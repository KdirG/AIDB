package com.example.database.repository;

import com.example.database.entity.SystemAiConfig;
import org.springframework.data.jpa.repository.JpaRepository;

import java.util.Optional;

public interface SystemAiConfigRepository extends JpaRepository<SystemAiConfig, Long> {
    Optional<SystemAiConfig> findFirstByActiveTrue();
}
