package com.example.service;

import com.example.core.command.DryRunDmlCommand;
import com.example.core.strategy.DatabaseStrategy;
import com.example.core.strategy.DatabaseStrategyFactory;
import com.example.database.entity.DmlAuditLog;
import com.example.database.repository.DmlAuditLogRepository;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.SerializationFeature;
import net.sf.jsqlparser.JSQLParserException;
import net.sf.jsqlparser.expression.DoubleValue;
import net.sf.jsqlparser.expression.Expression;
import net.sf.jsqlparser.expression.LongValue;
import net.sf.jsqlparser.expression.NullValue;
import net.sf.jsqlparser.expression.StringValue;
import net.sf.jsqlparser.expression.operators.relational.ExpressionList;
import net.sf.jsqlparser.expression.operators.relational.ItemsList;
import net.sf.jsqlparser.expression.operators.relational.MultiExpressionList;
import net.sf.jsqlparser.parser.CCJSqlParserUtil;
import net.sf.jsqlparser.schema.Column;
import net.sf.jsqlparser.schema.Table;
import net.sf.jsqlparser.statement.Statement;
import net.sf.jsqlparser.statement.delete.Delete;
import net.sf.jsqlparser.statement.insert.Insert;
import net.sf.jsqlparser.statement.update.Update;
import net.sf.jsqlparser.statement.update.UpdateSet;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.math.BigDecimal;
import java.nio.charset.StandardCharsets;
import java.sql.Connection;
import java.sql.DatabaseMetaData;
import java.sql.DriverManager;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.ResultSetMetaData;
import java.sql.SQLException;
import java.sql.SQLFeatureNotSupportedException;
import java.sql.Types;
import java.time.LocalDate;
import java.time.LocalDateTime;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;

/**
 * Kilitlemesiz (non-locking) DML Dry-Run ve 1-Click Undo servisi.
 * Dry-Run aşamasında kesinlikle açık veritabanı transaction'ı (BEGIN/ROLLBACK) tutulmaz;
 * yalnızca salt okunur SELECT COUNT(*) ve diyalekte uygun önizleme sorgusu çalıştırılır.
 */
@Service
public class DmlDryRunService {

    private static final long DRY_RUN_TTL_MS = 15 * 60 * 1000L; // 15 dakika
    private static final int DEFAULT_PREVIEW_LIMIT = 50;

    @Autowired
    private DmlAuditLogRepository auditLogRepository;

    @Autowired
    private DmlSchemaHelper schemaHelper;

    @Autowired
    private MssqlSqlcmdBridge mssqlBridge;

    @Autowired
    private DmlUndoService undoService;

    @Autowired
    private DocumentImportService documentImportService;

    private final ObjectMapper objectMapper = new ObjectMapper()
            .disable(SerializationFeature.WRITE_DATES_AS_TIMESTAMPS);

    private final Map<String, PendingDryRun> pendingStore = new ConcurrentHashMap<>();

