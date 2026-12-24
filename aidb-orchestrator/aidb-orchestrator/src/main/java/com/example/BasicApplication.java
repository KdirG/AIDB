package com.example;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.context.annotation.Bean;
import org.springframework.scheduling.annotation.EnableScheduling;
import org.springframework.web.servlet.config.annotation.CorsRegistry;
import org.springframework.web.servlet.config.annotation.WebMvcConfigurer;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.Arrays;
import java.util.List;

/**
 * AIDB Orchestrator Entry Point and Centralized CORS Configuration.
 */
@SpringBootApplication
@EnableScheduling
public class BasicApplication {

    @Value("${aidb.security.allowed-origins:http://localhost:3000,http://localhost:3001,tauri://localhost}")
    private String allowedOrigins;

    public static void main(String[] args) {
        loadLocalEnvIfPresent();
        SpringApplication.run(BasicApplication.class, args);
    }

    /**
     * Loads local gitignored .env.local secrets as fallback system properties
     * when launched directly from IDE/Maven without start-aidb.ps1.
     * Existing OS environment variables and JVM -D properties always take precedence.
     */
    private static void loadLocalEnvIfPresent() {
        Path dir = Paths.get("").toAbsolutePath();
        for (int depth = 0; depth < 4 && dir != null; depth++) {
            Path envFile = dir.resolve(".env.local");
            if (Files.isRegularFile(envFile)) {
                try {
                    List<String> lines = Files.readAllLines(envFile, StandardCharsets.UTF_8);
                    for (String raw : lines) {
                        String line = raw.trim();
                        if (line.isEmpty() || line.startsWith("#") || !line.contains("=")) {
                            continue;
                        }
                        int idx = line.indexOf('=');
                        String key = line.substring(0, idx).trim();
                        String val = line.substring(idx + 1).trim();
                        if ((val.startsWith("\"") && val.endsWith("\"")) || (val.startsWith("'") && val.endsWith("'"))) {
                            val = val.substring(1, val.length() - 1);
                        }
                        if (!key.isEmpty() && System.getenv(key) == null && System.getProperty(key) == null) {
                            System.setProperty(key, val);
                        }
                    }
                } catch (IOException ignored) {
                }
                break;
            }
            dir = dir.getParent();
        }
    }

    @Bean
    public WebMvcConfigurer corsConfigurer() {
        String[] origins = Arrays.stream(allowedOrigins.split(","))
                .map(String::trim)
                .filter(s -> !s.isEmpty())
                .toArray(String[]::new);

        return new WebMvcConfigurer() {
            @Override
            public void addCorsMappings(CorsRegistry registry) {
                registry.addMapping("/**")
                        .allowedOrigins(origins)
                        .allowedMethods("GET", "POST", "PUT", "DELETE", "OPTIONS")
                        .allowedHeaders("*")
                        .allowCredentials(true);
            }
        };
    }
}
