package com.example.database.entity;

import com.example.database.converter.CryptoConverter;
import com.fasterxml.jackson.annotation.JsonProperty;

import javax.persistence.*;

@Entity
@Table(name = "databases")
public class DatabaseEntity {
    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    @Column(nullable = false, unique = true)
    private String dbName; // Admin'in panelde gördüğü isim (Örn: "Mersin_Uni_Ogrenci")

    @Convert(converter = CryptoConverter.class)
    @JsonProperty(access = JsonProperty.Access.WRITE_ONLY)
    @Column(nullable = false, length = 1024)
    private String connectionUrl; // Veritabaninda AES-256-GCM ile sifreli saklanir

    @Column(nullable = false)
    private String dbType; // "mssql", "postgresql" vb.

    public DatabaseEntity() {}

    public DatabaseEntity(String dbName, String connectionUrl, String dbType) {
        this.dbName = dbName;
        this.connectionUrl = connectionUrl;
        this.dbType = dbType;
    }

    // Getter ve Setterlar
    public Long getId() { return id; }
    public String getDbName() { return dbName; }
    public void setDbName(String dbName) { this.dbName = dbName; }
    public String getConnectionUrl() { return connectionUrl; }
    public void setConnectionUrl(String connectionUrl) { this.connectionUrl = connectionUrl; }
    public String getDbType() { return dbType; }
    public void setDbType(String dbType) { this.dbType = dbType; }
}