    /**
     * UPDATE veya DELETE sorgusunu JSqlParser AST ile analiz eder,
     * veritabanını kilitlemeden etkilenecek kayıt sayısını ve öncesi/sonrası farkını (diff) döndürür.
     */
    public Map<String, Object> dryRun(DryRunDmlCommand command) {
        if (command == null || command.getSql() == null || command.getSql().trim().isEmpty()) {
            throw new IllegalArgumentException("Analiz edilecek SQL sorgusu boş olamaz.");
        }
        if (command.getConnectionUrl() == null || command.getConnectionUrl().trim().isEmpty()) {
            throw new IllegalArgumentException("Hedef veritabanı bağlantı adresi (connectionUrl) eksik.");
        }

        String sql = command.getSql().trim();
        DatabaseStrategy strategy = DatabaseStrategyFactory.resolve(
                command.getTargetDbType(), command.getConnectionUrl()
        );
        int previewLimit = command.getPreviewLimit() > 0 ? command.getPreviewLimit() : DEFAULT_PREVIEW_LIMIT;

        List<String> statements = splitSqlStatements(sql);
        if (statements.isEmpty()) {
            throw new IllegalArgumentException("Analiz edilecek geçerli bir SQL sorgusu bulunamadı.");
        }
        if (statements.size() > 1 || statements.get(0).trim().toUpperCase().startsWith("INSERT")) {
            return dryRunInsertOrBatch(command, strategy, statements, previewLimit);
        }

        ParsedDml parsed = parseAndValidateDml(statements.get(0));

        String countSql = strategy.buildCountQuery(parsed.tableName, parsed.whereClause);
        String previewSql = strategy.buildPreviewQuery(parsed.tableName, parsed.whereClause, previewLimit);

        long affectedRowCount;
        List<Map<String, Object>> beforeRows;

        // KİLİTLEMESİZ OKUMA: Auto-commit modunda salt okunur SELECT sorguları (BEGIN/ROLLBACK YOK)
        if (mssqlBridge.isMssqlWindowsAuth(command.getConnectionUrl())) {
            String[] hostDb = mssqlBridge.parseMssqlHostAndDb(command.getConnectionUrl());
            affectedRowCount = mssqlBridge.executeCountViaSqlcmd(hostDb[0], hostDb[1], countSql);
            beforeRows = mssqlBridge.executeSelectJsonViaSqlcmd(hostDb[0], hostDb[1], previewSql);
        } else {
            try (Connection conn = DriverManager.getConnection(command.getConnectionUrl())) {
                try {
                    conn.setReadOnly(true);
                } catch (Exception ignored) {
                    // Bazı sürücüler setReadOnly'yi desteklemeyebilir
                }

                affectedRowCount = schemaHelper.executeCountQuery(conn, countSql);
                beforeRows = schemaHelper.executeSelectQuery(conn, previewSql);
            } catch (SQLException e) {
                throw new RuntimeException("Dry-Run önizleme sorgusu çalıştırılamadı: " + e.getMessage(), e);
            }
        }

        List<Map<String, Object>> diffs = buildDiffs(parsed, beforeRows);

        pruneExpiredDryRuns();
        String dryRunToken = UUID.randomUUID().toString();
        PendingDryRun pending = new PendingDryRun(
                dryRunToken,
                parsed.operationType,
                parsed.tableName,
                parsed.whereClause,
                sql,
                command.getConnectionUrl(),
                strategy.getDbType(),
                affectedRowCount,
                diffs,
                System.currentTimeMillis()
        );
        pendingStore.put(dryRunToken, pending);
        command.setDryRunToken(dryRunToken);

        Map<String, Object> response = new LinkedHashMap<>();
        response.put("status", "DRY_RUN_READY");
        response.put("dryRunToken", dryRunToken);
        response.put("operationType", parsed.operationType);
        response.put("tableName", parsed.tableName);
        response.put("whereClause", parsed.whereClause);
        response.put("dbType", strategy.getDbType());
        response.put("affectedRowCount", affectedRowCount);
        response.put("previewLimit", previewLimit);
        response.put("previewTruncated", affectedRowCount > beforeRows.size());
        response.put("previewQuery", previewSql);
        response.put("originalSql", sql);
        response.put("diffs", diffs);
        return response;
    }

