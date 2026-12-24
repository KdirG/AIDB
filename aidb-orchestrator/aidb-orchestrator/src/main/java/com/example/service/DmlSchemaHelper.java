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
import java.time.Instant;
import java.time.LocalDate;
import java.time.LocalDateTime;
import java.time.OffsetDateTime;
import java.time.ZoneId;
import java.time.ZonedDateTime;
import java.time.format.DateTimeFormatter;
import java.time.format.DateTimeFormatterBuilder;
import java.time.temporal.ChronoField;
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
import org.springframework.stereotype.Component;

@Component
public class DmlSchemaHelper {

    @Autowired
    private MssqlSqlcmdBridge mssqlBridge;

    int countFilteredRows(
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

    List<Map<String, Object>> selectFilteredRows(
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

    List<Map<String, Object>> selectRowByPk(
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

    int executeFilteredUpdate(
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

    int executeFilteredDelete(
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

    static void buildFilterWhereClause(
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

    static class TableSchemaMeta {
        String actualTableName;
        String pkColumn;
        boolean pkAutoGenerated;
        Map<String, Integer> columnTypes = new LinkedHashMap<>();
        // fkColumnLower -> parentTableLower
        Map<String, String> importedFks = new LinkedHashMap<>();
    }

    static void applyDynamicParentFks(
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

    TableSchemaMeta inspectTableSchemaMeta(Connection conn, DatabaseStrategy strategy, String tableName) {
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

    long fetchNextPkId(Connection conn, DatabaseStrategy strategy, String qTable, String pkCol) throws SQLException {
        String sql = "SELECT COALESCE(MAX(" + strategy.quoteIdentifier(pkCol) + "), 0) + 1 FROM " + qTable;
        try (PreparedStatement ps = conn.prepareStatement(sql);
             ResultSet rs = ps.executeQuery()) {
            if (rs.next()) {
                return rs.getLong(1);
            }
        }
        return 1L;
    }

    boolean doesPrimaryKeyExist(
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

    static void removeKeyIgnoreCase(Map<String, Object> map, String targetKey) {
        if (map == null || targetKey == null) return;
        List<String> toRemove = new ArrayList<>();
        for (String k : map.keySet()) {
            if (k.equalsIgnoreCase(targetKey)) toRemove.add(k);
        }
        for (String k : toRemove) map.remove(k);
    }

    static Object getValueIgnoreCase(Map<String, Object> map, String targetKey) {
        if (map == null || targetKey == null) return null;
        for (Map.Entry<String, Object> e : map.entrySet()) {
            if (e.getKey().equalsIgnoreCase(targetKey)) return e.getValue();
        }
        return null;
    }

    static void setKeyIgnoreCase(Map<String, Object> map, String targetKey, Object val) {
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
                    LocalDateTime ldt = coerceToLocalDateTime(value);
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
                    LocalDateTime ldt = coerceToLocalDateTime(value);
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

    private static final DateTimeFormatter FLEX_SPACE_TS_FORMATTER = new DateTimeFormatterBuilder()
            .appendPattern("yyyy-MM-dd HH:mm:ss")
            .optionalStart()
            .appendFraction(ChronoField.NANO_OF_SECOND, 1, 9, true)
            .optionalEnd()
            .toFormatter();

    private static final DateTimeFormatter FLEX_ISO_TS_FORMATTER = new DateTimeFormatterBuilder()
            .appendPattern("yyyy-MM-dd'T'HH:mm:ss")
            .optionalStart()
            .appendFraction(ChronoField.NANO_OF_SECOND, 1, 9, true)
            .optionalEnd()
            .toFormatter();

    @SuppressWarnings("unchecked")
    static LocalDateTime coerceToLocalDateTime(Object value) {
        if (value == null) return null;
        if (value instanceof LocalDateTime) return (LocalDateTime) value;
        if (value instanceof LocalDate) return ((LocalDate) value).atStartOfDay();
        if (value instanceof OffsetDateTime) return ((OffsetDateTime) value).toLocalDateTime();
        if (value instanceof ZonedDateTime) return ((ZonedDateTime) value).toLocalDateTime();
        if (value instanceof java.sql.Timestamp) return ((java.sql.Timestamp) value).toLocalDateTime();
        if (value instanceof java.sql.Date) return ((java.sql.Date) value).toLocalDate().atStartOfDay();
        if (value instanceof Number) {
            return LocalDateTime.ofInstant(Instant.ofEpochMilli(((Number) value).longValue()), ZoneId.systemDefault());
        }
        // Legacy MySQL LocalDateTime serialized by Jackson as Map ({year, monthValue, dayOfMonth, ...})
        if (value instanceof Map) {
            Map<String, Object> m = (Map<String, Object>) value;
            Object yObj = m.get("year");
            Object moObj = m.get("monthValue");
            Object dObj = m.get("dayOfMonth");
            if (yObj instanceof Number && moObj instanceof Number && dObj instanceof Number) {
                int hour = m.get("hour") instanceof Number ? ((Number) m.get("hour")).intValue() : 0;
                int min = m.get("minute") instanceof Number ? ((Number) m.get("minute")).intValue() : 0;
                int sec = m.get("second") instanceof Number ? ((Number) m.get("second")).intValue() : 0;
                int nano = m.get("nano") instanceof Number ? ((Number) m.get("nano")).intValue() : 0;
                return LocalDateTime.of(((Number) yObj).intValue(), ((Number) moObj).intValue(),
                        ((Number) dObj).intValue(), hour, min, sec, nano);
            }
        }
        // Legacy Jackson array format [year, month, day, hour, minute, second, nano]
        if (value instanceof List) {
            List<?> l = (List<?>) value;
            if (l.size() >= 3 && l.get(0) instanceof Number && l.get(1) instanceof Number && l.get(2) instanceof Number) {
                int hour = l.size() > 3 && l.get(3) instanceof Number ? ((Number) l.get(3)).intValue() : 0;
                int min = l.size() > 4 && l.get(4) instanceof Number ? ((Number) l.get(4)).intValue() : 0;
                int sec = l.size() > 5 && l.get(5) instanceof Number ? ((Number) l.get(5)).intValue() : 0;
                int nano = l.size() > 6 && l.get(6) instanceof Number ? ((Number) l.get(6)).intValue() : 0;
                return LocalDateTime.of(((Number) l.get(0)).intValue(), ((Number) l.get(1)).intValue(),
                        ((Number) l.get(2)).intValue(), hour, min, sec, nano);
            }
        }
        return parseFlexibleDateTime(String.valueOf(value));
    }

    static LocalDateTime parseFlexibleDateTime(String input) {
        if (input == null) return null;
        // "17 / 12 / 2026 14:30" gibi OCR bosluklarini normalize et
        String s = input.trim()
                .replaceAll("\\s*/\\s*", "/")
                .replaceAll("\\s*\\.\\s*", ".");
        // Sonundaki Z veya timezone offset varsa temizle
        s = s.replaceAll("(?:Z|[+-]\\d{2}:?\\d{2})$", "").trim();

        // 1) Kesirli saniyeli ISO / PostgreSQL / MySQL timestamp formatlari (ms / us / ns)
        try {
            return LocalDateTime.parse(s, FLEX_ISO_TS_FORMATTER);
        } catch (Exception ignored) {}
        String spaced = s.replace('T', ' ');
        try {
            return LocalDateTime.parse(spaced, FLEX_SPACE_TS_FORMATTER);
        } catch (Exception ignored) {}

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
                return LocalDateTime.parse(spaced, fmt);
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
                return LocalDate.parse(spaced, fmt).atStartOfDay();
            } catch (Exception ignored) {}
        }
        return null;
    }

    static BigDecimal parseFlexibleDecimal(String rawStr) {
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

    Object executeParameterizedInsert(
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

    int executeParameterizedUpdate(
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

    String buildLiteralInsertOrUpdate(
            DatabaseStrategy strategy, String qTable, String action,
            Map<String, Object> rec, String pkCol, Object pkVal) {
        if ("UPDATE".equalsIgnoreCase(action) && pkCol != null && pkVal != null) {
            StringBuilder sb = new StringBuilder("UPDATE ").append(qTable).append(" SET ");
            boolean first = true;
            for (Map.Entry<String, Object> e : rec.entrySet()) {
                if (e.getKey().equalsIgnoreCase(pkCol)) continue;
                if (!first) sb.append(", ");
                sb.append(strategy.quoteIdentifier(e.getKey())).append(" = ").append(mssqlBridge.toSqlLiteral(e.getValue()));
                first = false;
            }
            sb.append(" WHERE ").append(strategy.quoteIdentifier(pkCol)).append(" = ").append(mssqlBridge.toSqlLiteral(pkVal));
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
            valList.append(mssqlBridge.toSqlLiteral(rec.get(cols.get(i))));
        }
        return "INSERT INTO " + qTable + " (" + colList + ") VALUES (" + valList + ")";
    }


    long executeCountQuery(Connection conn, String countSql) throws SQLException {
        try (java.sql.Statement stmt = conn.createStatement();
             ResultSet rs = stmt.executeQuery(countSql)) {
            return rs.next() ? rs.getLong(1) : 0L;
        }
    }

    private static Object normalizeSnapshotValue(Object val) {
        if (val == null) return null;
        if (val instanceof java.sql.Timestamp) {
            return ((java.sql.Timestamp) val).toLocalDateTime().toString();
        }
        if (val instanceof java.sql.Date) {
            return ((java.sql.Date) val).toLocalDate().toString();
        }
        if (val instanceof LocalDateTime || val instanceof LocalDate
                || val instanceof OffsetDateTime || val instanceof ZonedDateTime) {
            return val.toString();
        }
        return val;
    }

    List<Map<String, Object>> executeSelectQuery(Connection conn, String selectSql) throws SQLException {
        List<Map<String, Object>> rows = new ArrayList<>();
        try (java.sql.Statement stmt = conn.createStatement();
             ResultSet rs = stmt.executeQuery(selectSql)) {
            ResultSetMetaData meta = rs.getMetaData();
            int colCount = meta.getColumnCount();
            while (rs.next()) {
                Map<String, Object> row = new LinkedHashMap<>();
                for (int i = 1; i <= colCount; i++) {
                    String colLabel = meta.getColumnLabel(i);
                    row.put(colLabel, normalizeSnapshotValue(rs.getObject(i)));
                }
                rows.add(row);
            }
        }
        return rows;
    }


    List<String> resolvePrimaryKeys(Connection conn, String tableName, Map<String, Object> sampleRow) {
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



    String findMatchingKey(Map<String, Object> row, String columnName) {
        if (row == null || columnName == null) return null;
        for (String key : row.keySet()) {
            if (key.equalsIgnoreCase(columnName)) return key;
        }
        return null;
    }

}
