package com.example.controller;

import com.example.database.entity.ScheduledReport;
import com.example.database.entity.User;
import com.example.database.repository.ScheduledReportRepository;
import com.example.database.repository.UserRepository;
import com.example.service.ReportDeliveryService;
import com.example.service.ScheduledReportService;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.web.bind.annotation.*;

import java.time.LocalDateTime;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

@RestController
@RequestMapping("/api/reports/schedules")
public class ScheduledReportController {

    @Autowired
    private ScheduledReportRepository scheduleRepository;

    @Autowired
    private ScheduledReportService scheduleService;

    @Autowired
    private ReportDeliveryService deliveryService;

    @Autowired
    private UserRepository userRepository;

    private String currentUsername() {
        return SecurityContextHolder.getContext().getAuthentication().getName();
    }

    private boolean isCurrentAdmin() {
        return SecurityContextHolder.getContext().getAuthentication().getAuthorities().stream()
                .anyMatch(a -> a.getAuthority().toUpperCase().contains("ADMIN"));
    }

    private boolean canAccessDb(User user, boolean isAdmin, Long dbId) {
        if (isAdmin) return true;
        if (dbId == null) return false;
        return user.getAllowedDatabases().stream().anyMatch(d -> d.getId().equals(dbId));
    }

    @GetMapping
    public ResponseEntity<?> listSchedules() {
        String username = currentUsername();
        boolean isAdmin = isCurrentAdmin();
        List<ScheduledReport> items = isAdmin
                ? scheduleRepository.findAllByOrderByCreatedAtDesc()
                : scheduleRepository.findByOwnerUsernameOrderByCreatedAtDesc(username);
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("schedules", items);
        body.put("smtpConfigured", deliveryService.isSmtpConfigured());
        return ResponseEntity.ok(body);
    }

    @PostMapping
    public ResponseEntity<?> createSchedule(@RequestBody Map<String, Object> payload) {
        String username = currentUsername();
        boolean isAdmin = isCurrentAdmin();
        User user = userRepository.findByUsername(username)
                .orElseThrow(() -> new RuntimeException("User not found."));

        Long dbId = payload.get("dbId") instanceof Number ? ((Number) payload.get("dbId")).longValue() : null;
        if (dbId == null) {
            return ResponseEntity.badRequest().body(Map.of("error", "dbId is required."));
        }
        if (!canAccessDb(user, isAdmin, dbId)) {
            return ResponseEntity.status(HttpStatus.FORBIDDEN)
                    .body(Map.of("error", "Access denied for the selected database."));
        }

        try {
            ScheduledReport created = scheduleService.createSchedule(
                    username,
                    asString(payload.get("name")),
                    dbId,
                    asString(payload.get("sqlQuery")),
                    asString(payload.get("cronExpression")),
                    asString(payload.get("deliveryType")),
                    asString(payload.get("recipientEmail")),
                    asString(payload.get("webhookUrl")),
                    asString(payload.get("exportFormat"))
            );
            return ResponseEntity.ok(created);
        } catch (SecurityException se) {
            return ResponseEntity.status(HttpStatus.FORBIDDEN).body(Map.of("error", se.getMessage()));
        } catch (IllegalArgumentException iae) {
            return ResponseEntity.badRequest().body(Map.of("error", iae.getMessage()));
        }
    }