    /**
     * Dry-Run token'ını onaylar, kısa bir @Transactional blok içinde DML sorgusunu çalıştırır
     * ve eski veriyi JSON olarak DmlAuditLog tablosuna kaydeder.
     */
    @Transactional
    public Map<String, Object> confirm(String dryRunToken, String executedBy) {
        pruneExpiredDryRuns();
        PendingDryRun pending = pendingStore.get(dryRunToken);
        if (pending == null) {
            throw new IllegalArgumentException("Geçersiz veya süresi dolmuş dryRunToken: " + dryRunToken);
        }

        DatabaseStrategy strategy = DatabaseStrategyFactory.resolve(pending.dbType, pending.connectionUrl);

        // INSERT veya Coklu Islem Paketi (BATCH) icin atomik tek @Transactional yurutme + 1-Click Undo kaydi
        if (pending.batchStatements != null && !pending.batchStatements.isEmpty()) {
            int totalAffected = 0;
            List<Map<String, Object>> undoSteps = new ArrayList<>();
            if (mssqlBridge.isMssqlWindowsAuth(pending.connectionUrl)) {
                String[] hostDb = mssqlBridge.parseMssqlHostAndDb(pending.connectionUrl);
                StringBuilder batch = new StringBuilder("SET XACT_ABORT ON; BEGIN TRAN;\n");
                for (String s : pending.batchStatements) {
                    batch.append(s).append(";\n");
                }
                batch.append("COMMIT TRAN;");
                mssqlBridge.runSqlcmd(hostDb[0], hostDb[1], batch.toString());
                totalAffected = (int) pending.affectedRowCount;
            } else {
                try (Connection conn = DriverManager.getConnection(pending.connectionUrl)) {
                    conn.setAutoCommit(false);
                    Map<String, DmlSchemaHelper.TableSchemaMeta> schemaCache = new LinkedHashMap<>();
                    try (java.sql.Statement stmt = conn.createStatement()) {
                        for (String s : pending.batchStatements) {
                            Statement parsedStmt = null;
                            try { parsedStmt = CCJSqlParserUtil.parse(s); } catch (Exception ignored) {}

                            if (parsedStmt instanceof Update || parsedStmt instanceof Delete) {
                                ParsedDml pd = parseAndValidateDml(s);
                                String snapSql = "SELECT * FROM " + strategy.formatTableName(pd.tableName)
                                        + " WHERE " + strategy.normalizeWhereClause(pd.whereClause);
                                List<Map<String, Object>> snapRows = schemaHelper.executeSelectQuery(conn, snapSql);
                                int cnt = stmt.executeUpdate(s);
                                if (cnt > 0) totalAffected += cnt;
                                Map<String, Object> uStep = new LinkedHashMap<>();
                                uStep.put("undoType", parsedStmt instanceof Delete ? "RESTORE_DELETED" : "RESTORE_UPDATED");
                                uStep.put("table", pd.tableName);
                                uStep.put("rows", snapRows);
                                undoSteps.add(uStep);
                            } else if (parsedStmt instanceof Insert) {
                                Insert ins = (Insert) parsedStmt;
                                String tbl = ins.getTable() != null ? stripQuotes(ins.getTable().getName()) : "";
                                DmlSchemaHelper.TableSchemaMeta tMeta = schemaCache.computeIfAbsent(
                                        tbl.toLowerCase(), k -> schemaHelper.inspectTableSchemaMeta(conn, strategy, tbl));
                                List<String> cols = new ArrayList<>();
                                if (ins.getColumns() != null) {
                                    for (Column c : ins.getColumns()) cols.add(stripQuotes(c.getColumnName()));
                                }
                                String pkCol = tMeta.pkColumn != null ? tMeta.pkColumn : (cols.isEmpty() ? null : cols.get(0));
                                List<Object> capturedPks = new ArrayList<>();
                                int cnt = executeInsertCaptureKeys(stmt, s, pkCol, strategy.getDbType(), capturedPks);
                                if (cnt > 0) totalAffected += cnt;

                                if (capturedPks.isEmpty()) {
                                    for (Map<String, Object> rowMap : extractInsertRows(ins, cols)) {
                                        Object pkVal = pkCol != null ? schemaHelper.getValueIgnoreCase(rowMap, pkCol) : null;
                                        if (pkVal != null) {
                                            capturedPks.add(pkVal);
                                        }
                                    }
                                }

                                String actualTbl = tMeta.actualTableName != null ? tMeta.actualTableName : tbl;
                                if (pkCol != null) {
                                    for (Object pkVal : capturedPks) {
                                        if (pkVal != null) {
                                            Map<String, Object> uStep = new LinkedHashMap<>();
                                            uStep.put("undoType", "DELETE_INSERTED");
                                            uStep.put("table", actualTbl);
                                            uStep.put("pkColumn", pkCol);
                                            uStep.put("pkValue", pkVal);
                                            undoSteps.add(uStep);
                                        }
                                    }
                                }
                            } else {
                                int cnt = stmt.executeUpdate(s);
                                if (cnt > 0) totalAffected += cnt;
                            }
                        }
                        conn.commit();
                    } catch (Exception ex) {
                        try { conn.rollback(); } catch (SQLException ignored) {}
                        throw ex;
                    }
                } catch (Exception e) {
                    throw new RuntimeException("Onaylı DML paketi çalıştırılamadı: " + e.getMessage(), e);
                }
            }

            String snapshotJson;
            try {
                snapshotJson = objectMapper.writeValueAsString(undoSteps);
            } catch (Exception e) {
                snapshotJson = "[]";
            }

            DmlAuditLog auditLog = new DmlAuditLog();
            auditLog.setDryRunToken(pending.token);
            auditLog.setOperationType(pending.operationType);
            auditLog.setTableName(pending.tableName);
            auditLog.setWhereClause(pending.whereClause != null ? pending.whereClause : "BATCH");
            auditLog.setExecutedSql(pending.originalSql);
            auditLog.setDbType(pending.dbType);
            auditLog.setConnectionUrl(pending.connectionUrl);
            auditLog.setAffectedRowCount(totalAffected);
            auditLog.setBeforeDataJson(snapshotJson);
            auditLog.setExecutedBy(executedBy != null ? executedBy : "system");
            auditLog.setExecutedAt(LocalDateTime.now());
            auditLog.setUndone(false);
            DmlAuditLog saved = auditLogRepository.save(auditLog);
            pendingStore.remove(dryRunToken);

            Map<String, Object> result = new LinkedHashMap<>();
            result.put("status", "CONFIRMED");
            result.put("auditId", saved.getId());
            result.put("dryRunToken", saved.getDryRunToken());
            result.put("operationType", saved.getOperationType());
            result.put("tableName", saved.getTableName());
            result.put("affectedRowCount", totalAffected);
            result.put("executedAt", saved.getExecutedAt().toString());
            String actionVerb = "INSERT".equalsIgnoreCase(saved.getOperationType()) ? "eklendi" : "işlendi";
            result.put("message", totalAffected + " satır başarıyla " + actionVerb + ".");
            return result;
        }

        String snapshotSql = "SELECT * FROM " + strategy.formatTableName(pending.tableName)
                + " WHERE " + strategy.normalizeWhereClause(pending.whereClause);

        List<Map<String, Object>> fullBeforeSnapshot;
        int actualAffectedRows;

        if (mssqlBridge.isMssqlWindowsAuth(pending.connectionUrl)) {
            String[] hostDb = mssqlBridge.parseMssqlHostAndDb(pending.connectionUrl);
            fullBeforeSnapshot = mssqlBridge.executeSelectJsonViaSqlcmd(hostDb[0], hostDb[1], snapshotSql);
            actualAffectedRows = mssqlBridge.executeDmlViaSqlcmd(hostDb[0], hostDb[1], pending.originalSql);
        } else {
            try (Connection conn = DriverManager.getConnection(pending.connectionUrl)) {
                conn.setAutoCommit(false);
                try {
                    fullBeforeSnapshot = schemaHelper.executeSelectQuery(conn, snapshotSql);
                    try (java.sql.Statement stmt = conn.createStatement()) {
                        actualAffectedRows = stmt.executeUpdate(pending.originalSql);
                    }
                    conn.commit();
                } catch (Exception ex) {
                    try {
                        conn.rollback();
                    } catch (SQLException ignored) {}
                    throw ex;
                }
            } catch (Exception e) {
                throw new RuntimeException("Onaylı DML işlemi çalıştırılamadı: " + e.getMessage(), e);
            }
        }

        String beforeJson;
        try {
            beforeJson = objectMapper.writeValueAsString(fullBeforeSnapshot);
        } catch (Exception e) {
            throw new RuntimeException("Eski veri JSON formatına dönüştürülemedi: " + e.getMessage(), e);
        }

        DmlAuditLog auditLog = new DmlAuditLog();
        auditLog.setDryRunToken(pending.token);
        auditLog.setOperationType(pending.operationType);
        auditLog.setTableName(pending.tableName);
        auditLog.setWhereClause(pending.whereClause);
        auditLog.setExecutedSql(pending.originalSql);
        auditLog.setDbType(pending.dbType);
        auditLog.setConnectionUrl(pending.connectionUrl);
        auditLog.setAffectedRowCount(actualAffectedRows);
        auditLog.setBeforeDataJson(beforeJson);
        auditLog.setExecutedBy(executedBy != null ? executedBy : "system");
        auditLog.setExecutedAt(LocalDateTime.now());
        auditLog.setUndone(false);

        DmlAuditLog saved = auditLogRepository.save(auditLog);
        pendingStore.remove(dryRunToken);

        Map<String, Object> result = new LinkedHashMap<>();
        result.put("status", "CONFIRMED");
        result.put("auditId", saved.getId());
        result.put("dryRunToken", saved.getDryRunToken());
        result.put("operationType", saved.getOperationType());
        result.put("tableName", saved.getTableName());
        result.put("affectedRowCount", actualAffectedRows);
        result.put("executedAt", saved.getExecutedAt().toString());
        String actionVerb = "DELETE".equalsIgnoreCase(saved.getOperationType()) ? "silindi" : "güncellendi";
        result.put("message", actualAffectedRows + " satır başarıyla " + actionVerb + ".");
        return result;
    }

