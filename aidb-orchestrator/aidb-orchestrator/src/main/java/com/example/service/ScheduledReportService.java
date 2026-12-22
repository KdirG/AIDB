package com.example.service;

import com.example.database.entity.DatabaseEntity;
import com.example.database.entity.ScheduledReport;
import com.example.database.repository.DatabaseRepository;
import com.example.database.repository.ScheduledReportRepository;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.scheduling.support.CronSequenceGenerator;
import org.springframework.stereotype.Service;

import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.sql.*;
import java.time.LocalDateTime;
import java.time.ZoneId;
import java.time.format.DateTimeFormatter;
import java.util.*;
import java.util.Date;
import java.util.regex.Pattern;

/**
 * Deterministic Spring Boot @Scheduled report runner.
 * Runs saved read-only SELECT queries on cron schedules without LLM token overhead,
 * exports to XLSX/CSV/JSON in shared-docs, and delivers via SMTP email and/or Webhook.
 */
@Service
public class ScheduledReportService {

    private static final Pattern READ_ONLY_START = Pattern.compile("^\\s*(SELECT|WITH)\\b", Pattern.CASE_INSENSITIVE);
    private static final Pattern FORBIDDEN_MUTATION = Pattern.compile(
            "\\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|MERGE|CREATE|GRANT|REVOKE|EXEC|EXECUTE)\\b",
            Pattern.CASE_INSENSITIVE
    );

    @Autowired
    private ScheduledReportRepository scheduleRepository;

    @Autowired
    private DatabaseRepository databaseRepository;

    @Autowired
    private ReportDeliveryService deliveryService;

    @Value("${aidb.shared-docs.dir:}")
    private String configuredSharedDocsDir;

    public void validateReadOnlySql(String sql) {
        if (sql == null || sql.trim().isEmpty()) {
            throw new IllegalArgumentException("SQL query cannot be empty.");
        }
        String trimmed = sql.trim();
        if (trimmed.endsWith(";")) {
            trimmed = trimmed.substring(0, trimmed.length() - 1).trim();
        }
        if (trimmed.contains(";")) {
            throw new SecurityException("Multi-statement SQL is not allowed in scheduled reports.");
        }
        if (!READ_ONLY_START.matcher(trimmed).find()) {
            throw new SecurityException("Only read-only SELECT/WITH queries can be scheduled.");
        }
        if (FORBIDDEN_MUTATION.matcher(trimmed).find()) {
            throw new SecurityException("Mutation or DDL keywords are not allowed in scheduled reports.");
        }
    }

    public LocalDateTime computeNextRun(String cronExpression, LocalDateTime fromTime) {
        if (cronExpression == null || !CronSequenceGenerator.isValidExpression(cronExpression.trim())) {
            throw new IllegalArgumentException(
                    "Invalid Spring 6-field cron expression (sec min hour day month weekday), e.g. '0 0 9 * * MON'."
            );
        }
        CronSequenceGenerator generator = new CronSequenceGenerator(cronExpression.trim());
        Date base = Date.from(fromTime.atZone(ZoneId.systemDefault()).toInstant());
        Date next = generator.next(base);
        return LocalDateTime.ofInstant(next.toInstant(), ZoneId.systemDefault());
    }

