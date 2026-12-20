package com.example.core.strategy;

public class OracleStrategy implements DatabaseStrategy {

    @Override
    public String getDbType() {
        return "oracle";
    }

    @Override
    public String quoteIdentifier(String identifier) {
        return "\"" + identifier + "\"";
    }

    @Override
    public String buildPreviewQuery(String table, String whereClause, int limit) {
        int safeLimit = Math.max(1, limit);
        String where = normalizeWhereClause(whereClause);
        StringBuilder sb = new StringBuilder("SELECT * FROM ").append(formatTableName(table));
        if (!where.isEmpty()) {
            sb.append(" WHERE ").append(where);
        }
        sb.append(" FETCH FIRST ").append(safeLimit).append(" ROWS ONLY");
        return sb.toString();
    }
}
