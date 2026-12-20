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
        if (isMssqlWindowsAuth(command.getConnectionUrl())) {
            String[] hostDb = parseMssqlHostAndDb(command.getConnectionUrl());
            affectedRowCount = executeCountViaSqlcmd(hostDb[0], hostDb[1], countSql);
            beforeRows = executeSelectJsonViaSqlcmd(hostDb[0], hostDb[1], previewSql);
        } else {
            try (Connection conn = DriverManager.getConnection(command.getConnectionUrl())) {
                try {
                    conn.setReadOnly(true);
                } catch (Exception ignored) {
                    // Bazı sürücüler setReadOnly'yi desteklemeyebilir
                }

                affectedRowCount = executeCountQuery(conn, countSql);
                beforeRows = executeSelectQuery(conn, previewSql);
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
            if (isMssqlWindowsAuth(pending.connectionUrl)) {
                String[] hostDb = parseMssqlHostAndDb(pending.connectionUrl);
                StringBuilder batch = new StringBuilder("SET XACT_ABORT ON; BEGIN TRAN;\n");
                for (String s : pending.batchStatements) {
                    batch.append(s).append(";\n");
                }
                batch.append("COMMIT TRAN;");
                runSqlcmd(hostDb[0], hostDb[1], batch.toString());
                totalAffected = (int) pending.affectedRowCount;
            } else {
                try (Connection conn = DriverManager.getConnection(pending.connectionUrl)) {
                    conn.setAutoCommit(false);
                    Map<String, TableSchemaMeta> schemaCache = new LinkedHashMap<>();
                    try (java.sql.Statement stmt = conn.createStatement()) {
                        for (String s : pending.batchStatements) {
                            Statement parsedStmt = null;
                            try { parsedStmt = CCJSqlParserUtil.parse(s); } catch (Exception ignored) {}

                            if (parsedStmt instanceof Update || parsedStmt instanceof Delete) {
                                ParsedDml pd = parseAndValidateDml(s);
                                String snapSql = "SELECT * FROM " + strategy.formatTableName(pd.tableName)
                                        + " WHERE " + strategy.normalizeWhereClause(pd.whereClause);
                                List<Map<String, Object>> snapRows = executeSelectQuery(conn, snapSql);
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
                                TableSchemaMeta tMeta = schemaCache.computeIfAbsent(
                                        tbl.toLowerCase(), k -> inspectTableSchemaMeta(conn, strategy, tbl));
                                int cnt = stmt.executeUpdate(s);
                                if (cnt > 0) totalAffected += cnt;
                                List<String> cols = new ArrayList<>();
                                if (ins.getColumns() != null) {
                                    for (Column c : ins.getColumns()) cols.add(stripQuotes(c.getColumnName()));
                                }
                                String pkCol = tMeta.pkColumn != null ? tMeta.pkColumn : (cols.isEmpty() ? null : cols.get(0));
                                for (Map<String, Object> rowMap : extractInsertRows(ins, cols)) {
                                    Object pkVal = pkCol != null ? getValueIgnoreCase(rowMap, pkCol) : null;
                                    if (pkCol != null && pkVal != null) {
                                        Map<String, Object> uStep = new LinkedHashMap<>();
                                        uStep.put("undoType", "DELETE_INSERTED");
                                        uStep.put("table", tMeta.actualTableName != null ? tMeta.actualTableName : tbl);
                                        uStep.put("pkColumn", pkCol);
                                        uStep.put("pkValue", pkVal);
                                        undoSteps.add(uStep);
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

        if (isMssqlWindowsAuth(pending.connectionUrl)) {
            String[] hostDb = parseMssqlHostAndDb(pending.connectionUrl);
            fullBeforeSnapshot = executeSelectJsonViaSqlcmd(hostDb[0], hostDb[1], snapshotSql);
            actualAffectedRows = executeDmlViaSqlcmd(hostDb[0], hostDb[1], pending.originalSql);
        } else {
            try (Connection conn = DriverManager.getConnection(pending.connectionUrl)) {
                conn.setAutoCommit(false);
                try {
                    fullBeforeSnapshot = executeSelectQuery(conn, snapshotSql);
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
    public Map<String, Object> undo(Long auditId, String requestedBy) {
        DmlAuditLog auditLog = auditLogRepository.findById(auditId)
                .orElseThrow(() -> new IllegalArgumentException("DML denetim kaydı bulunamadı: " + auditId));

        if (auditLog.isUndone()) {
            throw new IllegalStateException("Bu DML işlemi daha önce geri alınmış (auditId=" + auditId + ").");
        }

        List<Map<String, Object>> beforeRows;
        try {
            beforeRows = objectMapper.readValue(
                    auditLog.getBeforeDataJson(),
                    new TypeReference<List<Map<String, Object>>>() {}
            );
        } catch (Exception e) {
            throw new RuntimeException("Audit kaydındaki JSON verisi okunamadı: " + e.getMessage(), e);
        }

        DatabaseStrategy strategy = DatabaseStrategyFactory.resolve(auditLog.getDbType(), auditLog.getConnectionUrl());
        int restoredRows = 0;

        if (isMssqlWindowsAuth(auditLog.getConnectionUrl())) {
            String[] hostDb = parseMssqlHostAndDb(auditLog.getConnectionUrl());
            restoredRows = undoViaSqlcmd(hostDb[0], hostDb[1], strategy, auditLog.getOperationType(), auditLog.getTableName(), beforeRows);
        } else {
            try (Connection conn = DriverManager.getConnection(auditLog.getConnectionUrl())) {
                conn.setAutoCommit(false);
                try {
                    if ("DELETE".equalsIgnoreCase(auditLog.getOperationType())) {
                        restoredRows = undoDelete(conn, strategy, auditLog.getTableName(), beforeRows);
                    } else if ("UPDATE".equalsIgnoreCase(auditLog.getOperationType())) {
                        restoredRows = undoUpdate(conn, strategy, auditLog.getTableName(), beforeRows);
                    } else if ("DOCUMENT_IMPORT".equalsIgnoreCase(auditLog.getOperationType())
                            || "INSERT".equalsIgnoreCase(auditLog.getOperationType())
                            || "BATCH".equalsIgnoreCase(auditLog.getOperationType())) {
                        restoredRows = undoBatchSteps(conn, strategy, beforeRows);
                    } else {
                        throw new IllegalStateException("Desteklenmeyen undo işlem tipi: " + auditLog.getOperationType());
                    }
                    conn.commit();
                } catch (Exception ex) {
                    try {
                        conn.rollback();
                    } catch (SQLException ignored) {}
                    throw ex;
                }
            } catch (Exception e) {
                throw new RuntimeException("1-Click Undo işlemi başarısız oldu: " + e.getMessage(), e);
            }
        }

        auditLog.setUndone(true);
        auditLog.setUndoneAt(LocalDateTime.now());
        auditLogRepository.save(auditLog);

        Map<String, Object> result = new LinkedHashMap<>();
        result.put("status", "UNDONE");
        result.put("auditId", auditLog.getId());
        result.put("operationType", auditLog.getOperationType());
        result.put("tableName", auditLog.getTableName());
        result.put("restoredRowCount", restoredRows);
        result.put("undoneAt", auditLog.getUndoneAt().toString());
        result.put("message", restoredRows + " satır başarıyla eski haline geri yüklendi.");
        return result;
    }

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
    public List<Map<String, Object>> getTableArchiveRows(String tableName, int limit) {
        if (tableName == null || tableName.trim().isEmpty()) {
            return Collections.emptyList();
        }
        String cleanTable = tableName.contains(".")
                ? tableName.substring(tableName.lastIndexOf('.') + 1)
                : tableName;
        List<DmlAuditLog> logs = auditLogRepository.findByTableNameIgnoreCaseOrderByExecutedAtDesc(cleanTable);
        if (logs.isEmpty()) {
            return Collections.emptyList();
        }

        int maxRows = Math.max(1, limit);
        List<Map<String, Object>> archiveRows = new ArrayList<>();
        java.time.format.DateTimeFormatter fmt = java.time.format.DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss");

        for (DmlAuditLog log : logs) {
            if (archiveRows.size() >= maxRows) break;
            try {
                List<Map<String, Object>> beforeRows = objectMapper.readValue(
                        log.getBeforeDataJson(),
                        new TypeReference<List<Map<String, Object>>>() {}
                );
                String endTimeStr = log.getExecutedAt() != null ? log.getExecutedAt().format(fmt) : "";
                for (Map<String, Object> row : beforeRows) {
                    if (archiveRows.size() >= maxRows) break;
                    Map<String, Object> enriched = new LinkedHashMap<>(row);
                    enriched.put("SysStartTime", endTimeStr);
                    enriched.put("SysEndTime", endTimeStr);
                    archiveRows.add(enriched);
                }
            } catch (Exception ignored) {
            }
        }
        return archiveRows;
    }

    /**
     * Dry-Run Onay (DmlAuditLog) kayitlarindan tek bir satirin gecmis versiyonlarini dondurur.
     */
    public List<Map<String, Object>> getRowHistoryRows(String tableName, Map<String, Object> rowData) {
        if (tableName == null || rowData == null || rowData.isEmpty()) {
            return Collections.emptyList();
        }
        List<Map<String, Object>> allRows = getTableArchiveRows(tableName, 500);
        if (allRows.isEmpty()) {
            return Collections.emptyList();
        }

        String pkKey = null;
        for (String k : rowData.keySet()) {
            if ("id".equalsIgnoreCase(k) || k.toLowerCase().endsWith("id")) {
                pkKey = k;
                break;
            }
        }
        if (pkKey == null) {
            pkKey = rowData.keySet().iterator().next();
        }
        Object targetVal = rowData.get(pkKey);
        if (targetVal == null) {
            return Collections.emptyList();
        }
        String targetStr = String.valueOf(targetVal);

        List<Map<String, Object>> matched = new ArrayList<>();
        for (Map<String, Object> histRow : allRows) {
            String matchedKey = findMatchingKey(histRow, pkKey);
            Object val = histRow.get(matchedKey);
            if (val != null && targetStr.equals(String.valueOf(val))) {
                matched.add(histRow);
            }
        }
        return matched;
    }

    /**
     * Document-to-DB (Gorsel/PDF -> Veritabani) kullanici onayli aktarimini
     * Foreign Key hiyerarsisine uygun (once ana tablo, sonra detay tablosu) sirayla
     * kisa bir @Transactional blok icinde calistirir ve DmlAuditLog kaydi olusturur.
     */
    @Transactional
    public Map<String, Object> executeDocumentImport(
            String connectionUrl,
            String dbType,
            String filename,
            List<Map<String, Object>> operations,
            String executedBy) {
        return executeDocumentImport(connectionUrl, dbType, filename, operations, executedBy, "tr");
    }

    @Transactional
    @SuppressWarnings("unchecked")
    public Map<String, Object> executeDocumentImport(
            String connectionUrl,
            String dbType,
            String filename,
            List<Map<String, Object>> operations,
            String executedBy,
            String language) {
        boolean isEn = "en".equalsIgnoreCase(language);
        if (connectionUrl == null || connectionUrl.trim().isEmpty()) {
            throw new IllegalArgumentException(isEn
                    ? "Target database connection URL is missing."
                    : "Hedef veritabanı bağlantı adresi eksik.");
        }
        if (operations == null || operations.isEmpty()) {
            throw new IllegalArgumentException(isEn
                    ? "No data operations found to import."
                    : "Aktarılacak veri işlemi bulunamadı.");
        }

        DatabaseStrategy strategy = DatabaseStrategyFactory.resolve(dbType, connectionUrl);
        int totalInsertedOrUpdated = 0;
        List<String> executedSqls = new ArrayList<>();
        List<Map<String, Object>> stepResults = new ArrayList<>();
        List<Map<String, Object>> undoSteps = new ArrayList<>();
        Map<String, Object> resolvedParentIds = new LinkedHashMap<>();
        Map<String, Object> autoGeneratedParentIds = new LinkedHashMap<>();
        String primaryTable = "";

        List<Map<String, Object>> orderedOps = orderDocumentOperations(operations);

        if (isMssqlWindowsAuth(connectionUrl)) {
            String[] hostDb = parseMssqlHostAndDb(connectionUrl);
            StringBuilder batch = new StringBuilder("SET XACT_ABORT ON; BEGIN TRAN;\n");
            for (Map<String, Object> op : orderedOps) {
                String table = String.valueOf(op.get("table") != null ? op.get("table") : "").trim();
                String action = String.valueOf(op.get("action") != null ? op.get("action") : "INSERT").trim().toUpperCase();
                if (table.isEmpty()) continue;
                if (primaryTable.isEmpty()) primaryTable = table;

                if ("MATCH_EXISTING".equals(action)) {
                    if (op.get("matched_id") != null) {
                        resolvedParentIds.put(table.toLowerCase(), op.get("matched_id"));
                    }
                    continue;
                }
                String qTable = strategy.formatTableName(table);
                if ("parent".equalsIgnoreCase(String.valueOf(op.get("role")))) {
                    Map<String, Object> rec = (Map<String, Object>) op.get("record");
                    if (rec == null || rec.isEmpty()) continue;
                    String stmtSql = buildLiteralInsertOrUpdate(strategy, qTable, action, rec,
                            op.get("pk_column") != null ? String.valueOf(op.get("pk_column")) : null,
                            op.get("matched_id"));
                    batch.append(stmtSql).append(";\n");
                    executedSqls.add(stmtSql);
                    totalInsertedOrUpdated++;
                } else {
                    List<Map<String, Object>> recs = (List<Map<String, Object>>) op.get("records");
                    if (recs == null) continue;
                    String fkCol = op.get("fk_column") != null ? String.valueOf(op.get("fk_column")) : null;
                    String parentTbl = op.get("parent_table") != null ? String.valueOf(op.get("parent_table")).toLowerCase() : null;
                    for (Map<String, Object> rec : recs) {
                        if (rec == null || rec.isEmpty()) continue;
                        Map<String, Object> copy = new LinkedHashMap<>(rec);
                        if (fkCol != null && parentTbl != null && resolvedParentIds.containsKey(parentTbl)
                                && (copy.get(fkCol) == null || String.valueOf(copy.get(fkCol)).trim().isEmpty())) {
                            copy.put(fkCol, resolvedParentIds.get(parentTbl));
                        }
                        String stmtSql = buildLiteralInsertOrUpdate(strategy, qTable, "INSERT", copy, null, null);
                        batch.append(stmtSql).append(";\n");
                        executedSqls.add(stmtSql);
                        totalInsertedOrUpdated++;
                    }
                }
            }
            batch.append("COMMIT TRAN;");
            if (!executedSqls.isEmpty()) {
                runSqlcmd(hostDb[0], hostDb[1], batch.toString());
            }
        } else {
            try (Connection conn = DriverManager.getConnection(connectionUrl)) {
                conn.setAutoCommit(false);
                Map<String, TableSchemaMeta> schemaCache = new LinkedHashMap<>();
                try {
                    int stepNum = 0;
                    for (Map<String, Object> op : orderedOps) {
                        stepNum++;
                        String table = resolveOpTable(op);
                        String action = resolveOpAction(op);
                        if (table.isEmpty()) continue;
                        if (primaryTable.isEmpty()) primaryTable = table;

                        if ("MATCH_EXISTING".equals(action)) {
                            if (op.get("matched_id") != null) {
                                resolvedParentIds.put(table.toLowerCase(), op.get("matched_id"));
                            }
                            Map<String, Object> sr = new LinkedHashMap<>();
                            sr.put("stepOrder", stepNum);
                            sr.put("table", table);
                            sr.put("operationType", action);
                            sr.put("affectedRows", 0);
                            stepResults.add(sr);
                            continue;
                        }

                        TableSchemaMeta tableMeta = schemaCache.computeIfAbsent(
                                table.toLowerCase(),
                                k -> inspectTableSchemaMeta(conn, strategy, table)
                        );
                        String effectiveTable = tableMeta.actualTableName != null ? tableMeta.actualTableName : table;
                        String qTable = strategy.formatTableName(effectiveTable);
                        String pkCol = tableMeta.pkColumn != null
                                ? tableMeta.pkColumn
                                : (op.get("pk_column") != null ? String.valueOf(op.get("pk_column")) : null);

                        int stepAffected = 0;

                        if ("UPDATE".equals(action)) {
                            Map<String, Object> rawSetValues = (Map<String, Object>) op.get("set_values");
                            if (rawSetValues == null || rawSetValues.isEmpty()) {
                                rawSetValues = (Map<String, Object>) op.get("record");
                            }
                            List<Map<String, Object>> filters = (List<Map<String, Object>>) op.get("filters");
                            if (rawSetValues != null && !rawSetValues.isEmpty()) {
                                Map<String, Object> setValues = new LinkedHashMap<>(rawSetValues);
                                String updFkCol = op.get("fk_column") != null ? String.valueOf(op.get("fk_column")) : null;
                                String updParentTbl = op.get("parent_table") != null ? String.valueOf(op.get("parent_table")).toLowerCase() : null;
                                // Ana tablo otomatik ID urettiyse UPDATE set_values icindeki ilgili FK sutununu dinamik guncelle
                                applyDynamicParentFks(setValues, updFkCol, updParentTbl, tableMeta, resolvedParentIds, autoGeneratedParentIds, true);

                                if (filters != null && !filters.isEmpty()) {
                                    List<Map<String, Object>> beforeUpdRows = selectFilteredRows(conn, strategy, qTable, filters, tableMeta);
                                    stepAffected = executeFilteredUpdate(conn, strategy, qTable, setValues, filters, tableMeta, executedSqls);
                                    if (!beforeUpdRows.isEmpty()) {
                                        Map<String, Object> uStep = new LinkedHashMap<>();
                                        uStep.put("undoType", "RESTORE_UPDATED");
                                        uStep.put("table", effectiveTable);
                                        uStep.put("rows", beforeUpdRows);
                                        undoSteps.add(uStep);
                                    }
                                } else if (pkCol != null && op.get("matched_id") != null) {
                                    List<Map<String, Object>> beforeUpdRows = selectRowByPk(conn, strategy, qTable, pkCol, op.get("matched_id"), tableMeta);
                                    stepAffected = executeParameterizedUpdate(
                                            conn, strategy, qTable, setValues, pkCol, op.get("matched_id"), tableMeta, executedSqls);
                                    resolvedParentIds.put(table.toLowerCase(), op.get("matched_id"));
                                    if (!beforeUpdRows.isEmpty()) {
                                        Map<String, Object> uStep = new LinkedHashMap<>();
                                        uStep.put("undoType", "RESTORE_UPDATED");
                                        uStep.put("table", effectiveTable);
                                        uStep.put("rows", beforeUpdRows);
                                        undoSteps.add(uStep);
                                    }
                                } else {
                                    throw new SecurityException(isEn
                                            ? "Step " + stepNum + " (UPDATE " + table + ") requires a WHERE filter."
                                            : "Adım " + stepNum + " (UPDATE " + table + ") için WHERE koşulu zorunludur.");
                                }
                            }
                            totalInsertedOrUpdated += stepAffected;
                        } else if ("DELETE".equals(action)) {
                            List<Map<String, Object>> filters = (List<Map<String, Object>>) op.get("filters");
                            if (filters == null || filters.isEmpty()) {
                                throw new SecurityException(isEn
                                        ? "Step " + stepNum + " (DELETE " + table + ") requires a WHERE filter."
                                        : "Adım " + stepNum + " (DELETE " + table + ") için WHERE koşulu zorunludur.");
                            }
                            List<Map<String, Object>> beforeDelRows = selectFilteredRows(conn, strategy, qTable, filters, tableMeta);
                            stepAffected = executeFilteredDelete(conn, strategy, qTable, filters, tableMeta, executedSqls);
                            if (!beforeDelRows.isEmpty()) {
                                Map<String, Object> uStep = new LinkedHashMap<>();
                                uStep.put("undoType", "RESTORE_DELETED");
                                uStep.put("table", effectiveTable);
                                uStep.put("rows", beforeDelRows);
                                undoSteps.add(uStep);
                            }
                            totalInsertedOrUpdated += stepAffected;
                        } else if ("parent".equalsIgnoreCase(String.valueOf(op.get("role"))) && op.get("record") instanceof Map) {
                            Map<String, Object> rawRec = (Map<String, Object>) op.get("record");
                            if (rawRec == null || rawRec.isEmpty()) continue;
                            Map<String, Object> rec = new LinkedHashMap<>(rawRec);

                            String fkCol = op.get("fk_column") != null ? String.valueOf(op.get("fk_column")) : null;
                            String parentTbl = op.get("parent_table") != null ? String.valueOf(op.get("parent_table")).toLowerCase() : null;
                            applyDynamicParentFks(rec, fkCol, parentTbl, tableMeta, resolvedParentIds, autoGeneratedParentIds, false);

                            Object assignedPk = null;
                            boolean useGeneratedKeys = false;
                            if (pkCol != null) {
                                Object explicitVal = getValueIgnoreCase(rec, pkCol);
                                boolean hasExplicitPk = explicitVal != null && !String.valueOf(explicitVal).trim().isEmpty();
                                if (hasExplicitPk) {
                                    // KURAL 1: Kullanicinin onayladigi acik PK degerini (orn. EMPLOYEEID=9) EZME!
                                    if (!tableMeta.pkAutoGenerated && doesPrimaryKeyExist(conn, strategy, qTable, pkCol, explicitVal, tableMeta)) {
                                        assignedPk = fetchNextPkId(conn, strategy, qTable, pkCol);
                                        setKeyIgnoreCase(rec, pkCol, assignedPk);
                                    } else {
                                        assignedPk = explicitVal;
                                    }
                                } else if (tableMeta.pkAutoGenerated) {
                                    // PK bos/null ise DB otomatik uretecek -> RETURN_GENERATED_KEYS devrede
                                    removeKeyIgnoreCase(rec, pkCol);
                                    useGeneratedKeys = true;
                                } else {
                                    assignedPk = fetchNextPkId(conn, strategy, qTable, pkCol);
                                    setKeyIgnoreCase(rec, pkCol, assignedPk);
                                }
                            }

                            Object generatedId = executeParameterizedInsert(
                                    conn, strategy, qTable, rec, tableMeta, pkCol, useGeneratedKeys, executedSqls);
                            stepAffected = 1;
                            totalInsertedOrUpdated += stepAffected;
                            Object finalParentPk = null;
                            if (useGeneratedKeys && generatedId != null) {
                                finalParentPk = generatedId;
                                resolvedParentIds.put(table.toLowerCase(), generatedId);
                                autoGeneratedParentIds.put(table.toLowerCase(), generatedId);
                            } else if (assignedPk != null) {
                                finalParentPk = assignedPk;
                                resolvedParentIds.put(table.toLowerCase(), assignedPk);
                            } else if (pkCol != null && getValueIgnoreCase(rec, pkCol) != null) {
                                finalParentPk = getValueIgnoreCase(rec, pkCol);
                                resolvedParentIds.put(table.toLowerCase(), finalParentPk);
                            }
                            if (pkCol != null && finalParentPk != null) {
                                Map<String, Object> uStep = new LinkedHashMap<>();
                                uStep.put("undoType", "DELETE_INSERTED");
                                uStep.put("table", effectiveTable);
                                uStep.put("pkColumn", pkCol);
                                uStep.put("pkValue", finalParentPk);
                                undoSteps.add(uStep);
                            }
                        } else {
                            List<Map<String, Object>> recs = (List<Map<String, Object>>) op.get("records");
                            if (recs == null) continue;
                            String fkCol = op.get("fk_column") != null ? String.valueOf(op.get("fk_column")) : null;
                            String parentTbl = op.get("parent_table") != null ? String.valueOf(op.get("parent_table")).toLowerCase() : null;
                            Long runningChildPk = null;

                            for (Map<String, Object> rec : recs) {
                                if (rec == null || rec.isEmpty()) continue;
                                Map<String, Object> copy = new LinkedHashMap<>(rec);

                                // Parent'tan donen gercek ID'yi (RETURN_GENERATED_KEYS veya MAX+1) FK alanina dinamik bagla
                                applyDynamicParentFks(copy, fkCol, parentTbl, tableMeta, resolvedParentIds, autoGeneratedParentIds, false);

                                Object assignedRowPk = null;
                                boolean useChildGenKeys = false;
                                if (pkCol != null) {
                                    Object existingChildPk = getValueIgnoreCase(copy, pkCol);
                                    boolean hasExplicitChildPk = existingChildPk != null && !String.valueOf(existingChildPk).trim().isEmpty();
                                    if (hasExplicitChildPk) {
                                        // Acik PK degerini koru; yalnizca mevcut kayitla cakisiyorsa MAX+1 ata
                                        if (!tableMeta.pkAutoGenerated && doesPrimaryKeyExist(conn, strategy, qTable, pkCol, existingChildPk, tableMeta)) {
                                            if (runningChildPk == null) {
                                                runningChildPk = fetchNextPkId(conn, strategy, qTable, pkCol);
                                            } else {
                                                runningChildPk = runningChildPk + 1L;
                                            }
                                            setKeyIgnoreCase(copy, pkCol, runningChildPk);
                                            assignedRowPk = runningChildPk;
                                        } else {
                                            assignedRowPk = existingChildPk;
                                        }
                                    } else if (tableMeta.pkAutoGenerated) {
                                        removeKeyIgnoreCase(copy, pkCol);
                                        useChildGenKeys = true;
                                    } else {
                                        if (runningChildPk == null) {
                                            runningChildPk = fetchNextPkId(conn, strategy, qTable, pkCol);
                                        } else {
                                            runningChildPk = runningChildPk + 1L;
                                        }
                                        setKeyIgnoreCase(copy, pkCol, runningChildPk);
                                        assignedRowPk = runningChildPk;
                                    }
                                }

                                Object genChildId = executeParameterizedInsert(
                                        conn, strategy, qTable, copy, tableMeta, pkCol, useChildGenKeys, executedSqls);
                                Object finalChildPk = (useChildGenKeys && genChildId != null)
                                        ? genChildId
                                        : (assignedRowPk != null ? assignedRowPk : (pkCol != null ? getValueIgnoreCase(copy, pkCol) : null));
                                if (pkCol != null && finalChildPk != null) {
                                    Map<String, Object> uStep = new LinkedHashMap<>();
                                    uStep.put("undoType", "DELETE_INSERTED");
                                    uStep.put("table", effectiveTable);
                                    uStep.put("pkColumn", pkCol);
                                    uStep.put("pkValue", finalChildPk);
                                    undoSteps.add(uStep);
                                }
                                // Cok katmanli hiyerarsi (orn. ARTIST -> ALBUM -> TRACK) icin alt tablonun ID'sini de sakla
                                if (!resolvedParentIds.containsKey(table.toLowerCase())) {
                                    if (useChildGenKeys && genChildId != null) {
                                        resolvedParentIds.put(table.toLowerCase(), genChildId);
                                        autoGeneratedParentIds.put(table.toLowerCase(), genChildId);
                                    } else if (assignedRowPk != null) {
                                        resolvedParentIds.put(table.toLowerCase(), assignedRowPk);
                                    }
                                }
                                stepAffected++;
                                totalInsertedOrUpdated++;
                            }
                        }

                        Map<String, Object> sr = new LinkedHashMap<>();
                        sr.put("stepOrder", stepNum);
                        sr.put("table", table);
                        sr.put("operationType", action);
                        sr.put("affectedRows", stepAffected);
                        stepResults.add(sr);
                    }
                    conn.commit();
                } catch (Exception ex) {
                    try { conn.rollback(); } catch (SQLException ignored) {}
                    throw ex;
                }
            } catch (Exception e) {
                String prefix = isEn ? "Document import failed: " : "Belge veritabanına aktarılamadı: ";
                throw new RuntimeException(prefix + e.getMessage(), e);
            }
        }

        DmlAuditLog auditLog = new DmlAuditLog();
        auditLog.setDryRunToken("doc-import-" + UUID.randomUUID().toString());
        auditLog.setOperationType("DOCUMENT_IMPORT");
        auditLog.setTableName(primaryTable.isEmpty() ? "DOCUMENT_IMPORT" : primaryTable);
        auditLog.setWhereClause("source=" + (filename != null ? filename : "document"));
        auditLog.setExecutedSql(String.join(";\n", executedSqls));
        auditLog.setDbType(strategy.getDbType());
        auditLog.setConnectionUrl(connectionUrl);
        auditLog.setAffectedRowCount(totalInsertedOrUpdated);
        try {
            auditLog.setBeforeDataJson(objectMapper.writeValueAsString(!undoSteps.isEmpty() ? undoSteps : orderedOps));
        } catch (Exception e) {
            auditLog.setBeforeDataJson("[]");
        }
        auditLog.setExecutedBy(executedBy != null ? executedBy : "system");
        auditLog.setExecutedAt(LocalDateTime.now());
        auditLog.setUndone(false);
        DmlAuditLog saved = auditLogRepository.save(auditLog);

        Map<String, Object> res = new LinkedHashMap<>();
        res.put("status", "CONFIRMED");
        res.put("auditId", saved.getId());
        res.put("affectedRowCount", totalInsertedOrUpdated);
        res.put("tableName", saved.getTableName());
        res.put("executedSql", saved.getExecutedSql());
        res.put("stepResults", stepResults);
        res.put("message", isEn
                ? totalInsertedOrUpdated + " record(s) successfully processed from document into the database."
                : totalInsertedOrUpdated + " kayıt belgeden veritabanına başarıyla işlendi.");
        return res;
    }

    /**
     * Kilitlemesiz (Non-Locking) Coklu Islem Paketi Onizlemesi:
     * Her adimi ayri analiz eder (INSERT satir sayisi, UPDATE/DELETE icin SELECT COUNT(*))
     * ve numarali ozetler dondurur.
     */
    @SuppressWarnings("unchecked")
    public Map<String, Object> previewDocumentImportBatch(
            String connectionUrl,
            String dbType,
            String filename,
            List<Map<String, Object>> operations,
            String language) {
        boolean isEn = "en".equalsIgnoreCase(language);
        if (connectionUrl == null || connectionUrl.trim().isEmpty()) {
            throw new IllegalArgumentException(isEn
                    ? "Target database connection URL is missing."
                    : "Hedef veritabanı bağlantı adresi eksik.");
        }
        if (operations == null || operations.isEmpty()) {
            throw new IllegalArgumentException(isEn
                    ? "No operations found to preview."
                    : "Önizlenecek veri işlemi bulunamadı.");
        }

        DatabaseStrategy strategy = DatabaseStrategyFactory.resolve(dbType, connectionUrl);
        List<Map<String, Object>> orderedOps = orderDocumentOperations(operations);
        List<Map<String, Object>> steps = new ArrayList<>();

        try (Connection conn = DriverManager.getConnection(connectionUrl)) {
            Map<String, TableSchemaMeta> schemaCache = new LinkedHashMap<>();
            int stepNo = 0;
            for (Map<String, Object> op : orderedOps) {
                stepNo++;
                String table = resolveOpTable(op);
                String action = resolveOpAction(op);
                if (table.isEmpty()) continue;

                String desc = op.get("description") != null ? String.valueOf(op.get("description")).trim() : "";
                TableSchemaMeta tableMeta = schemaCache.computeIfAbsent(
                        table.toLowerCase(),
                        k -> inspectTableSchemaMeta(conn, strategy, table)
                );
                String qTable = strategy.formatTableName(tableMeta.actualTableName != null ? tableMeta.actualTableName : table);

                int count = 0;
                String label;
                if ("INSERT".equals(action)) {
                    List<Map<String, Object>> recs = (List<Map<String, Object>>) op.get("records");
                    count = (recs != null && !recs.isEmpty()) ? recs.size() : (op.get("record") != null ? 1 : 0);
                    label = isEn
                            ? stepNo + ". " + table + " (" + count + " New Record to be Inserted)"
                            : stepNo + ". " + table + " (" + count + " Yeni Kayıt Eklenecek)";
                } else if ("UPDATE".equals(action) || "DELETE".equals(action)) {
                    List<Map<String, Object>> filters = (List<Map<String, Object>>) op.get("filters");
                    if (filters == null || filters.isEmpty()) {
                        throw new SecurityException(isEn
                                ? "Step " + stepNo + " (" + action + " " + table + ") requires a WHERE filter."
                                : "Adım " + stepNo + " (" + action + " " + table + ") için WHERE koşulu zorunludur.");
                    }
                    count = countFilteredRows(conn, strategy, qTable, filters, tableMeta);
                    String actionTitle = !desc.isEmpty() ? desc : ("UPDATE".equals(action)
                            ? (isEn ? "Record Update" : "Kayıt Güncelleme")
                            : (isEn ? "Record Delete" : "Kayıt Silme"));
                    label = isEn
                            ? stepNo + ". " + table + " (" + actionTitle + " - " + count + " affected rows)"
                            : stepNo + ". " + table + " (" + actionTitle + " - Etkilenen Satır Sayısı: " + count + ")";
                } else {
                    label = stepNo + ". " + table + " (" + (isEn ? "Matched Existing" : "Mevcut Kayıt Eşleşti") + ")";
                }

                Map<String, Object> stepInfo = new LinkedHashMap<>();
                stepInfo.put("stepOrder", stepNo);
                stepInfo.put("table", table);
                stepInfo.put("operationType", action);
                stepInfo.put("affectedRowCount", count);
                stepInfo.put("label", label);
                steps.add(stepInfo);
            }
        } catch (SecurityException se) {
            throw se;
        } catch (Exception e) {
            throw new RuntimeException((isEn ? "Batch preview failed: " : "Çoklu işlem önizlemesi başarısız: ") + e.getMessage(), e);
        }

        Map<String, Object> out = new LinkedHashMap<>();
        out.put("status", "BATCH_PREVIEW_READY");
        out.put("filename", filename);
        out.put("totalSteps", steps.size());
        out.put("steps", steps);
        return out;
    }

    private static String resolveOpTable(Map<String, Object> op) {
        Object t = op.get("table") != null ? op.get("table") : op.get("target_table");
        return t != null ? String.valueOf(t).trim() : "";
    }

    private static String resolveOpAction(Map<String, Object> op) {
        Object a = op.get("action") != null ? op.get("action") : op.get("operation_type");
        return a != null ? String.valueOf(a).trim().toUpperCase() : "INSERT";
    }

    private static List<Map<String, Object>> orderDocumentOperations(List<Map<String, Object>> operations) {
        boolean hasExplicitOrder = true;
        for (Map<String, Object> op : operations) {
            if (!(op.get("step_order") instanceof Number)) {
                hasExplicitOrder = false;
                break;
            }
        }
        List<Map<String, Object>> ordered = new ArrayList<>(operations);
        if (hasExplicitOrder) {
            ordered.sort((a, b) -> Integer.compare(
                    ((Number) a.get("step_order")).intValue(),
                    ((Number) b.get("step_order")).intValue()));
            return ordered;
        }
        List<Map<String, Object>> insertsParent = new ArrayList<>();
        List<Map<String, Object>> insertsChild = new ArrayList<>();
        List<Map<String, Object>> mutations = new ArrayList<>();
        for (Map<String, Object> op : operations) {
            String act = resolveOpAction(op);
            if ("UPDATE".equals(act) || "DELETE".equals(act)) {
                mutations.add(op);
            } else if ("parent".equalsIgnoreCase(String.valueOf(op.get("role")))) {
                insertsParent.add(op);
            } else {
                insertsChild.add(op);
            }
        }
        List<Map<String, Object>> res = new ArrayList<>();
        res.addAll(insertsParent);
        res.addAll(insertsChild);
        res.addAll(mutations);
        return res;
    }

    private int countFilteredRows(
            Connection conn, DatabaseStrategy strategy, String qTable,
            List<Map<String, Object>> filters, TableSchemaMeta tableMeta) throws SQLException {
        StringBuilder where = new StringBuilder();
        List<String> filterCols = new ArrayList<>();
        List<Object> filterVals = new ArrayList<>();
        buildFilterWhereClause(strategy, filters, where, filterCols, filterVals);
        if (filterCols.isEmpty()) return 0;
        String sql = "SELECT COUNT(*) FROM " + qTable + " WHERE " + where;
        try (PreparedStatement ps = conn.prepareStatement(sql)) {
            for (int i = 0; i < filterCols.size(); i++) {
                Integer t = tableMeta != null ? tableMeta.columnTypes.get(filterCols.get(i).toLowerCase()) : null;
                bindTypedParameter(ps, i + 1, filterVals.get(i), t, strategy.getDbType());
            }
            try (ResultSet rs = ps.executeQuery()) {
                return rs.next() ? rs.getInt(1) : 0;
            }
        }
    }

    private List<Map<String, Object>> selectFilteredRows(
            Connection conn, DatabaseStrategy strategy, String qTable,
            List<Map<String, Object>> filters, TableSchemaMeta tableMeta) throws SQLException {
        StringBuilder where = new StringBuilder();
        List<String> filterCols = new ArrayList<>();
        List<Object> filterVals = new ArrayList<>();
        buildFilterWhereClause(strategy, filters, where, filterCols, filterVals);
        if (filterCols.isEmpty()) return Collections.emptyList();
        String sql = "SELECT * FROM " + qTable + " WHERE " + where;
        List<Map<String, Object>> rows = new ArrayList<>();
        try (PreparedStatement ps = conn.prepareStatement(sql)) {
            for (int i = 0; i < filterCols.size(); i++) {
                Integer t = tableMeta != null ? tableMeta.columnTypes.get(filterCols.get(i).toLowerCase()) : null;
                bindTypedParameter(ps, i + 1, filterVals.get(i), t, strategy.getDbType());
            }
            try (ResultSet rs = ps.executeQuery()) {
                ResultSetMetaData meta = rs.getMetaData();
                int colCount = meta.getColumnCount();
                while (rs.next()) {
                    Map<String, Object> row = new LinkedHashMap<>();
                    for (int c = 1; c <= colCount; c++) {
                        row.put(meta.getColumnLabel(c), rs.getObject(c));
                    }
                    rows.add(row);
                }
            }
        }
        return rows;
    }

    private List<Map<String, Object>> selectRowByPk(
            Connection conn, DatabaseStrategy strategy, String qTable,
            String pkCol, Object pkVal, TableSchemaMeta tableMeta) throws SQLException {
        String sql = "SELECT * FROM " + qTable + " WHERE " + strategy.quoteIdentifier(pkCol) + " = ?";
        List<Map<String, Object>> rows = new ArrayList<>();
        try (PreparedStatement ps = conn.prepareStatement(sql)) {
            Integer t = tableMeta != null ? tableMeta.columnTypes.get(pkCol.toLowerCase()) : null;
            bindTypedParameter(ps, 1, pkVal, t, strategy.getDbType());
            try (ResultSet rs = ps.executeQuery()) {
                ResultSetMetaData meta = rs.getMetaData();
                int colCount = meta.getColumnCount();
                while (rs.next()) {
                    Map<String, Object> row = new LinkedHashMap<>();
                    for (int c = 1; c <= colCount; c++) {
                        row.put(meta.getColumnLabel(c), rs.getObject(c));
                    }
                    rows.add(row);
                }
            }
        }
        return rows;
    }

    @SuppressWarnings("unchecked")
    private int undoBatchSteps(
            Connection conn, DatabaseStrategy strategy,
            List<Map<String, Object>> undoSteps) throws SQLException {
        if (undoSteps == null || undoSteps.isEmpty()) return 0;
        int restored = 0;
        Map<String, TableSchemaMeta> schemaCache = new LinkedHashMap<>();

        // Ters Foreign Key sirasinda geri al (once UPDATE/DELETE eski haline, sonra child INSERT sil, en son parent INSERT sil)
        for (int i = undoSteps.size() - 1; i >= 0; i--) {
            Map<String, Object> step = undoSteps.get(i);
            if (step == null) continue;
            String undoType = step.get("undoType") != null ? String.valueOf(step.get("undoType")).toUpperCase() : "";
            String table = step.get("table") != null ? String.valueOf(step.get("table")).trim() : "";
            if (table.isEmpty()) continue;

            if ("RESTORE_UPDATED".equals(undoType)) {
                List<Map<String, Object>> rows = (List<Map<String, Object>>) step.get("rows");
                if (rows != null && !rows.isEmpty()) {
                    restored += undoUpdate(conn, strategy, table, rows);
                }
            } else if ("RESTORE_DELETED".equals(undoType)) {
                List<Map<String, Object>> rows = (List<Map<String, Object>>) step.get("rows");
                if (rows != null && !rows.isEmpty()) {
                    restored += undoDelete(conn, strategy, table, rows);
                }
            } else if ("DELETE_INSERTED".equals(undoType)) {
                String pkCol = step.get("pkColumn") != null ? String.valueOf(step.get("pkColumn")).trim() : "";
                Object pkVal = step.get("pkValue");
                if (pkCol.isEmpty() || pkVal == null) continue;
                TableSchemaMeta tMeta = schemaCache.computeIfAbsent(
                        table.toLowerCase(), k -> inspectTableSchemaMeta(conn, strategy, table));
                String qTable = strategy.formatTableName(tMeta.actualTableName != null ? tMeta.actualTableName : table);
                String delSql = "DELETE FROM " + qTable + " WHERE " + strategy.quoteIdentifier(pkCol) + " = ?";
                try (PreparedStatement ps = conn.prepareStatement(delSql)) {
                    Integer t = tMeta.columnTypes.get(pkCol.toLowerCase());
                    bindTypedParameter(ps, 1, pkVal, t, strategy.getDbType());
                    restored += ps.executeUpdate();
                }
            }
        }
        return restored;
    }

    private int executeFilteredUpdate(
            Connection conn, DatabaseStrategy strategy, String qTable,
            Map<String, Object> setValues, List<Map<String, Object>> filters,
            TableSchemaMeta tableMeta, List<String> executedSqls) throws SQLException {
        List<String> setCols = new ArrayList<>(setValues.keySet());
        StringBuilder sql = new StringBuilder("UPDATE ").append(qTable).append(" SET ");
        for (int i = 0; i < setCols.size(); i++) {
            if (i > 0) sql.append(", ");
            sql.append(strategy.quoteIdentifier(setCols.get(i))).append(" = ?");
        }
        StringBuilder where = new StringBuilder();
        List<String> filterCols = new ArrayList<>();
        List<Object> filterVals = new ArrayList<>();
        buildFilterWhereClause(strategy, filters, where, filterCols, filterVals);
        if (filterCols.isEmpty()) {
            throw new SecurityException("UPDATE sorgusu için geçerli bir WHERE filtresi zorunludur.");
        }
        sql.append(" WHERE ").append(where);
        String sqlStr = sql.toString();
        executedSqls.add(sqlStr);
        try (PreparedStatement ps = conn.prepareStatement(sqlStr)) {
            int idx = 1;
            for (String col : setCols) {
                Integer t = tableMeta != null ? tableMeta.columnTypes.get(col.toLowerCase()) : null;
                bindTypedParameter(ps, idx++, setValues.get(col), t, strategy.getDbType());
            }
            for (int i = 0; i < filterCols.size(); i++) {
                Integer t = tableMeta != null ? tableMeta.columnTypes.get(filterCols.get(i).toLowerCase()) : null;
                bindTypedParameter(ps, idx++, filterVals.get(i), t, strategy.getDbType());
            }
            return ps.executeUpdate();
        }
    }

    private int executeFilteredDelete(
            Connection conn, DatabaseStrategy strategy, String qTable,
            List<Map<String, Object>> filters, TableSchemaMeta tableMeta,
            List<String> executedSqls) throws SQLException {
        StringBuilder where = new StringBuilder();
        List<String> filterCols = new ArrayList<>();
        List<Object> filterVals = new ArrayList<>();
        buildFilterWhereClause(strategy, filters, where, filterCols, filterVals);
        if (filterCols.isEmpty()) {
            throw new SecurityException("DELETE sorgusu için geçerli bir WHERE filtresi zorunludur.");
        }
        String sqlStr = "DELETE FROM " + qTable + " WHERE " + where;
        executedSqls.add(sqlStr);
        try (PreparedStatement ps = conn.prepareStatement(sqlStr)) {
            for (int i = 0; i < filterCols.size(); i++) {
                Integer t = tableMeta != null ? tableMeta.columnTypes.get(filterCols.get(i).toLowerCase()) : null;
                bindTypedParameter(ps, i + 1, filterVals.get(i), t, strategy.getDbType());
            }
            return ps.executeUpdate();
        }
    }

    private static void buildFilterWhereClause(
            DatabaseStrategy strategy, List<Map<String, Object>> filters,
            StringBuilder whereOut, List<String> colsOut, List<Object> valsOut) {
        if (filters == null) return;
        for (Map<String, Object> flt : filters) {
            if (flt == null) continue;
            Object colObj = flt.get("sutun") != null ? flt.get("sutun") : flt.get("column");
            Object valObj = flt.containsKey("deger") ? flt.get("deger") : flt.get("value");
            if (colObj == null || valObj == null) continue;
            String col = String.valueOf(colObj).trim();
            if (col.isEmpty() || String.valueOf(valObj).trim().isEmpty()) continue;
            String opSym = flt.get("operator") != null ? String.valueOf(flt.get("operator")).trim().toUpperCase() : "=";
            if (!Arrays.asList("=", "!=", "<>", ">", ">=", "<", "<=", "LIKE").contains(opSym)) {
                opSym = "=";
            }
            if (whereOut.length() > 0) whereOut.append(" AND ");
            whereOut.append(strategy.quoteIdentifier(col)).append(" ").append(opSym).append(" ?");
            colsOut.add(col);
            valsOut.add(valObj);
        }
    }

    private static class TableSchemaMeta {
        String actualTableName;
        String pkColumn;
        boolean pkAutoGenerated;
        Map<String, Integer> columnTypes = new LinkedHashMap<>();
        // fkColumnLower -> parentTableLower
        Map<String, String> importedFks = new LinkedHashMap<>();
    }

    private static void applyDynamicParentFks(
            Map<String, Object> targetMap,
            String explicitFkCol,
            String explicitParentTbl,
            TableSchemaMeta tableMeta,
            Map<String, Object> resolvedParentIds,
            Map<String, Object> autoGeneratedParentIds,
            boolean onlyExistingKeys) {
        if (targetMap == null) return;
        // 1) Acik fk_column + parent_table tanimi
        if (explicitFkCol != null && explicitParentTbl != null) {
            if (autoGeneratedParentIds.containsKey(explicitParentTbl)) {
                if (!onlyExistingKeys || getValueIgnoreCase(targetMap, explicitFkCol) != null) {
                    setKeyIgnoreCase(targetMap, explicitFkCol, autoGeneratedParentIds.get(explicitParentTbl));
                }
            } else if (resolvedParentIds.containsKey(explicitParentTbl)) {
                Object curVal = getValueIgnoreCase(targetMap, explicitFkCol);
                if (!onlyExistingKeys && (curVal == null || String.valueOf(curVal).trim().isEmpty())) {
                    setKeyIgnoreCase(targetMap, explicitFkCol, resolvedParentIds.get(explicitParentTbl));
                }
            }
        }
        // 2) Veritabani FK meta verisi (DatabaseMetaData.getImportedKeys) uzerinden otomatik uretilen ana ID'leri bagla
        if (tableMeta != null && !tableMeta.importedFks.isEmpty() && !autoGeneratedParentIds.isEmpty()) {
            for (Map.Entry<String, String> fkEntry : tableMeta.importedFks.entrySet()) {
                String fkColLow = fkEntry.getKey();
                String parentTblLow = fkEntry.getValue();
                if (autoGeneratedParentIds.containsKey(parentTblLow)) {
                    if (!onlyExistingKeys || getValueIgnoreCase(targetMap, fkColLow) != null) {
                        setKeyIgnoreCase(targetMap, fkColLow, autoGeneratedParentIds.get(parentTblLow));
                    }
                }
            }
        }
    }

    private TableSchemaMeta inspectTableSchemaMeta(Connection conn, DatabaseStrategy strategy, String tableName) {
        TableSchemaMeta info = new TableSchemaMeta();
        info.actualTableName = tableName;
        try {
            DatabaseMetaData meta = conn.getMetaData();
            String catalog = null;
            String schema = null;
            try { catalog = conn.getCatalog(); } catch (Exception ignored) {}
            try { schema = conn.getSchema(); } catch (Exception ignored) {}

            // Tablo adini buyuk/kucuk harf duyarliligina gore cozumle
            String resolvedTable = tableName;
            List<String> candidates = Arrays.asList(tableName, tableName.toUpperCase(), tableName.toLowerCase());
            for (String cand : candidates) {
                try (ResultSet rs = meta.getTables(catalog, schema, cand, new String[]{"TABLE"})) {
                    if (rs.next()) {
                        resolvedTable = rs.getString("TABLE_NAME");
                        break;
                    }
                } catch (Exception ignored) {}
            }
            info.actualTableName = resolvedTable;

            // Primary Key sutununu bul
            try (ResultSet pkRs = meta.getPrimaryKeys(catalog, schema, resolvedTable)) {
                if (pkRs.next()) {
                    info.pkColumn = pkRs.getString("COLUMN_NAME");
                }
            } catch (Exception ignored) {}

            // Foreign Key iliskilerini (imported keys) oku -> dinamik parent ID baglama icin
            try (ResultSet fkRs = meta.getImportedKeys(catalog, schema, resolvedTable)) {
                while (fkRs.next()) {
                    String fkCol = fkRs.getString("FKCOLUMN_NAME");
                    String pkTbl = fkRs.getString("PKTABLE_NAME");
                    if (fkCol != null && pkTbl != null) {
                        info.importedFks.put(fkCol.toLowerCase(), pkTbl.toLowerCase());
                    }
                }
            } catch (Exception ignored) {}

            // Sutun veri tiplerini ve auto-increment / sequence bilgisini oku
            try (ResultSet colRs = meta.getColumns(catalog, schema, resolvedTable, null)) {
                while (colRs.next()) {
                    String colName = colRs.getString("COLUMN_NAME");
                    int dataType = colRs.getInt("DATA_TYPE");
                    if (colName != null) {
                        info.columnTypes.put(colName.toLowerCase(), dataType);
                        if (info.pkColumn != null && colName.equalsIgnoreCase(info.pkColumn)) {
                            String isAutoInc = "";
                            try { isAutoInc = colRs.getString("IS_AUTOINCREMENT"); } catch (Exception ignored) {}
                            String colDef = "";
                            try { colDef = colRs.getString("COLUMN_DEF"); } catch (Exception ignored) {}
                            if ("YES".equalsIgnoreCase(isAutoInc)) {
                                info.pkAutoGenerated = true;
                            } else if (colDef != null) {
                                String defLow = colDef.toLowerCase();
                                if (defLow.contains("nextval") || defLow.contains("seq")
                                        || defLow.contains("identity") || defLow.contains("auto_increment")
                                        || defLow.contains("gen_id")) {
                                    info.pkAutoGenerated = true;
                                }
                            }
                        }
                    }
                }
            } catch (Exception ignored) {}

            // Oracle ozel: Identity veya BEFORE INSERT trigger kontrolu
            if (!info.pkAutoGenerated && "oracle".equalsIgnoreCase(strategy.getDbType())) {
                try (PreparedStatement ps = conn.prepareStatement(
                        "SELECT COUNT(*) FROM USER_TRIGGERS WHERE UPPER(TABLE_NAME) = UPPER(?) " +
                                "AND UPPER(TRIGGERING_EVENT) LIKE '%INSERT%' AND STATUS = 'ENABLED'")) {
                    ps.setString(1, resolvedTable);
                    try (ResultSet rs = ps.executeQuery()) {
                        if (rs.next() && rs.getInt(1) > 0) info.pkAutoGenerated = true;
                    }
                } catch (Exception ignored) {}

                if (!info.pkAutoGenerated && info.pkColumn != null) {
                    try (PreparedStatement ps = conn.prepareStatement(
                            "SELECT COUNT(*) FROM USER_TAB_IDENTITY_COLS WHERE UPPER(TABLE_NAME) = UPPER(?) " +
                                    "AND UPPER(COLUMN_NAME) = UPPER(?)")) {
                        ps.setString(1, resolvedTable);
                        ps.setString(2, info.pkColumn);
                        try (ResultSet rs = ps.executeQuery()) {
                            if (rs.next() && rs.getInt(1) > 0) info.pkAutoGenerated = true;
                        }
                    } catch (Exception ignored) {}
                }
            }

            // Firebird ozel: BEFORE INSERT trigger / generator kontrolu
            if (!info.pkAutoGenerated && "firebird".equalsIgnoreCase(strategy.getDbType())) {
                try (PreparedStatement ps = conn.prepareStatement(
                        "SELECT COUNT(*) FROM RDB$TRIGGERS WHERE UPPER(TRIM(RDB$RELATION_NAME)) = UPPER(?) " +
                                "AND RDB$TRIGGER_TYPE IN (1, 17, 25, 113) " +
                                "AND COALESCE(RDB$TRIGGER_INACTIVE, 0) = 0 AND COALESCE(RDB$SYSTEM_FLAG, 0) = 0")) {
                    ps.setString(1, resolvedTable);
                    try (ResultSet rs = ps.executeQuery()) {
                        if (rs.next() && rs.getInt(1) > 0) info.pkAutoGenerated = true;
                    }
                } catch (Exception ignored) {}
            }
        } catch (Exception ignored) {}
        return info;
    }

    private long fetchNextPkId(Connection conn, DatabaseStrategy strategy, String qTable, String pkCol) throws SQLException {
        String sql = "SELECT COALESCE(MAX(" + strategy.quoteIdentifier(pkCol) + "), 0) + 1 FROM " + qTable;
        try (PreparedStatement ps = conn.prepareStatement(sql);
             ResultSet rs = ps.executeQuery()) {
            if (rs.next()) {
                return rs.getLong(1);
            }
        }
        return 1L;
    }

    private boolean doesPrimaryKeyExist(
            Connection conn, DatabaseStrategy strategy, String qTable, String pkCol,
            Object pkVal, TableSchemaMeta tableMeta) {
        String sql = "SELECT COUNT(*) FROM " + qTable + " WHERE " + strategy.quoteIdentifier(pkCol) + " = ?";
        try (PreparedStatement ps = conn.prepareStatement(sql)) {
            Integer sqlType = tableMeta != null ? tableMeta.columnTypes.get(pkCol.toLowerCase()) : null;
            bindTypedParameter(ps, 1, pkVal, sqlType, strategy.getDbType());
            try (ResultSet rs = ps.executeQuery()) {
                return rs.next() && rs.getLong(1) > 0;
            }
        } catch (Exception e) {
            return false;
        }
    }

    private static void removeKeyIgnoreCase(Map<String, Object> map, String targetKey) {
        if (map == null || targetKey == null) return;
        List<String> toRemove = new ArrayList<>();
        for (String k : map.keySet()) {
            if (k.equalsIgnoreCase(targetKey)) toRemove.add(k);
        }
        for (String k : toRemove) map.remove(k);
    }

    private static Object getValueIgnoreCase(Map<String, Object> map, String targetKey) {
        if (map == null || targetKey == null) return null;
        for (Map.Entry<String, Object> e : map.entrySet()) {
            if (e.getKey().equalsIgnoreCase(targetKey)) return e.getValue();
        }
        return null;
    }

    private static void setKeyIgnoreCase(Map<String, Object> map, String targetKey, Object val) {
        if (map == null || targetKey == null) return;
        for (String k : new ArrayList<>(map.keySet())) {
            if (k.equalsIgnoreCase(targetKey)) {
                map.put(k, val);
                return;
            }
        }
        map.put(targetKey, val);
    }

    /**
     * Diyalekt uyumlu tip donusumu ve PreparedStatement parametre baglama (ORA-01861 cozumu).
     * Hedef sutunun JDBC veri tipine (DATE, TIMESTAMP, NUMERIC, INTEGER, VARCHAR) gore
     * java.sql.Timestamp / java.sql.Date / BigDecimal / Long donusumu yapar.
     */
    static void bindTypedParameter(
            PreparedStatement ps, int index, Object value, Integer sqlType, String dbType) throws SQLException {
        if (value == null) {
            if (sqlType != null) {
                ps.setNull(index, sqlType);
            } else {
                ps.setObject(index, null);
            }
            return;
        }

        String rawStr = String.valueOf(value).trim();
        if (sqlType == null) {
            ps.setObject(index, value);
            return;
        }

        if (rawStr.isEmpty() && sqlType != Types.VARCHAR && sqlType != Types.NVARCHAR
                && sqlType != Types.CHAR && sqlType != Types.NCHAR && sqlType != Types.LONGVARCHAR && sqlType != Types.CLOB) {
            ps.setNull(index, sqlType);
            return;
        }

        switch (sqlType) {
            case Types.TIMESTAMP:
            case Types.TIMESTAMP_WITH_TIMEZONE: {
                if (value instanceof java.sql.Timestamp) {
                    ps.setTimestamp(index, (java.sql.Timestamp) value);
                } else if (value instanceof java.util.Date) {
                    ps.setTimestamp(index, new java.sql.Timestamp(((java.util.Date) value).getTime()));
                } else {
                    LocalDateTime ldt = parseFlexibleDateTime(rawStr);
                    if (ldt != null) {
                        ps.setTimestamp(index, java.sql.Timestamp.valueOf(ldt));
                    } else {
                        ps.setObject(index, value);
                    }
                }
                break;
            }
            case Types.DATE: {
                if (value instanceof java.sql.Date) {
                    ps.setDate(index, (java.sql.Date) value);
                } else if (value instanceof java.sql.Timestamp) {
                    if ("oracle".equalsIgnoreCase(dbType)) {
                        ps.setTimestamp(index, (java.sql.Timestamp) value);
                    } else {
                        ps.setDate(index, new java.sql.Date(((java.sql.Timestamp) value).getTime()));
                    }
                } else {
                    LocalDateTime ldt = parseFlexibleDateTime(rawStr);
                    if (ldt != null) {
                        // Oracle DATE sutunlari saat bilgisi de tasidigi icin java.sql.Timestamp ORA-01861'i kesin onler
                        if ("oracle".equalsIgnoreCase(dbType)) {
                            ps.setTimestamp(index, java.sql.Timestamp.valueOf(ldt));
                        } else {
                            ps.setDate(index, java.sql.Date.valueOf(ldt.toLocalDate()));
                        }
                    } else {
                        ps.setObject(index, value);
                    }
                }
                break;
            }
            case Types.INTEGER:
            case Types.SMALLINT:
            case Types.TINYINT: {
                if (value instanceof Number) {
                    ps.setInt(index, ((Number) value).intValue());
                } else {
                    BigDecimal bd = parseFlexibleDecimal(rawStr);
                    ps.setInt(index, bd.intValue());
                }
                break;
            }
            case Types.BIGINT: {
                if (value instanceof Number) {
                    ps.setLong(index, ((Number) value).longValue());
                } else {
                    BigDecimal bd = parseFlexibleDecimal(rawStr);
                    ps.setLong(index, bd.longValue());
                }
                break;
            }
            case Types.NUMERIC:
            case Types.DECIMAL: {
                if (value instanceof BigDecimal) {
                    ps.setBigDecimal(index, (BigDecimal) value);
                } else if (value instanceof Number) {
                    ps.setBigDecimal(index, new BigDecimal(value.toString()));
                } else {
                    ps.setBigDecimal(index, parseFlexibleDecimal(rawStr));
                }
                break;
            }
            case Types.DOUBLE:
            case Types.FLOAT:
            case Types.REAL: {
                if (value instanceof Number) {
                    ps.setDouble(index, ((Number) value).doubleValue());
                } else {
                    ps.setDouble(index, parseFlexibleDecimal(rawStr).doubleValue());
                }
                break;
            }
            case Types.BOOLEAN:
            case Types.BIT: {
                if (value instanceof Boolean) {
                    ps.setBoolean(index, (Boolean) value);
                } else {
                    ps.setBoolean(index, "true".equalsIgnoreCase(rawStr) || "1".equals(rawStr) || "yes".equalsIgnoreCase(rawStr));
                }
                break;
            }
            default: {
                ps.setString(index, String.valueOf(value));
                break;
            }
        }
    }

    static LocalDateTime parseFlexibleDateTime(String input) {
        if (input == null) return null;
        // "17 / 12 / 2026 14:30" gibi OCR bosluklarini normalize et
        String s = input.trim()
                .replaceAll("\\s*/\\s*", "/")
                .replaceAll("\\s*\\.\\s*", ".")
                .replace('T', ' ');
        // Sonundaki Z veya timezone offset varsa temizle
        s = s.replaceAll("(?:Z|[+-]\\d{2}:?\\d{2})$", "").trim();

        List<DateTimeFormatter> dtFormats = Arrays.asList(
                DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss"),
                DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm"),
                DateTimeFormatter.ofPattern("dd/MM/yyyy HH:mm:ss"),
                DateTimeFormatter.ofPattern("dd/MM/yyyy HH:mm"),
                DateTimeFormatter.ofPattern("dd.MM.yyyy HH:mm:ss"),
                DateTimeFormatter.ofPattern("dd.MM.yyyy HH:mm"),
                DateTimeFormatter.ofPattern("yyyy/MM/dd HH:mm:ss"),
                DateTimeFormatter.ofPattern("yyyy/MM/dd HH:mm")
        );
        for (DateTimeFormatter fmt : dtFormats) {
            try {
                return LocalDateTime.parse(s, fmt);
            } catch (Exception ignored) {}
        }

        List<DateTimeFormatter> dFormats = Arrays.asList(
                DateTimeFormatter.ofPattern("yyyy-MM-dd"),
                DateTimeFormatter.ofPattern("dd/MM/yyyy"),
                DateTimeFormatter.ofPattern("dd.MM.yyyy"),
                DateTimeFormatter.ofPattern("yyyy/MM/dd")
        );
        for (DateTimeFormatter fmt : dFormats) {
            try {
                return LocalDate.parse(s, fmt).atStartOfDay();
            } catch (Exception ignored) {}
        }
        return null;
    }

    private static BigDecimal parseFlexibleDecimal(String rawStr) {
        String cleaned = rawStr.replaceAll("[^0-9.,-]", "").trim();
        if (cleaned.contains(",") && !cleaned.contains(".")) {
            cleaned = cleaned.replace(',', '.');
        } else if (cleaned.contains(",") && cleaned.contains(".")) {
            if (cleaned.lastIndexOf(',') > cleaned.lastIndexOf('.')) {
                cleaned = cleaned.replace(".", "").replace(',', '.');
            } else {
                cleaned = cleaned.replace(",", "");
            }
        }
        return new BigDecimal(cleaned);
    }

    private Object executeParameterizedInsert(
            Connection conn, DatabaseStrategy strategy, String qTable,
            Map<String, Object> rec, TableSchemaMeta tableMeta, String pkCol,
            boolean useGeneratedKeys, List<String> executedSqls) throws SQLException {
        List<String> cols = new ArrayList<>(rec.keySet());
        StringBuilder colList = new StringBuilder();
        StringBuilder placeholders = new StringBuilder();
        for (int i = 0; i < cols.size(); i++) {
            if (i > 0) {
                colList.append(", ");
                placeholders.append(", ");
            }
            colList.append(strategy.quoteIdentifier(cols.get(i)));
            placeholders.append("?");
        }
        String sql = "INSERT INTO " + qTable + " (" + colList + ") VALUES (" + placeholders + ")";
        executedSqls.add(sql);

        PreparedStatement ps;
        if (useGeneratedKeys) {
            if ("oracle".equalsIgnoreCase(strategy.getDbType()) && pkCol != null) {
                ps = conn.prepareStatement(sql, new String[]{pkCol});
            } else {
                ps = conn.prepareStatement(sql, java.sql.Statement.RETURN_GENERATED_KEYS);
            }
        } else {
            ps = conn.prepareStatement(sql);
        }
        try (PreparedStatement stmt = ps) {
            for (int i = 0; i < cols.size(); i++) {
                String col = cols.get(i);
                Integer sqlType = tableMeta != null ? tableMeta.columnTypes.get(col.toLowerCase()) : null;
                bindTypedParameter(stmt, i + 1, rec.get(col), sqlType, strategy.getDbType());
            }
            stmt.executeUpdate();
            if (useGeneratedKeys) {
                try (ResultSet keys = stmt.getGeneratedKeys()) {
                    if (keys != null && keys.next()) {
                        return keys.getObject(1);
                    }
                } catch (Exception ignored) {}
            }
        }
        return null;
    }

    private int executeParameterizedUpdate(
            Connection conn, DatabaseStrategy strategy, String qTable,
            Map<String, Object> rec, String pkCol, Object pkVal,
            TableSchemaMeta tableMeta, List<String> executedSqls) throws SQLException {
        List<String> updateCols = new ArrayList<>();
        for (String col : rec.keySet()) {
            if (!col.equalsIgnoreCase(pkCol)) updateCols.add(col);
        }
        if (updateCols.isEmpty()) return 0;
        StringBuilder sql = new StringBuilder("UPDATE ").append(qTable).append(" SET ");
        for (int i = 0; i < updateCols.size(); i++) {
            if (i > 0) sql.append(", ");
            sql.append(strategy.quoteIdentifier(updateCols.get(i))).append(" = ?");
        }
        sql.append(" WHERE ").append(strategy.quoteIdentifier(pkCol)).append(" = ?");
        String sqlStr = sql.toString();
        executedSqls.add(sqlStr);
        try (PreparedStatement ps = conn.prepareStatement(sqlStr)) {
            int idx = 1;
            for (String col : updateCols) {
                Integer sqlType = tableMeta != null ? tableMeta.columnTypes.get(col.toLowerCase()) : null;
                bindTypedParameter(ps, idx++, rec.get(col), sqlType, strategy.getDbType());
            }
            Integer pkType = tableMeta != null ? tableMeta.columnTypes.get(pkCol.toLowerCase()) : null;
            bindTypedParameter(ps, idx, pkVal, pkType, strategy.getDbType());
            return ps.executeUpdate();
        }
    }

    private String buildLiteralInsertOrUpdate(
            DatabaseStrategy strategy, String qTable, String action,
            Map<String, Object> rec, String pkCol, Object pkVal) {
        if ("UPDATE".equalsIgnoreCase(action) && pkCol != null && pkVal != null) {
            StringBuilder sb = new StringBuilder("UPDATE ").append(qTable).append(" SET ");
            boolean first = true;
            for (Map.Entry<String, Object> e : rec.entrySet()) {
                if (e.getKey().equalsIgnoreCase(pkCol)) continue;
                if (!first) sb.append(", ");
                sb.append(strategy.quoteIdentifier(e.getKey())).append(" = ").append(toSqlLiteral(e.getValue()));
                first = false;
            }
            sb.append(" WHERE ").append(strategy.quoteIdentifier(pkCol)).append(" = ").append(toSqlLiteral(pkVal));
            return sb.toString();
        }
        List<String> cols = new ArrayList<>(rec.keySet());
        StringBuilder colList = new StringBuilder();
        StringBuilder valList = new StringBuilder();
        for (int i = 0; i < cols.size(); i++) {
            if (i > 0) {
                colList.append(", ");
                valList.append(", ");
            }
            colList.append(strategy.quoteIdentifier(cols.get(i)));
            valList.append(toSqlLiteral(rec.get(cols.get(i))));
        }
        return "INSERT INTO " + qTable + " (" + colList + ") VALUES (" + valList + ")";
    }

    // --- AST Ayrıştırma & Güvenlik Doğrulaması ---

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

    private long executeCountQuery(Connection conn, String countSql) throws SQLException {
        try (java.sql.Statement stmt = conn.createStatement();
             ResultSet rs = stmt.executeQuery(countSql)) {
            return rs.next() ? rs.getLong(1) : 0L;
        }
    }

    private List<Map<String, Object>> executeSelectQuery(Connection conn, String selectSql) throws SQLException {
        List<Map<String, Object>> rows = new ArrayList<>();
        try (java.sql.Statement stmt = conn.createStatement();
             ResultSet rs = stmt.executeQuery(selectSql)) {
            ResultSetMetaData meta = rs.getMetaData();
            int colCount = meta.getColumnCount();
            while (rs.next()) {
                Map<String, Object> row = new LinkedHashMap<>();
                for (int i = 1; i <= colCount; i++) {
                    String colLabel = meta.getColumnLabel(i);
                    row.put(colLabel, rs.getObject(i));
                }
                rows.add(row);
            }
        }
        return rows;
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

    private int undoDelete(Connection conn, DatabaseStrategy strategy, String tableName,
                           List<Map<String, Object>> beforeRows) throws SQLException {
        int restored = 0;
        String formattedTable = strategy.formatTableName(tableName);

        for (Map<String, Object> row : beforeRows) {
            if (row.isEmpty()) continue;
            List<String> cols = new ArrayList<>(row.keySet());
            StringBuilder colList = new StringBuilder();
            StringBuilder placeholders = new StringBuilder();
            for (int i = 0; i < cols.size(); i++) {
                if (i > 0) {
                    colList.append(", ");
                    placeholders.append(", ");
                }
                colList.append(strategy.quoteIdentifier(cols.get(i)));
                placeholders.append("?");
            }
            String insertSql = "INSERT INTO " + formattedTable + " (" + colList + ") VALUES (" + placeholders + ")";
            try (PreparedStatement ps = conn.prepareStatement(insertSql)) {
                for (int i = 0; i < cols.size(); i++) {
                    ps.setObject(i + 1, row.get(cols.get(i)));
                }
                restored += ps.executeUpdate();
            }
        }
        return restored;
    }

    private int undoUpdate(Connection conn, DatabaseStrategy strategy, String tableName,
                           List<Map<String, Object>> beforeRows) throws SQLException {
        if (beforeRows.isEmpty()) return 0;

        List<String> pkCols = resolvePrimaryKeys(conn, tableName, beforeRows.get(0));
        String formattedTable = strategy.formatTableName(tableName);
        int restored = 0;

        for (Map<String, Object> row : beforeRows) {
            Set<String> pkLower = new LinkedHashSet<>();
            for (String pk : pkCols) {
                pkLower.add(pk.toLowerCase());
            }

            List<String> updateCols = new ArrayList<>();
            for (String col : row.keySet()) {
                if (!pkLower.contains(col.toLowerCase())) {
                    updateCols.add(col);
                }
            }
            if (updateCols.isEmpty()) continue;

            StringBuilder sql = new StringBuilder("UPDATE ").append(formattedTable).append(" SET ");
            for (int i = 0; i < updateCols.size(); i++) {
                if (i > 0) sql.append(", ");
                sql.append(strategy.quoteIdentifier(updateCols.get(i))).append(" = ?");
            }
            sql.append(" WHERE ");
            for (int i = 0; i < pkCols.size(); i++) {
                if (i > 0) sql.append(" AND ");
                sql.append(strategy.quoteIdentifier(pkCols.get(i))).append(" = ?");
            }

            try (PreparedStatement ps = conn.prepareStatement(sql.toString())) {
                int idx = 1;
                for (String col : updateCols) {
                    ps.setObject(idx++, row.get(col));
                }
                for (String pk : pkCols) {
                    String matchedKey = findMatchingKey(row, pk);
                    ps.setObject(idx++, row.get(matchedKey));
                }
                restored += ps.executeUpdate();
            }
        }
        return restored;
    }

    private List<String> resolvePrimaryKeys(Connection conn, String tableName, Map<String, Object> sampleRow) {
        List<String> pks = new ArrayList<>();
        String simpleTable = tableName.contains(".")
                ? tableName.substring(tableName.lastIndexOf('.') + 1)
                : tableName;
        String[] candidates = new String[]{simpleTable, simpleTable.toUpperCase(), simpleTable.toLowerCase()};

        try {
            DatabaseMetaData meta = conn.getMetaData();
            for (String candidate : candidates) {
                try (ResultSet rs = meta.getPrimaryKeys(null, null, candidate)) {
                    while (rs.next()) {
                        String col = rs.getString("COLUMN_NAME");
                        if (col != null && !pks.contains(col)) {
                            pks.add(findMatchingKey(sampleRow, col));
                        }
                    }
                }
                if (!pks.isEmpty()) {
                    return pks;
                }
            }
        } catch (SQLException ignored) {}

        // Fallback: 'id' kolonu veya ilk kolon
        for (String key : sampleRow.keySet()) {
            if ("id".equalsIgnoreCase(key)) {
                return Collections.singletonList(key);
            }
        }
        return Collections.singletonList(sampleRow.keySet().iterator().next());
    }

    private void pruneExpiredDryRuns() {
        long now = System.currentTimeMillis();
        pendingStore.entrySet().removeIf(entry -> (now - entry.getValue().createdAt) > DRY_RUN_TTL_MS);
    }

    // --- MSSQL Windows Authentication (sqlcmd, DLL gerektirmez) Yardımcıları ---

    private boolean isMssqlWindowsAuth(String connectionUrl) {
        if (connectionUrl == null) return false;
        String lower = connectionUrl.toLowerCase();
        return lower.startsWith("jdbc:sqlserver:") && lower.contains("integratedsecurity=true");
    }

    private String[] parseMssqlHostAndDb(String jdbcUrl) {
        String host = "localhost";
        String dbName = "master";
        try {
            String clean = jdbcUrl.replaceFirst("(?i)^jdbc:sqlserver://", "");
            String[] parts = clean.split(";");
            if (parts.length > 0 && !parts[0].trim().isEmpty()) {
                host = parts[0].contains(":") ? parts[0].split(":")[0] : parts[0];
            }
            for (String p : parts) {
                if (p.toLowerCase().startsWith("databasename=")) {
                    dbName = p.split("=", 2)[1].trim();
                }
            }
        } catch (Exception ignored) {}
        return new String[]{host, dbName};
    }

    private String runSqlcmd(String host, String dbName, String sqlQuery) {
        try {
            ProcessBuilder pb = new ProcessBuilder(
                    "sqlcmd", "-S", host, "-d", dbName, "-E",
                    "-h", "-1", "-W", "-f", "65001", "-y", "0",
                    "-b", "-Q", "SET NOCOUNT ON; " + sqlQuery
            );
            pb.redirectErrorStream(true);
            Process process = pb.start();
            StringBuilder out = new StringBuilder();
            try (BufferedReader reader = new BufferedReader(
                    new InputStreamReader(process.getInputStream(), StandardCharsets.UTF_8))) {
                String line;
                while ((line = reader.readLine()) != null) {
                    out.append(line).append("\n");
                }
            }
            int exitCode = process.waitFor();
            String output = out.toString().trim();
            if (exitCode != 0) {
                throw new RuntimeException("sqlcmd hatası (kod=" + exitCode + "): " + output);
            }
            return output;
        } catch (RuntimeException re) {
            throw re;
        } catch (Exception e) {
            throw new RuntimeException("MSSQL Windows Auth (sqlcmd) çalıştırılamadı: " + e.getMessage(), e);
        }
    }

    private long executeCountViaSqlcmd(String host, String dbName, String countSql) {
        String out = runSqlcmd(host, dbName, countSql);
        for (String line : out.split("\\r?\\n")) {
            String t = line.trim();
            if (t.matches("\\d+")) {
                return Long.parseLong(t);
            }
        }
        return 0L;
    }

    private List<Map<String, Object>> executeSelectJsonViaSqlcmd(String host, String dbName, String selectSql) {
        String jsonSql = "SELECT * FROM (" + selectSql + ") AS _aidb_dryrun FOR JSON PATH, INCLUDE_NULL_VALUES";
        String out = runSqlcmd(host, dbName, jsonSql);
        if (out.isEmpty()) {
            return Collections.emptyList();
        }
        String joined = out.replaceAll("\\r?\\n", "").trim();
        int startIdx = joined.indexOf('[');
        int endIdx = joined.lastIndexOf(']');
        if (startIdx < 0 || endIdx < startIdx) {
            return Collections.emptyList();
        }
        String jsonArray = joined.substring(startIdx, endIdx + 1);
        try {
            return objectMapper.readValue(jsonArray, new TypeReference<List<Map<String, Object>>>() {});
        } catch (Exception e) {
            throw new RuntimeException("Dry-Run JSON çıktısı ayrıştırılamadı: " + e.getMessage(), e);
        }
    }

    private int executeDmlViaSqlcmd(String host, String dbName, String dmlSql) {
        String batch = "SET XACT_ABORT ON; BEGIN TRAN; " + dmlSql + "; SELECT @@ROWCOUNT; COMMIT TRAN;";
        String out = runSqlcmd(host, dbName, batch);
        for (String line : out.split("\\r?\\n")) {
            String t = line.trim();
            if (t.matches("\\d+")) {
                return Integer.parseInt(t);
            }
        }
        return 0;
    }

    private int undoViaSqlcmd(String host, String dbName, DatabaseStrategy strategy,
                              String operationType, String tableName, List<Map<String, Object>> beforeRows) {
        if (beforeRows == null || beforeRows.isEmpty()) return 0;
        String formattedTable = strategy.formatTableName(tableName);
        StringBuilder batch = new StringBuilder("SET XACT_ABORT ON; BEGIN TRAN;\n");

        if ("DELETE".equalsIgnoreCase(operationType)) {
            for (Map<String, Object> row : beforeRows) {
                if (row.isEmpty()) continue;
                List<String> cols = new ArrayList<>(row.keySet());
                StringBuilder colList = new StringBuilder();
                StringBuilder valList = new StringBuilder();
                for (int i = 0; i < cols.size(); i++) {
                    if (i > 0) {
                        colList.append(", ");
                        valList.append(", ");
                    }
                    colList.append(strategy.quoteIdentifier(cols.get(i)));
                    valList.append(toSqlLiteral(row.get(cols.get(i))));
                }
                batch.append("INSERT INTO ").append(formattedTable)
                        .append(" (").append(colList).append(") VALUES (").append(valList).append(");\n");
            }
        } else if ("UPDATE".equalsIgnoreCase(operationType)) {
            List<String> pkCols = resolveMssqlPrimaryKeysViaSqlcmd(host, dbName, tableName, beforeRows.get(0));
            Set<String> pkLower = new LinkedHashSet<>();
            for (String pk : pkCols) pkLower.add(pk.toLowerCase());

            for (Map<String, Object> row : beforeRows) {
                List<String> updateCols = new ArrayList<>();
                for (String col : row.keySet()) {
                    if (!pkLower.contains(col.toLowerCase())) updateCols.add(col);
                }
                if (updateCols.isEmpty()) continue;

                batch.append("UPDATE ").append(formattedTable).append(" SET ");
                for (int i = 0; i < updateCols.size(); i++) {
                    if (i > 0) batch.append(", ");
                    String col = updateCols.get(i);
                    batch.append(strategy.quoteIdentifier(col)).append(" = ").append(toSqlLiteral(row.get(col)));
                }
                batch.append(" WHERE ");
                for (int i = 0; i < pkCols.size(); i++) {
                    if (i > 0) batch.append(" AND ");
                    String pk = pkCols.get(i);
                    String matchedKey = findMatchingKey(row, pk);
                    batch.append(strategy.quoteIdentifier(pk)).append(" = ").append(toSqlLiteral(row.get(matchedKey)));
                }
                batch.append(";\n");
            }
        } else {
            throw new IllegalStateException("Desteklenmeyen undo işlem tipi: " + operationType);
        }

        batch.append("COMMIT TRAN;");
        runSqlcmd(host, dbName, batch.toString());
        return beforeRows.size();
    }

    private List<String> resolveMssqlPrimaryKeysViaSqlcmd(String host, String dbName, String tableName, Map<String, Object> sampleRow) {
        String simpleTable = tableName.contains(".")
                ? tableName.substring(tableName.lastIndexOf('.') + 1)
                : tableName;
        String safeName = stripQuotes(simpleTable).replace("'", "''");
        String pkSql = "SELECT c.name FROM sys.tables t "
                + "JOIN sys.indexes i ON t.object_id = i.object_id AND i.is_primary_key = 1 "
                + "JOIN sys.index_columns ic ON i.object_id = ic.object_id AND i.index_id = ic.index_id "
                + "JOIN sys.columns c ON ic.object_id = c.object_id AND ic.column_id = c.column_id "
                + "WHERE t.name = '" + safeName + "' ORDER BY ic.key_ordinal";
        try {
            String out = runSqlcmd(host, dbName, pkSql);
            List<String> pks = new ArrayList<>();
            for (String line : out.split("\\r?\\n")) {
                String t = line.trim();
                if (!t.isEmpty()) {
                    pks.add(findMatchingKey(sampleRow, t));
                }
            }
            if (!pks.isEmpty()) return pks;
        } catch (Exception ignored) {}

        for (String key : sampleRow.keySet()) {
            if ("id".equalsIgnoreCase(key)) return Collections.singletonList(key);
        }
        return Collections.singletonList(sampleRow.keySet().iterator().next());
    }

    private String toSqlLiteral(Object value) {
        if (value == null) return "NULL";
        if (value instanceof Number) return value.toString();
        if (value instanceof Boolean) return ((Boolean) value) ? "1" : "0";
        return "N'" + value.toString().replace("'", "''") + "'";
    }

    // --- İç Veri Taşıyıcılar ---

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
        boolean useWindowsAuth = isMssqlWindowsAuth(command.getConnectionUrl());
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
                        String[] hostDb = parseMssqlHostAndDb(command.getConnectionUrl());
                        count = executeCountViaSqlcmd(hostDb[0], hostDb[1], countSql);
                        beforeRows = executeSelectJsonViaSqlcmd(hostDb[0], hostDb[1], previewSql);
                    } else {
                        count = executeCountQuery(readConn, countSql);
                        beforeRows = executeSelectQuery(readConn, previewSql);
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
}
