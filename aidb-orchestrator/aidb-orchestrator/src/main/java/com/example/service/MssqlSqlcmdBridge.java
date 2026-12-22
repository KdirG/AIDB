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
import org.springframework.stereotype.Component;

@Component
public class MssqlSqlcmdBridge {

    private final ObjectMapper objectMapper = new ObjectMapper()
            .disable(SerializationFeature.WRITE_DATES_AS_TIMESTAMPS);

    boolean isMssqlWindowsAuth(String connectionUrl) {
        if (connectionUrl == null) return false;
        String lower = connectionUrl.toLowerCase();
        return lower.startsWith("jdbc:sqlserver:") && lower.contains("integratedsecurity=true");
    }

    String[] parseMssqlHostAndDb(String jdbcUrl) {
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

    String runSqlcmd(String host, String dbName, String sqlQuery) {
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

    long executeCountViaSqlcmd(String host, String dbName, String countSql) {
        String out = runSqlcmd(host, dbName, countSql);
        for (String line : out.split("\\r?\\n")) {
            String t = line.trim();
            if (t.matches("\\d+")) {
                return Long.parseLong(t);
            }
        }
        return 0L;
    }

    List<Map<String, Object>> executeSelectJsonViaSqlcmd(String host, String dbName, String selectSql) {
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

    int executeDmlViaSqlcmd(String host, String dbName, String dmlSql) {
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

    int undoViaSqlcmd(String host, String dbName, DatabaseStrategy strategy,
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

    List<String> resolveMssqlPrimaryKeysViaSqlcmd(String host, String dbName, String tableName, Map<String, Object> sampleRow) {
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

    String toSqlLiteral(Object value) {
        if (value == null) return "NULL";
        if (value instanceof Number) return value.toString();
        if (value instanceof Boolean) return ((Boolean) value) ? "1" : "0";
        return "N'" + value.toString().replace("'", "''") + "'";
    }



    String findMatchingKey(Map<String, Object> row, String columnName) {
        if (row == null || columnName == null) return null;
        for (String key : row.keySet()) {
            if (key.equalsIgnoreCase(columnName)) return key;
        }
        return null;
    }

    String stripQuotes(String identifier) {
        if (identifier == null) return "";
        String s = identifier.trim();
        if ((s.startsWith("[") && s.endsWith("]"))
                || (s.startsWith("\"") && s.endsWith("\""))
                || (s.startsWith("`") && s.endsWith("`"))) {
            return s.substring(1, s.length() - 1);
        }
        return s;
    }

}