    public ScheduledReport createSchedule(
            String ownerUsername,
            String name,
            Long dbId,
            String sqlQuery,
            String cronExpression,
            String deliveryType,
            String recipientEmail,
            String webhookUrl,
            String exportFormat
    ) {
        validateReadOnlySql(sqlQuery);
        String cleanName = (name == null || name.trim().isEmpty()) ? "Scheduled Report" : name.trim();
        String cleanCron = (cronExpression == null || cronExpression.trim().isEmpty())
                ? "0 0 9 * * MON"
                : cronExpression.trim();
        LocalDateTime nextRun = computeNextRun(cleanCron, LocalDateTime.now());

        String cleanDelivery = (deliveryType == null || deliveryType.trim().isEmpty())
                ? "EMAIL"
                : deliveryType.trim().toUpperCase(Locale.ROOT);
        if (!Arrays.asList("EMAIL", "WEBHOOK", "BOTH").contains(cleanDelivery)) {
            throw new IllegalArgumentException("deliveryType must be EMAIL, WEBHOOK, or BOTH.");
        }
        if (("EMAIL".equals(cleanDelivery) || "BOTH".equals(cleanDelivery))
                && (recipientEmail == null || !recipientEmail.contains("@"))) {
            throw new IllegalArgumentException("A valid recipientEmail is required for EMAIL delivery.");
        }
        if (("WEBHOOK".equals(cleanDelivery) || "BOTH".equals(cleanDelivery))
                && (webhookUrl == null || (!webhookUrl.trim().startsWith("http://") && !webhookUrl.trim().startsWith("https://")))) {
            throw new IllegalArgumentException("A valid http(s) webhookUrl is required for WEBHOOK delivery.");
        }

        String cleanFormat = (exportFormat == null || exportFormat.trim().isEmpty())
                ? "XLSX"
                : exportFormat.trim().toUpperCase(Locale.ROOT);
        if (!Arrays.asList("XLSX", "CSV", "JSON").contains(cleanFormat)) {
            cleanFormat = "XLSX";
        }

        DatabaseEntity db = databaseRepository.findById(dbId)
                .orElseThrow(() -> new IllegalArgumentException("Target database not found: " + dbId));

        ScheduledReport report = new ScheduledReport();
        report.setName(cleanName);
        report.setOwnerUsername(ownerUsername);
        report.setDbId(db.getId());
        report.setDbName(db.getDbName());
        report.setSqlQuery(sqlQuery.trim());
        report.setCronExpression(cleanCron);
        report.setDeliveryType(cleanDelivery);
        report.setRecipientEmail(recipientEmail != null ? recipientEmail.trim() : null);
        report.setWebhookUrl(webhookUrl != null ? webhookUrl.trim() : null);
        report.setExportFormat(cleanFormat);
        report.setEnabled(true);
        report.setNextRunAt(nextRun);
        report.setLastStatus("SCHEDULED");
        return scheduleRepository.save(report);
    }

    @Scheduled(fixedDelayString = "${aidb.scheduler.poll-ms:60000}", initialDelayString = "${aidb.scheduler.initial-delay-ms:30000}")
    public void pollAndExecuteDueReports() {
        List<ScheduledReport> active = scheduleRepository.findByEnabledTrue();
        LocalDateTime now = LocalDateTime.now();
        for (ScheduledReport report : active) {
            if (report.getNextRunAt() == null || !report.getNextRunAt().isAfter(now)) {
                try {
                    executeReport(report);
                } catch (Exception ex) {
                    System.err.println("[ScheduledReport] Failed report id=" + report.getId() + ": " + ex.getMessage());
                }
            }
        }
    }