    /**
     * 1-Click Undo: DmlAuditLog içindeki eski JSON verisini okuyarak
     * DELETE işlemlerini INSERT ile, UPDATE işlemlerini PK bazlı UPDATE ile geri alır.
     */
    @Transactional

    public PendingDryRun getPendingDryRun(String dryRunToken) {
        pruneExpiredDryRuns();
        return pendingStore.get(dryRunToken);
    }

    /**
     * Orijinal SELECT/UPDATE/DELETE SQL ifadesinden hedef tablo adini cikarir.
     */
    public String extractTableNameFromSql(String sql) {
        if (sql == null || sql.trim().isEmpty()) {
            return null;
        }
        java.util.regex.Matcher mDml = java.util.regex.Pattern.compile(
                "\\b(?:UPDATE|DELETE\\s+FROM|INTO)\\s+(?:[\\[\"`]?[\\w\\u00C0-\\u017F]+[\\]\"`]?\\.)?[\\[\"`]?([A-Za-z_\\u00C0-\\u017F][\\w\\u00C0-\\u017F]*)[\\]\"`]?",
                java.util.regex.Pattern.CASE_INSENSITIVE
        ).matcher(sql);
        if (mDml.find()) {
            return stripQuotes(mDml.group(1));
        }
        java.util.regex.Matcher mFrom = java.util.regex.Pattern.compile(
                "\\bFROM\\s+(?:[\\[\"`]?[\\w\\u00C0-\\u017F]+[\\]\"`]?\\.)?[\\[\"`]?([A-Za-z_\\u00C0-\\u017F][\\w\\u00C0-\\u017F]*)[\\]\"`]?",
                java.util.regex.Pattern.CASE_INSENSITIVE
        ).matcher(sql);
        if (mFrom.find()) {
            return stripQuotes(mFrom.group(1));
        }
        return null;
    }

    /**
     * Dry-Run Onay (DmlAuditLog) kayitlarindan tablonun gecmis satir arsivini dondurur.
     * "Tablo Gecmisini Gor" butonuyla tum 5 veritabaninda sorunsuz calisir.
     */