    @PutMapping("/{id}/toggle")
    public ResponseEntity<?> toggleSchedule(@PathVariable Long id) {
        String username = currentUsername();
        boolean isAdmin = isCurrentAdmin();
        ScheduledReport report = scheduleRepository.findById(id).orElse(null);
        if (report == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND).body(Map.of("error", "Schedule not found."));
        }
        if (!isAdmin && !username.equals(report.getOwnerUsername())) {
            return ResponseEntity.status(HttpStatus.FORBIDDEN).body(Map.of("error", "Permission denied."));
        }
        report.setEnabled(!report.isEnabled());
        if (report.isEnabled()) {
            report.setNextRunAt(scheduleService.computeNextRun(report.getCronExpression(), LocalDateTime.now()));
        }
        return ResponseEntity.ok(scheduleRepository.save(report));
    }

    @PostMapping("/{id}/run-now")
    public ResponseEntity<?> runNow(@PathVariable Long id) {
        String username = currentUsername();
        boolean isAdmin = isCurrentAdmin();
        ScheduledReport report = scheduleRepository.findById(id).orElse(null);
        if (report == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND).body(Map.of("error", "Schedule not found."));
        }
        if (!isAdmin && !username.equals(report.getOwnerUsername())) {
            return ResponseEntity.status(HttpStatus.FORBIDDEN).body(Map.of("error", "Permission denied."));
        }
        Map<String, Object> execResult = scheduleService.executeReport(report);
        return ResponseEntity.ok(execResult);
    }

    @DeleteMapping("/{id}")
    public ResponseEntity<?> deleteSchedule(@PathVariable Long id) {
        String username = currentUsername();
        boolean isAdmin = isCurrentAdmin();
        ScheduledReport report = scheduleRepository.findById(id).orElse(null);
        if (report == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND).body(Map.of("error", "Schedule not found."));
        }
        if (!isAdmin && !username.equals(report.getOwnerUsername())) {
            return ResponseEntity.status(HttpStatus.FORBIDDEN).body(Map.of("error", "Permission denied."));
        }
        scheduleRepository.delete(report);
        return ResponseEntity.ok(Map.of("deleted", true, "id", id));
    }

    /**
     * Human-in-the-Loop (HITL) Email Approval confirmation endpoint.
     * Enforces fail-closed ROLE_ADMIN check, sandboxed attachment path validation, and optional PII masking.
     */
    @PostMapping("/email/confirm-send")
    public ResponseEntity<?> confirmAndSendEmail(@RequestBody Map<String, Object> payload) {
        if (!isCurrentAdmin()) {
            return ResponseEntity.status(HttpStatus.FORBIDDEN)
                    .body(Map.of("error", "Permission denied: external email delivery requires ADMIN role."));
        }
        String recipient = asString(payload.get("recipient"));
        String subject = asString(payload.get("subject"));
        String body = asString(payload.get("body"));
        String attachmentName = asString(payload.get("attachmentName"));
        boolean maskPii = !Boolean.FALSE.equals(payload.get("maskPii"));

        if (recipient == null || !recipient.trim().contains("@")) {
            return ResponseEntity.badRequest().body(Map.of("error", "Valid recipient email is required."));
        }
        if (subject == null || subject.trim().isEmpty()) {
            subject = "AIDB Report";
        }
        String finalBody = maskPii ? deliveryService.maskSensitiveText(body != null ? body : "") : (body != null ? body : "");

        byte[] attBytes = null;
        String mimeType = "application/octet-stream";
        String cleanAttName = null;
        if (attachmentName != null && !attachmentName.trim().isEmpty()) {
            cleanAttName = attachmentName.trim();
            if (cleanAttName.contains("..") || cleanAttName.contains("/") || cleanAttName.contains("\\")) {
                return ResponseEntity.status(HttpStatus.FORBIDDEN).body(Map.of("error", "Invalid attachment filename."));
            }
            try {
                java.nio.file.Path docsDir = resolveSharedDocsPath();
                java.nio.file.Path attPath = docsDir.resolve(cleanAttName).normalize();
                if (!attPath.startsWith(docsDir) || !java.nio.file.Files.isRegularFile(attPath)) {
                    return ResponseEntity.status(HttpStatus.NOT_FOUND).body(Map.of("error", "Attachment file not found: " + cleanAttName));
                }
                attBytes = java.nio.file.Files.readAllBytes(attPath);
                String lower = cleanAttName.toLowerCase();
                if (lower.endsWith(".xlsx")) mimeType = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
                else if (lower.endsWith(".csv")) mimeType = "text/csv";
                else if (lower.endsWith(".json")) mimeType = "application/json";
            } catch (Exception e) {
                return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR).body(Map.of("error", "Failed to read attachment: " + e.getMessage()));
            }
        }

        try {
            String status = deliveryService.sendSmtpEmail(recipient.trim(), subject.trim(), finalBody, cleanAttName, attBytes, mimeType);
            Map<String, Object> resp = new LinkedHashMap<>();
            resp.put("status", status);
            resp.put("recipient", recipient.trim());
            resp.put("attachmentName", cleanAttName);
            resp.put("piiMasked", maskPii);
            return ResponseEntity.ok(resp);
        } catch (Exception ex) {
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(Map.of("error", "SMTP delivery failed: " + ex.getMessage()));
        }
    }

    private java.nio.file.Path resolveSharedDocsPath() {
        String envDir = System.getenv("AIDB_SHARED_DOCS_DIR");
        if (envDir != null && !envDir.trim().isEmpty()) {
            return java.nio.file.Paths.get(envDir.trim()).toAbsolutePath().normalize();
        }
        java.nio.file.Path cwd = java.nio.file.Paths.get("").toAbsolutePath().normalize();
        java.nio.file.Path c1 = cwd.resolve("shared-docs");
        if (java.nio.file.Files.exists(c1)) return c1;
        java.nio.file.Path p1 = cwd.getParent();
        if (p1 != null && java.nio.file.Files.exists(p1.resolve("shared-docs"))) return p1.resolve("shared-docs");
        if (p1 != null && p1.getParent() != null && java.nio.file.Files.exists(p1.getParent().resolve("shared-docs"))) {
            return p1.getParent().resolve("shared-docs");
        }
        return c1;
    }

    private static String asString(Object o) {
        return o == null ? null : String.valueOf(o);
    }
}
