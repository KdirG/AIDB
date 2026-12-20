package com.example.core.command;

/**
 * Kilitlemesiz (non-locking) DML Dry-Run komutu.
 * UPDATE ve DELETE sorgularında önizleme + diff üretimi ve dryRunToken oluşturulması için kullanılır.
 */
public class DryRunDmlCommand extends BaseCommand {

    private String sql;
    private Long dbId;
    private String targetDbType;
    private String connectionUrl;
    private int previewLimit = 50;
    private String rawPrompt;
    private String language = "tr";
    private String dryRunToken;

    public DryRunDmlCommand() {
        super();
        this.type = "DRY_RUN_DML";
    }

    public static DryRunDmlCommand fromSqlQueryCommand(SqlQueryCommand source) {
        DryRunDmlCommand cmd = new DryRunDmlCommand();
        cmd.setRequestId(source.getRequestId());
        cmd.setUserId(source.getUserId());
        cmd.setUserRole(source.getUserRole());
        cmd.setDbId(source.getDbId());
        cmd.setTargetDbType(source.getTargetDbType());
        cmd.setConnectionUrl(source.getConnectionUrl());
        cmd.setRawPrompt(source.getRawPrompt());
        cmd.setLanguage(source.getLanguage());
        String candidateSql = (source.getGeneratedSql() != null && !source.getGeneratedSql().trim().isEmpty())
                ? source.getGeneratedSql().trim()
                : (source.getRawPrompt() != null ? source.getRawPrompt().trim() : "");
        cmd.setSql(candidateSql);
        return cmd;
    }

    public String getSql() { return sql; }
    public void setSql(String sql) { this.sql = sql; }

    public Long getDbId() { return dbId; }
    public void setDbId(Long dbId) { this.dbId = dbId; }

    public String getTargetDbType() { return targetDbType; }
    public void setTargetDbType(String targetDbType) { this.targetDbType = targetDbType; }

    public String getConnectionUrl() { return connectionUrl; }
    public void setConnectionUrl(String connectionUrl) { this.connectionUrl = connectionUrl; }

    public int getPreviewLimit() { return previewLimit; }
    public void setPreviewLimit(int previewLimit) { this.previewLimit = previewLimit > 0 ? previewLimit : 50; }

    public String getRawPrompt() { return rawPrompt; }
    public void setRawPrompt(String rawPrompt) { this.rawPrompt = rawPrompt; }

    public String getLanguage() { return language; }
    public void setLanguage(String language) { this.language = language; }

    public String getDryRunToken() { return dryRunToken; }
    public void setDryRunToken(String dryRunToken) { this.dryRunToken = dryRunToken; }
}
