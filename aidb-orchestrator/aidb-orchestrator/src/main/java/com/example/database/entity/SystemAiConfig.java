package com.example.database.entity;

import com.example.database.converter.CryptoConverter;

import javax.persistence.*;
import java.time.LocalDateTime;

@Entity
@Table(name = "ai_model_profiles")
public class SystemAiConfig {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    @Column(nullable = false, length = 128)
    private String profileName = "Yerel Ollama";

    @Column(nullable = false, length = 32)
    private String provider = "ollama";

    @Column(nullable = false, length = 128)
    private String modelName = "qwen2.5-coder:latest";

    @Column(length = 512)
    private String baseUrl = "http://localhost:11434";

    @Convert(converter = CryptoConverter.class)
    @Column(length = 1024)
    private String apiKey = "";

    @Column(nullable = false)
    private boolean active = false;

    private LocalDateTime updatedAt = LocalDateTime.now();

    public Long getId() { return id; }
    public void setId(Long id) { this.id = id; }

    public String getProfileName() { return profileName; }
    public void setProfileName(String profileName) { this.profileName = profileName; }

    public String getProvider() { return provider; }
    public void setProvider(String provider) { this.provider = provider; }

    public String getModelName() { return modelName; }
    public void setModelName(String modelName) { this.modelName = modelName; }

    public String getBaseUrl() { return baseUrl; }
    public void setBaseUrl(String baseUrl) { this.baseUrl = baseUrl; }

    public String getApiKey() { return apiKey; }
    public void setApiKey(String apiKey) { this.apiKey = apiKey; }

    public boolean isActive() { return active; }
    public void setActive(boolean active) { this.active = active; }

    public LocalDateTime getUpdatedAt() { return updatedAt; }
    public void setUpdatedAt(LocalDateTime updatedAt) { this.updatedAt = updatedAt; }
}
