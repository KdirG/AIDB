package com.example.core.strategy;

public class FirebirdStrategy implements DatabaseStrategy {

    @Override
    public String getDbType() {
        return "firebird";
    }

    @Override
    public String quoteIdentifier(String identifier) {
        return "\"" + identifier + "\"";
    }

    @Override
    public String buildPreviewQuery(String table, String whereClause, int limit) {
        int safeLimit = Math.max(1, limit);
        String where = normalizeWhereClause(whereClause);
        StringBuilder sb = new StringBuilder("SELECT FIRST ")
                .append(safeLimit)
                .append(" * FROM ")
                .append(formatTableName(table));
        if (!where.isEmpty()) {
            sb.append(" WHERE ").append(where);
        }
        return sb.toString();
    }
}
