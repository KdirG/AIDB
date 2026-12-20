package com.example.core.strategy;

public final class DatabaseStrategyFactory {

    private static final PostgreSqlStrategy POSTGRESQL = new PostgreSqlStrategy();
    private static final MsSqlStrategy MSSQL = new MsSqlStrategy();
    private static final MySqlStrategy MYSQL = new MySqlStrategy();
    private static final OracleStrategy ORACLE = new OracleStrategy();
    private static final FirebirdStrategy FIREBIRD = new FirebirdStrategy();

    private DatabaseStrategyFactory() {}

    public static DatabaseStrategy resolve(String dbType, String connectionUrl) {
        String type = dbType != null ? dbType.trim().toLowerCase() : "";
        String url = connectionUrl != null ? connectionUrl.trim().toLowerCase() : "";

        if (type.contains("firebird") || url.contains("jdbc:firebirdsql:")) {
            return FIREBIRD;
        }
        if (type.contains("oracle") || url.contains("jdbc:oracle:")) {
            return ORACLE;
        }
        if (type.contains("mysql") || url.contains("jdbc:mysql:")) {
            return MYSQL;
        }
        if (type.contains("postgres") || url.contains("jdbc:postgresql:") || url.contains("jdbc:h2:")) {
            return POSTGRESQL;
        }
        if (type.contains("mssql") || type.contains("sqlserver") || url.contains("jdbc:sqlserver:") || url.contains("jdbc:jtds:")) {
            return MSSQL;
        }
        return POSTGRESQL;
    }
}
