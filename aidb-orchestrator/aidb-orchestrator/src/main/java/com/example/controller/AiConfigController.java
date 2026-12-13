package com.example.controller;

import com.example.database.entity.SystemAiConfig;
import com.example.database.repository.SystemAiConfigRepository;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.http.ResponseEntity;
import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.web.bind.annotation.*;

import java.time.LocalDateTime;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.stream.Collectors;

@RestController
@CrossOrigin(origins = {"http://localhost:3000", "http://localhost:3001", "tauri://localhost"})
public class AiConfigController {

    @Autowired
    private SystemAiConfigRepository aiConfigRepository;

    private SystemAiConfig ensureDefaultAndGetActive() {
        List<SystemAiConfig> all = aiConfigRepository.findAll();
        if (all.isEmpty()) {
            SystemAiConfig def = new SystemAiConfig();
            def.setProfileName("Yerel Ollama");
            def.setProvider("ollama");
            def.setModelName("qwen2.5-coder:latest");
            def.setBaseUrl("http://localhost:11434");
            def.setApiKey("");
            def.setActive(true);
            def.setUpdatedAt(LocalDateTime.now());
            return aiConfigRepository.save(def);
        }
        return all.stream().filter(SystemAiConfig::isActive).findFirst().orElseGet(() -> {
            SystemAiConfig first = all.get(0);
            first.setActive(true);
            return aiConfigRepository.save(first);
        });
    }

    private Map<String, Object> toSafeDto(SystemAiConfig cfg) {
        Map<String, Object> dto = new LinkedHashMap<>();
        dto.put("id", cfg.getId());
        dto.put("profileName", cfg.getProfileName() != null ? cfg.getProfileName() : cfg.getModelName());
        dto.put("provider", cfg.getProvider());
        dto.put("modelName", cfg.getModelName());
        dto.put("baseUrl", cfg.getBaseUrl() != null ? cfg.getBaseUrl() : "");
        dto.put("hasApiKey", cfg.getApiKey() != null && !cfg.getApiKey().trim().isEmpty());
        dto.put("active", cfg.isActive());
        dto.put("updatedAt", cfg.getUpdatedAt() != null ? cfg.getUpdatedAt().toString() : "");
        return dto;
    }

    private void deactivateAllOthers(Long keepId) {
        for (SystemAiConfig item : aiConfigRepository.findAll()) {
            boolean shouldBeActive = keepId != null && keepId.equals(item.getId());
            if (item.isActive() != shouldBeActive) {
                item.setActive(shouldBeActive);
                aiConfigRepository.save(item);
            }
        }
    }

    @GetMapping("/api/v1/ai-config")
    public ResponseEntity<?> getActiveAiConfig() {
        return ResponseEntity.ok(toSafeDto(ensureDefaultAndGetActive()));
    }

    @GetMapping("/api/admin/ai-configs")
    @PreAuthorize("hasRole('ADMIN')")
    public ResponseEntity<?> listAiConfigs() {
        ensureDefaultAndGetActive();
        List<Map<String, Object>> list = aiConfigRepository.findAll().stream()
                .map(this::toSafeDto)
                .collect(Collectors.toList());
        return ResponseEntity.ok(list);
    }

