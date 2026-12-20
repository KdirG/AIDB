package com.example.database.entity;

import com.example.database.converter.CryptoConverter;
import com.fasterxml.jackson.annotation.JsonIgnore;

import javax.persistence.*;
import java.time.LocalDateTime;

@Entity
@Table(name = "dml_audit_logs")
public class DmlAuditLog {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    @Column(nullable = false, length = 64)
    private String dryRunToken;

    @Column(nullable = false, length = 16)
    private String operationType; // UPDATE veya DELETE

    @Column(nullable = false, length = 255)
    private String tableName;

    @Column(length = 2000)
    private String whereClause;

    @Lob
    @Column(nullable = false)
    private String executedSql;

    @Column(nullable = false, length = 32)
    private String dbType;

    @Convert(converter = CryptoConverter.class)
    @JsonIgnore
    @Column(nullable = false, length = 1024)
    private String connectionUrl;

    @Column(nullable = false)
    private int affectedRowCount;

    @Lob
    @Column(nullable = false)
    private String beforeDataJson;

    @Column(length = 128)
    private String executedBy;

    @Column(nullable = false)
    private LocalDateTime executedAt = LocalDateTime.now();

    @Column(nullable = false)
    private boolean undone = false;

    private LocalDateTime undoneAt;

    public DmlAuditLog() {}

    public Long getId() { return id; }
    public void setId(Long id) { this.id = id; }

    public String getDryRunToken() { return dryRunToken; }
    public void setDryRunToken(String dryRunToken) { this.dryRunToken = dryRunToken; }

    public String getOperationType() { return operationType; }
    public void setOperationType(String operationType) { this.operationType = operationType; }

    public String getTableName() { return tableName; }
    public void setTableName(String tableName) { this.tableName = tableName; }

    public String getWhereClause() { return whereClause; }
    public void setWhereClause(String whereClause) { this.whereClause = whereClause; }

    public String getExecutedSql() { return executedSql; }
    public void setExecutedSql(String executedSql) { this.executedSql = executedSql; }

    public String getDbType() { return dbType; }
    public void setDbType(String dbType) { this.dbType = dbType; }

    public String getConnectionUrl() { return connectionUrl; }
    public void setConnectionUrl(String connectionUrl) { this.connectionUrl = connectionUrl; }

    public int getAffectedRowCount() { return affectedRowCount; }
    public void setAffectedRowCount(int affectedRowCount) { this.affectedRowCount = affectedRowCount; }

    public String getBeforeDataJson() { return beforeDataJson; }
    public void setBeforeDataJson(String beforeDataJson) { this.beforeDataJson = beforeDataJson; }

    public String getExecutedBy() { return executedBy; }
    public void setExecutedBy(String executedBy) { this.executedBy = executedBy; }

    public LocalDateTime getExecutedAt() { return executedAt; }
    public void setExecutedAt(LocalDateTime executedAt) { this.executedAt = executedAt; }

    public boolean isUndone() { return undone; }
    public void setUndone(boolean undone) { this.undone = undone; }

    public LocalDateTime getUndoneAt() { return undoneAt; }
    public void setUndoneAt(LocalDateTime undoneAt) { this.undoneAt = undoneAt; }
}