    public Map<String, Object> executeReport(ScheduledReport report) {
        LocalDateTime runTime = LocalDateTime.now();
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("scheduleId", report.getId());
        result.put("name", report.getName());

        try {
            validateReadOnlySql(report.getSqlQuery());
            DatabaseEntity db = databaseRepository.findById(report.getDbId())
                    .orElseThrow(() -> new IllegalStateException("Target database no longer exists: " + report.getDbId()));

            List<String> columns = new ArrayList<>();
            List<Map<String, Object>> rows = new ArrayList<>();

            String cleanSql = report.getSqlQuery().trim();
            if (cleanSql.endsWith(";")) {
                cleanSql = cleanSql.substring(0, cleanSql.length() - 1).trim();
            }

            try (Connection conn = DriverManager.getConnection(db.getConnectionUrl());
                 Statement stmt = conn.createStatement()) {
                try { conn.setReadOnly(true); } catch (Exception ignored) {}
                stmt.setMaxRows(5000);
                try (ResultSet rs = stmt.executeQuery(cleanSql)) {
                    ResultSetMetaData meta = rs.getMetaData();
                    int colCount = meta.getColumnCount();
                    for (int i = 1; i <= colCount; i++) {
                        String label = meta.getColumnLabel(i);
                        columns.add((label != null && !label.isEmpty()) ? label : meta.getColumnName(i));
                    }
                    while (rs.next()) {
                        Map<String, Object> row = new LinkedHashMap<>();
                        for (int i = 1; i <= colCount; i++) {
                            row.put(columns.get(i - 1), rs.getObject(i));
                        }
                        rows.add(row);
                    }
                }
            }

            String format = report.getExportFormat() != null ? report.getExportFormat().toUpperCase(Locale.ROOT) : "XLSX";
            String ext;
            String mimeType;
            byte[] fileBytes;
            if ("CSV".equals(format)) {
                ext = ".csv";
                mimeType = "text/csv";
                fileBytes = deliveryService.exportCsv(columns, rows);
            } else if ("JSON".equals(format)) {
                ext = ".json";
                mimeType = "application/json";
                fileBytes = deliveryService.exportJson(rows);
            } else {
                ext = ".xlsx";
                mimeType = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
                fileBytes = deliveryService.exportXlsx(report.getName(), columns, rows);
            }

            String slug = report.getName().replaceAll("[^A-Za-z0-9_-]+", "_").replaceAll("^_+|_+$", "");
            if (slug.isEmpty()) slug = "scheduled_report";
            String stamp = runTime.format(DateTimeFormatter.ofPattern("yyyyMMdd_HHmmss"));
            String outputFileName = slug + "_" + stamp + ext;

            Path docsDir = resolveSharedDocsDir();
            Files.createDirectories(docsDir);
            Files.write(docsDir.resolve(outputFileName), fileBytes);

            List<String> deliveryNotes = new ArrayList<>();
            String deliveryType = report.getDeliveryType() != null ? report.getDeliveryType().toUpperCase(Locale.ROOT) : "EMAIL";

            if ("EMAIL".equals(deliveryType) || "BOTH".equals(deliveryType)) {
                String subject = "[AIDB Report] " + report.getName() + " (" + rows.size() + " rows)";
                String body = "AIDB Scheduled Report\n\n"
                        + "Report: " + report.getName() + "\n"
                        + "Database: " + (report.getDbName() != null ? report.getDbName() : db.getDbName()) + "\n"
                        + "Executed At: " + runTime.toString() + "\n"
                        + "Rows: " + rows.size() + "\n"
                        + "Attachment: " + outputFileName + "\n";
                String mailStatus = deliveryService.sendSmtpEmail(
                        report.getRecipientEmail(), subject, body, outputFileName, fileBytes, mimeType
                );
                deliveryNotes.add(mailStatus);
            }

            if ("WEBHOOK".equals(deliveryType) || "BOTH".equals(deliveryType)) {
                Map<String, Object> webhookPayload = new LinkedHashMap<>();
                webhookPayload.put("event", "AIDB_SCHEDULED_REPORT");
                webhookPayload.put("reportId", report.getId());
                webhookPayload.put("reportName", report.getName());
                webhookPayload.put("database", report.getDbName() != null ? report.getDbName() : db.getDbName());
                webhookPayload.put("executedAt", runTime.toString());
                webhookPayload.put("rowCount", rows.size());
                webhookPayload.put("columns", columns);
                webhookPayload.put("outputFile", outputFileName);
                webhookPayload.put("previewRows", rows.subList(0, Math.min(rows.size(), 20)));
                int code = deliveryService.sendWebhook(report.getWebhookUrl(), webhookPayload);
                deliveryNotes.add("WEBHOOK_HTTP_" + code);
            }

            String finalStatus = deliveryNotes.isEmpty() ? "SUCCESS" : String.join("+", deliveryNotes);
            report.setLastRunAt(runTime);
            report.setNextRunAt(computeNextRun(report.getCronExpression(), runTime));
            report.setLastStatus(finalStatus);
            report.setLastRowCount(rows.size());
            report.setLastOutputFile(outputFileName);
            report.setLastError(null);
            scheduleRepository.save(report);

            result.put("status", finalStatus);
            result.put("rowCount", rows.size());
            result.put("outputFile", outputFileName);
            result.put("nextRunAt", report.getNextRunAt().toString());
            return result;
        } catch (Exception ex) {
            String err = ex.getMessage() != null ? ex.getMessage() : ex.getClass().getSimpleName();
            if (err.length() > 950) err = err.substring(0, 950);
            report.setLastRunAt(runTime);
            try {
                report.setNextRunAt(computeNextRun(report.getCronExpression(), runTime));
            } catch (Exception ignored) {}
            report.setLastStatus("ERROR");
            report.setLastError(err);
            scheduleRepository.save(report);

            result.put("status", "ERROR");
            result.put("error", err);
            return result;
        }
    }

    private Path resolveSharedDocsDir() {
        if (configuredSharedDocsDir != null && !configuredSharedDocsDir.trim().isEmpty()) {
            return Paths.get(configuredSharedDocsDir.trim()).toAbsolutePath().normalize();
        }
        Path cwd = Paths.get("").toAbsolutePath().normalize();
        Path candidate = cwd.resolve("shared-docs");
        if (Files.exists(candidate)) return candidate;
        Path parent = cwd.getParent();
        if (parent != null && Files.exists(parent.resolve("shared-docs"))) return parent.resolve("shared-docs");
        if (parent != null && parent.getParent() != null && Files.exists(parent.getParent().resolve("shared-docs"))) {
            return parent.getParent().resolve("shared-docs");
        }
        return candidate;
    }
}