    ParsedDml parseAndValidateDml(String sql) {
        Statement statement;
        try {
            statement = CCJSqlParserUtil.parse(sql);
        } catch (JSQLParserException e) {
            throw new IllegalArgumentException("SQL sözdizimi JSqlParser ile ayrıştırılamadı: " + e.getMessage(), e);
        }

        if (statement instanceof Update) {
            Update update = (Update) statement;
            Expression where = update.getWhere();
            if (where == null || where.toString().trim().isEmpty()) {
                throw new SecurityException("Güvenlik İhlali: WHERE koşulu olmayan UPDATE sorgusuna izin verilmez.");
            }
            String tableName = extractTableName(update.getTable());
            Map<String, Object> setValues = new LinkedHashMap<>();
            if (update.getUpdateSets() != null) {
                for (UpdateSet updateSet : update.getUpdateSets()) {
                    List<Column> cols = updateSet.getColumns();
                    List<Expression> exprs = updateSet.getExpressions();
                    int size = Math.min(cols.size(), exprs.size());
                    for (int i = 0; i < size; i++) {
                        String colName = stripQuotes(cols.get(i).getColumnName());
                        Object val = extractLiteralOrExpression(exprs.get(i));
                        setValues.put(colName, val);
                    }
                }
            }
            return new ParsedDml("UPDATE", tableName, where.toString().trim(), setValues);
        }

        if (statement instanceof Delete) {
            Delete delete = (Delete) statement;
            Expression where = delete.getWhere();
            if (where == null || where.toString().trim().isEmpty()) {
                throw new SecurityException("Güvenlik İhlali: WHERE koşulu olmayan DELETE sorgusuna izin verilmez.");
            }
            String tableName = extractTableName(delete.getTable());
            return new ParsedDml("DELETE", tableName, where.toString().trim(), Collections.emptyMap());
        }

        throw new IllegalArgumentException("Yalnızca UPDATE veya DELETE sorguları Dry-Run ile işlenebilir.");
    }

    private String extractTableName(Table table) {
        if (table == null) {
            throw new IllegalArgumentException("Hedef tablo adı çözümlenemedi.");
        }
        String name = stripQuotes(table.getName());
        if (table.getSchemaName() != null && !table.getSchemaName().trim().isEmpty()) {
            return stripQuotes(table.getSchemaName()) + "." + name;
        }
        return name;
    }

    private String stripQuotes(String identifier) {
        if (identifier == null) return "";
        String s = identifier.trim();
        if ((s.startsWith("[") && s.endsWith("]"))
                || (s.startsWith("\"") && s.endsWith("\""))
                || (s.startsWith("`") && s.endsWith("`"))) {
            return s.substring(1, s.length() - 1);
        }
        return s;
    }

    private Object extractLiteralOrExpression(Expression expr) {
        if (expr == null || expr instanceof NullValue) {
            return null;
        }
        if (expr instanceof StringValue) {
            return ((StringValue) expr).getValue();
        }
        if (expr instanceof LongValue) {
            return ((LongValue) expr).getValue();
        }
        if (expr instanceof DoubleValue) {
            return ((DoubleValue) expr).getValue();
        }
        return expr.toString();
    }


    private List<Map<String, Object>> buildDiffs(ParsedDml parsed, List<Map<String, Object>> beforeRows) {
        List<Map<String, Object>> diffs = new ArrayList<>();
        for (Map<String, Object> before : beforeRows) {
            Map<String, Object> entry = new LinkedHashMap<>();
            entry.put("before", before);

            if ("DELETE".equals(parsed.operationType)) {
                entry.put("after", null);
                entry.put("changes", Collections.singletonMap("_action", "DELETE"));
            } else {
                Map<String, Object> after = new LinkedHashMap<>(before);
                Map<String, Object> changes = new LinkedHashMap<>();

                for (Map.Entry<String, Object> setEntry : parsed.setValues.entrySet()) {
                    String targetKey = findMatchingKey(after, setEntry.getKey());
                    Object oldVal = after.get(targetKey);
                    Object newVal = setEntry.getValue();
                    after.put(targetKey, newVal);

                    Map<String, Object> delta = new LinkedHashMap<>();
                    delta.put("before", oldVal);
                    delta.put("after", newVal);
                    changes.put(targetKey, delta);
                }

                entry.put("after", after);
                entry.put("changes", changes);
            }
            diffs.add(entry);
        }
        return diffs;
    }

    private String findMatchingKey(Map<String, Object> row, String columnName) {
        for (String existing : row.keySet()) {
            if (existing.equalsIgnoreCase(columnName)) {
                return existing;
            }
        }
        return columnName;
    }


    private void pruneExpiredDryRuns() {
        long now = System.currentTimeMillis();
        pendingStore.entrySet().removeIf(entry -> (now - entry.getValue().createdAt) > DRY_RUN_TTL_MS);
    }

