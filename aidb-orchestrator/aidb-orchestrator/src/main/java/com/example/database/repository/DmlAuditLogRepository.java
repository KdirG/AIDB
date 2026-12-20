package com.example.database.repository;

import com.example.database.entity.DmlAuditLog;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.stereotype.Repository;

import java.util.List;
import java.util.Optional;

@Repository
public interface DmlAuditLogRepository extends JpaRepository<DmlAuditLog, Long> {
    Optional<DmlAuditLog> findByDryRunToken(String dryRunToken);
    List<DmlAuditLog> findAllByOrderByExecutedAtDesc();
    List<DmlAuditLog> findByTableNameIgnoreCaseOrderByExecutedAtDesc(String tableName);
}
