package com.example.database.entity;

import javax.persistence.*;
import java.time.LocalDateTime;

@Entity
@Table(name = "scheduled_reports")
public class ScheduledReport {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    @Column(nullable = false, length = 160)
    private String name;

    @Column(nullable = false, length = 100)
    private String ownerUsername;

    @Column(nullable = false)
    private Long dbId;

    @Column(length = 120)
    private String dbName;

    @Column(nullable = false, length = 4000)
    private String sqlQuery;

    @Column(nullable = false, length = 80)
    private String cronExpression;

    @Column(nullable = false, length = 20)
    private String deliveryType = "EMAIL"; // EMAIL, WEBHOOK, BOTH

    @Column(length = 255)
    private String recipientEmail;

    @Column(length = 500)
    private String webhookUrl;

    @Column(nullable = false, length = 16)
    private String exportFormat = "XLSX"; // XLSX, CSV, JSON

    @Column(nullable = false)
    private boolean enabled = true;

    private LocalDateTime nextRunAt;
    private LocalDateTime lastRunAt;

    @Column(length = 64)
    private String lastStatus;

    private Integer lastRowCount;

    @Column(length = 255)
    private String lastOutputFile;

    @Column(length = 1000)
    private String lastError;

    @Column(nullable = false)
    private LocalDateTime createdAt = LocalDateTime.now();

    public ScheduledReport() {}

    public Long getId() { return id; }
    public void setId(Long id) { this.id = id; }
    public String getName() { return name; }
    public void setName(String name) { this.name = name; }
    public String getOwnerUsername() { return ownerUsername; }
    public void setOwnerUsername(String ownerUsername) { this.ownerUsername = ownerUsername; }
    public Long getDbId() { return dbId; }
    public void setDbId(Long dbId) { this.dbId = dbId; }
    public String getDbName() { return dbName; }
    public void setDbName(String dbName) { this.dbName = dbName; }
    public String getSqlQuery() { return sqlQuery; }
    public void setSqlQuery(String sqlQuery) { this.sqlQuery = sqlQuery; }
    public String getCronExpression() { return cronExpression; }
    public void setCronExpression(String cronExpression) { this.cronExpression = cronExpression; }
    public String getDeliveryType() { return deliveryType; }
    public void setDeliveryType(String deliveryType) { this.deliveryType = deliveryType; }
    public String getRecipientEmail() { return recipientEmail; }
    public void setRecipientEmail(String recipientEmail) { this.recipientEmail = recipientEmail; }
    public String getWebhookUrl() { return webhookUrl; }
    public void setWebhookUrl(String webhookUrl) { this.webhookUrl = webhookUrl; }
    public String getExportFormat() { return exportFormat; }
    public void setExportFormat(String exportFormat) { this.exportFormat = exportFormat; }
    public boolean isEnabled() { return enabled; }
    public void setEnabled(boolean enabled) { this.enabled = enabled; }
    public LocalDateTime getNextRunAt() { return nextRunAt; }
    public void setNextRunAt(LocalDateTime nextRunAt) { this.nextRunAt = nextRunAt; }
    public LocalDateTime getLastRunAt() { return lastRunAt; }
    public void setLastRunAt(LocalDateTime lastRunAt) { this.lastRunAt = lastRunAt; }
    public String getLastStatus() { return lastStatus; }
    public void setLastStatus(String lastStatus) { this.lastStatus = lastStatus; }
    public Integer getLastRowCount() { return lastRowCount; }
    public void setLastRowCount(Integer lastRowCount) { this.lastRowCount = lastRowCount; }
    public String getLastOutputFile() { return lastOutputFile; }
    public void setLastOutputFile(String lastOutputFile) { this.lastOutputFile = lastOutputFile; }
    public String getLastError() { return lastError; }
    public void setLastError(String lastError) { this.lastError = lastError; }
    public LocalDateTime getCreatedAt() { return createdAt; }
    public void setCreatedAt(LocalDateTime createdAt) { this.createdAt = createdAt; }
}