    // --- MSSQL Windows Authentication (sqlcmd, DLL gerektirmez) Yardımcıları ---


    static class ParsedDml {
        final String operationType;
        final String tableName;
        final String whereClause;
        final Map<String, Object> setValues;

        ParsedDml(String operationType, String tableName, String whereClause, Map<String, Object> setValues) {
            this.operationType = operationType;
            this.tableName = tableName;
            this.whereClause = whereClause;
            this.setValues = setValues;
        }
    }

    /**
     * INSERT veya noktali virgul (;) ile ayrilmis coklu INSERT/UPDATE/DELETE paketleri icin
     * kilitlemesiz (non-locking) Dry-Run onizlemesi uretir.
     */
    private Map<String, Object> dryRunInsertOrBatch(
            DryRunDmlCommand command,
            DatabaseStrategy strategy,
            List<String> statements,
            int previewLimit) {
        long totalAffected = 0L;
        List<Map<String, Object>> allDiffs = new ArrayList<>();
        List<Map<String, Object>> steps = new ArrayList<>();
        Set<String> touchedTables = new LinkedHashSet<>();
        boolean allInserts = true;

        Connection readConn = null;
        boolean useWindowsAuth = mssqlBridge.isMssqlWindowsAuth(command.getConnectionUrl());
        try {
            if (!useWindowsAuth) {
                readConn = DriverManager.getConnection(command.getConnectionUrl());
                try { readConn.setReadOnly(true); } catch (Exception ignored) {}
            }

            int stepNo = 0;
            for (String stmtSql : statements) {
                stepNo++;
                Statement parsedStmt;
                try {
                    parsedStmt = CCJSqlParserUtil.parse(stmtSql);
                } catch (JSQLParserException e) {
                    throw new IllegalArgumentException("Adım " + stepNo + " SQL sözdizimi ayrıştırılamadı: " + e.getMessage(), e);
                }

                if (parsedStmt instanceof Insert) {
                    Insert ins = (Insert) parsedStmt;
                    String tblName = ins.getTable() != null ? stripQuotes(ins.getTable().getName()) : "UNKNOWN";
                    touchedTables.add(tblName);

                    List<String> cols = new ArrayList<>();
                    if (ins.getColumns() != null) {
                        for (Column c : ins.getColumns()) {
                            cols.add(stripQuotes(c.getColumnName()));
                        }
                    }

                    List<Map<String, Object>> insertRows = extractInsertRows(ins, cols);
                    int rowCount = Math.max(insertRows.size(), 1);
                    totalAffected += rowCount;

                    for (Map<String, Object> rMap : insertRows) {
                        if (allDiffs.size() < previewLimit) {
                            Map<String, Object> diff = new LinkedHashMap<>();
                            diff.put("operation", "INSERT");
                            diff.put("table", tblName);
                            diff.put("stepOrder", stepNo);
                            diff.put("before", rMap);
                            diff.put("after", rMap);
                            diff.put("changes", Collections.emptyMap());
                            allDiffs.add(diff);
                        }
                    }

                    Map<String, Object> stepInfo = new LinkedHashMap<>();
                    stepInfo.put("stepOrder", stepNo);
                    stepInfo.put("operationType", "INSERT");
                    stepInfo.put("tableName", tblName);
                    stepInfo.put("affectedRowCount", rowCount);
                    stepInfo.put("sql", stmtSql);
                    steps.add(stepInfo);
                } else {
                    allInserts = false;
                    ParsedDml parsed = parseAndValidateDml(stmtSql);
                    touchedTables.add(parsed.tableName);

                    String countSql = strategy.buildCountQuery(parsed.tableName, parsed.whereClause);
                    String previewSql = strategy.buildPreviewQuery(parsed.tableName, parsed.whereClause, previewLimit);

                    long count;
                    List<Map<String, Object>> beforeRows;
                    if (useWindowsAuth) {
                        String[] hostDb = mssqlBridge.parseMssqlHostAndDb(command.getConnectionUrl());
                        count = mssqlBridge.executeCountViaSqlcmd(hostDb[0], hostDb[1], countSql);
                        beforeRows = mssqlBridge.executeSelectJsonViaSqlcmd(hostDb[0], hostDb[1], previewSql);
                    } else {
                        count = schemaHelper.executeCountQuery(readConn, countSql);
                        beforeRows = schemaHelper.executeSelectQuery(readConn, previewSql);
                    }
                    totalAffected += count;

                    List<Map<String, Object>> stepDiffs = buildDiffs(parsed, beforeRows);
                    for (Map<String, Object> d : stepDiffs) {
                        if (allDiffs.size() < previewLimit) {
                            d.put("table", parsed.tableName);
                            d.put("stepOrder", stepNo);
                            allDiffs.add(d);
                        }
                    }

                    Map<String, Object> stepInfo = new LinkedHashMap<>();
                    stepInfo.put("stepOrder", stepNo);
                    stepInfo.put("operationType", parsed.operationType);
                    stepInfo.put("tableName", parsed.tableName);
                    stepInfo.put("affectedRowCount", count);
                    stepInfo.put("sql", stmtSql);
                    steps.add(stepInfo);
                }
            }
        } catch (SecurityException | IllegalArgumentException ex) {
            throw ex;
        } catch (Exception e) {
            throw new RuntimeException("Dry-Run önizleme sorgusu çalıştırılamadı: " + e.getMessage(), e);
        } finally {
            if (readConn != null) {
                try { readConn.close(); } catch (SQLException ignored) {}
            }
        }

        String opType = (statements.size() == 1 && allInserts) ? "INSERT" : "BATCH";
        String tableSummary = String.join(", ", touchedTables);

        pruneExpiredDryRuns();
        String dryRunToken = UUID.randomUUID().toString();
        PendingDryRun pending = new PendingDryRun(
                dryRunToken,
                opType,
                tableSummary,
                statements.size() + " steps",
                String.join(";\n", statements),
                command.getConnectionUrl(),
                strategy.getDbType(),
                totalAffected,
                allDiffs,
                System.currentTimeMillis(),
                statements
        );
        pendingStore.put(dryRunToken, pending);
        command.setDryRunToken(dryRunToken);

        Map<String, Object> response = new LinkedHashMap<>();
        response.put("status", "DRY_RUN_READY");
        response.put("dryRunToken", dryRunToken);
        response.put("operationType", opType);
        response.put("tableName", tableSummary);
        response.put("whereClause", statements.size() + " steps");
        response.put("dbType", strategy.getDbType());
        response.put("affectedRowCount", totalAffected);
        response.put("previewLimit", previewLimit);
        response.put("previewTruncated", totalAffected > allDiffs.size());
        response.put("previewQuery", "");
        response.put("originalSql", String.join(";\n", statements));
        response.put("diffs", allDiffs);
        response.put("steps", steps);
        return response;
    }