    @PostMapping("/api/admin/ai-configs")
    @PreAuthorize("hasRole('ADMIN')")
    public ResponseEntity<?> createAiConfig(@RequestBody Map<String, Object> payload) {
        String provider = String.valueOf(payload.getOrDefault("provider", "ollama")).trim().toLowerCase();
        String modelName = String.valueOf(payload.getOrDefault("modelName", "")).trim();
        String profileName = String.valueOf(payload.getOrDefault("profileName", "")).trim();
        String baseUrl = String.valueOf(payload.getOrDefault("baseUrl", "")).trim();
        String apiKey = payload.get("apiKey") != null ? String.valueOf(payload.get("apiKey")).trim() : "";
        boolean activate = !Boolean.FALSE.equals(payload.get("activate"));

        if (modelName.isEmpty()) {
            return ResponseEntity.badRequest().body(Map.of("error", "Model adı boş olamaz."));
        }
        if (!apiKey.isEmpty() && !apiKey.chars().allMatch(c -> c >= 32 && c < 127)) {
            return ResponseEntity.badRequest().body(Map.of("error", "API anahtarı yalnızca ASCII karakterler içermelidir."));
        }

        SystemAiConfig cfg = new SystemAiConfig();
        cfg.setProfileName(profileName.isEmpty() ? (provider.toUpperCase() + " - " + modelName) : profileName);
        cfg.setProvider(provider);
        cfg.setModelName(modelName);
        cfg.setBaseUrl(baseUrl);
        cfg.setApiKey("ollama".equals(provider) ? "" : apiKey);
        cfg.setActive(activate);
        cfg.setUpdatedAt(LocalDateTime.now());

        SystemAiConfig saved = aiConfigRepository.save(cfg);
        if (activate) {
            deactivateAllOthers(saved.getId());
        }
        return ResponseEntity.ok(toSafeDto(saved));
    }

    @PostMapping("/api/admin/ai-configs/{id}/activate")
    @PreAuthorize("hasRole('ADMIN')")
    public ResponseEntity<?> activateAiConfig(@PathVariable Long id) {
        SystemAiConfig target = aiConfigRepository.findById(id)
                .orElseThrow(() -> new RuntimeException("Model profili bulunamadı."));
        deactivateAllOthers(target.getId());
        target.setActive(true);
        target.setUpdatedAt(LocalDateTime.now());
        aiConfigRepository.save(target);
        return ResponseEntity.ok(toSafeDto(target));
    }

    @DeleteMapping("/api/admin/ai-configs/{id}")
    @PreAuthorize("hasRole('ADMIN')")
    public ResponseEntity<?> deleteAiConfig(@PathVariable Long id) {
        SystemAiConfig target = aiConfigRepository.findById(id)
                .orElseThrow(() -> new RuntimeException("Model profili bulunamadı."));
        boolean wasActive = target.isActive();
        aiConfigRepository.delete(target);
        if (wasActive) {
            ensureDefaultAndGetActive();
        }
        return ResponseEntity.ok(Map.of("status", "DELETED", "id", id));
    }

    @PutMapping("/api/admin/ai-config")
    @PreAuthorize("hasRole('ADMIN')")
    public ResponseEntity<?> updateAiConfig(@RequestBody Map<String, String> payload) {
        SystemAiConfig cfg = ensureDefaultAndGetActive();

        String provider = payload.getOrDefault("provider", "ollama").trim().toLowerCase();
        String modelName = payload.getOrDefault("modelName", "qwen2.5-coder:latest").trim();
        String baseUrl = payload.getOrDefault("baseUrl", "").trim();
        String apiKey = payload.get("apiKey");

        if (modelName.isEmpty()) {
            return ResponseEntity.badRequest().body(Map.of("error", "Model adı boş olamaz."));
        }

        cfg.setProvider(provider);
        cfg.setModelName(modelName);
        cfg.setBaseUrl(baseUrl);
        if (apiKey != null && !apiKey.trim().isEmpty()) {
            String trimmedKey = apiKey.trim();
            if (!trimmedKey.chars().allMatch(c -> c >= 32 && c < 127)) {
                return ResponseEntity.badRequest().body(Map.of("error", "API anahtarı yalnızca ASCII karakterler içermelidir."));
            }
            cfg.setApiKey(trimmedKey);
        } else if ("ollama".equals(provider)) {
            cfg.setApiKey("");
        }
        cfg.setActive(true);
        cfg.setUpdatedAt(LocalDateTime.now());

        aiConfigRepository.save(cfg);
        return ResponseEntity.ok(toSafeDto(cfg));
    }
}
