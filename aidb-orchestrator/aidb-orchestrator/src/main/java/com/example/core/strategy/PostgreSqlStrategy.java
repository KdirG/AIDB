package com.example.core.strategy;

public class PostgreSqlStrategy implements DatabaseStrategy {

    @Override
    public String getDbType() {
        return "postgresql";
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
        sb.append(" LIMIT ").append(safeLimit);
        return sb.toString();
    }
}