    private int executeInsertCaptureKeys(
            java.sql.Statement stmt,
            String sql,
            String pkCol,
            String dbType,
            List<Object> capturedPks) throws SQLException {
        String upper = sql != null ? sql.toUpperCase() : "";
        boolean hasReturning = upper.contains(" RETURNING ");
        boolean preferNamedKey = !hasReturning && pkCol != null && !pkCol.isBlank()
                && ("postgresql".equalsIgnoreCase(dbType)
                || "oracle".equalsIgnoreCase(dbType)
                || "firebird".equalsIgnoreCase(dbType));

        int cnt;
        boolean keysRequested = false;
        if (preferNamedKey) {
            try {
                cnt = stmt.executeUpdate(sql, new String[]{pkCol});
                keysRequested = true;
            } catch (SQLFeatureNotSupportedException e) {
                cnt = stmt.executeUpdate(sql, java.sql.Statement.RETURN_GENERATED_KEYS);
                keysRequested = true;
            }
        } else if (!hasReturning) {
            try {
                cnt = stmt.executeUpdate(sql, java.sql.Statement.RETURN_GENERATED_KEYS);
                keysRequested = true;
            } catch (SQLFeatureNotSupportedException e) {
                cnt = stmt.executeUpdate(sql);
            }
        } else {
            cnt = stmt.executeUpdate(sql);
        }

        if (keysRequested) {
            try (ResultSet gk = stmt.getGeneratedKeys()) {
                if (gk != null) {
                    ResultSetMetaData md = gk.getMetaData();
                    int colCount = md != null ? md.getColumnCount() : 1;
                    int pkIdx = 1;
                    if (pkCol != null && md != null) {
                        for (int i = 1; i <= colCount; i++) {
                            String lbl = md.getColumnLabel(i);
                            String name = md.getColumnName(i);
                            if (pkCol.equalsIgnoreCase(lbl) || pkCol.equalsIgnoreCase(name)) {
                                pkIdx = i;
                                break;
                            }
                        }
                    }
                    while (gk.next()) {
                        Object keyVal = gk.getObject(pkIdx);
                        if (keyVal != null) {
                            capturedPks.add(keyVal);
                        }
                    }
                }
            } catch (SQLException ignored) {
                // Fallback to explicit INSERT column values if driver does not expose generated keys
            }
        }
        return cnt;
    }

