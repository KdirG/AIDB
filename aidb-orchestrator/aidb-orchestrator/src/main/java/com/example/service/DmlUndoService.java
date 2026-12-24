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
public class DmlUndoService {

    @Autowired
    private DmlAuditLogRepository auditLogRepository;

    @Autowired
    private DmlSchemaHelper schemaHelper;

    @Autowired
    private MssqlSqlcmdBridge mssqlBridge;

    private final ObjectMapper objectMapper = new ObjectMapper()
            .disable(SerializationFeature.WRITE_DATES_AS_TIMESTAMPS);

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

        if (mssqlBridge.isMssqlWindowsAuth(auditLog.getConnectionUrl())) {
            String[] hostDb = mssqlBridge.parseMssqlHostAndDb(auditLog.getConnectionUrl());
            restoredRows = mssqlBridge.undoViaSqlcmd(hostDb[0], hostDb[1], strategy, auditLog.getOperationType(), auditLog.getTableName(), beforeRows);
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

    int undoBatchSteps(
            Connection conn, DatabaseStrategy strategy,
            List<Map<String, Object>> undoSteps) throws SQLException {
        if (undoSteps == null || undoSteps.isEmpty()) return 0;
        int restored = 0;
        Map<String, DmlSchemaHelper.TableSchemaMeta> schemaCache = new LinkedHashMap<>();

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
                DmlSchemaHelper.TableSchemaMeta tMeta = schemaCache.computeIfAbsent(
                        table.toLowerCase(), k -> schemaHelper.inspectTableSchemaMeta(conn, strategy, table));
                String qTable = strategy.formatTableName(tMeta.actualTableName != null ? tMeta.actualTableName : table);
                String delSql = "DELETE FROM " + qTable + " WHERE " + strategy.quoteIdentifier(pkCol) + " = ?";
                try (PreparedStatement ps = conn.prepareStatement(delSql)) {
                    Integer t = tMeta.columnTypes.get(pkCol.toLowerCase());
                    schemaHelper.bindTypedParameter(ps, 1, pkVal, t, strategy.getDbType());
                    restored += ps.executeUpdate();
                }
            }
        }
        return restored;
    }


    int undoDelete(Connection conn, DatabaseStrategy strategy, String tableName,
                           List<Map<String, Object>> beforeRows) throws SQLException {
        int restored = 0;
        String formattedTable = strategy.formatTableName(tableName);
        DmlSchemaHelper.TableSchemaMeta tableMeta = schemaHelper.inspectTableSchemaMeta(conn, strategy, tableName);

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
                    String col = cols.get(i);
                    Integer sqlType = tableMeta != null ? tableMeta.columnTypes.get(col.toLowerCase()) : null;
                    schemaHelper.bindTypedParameter(ps, i + 1, row.get(col), sqlType, strategy.getDbType());
                }
                restored += ps.executeUpdate();
            }
        }
        return restored;
    }

    int undoUpdate(Connection conn, DatabaseStrategy strategy, String tableName,
                           List<Map<String, Object>> beforeRows) throws SQLException {
        if (beforeRows.isEmpty()) return 0;

        List<String> pkCols = schemaHelper.resolvePrimaryKeys(conn, tableName, beforeRows.get(0));
        DmlSchemaHelper.TableSchemaMeta tableMeta = schemaHelper.inspectTableSchemaMeta(conn, strategy, tableName);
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
                    Integer sqlType = tableMeta != null ? tableMeta.columnTypes.get(col.toLowerCase()) : null;
                    schemaHelper.bindTypedParameter(ps, idx++, row.get(col), sqlType, strategy.getDbType());
                }
                for (String pk : pkCols) {
                    String matchedKey = findMatchingKey(row, pk);
                    Integer sqlType = tableMeta != null ? tableMeta.columnTypes.get(pk.toLowerCase()) : null;
                    schemaHelper.bindTypedParameter(ps, idx++, row.get(matchedKey), sqlType, strategy.getDbType());
                }
                restored += ps.executeUpdate();
            }
        }
        return restored;
    }


    String findMatchingKey(Map<String, Object> row, String columnName) {
        if (row == null || columnName == null) return null;
        for (String key : row.keySet()) {
            if (key.equalsIgnoreCase(columnName)) return key;
        }
        return null;
    }

}
