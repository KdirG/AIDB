package com.example.core.command;

import java.util.ArrayList;
import java.util.List;
import java.util.regex.Pattern;

/**
 * Mimarideki "İstek Paketleme (Command Pattern)" katmanının ana oyuncusudur.
 * Kullanıcının ham prompt'unu ve güvenlik metadatalarını Python Worker'a taşır.
 * Sorgu UPDATE veya DELETE ise akışı kilitlemesiz DryRunDmlCommand'a yönlendirir.
 */
public class SqlQueryCommand extends BaseCommand {

    private static final Pattern DML_UPDATE_OR_DELETE_PATTERN = Pattern.compile(
            "^\\s*(?:UPDATE\\s+[\\w\\[\\]\"`\\.]+\\s+SET\\b|DELETE\\s+FROM\\b)",
            Pattern.CASE_INSENSITIVE | Pattern.DOTALL
    );

    private String rawPrompt;           // Kullanıcının TR/EN sorusu
    private String targetDbType;        // "mssql", "postgresql" vb.
    private String targetSchema;        // Hedef DB şema özeti
    private List<String> restrictedTables = new ArrayList<>(); // Yasaklı tablolar
    private String generatedSql;
    private boolean allowDdl = false;   // Güvenlik: CREATE/DROP izni
    private boolean needsTranslation = true;  // translator.py aktif mi?
    private boolean needsRefinement = true;   // refiner.py (Smart Mode) aktif mi?
    private String language = "tr";           // Arayüz dili ("tr" veya "en")
    
    // ✨ EKLEDİĞİMİZ ALANLAR: Yetki kontrolü ve Dinamik Bağlantı için ✨
    private Long dbId;                  // Frontend'den gelen veritabanı ID'si
    private String connectionUrl;       // Python'un bağlanacağı JDBC -> ODBC URL'i

    // ✨ TEMPORAL HISTORY Desteği için ✨
    private java.util.Map<String, Object> rowData; // Geçmişi çekilecek satır verisi
    private String originalSql; // Satırın çekildiği orijinal sorgu

    // ADMIN LLM MODEL SECIMI (Sunucu tarafindan enjekte edilir)
    private String llmProvider = "ollama";
    private String llmModel = "qwen2.5-coder:latest";
    private String llmBaseUrl = "";
    private String llmApiKey = "";

    // FOLLOW-UP SORGU BAGLAMI (Son turlarin kompakt ozeti: prompt, generatedSql, columns, rowCount)
    private List<java.util.Map<String, Object>> conversationHistory = new ArrayList<>();
    // -------------------------------------------------------------

    public SqlQueryCommand() {
        super();
        this.type = "QUERY";
    }

    // --- MEVCUT GETTER VE SETTERLAR (DOKUNULMADI) ---
    public String getGeneratedSql() { return generatedSql; }
    public void setGeneratedSql(String generatedSql) { this.generatedSql = generatedSql; }
    public String getRawPrompt() { return rawPrompt; }
    public void setRawPrompt(String rawPrompt) { this.rawPrompt = rawPrompt; }
    public String getTargetDbType() { return targetDbType; }
    public void setTargetDbType(String targetDbType) { this.targetDbType = targetDbType; }
    public String getTargetSchema() { return targetSchema; }
    public void setTargetSchema(String targetSchema) { this.targetSchema = targetSchema; }
    public List<String> getRestrictedTables() { return restrictedTables; }
    public void setRestrictedTables(List<String> restrictedTables) { this.restrictedTables = restrictedTables; }
    public boolean isAllowDdl() { return allowDdl; }
    public void setAllowDdl(boolean allowDdl) { this.allowDdl = allowDdl; }
    public boolean isNeedsTranslation() { return needsTranslation; }
    public void setNeedsTranslation(boolean needsTranslation) { this.needsTranslation = needsTranslation; }
    public boolean isNeedsRefinement() { return needsRefinement; }
    public void setNeedsRefinement(boolean needsRefinement) { this.needsRefinement = needsRefinement; }
    public String getLanguage() { return language; }
    public void setLanguage(String language) { this.language = language; }

    // ✨ YENİ GETTER VE SETTERLAR ✨
    public Long getDbId() { return dbId; }
    public void setDbId(Long dbId) { this.dbId = dbId; }
    public String getConnectionUrl() { return connectionUrl; }
    public void setConnectionUrl(String connectionUrl) { this.connectionUrl = connectionUrl; }
    public java.util.Map<String, Object> getRowData() { return rowData; }
    public void setRowData(java.util.Map<String, Object> rowData) { this.rowData = rowData; }
    public String getOriginalSql() { return originalSql; }
    public void setOriginalSql(String originalSql) { this.originalSql = originalSql; }
    public String getLlmProvider() { return llmProvider; }
    public void setLlmProvider(String llmProvider) { this.llmProvider = llmProvider; }
    public String getLlmModel() { return llmModel; }
    public void setLlmModel(String llmModel) { this.llmModel = llmModel; }
    public String getLlmBaseUrl() { return llmBaseUrl; }
    public void setLlmBaseUrl(String llmBaseUrl) { this.llmBaseUrl = llmBaseUrl; }
    public String getLlmApiKey() { return llmApiKey; }
    public void setLlmApiKey(String llmApiKey) { this.llmApiKey = llmApiKey; }
    public List<java.util.Map<String, Object>> getConversationHistory() { return conversationHistory; }
    public void setConversationHistory(List<java.util.Map<String, Object>> conversationHistory) {
        this.conversationHistory = (conversationHistory != null) ? conversationHistory : new ArrayList<>();
    }

    /**
     * Komut içindeki sorgunun doğrudan UPDATE veya DELETE DML ifadesi olup olmadığını kontrol eder.
     */
    public boolean isDmlMutationQuery() {
        String candidate = (generatedSql != null && !generatedSql.trim().isEmpty())
                ? generatedSql
                : rawPrompt;
        if (candidate == null || candidate.trim().isEmpty()) {
            return false;
        }
        return DML_UPDATE_OR_DELETE_PATTERN.matcher(candidate).find();
    }

    /**
     * Sorgu UPDATE veya DELETE ise akışı DryRunDmlCommand nesnesine yönlendirir;
     * aksi halde mevcut SqlQueryCommand ile devam eder.
     */
    public BaseCommand resolveExecutionCommand() {
        if (isDmlMutationQuery()) {
            return DryRunDmlCommand.fromSqlQueryCommand(this);
        }
        return this;
    }

    public DryRunDmlCommand routeToDryRunIfDml() {
        BaseCommand resolved = resolveExecutionCommand();
        return (resolved instanceof DryRunDmlCommand) ? (DryRunDmlCommand) resolved : null;
    }

    @Override
    public String toString() {
        return "SqlQueryCommand{" +
                "requestId='" + requestId + '\'' +
                ", type='" + type + '\'' +
                ", dbId=" + dbId +
                ", rawPrompt='" + rawPrompt + '\'' +
                ", role='" + userRole + '\'' +
                '}';
    }
}