    private List<Map<String, Object>> extractInsertRows(Insert ins, List<String> cols) {
        List<Map<String, Object>> rows = new ArrayList<>();
        ItemsList itemsList = ins.getItemsList();
        List<ExpressionList> exprLists = new ArrayList<>();
        if (itemsList instanceof ExpressionList) {
            exprLists.add((ExpressionList) itemsList);
        } else if (itemsList instanceof MultiExpressionList) {
            exprLists.addAll(((MultiExpressionList) itemsList).getExpressionLists());
        }
        for (ExpressionList el : exprLists) {
            Map<String, Object> row = new LinkedHashMap<>();
            List<Expression> exprs = el.getExpressions();
            for (int i = 0; i < exprs.size(); i++) {
                String colName = i < cols.size() ? cols.get(i) : ("COL_" + (i + 1));
                row.put(colName, evaluateLiteralExpression(exprs.get(i)));
            }
            if (!row.isEmpty()) {
                rows.add(row);
            }
        }
        return rows;
    }

    private Object evaluateLiteralExpression(Expression expr) {
        if (expr == null || expr instanceof NullValue) return null;
        if (expr instanceof StringValue) return ((StringValue) expr).getValue();
        if (expr instanceof LongValue) return ((LongValue) expr).getValue();
        if (expr instanceof DoubleValue) return ((DoubleValue) expr).getValue();
        return expr.toString();
    }

    static List<String> splitSqlStatements(String sql) {
        List<String> result = new ArrayList<>();
        if (sql == null || sql.trim().isEmpty()) return result;
        StringBuilder current = new StringBuilder();
        boolean inSingle = false;
        boolean inDouble = false;
        int n = sql.length();
        for (int i = 0; i < n; i++) {
            char ch = sql.charAt(i);
            if (ch == '\'' && !inDouble) {
                if (inSingle && i + 1 < n && sql.charAt(i + 1) == '\'') {
                    current.append("''");
                    i++;
                    continue;
                }
                inSingle = !inSingle;
                current.append(ch);
            } else if (ch == '"' && !inSingle) {
                inDouble = !inDouble;
                current.append(ch);
            } else if (ch == '-' && !inSingle && !inDouble && i + 1 < n && sql.charAt(i + 1) == '-') {
                while (i < n && sql.charAt(i) != '\n') i++;
                current.append('\n');
            } else if (ch == ';' && !inSingle && !inDouble) {
                String trimmed = current.toString().trim();
                if (!trimmed.isEmpty()) result.add(trimmed);
                current.setLength(0);
            } else {
                current.append(ch);
            }
        }
        String tail = current.toString().trim();
        if (!tail.isEmpty()) result.add(tail);
        return result;
    }

    public static class PendingDryRun {
        public final String token;
        public final String operationType;
        public final String tableName;
        public final String whereClause;
        public final String originalSql;
        public final String connectionUrl;
        public final String dbType;
        public final long affectedRowCount;
        public final List<Map<String, Object>> diffs;
        public final long createdAt;
        public final List<String> batchStatements;

        PendingDryRun(String token, String operationType, String tableName, String whereClause,
                      String originalSql, String connectionUrl, String dbType, long affectedRowCount,
                      List<Map<String, Object>> diffs, long createdAt) {
            this(token, operationType, tableName, whereClause, originalSql, connectionUrl, dbType,
                    affectedRowCount, diffs, createdAt, null);
        }

        PendingDryRun(String token, String operationType, String tableName, String whereClause,
                      String originalSql, String connectionUrl, String dbType, long affectedRowCount,
                      List<Map<String, Object>> diffs, long createdAt, List<String> batchStatements) {
            this.token = token;
            this.operationType = operationType;
            this.tableName = tableName;
            this.whereClause = whereClause;
            this.originalSql = originalSql;
            this.connectionUrl = connectionUrl;
            this.dbType = dbType;
            this.affectedRowCount = affectedRowCount;
            this.diffs = diffs;
            this.createdAt = createdAt;
            this.batchStatements = batchStatements;
        }
    }

    public Map<String, Object> undo(Long auditId, String requestedBy) {
        return undoService.undo(auditId, requestedBy);
    }

    public List<Map<String, Object>> getTableArchiveRows(String tableName, int limit) {
        return undoService.getTableArchiveRows(tableName, limit);
    }

    public List<Map<String, Object>> getRowHistoryRows(String tableName, Map<String, Object> rowData) {
        return undoService.getRowHistoryRows(tableName, rowData);
    }

    public Map<String, Object> executeDocumentImport(
            String connectionUrl,
            String dbType,
            String fileName,
            List<Map<String, Object>> operations,
            String executedBy) {
        return documentImportService.executeDocumentImport(connectionUrl, dbType, fileName, operations, executedBy);
    }

    public Map<String, Object> executeDocumentImport(
            String connectionUrl,
            String dbType,
            String fileName,
            List<Map<String, Object>> operations,
            String executedBy,
            String language) {
        return documentImportService.executeDocumentImport(connectionUrl, dbType, fileName, operations, executedBy, language);
    }

    public Map<String, Object> previewDocumentImportBatch(
            String connectionUrl,
            String dbType,
            String fileName,
            List<Map<String, Object>> operations,
            String language) {
        return documentImportService.previewDocumentImportBatch(connectionUrl, dbType, fileName, operations, language);
    }

}
