package com.example.service;

import com.example.database.entity.DatabaseEntity;
import com.example.database.entity.ScheduledReport;
import com.example.database.repository.DatabaseRepository;
import com.example.database.repository.ScheduledReportRepository;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.junit4.SpringRunner;

import java.io.ByteArrayInputStream;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.Statement;
import java.time.LocalDateTime;
import java.util.*;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

import static org.junit.Assert.*;

@RunWith(SpringRunner.class)
@SpringBootTest
@ActiveProfiles("test")
public class ScheduledReportServiceTest {

    @Autowired
    private ScheduledReportService scheduledReportService;

    @Autowired
    private ReportDeliveryService reportDeliveryService;

    @Autowired
    private DatabaseRepository databaseRepository;

    @Autowired
    private ScheduledReportRepository scheduledReportRepository;

    @Test
    public void testReadOnlySqlGuardAndCronValidation() {
        scheduledReportService.validateReadOnlySql("SELECT 1 AS VAL");
        scheduledReportService.validateReadOnlySql("WITH cte AS (SELECT 1) SELECT * FROM cte");

        try {
            scheduledReportService.validateReadOnlySql("DELETE FROM users WHERE id = 1");
            fail("DELETE must be rejected");
        } catch (SecurityException expected) {}

        try {
            scheduledReportService.validateReadOnlySql("SELECT 1; DROP TABLE users");
            fail("Multi-statement SQL must be rejected");
        } catch (SecurityException expected) {}

        LocalDateTime next = scheduledReportService.computeNextRun("0 0 9 * * MON", LocalDateTime.of(2026, 12, 20, 10, 0));
        assertNotNull(next);
        assertEquals(9, next.getHour());

        try {
            scheduledReportService.computeNextRun("not a cron", LocalDateTime.now());
            fail("Invalid cron must fail");
        } catch (IllegalArgumentException expected) {}
    }

    @Test
    public void testXlsxAndCsvExportFormat() throws Exception {
        List<String> cols = Arrays.asList("ID", "COUNTRY", "TOTAL");
        List<Map<String, Object>> rows = new ArrayList<>();
        Map<String, Object> r1 = new LinkedHashMap<>();
        r1.put("ID", 1);
        r1.put("COUNTRY", "France");
        r1.put("TOTAL", 125.5);
        rows.add(r1);

        byte[] xlsx = reportDeliveryService.exportXlsx("Weekly Sales", cols, rows);
        assertTrue(xlsx.length > 100);
        Set<String> entryNames = new HashSet<>();
        try (ZipInputStream zis = new ZipInputStream(new ByteArrayInputStream(xlsx))) {
            ZipEntry entry;
            while ((entry = zis.getNextEntry()) != null) {
                entryNames.add(entry.getName());
            }
        }
        assertTrue(entryNames.contains("[Content_Types].xml"));
        assertTrue(entryNames.contains("xl/workbook.xml"));
        assertTrue(entryNames.contains("xl/worksheets/sheet1.xml"));

        byte[] csv = reportDeliveryService.exportCsv(cols, rows);
        String csvStr = new String(csv, "UTF-8");
        assertTrue(csvStr.contains("ID,COUNTRY,TOTAL"));
        assertTrue(csvStr.contains("1,France,125.5"));

        String masked = reportDeliveryService.maskSensitiveText("TC: 12345678901, IBAN: TR120001000200030004000506, Tel: 05321234567");
        assertFalse(masked.contains("12345678901"));
        assertFalse(masked.contains("TR120001000200030004000506"));
        assertFalse(masked.contains("05321234567"));
        assertTrue(masked.contains("[TCKN_MASKED]"));
        assertTrue(masked.contains("[IBAN_MASKED]"));
        assertTrue(masked.contains("[PHONE_MASKED]"));
    }

    @Test
    public void testCreateAndExecuteScheduledReportAgainstH2() throws Exception {
        String url = "jdbc:h2:mem:sched_report_test;DB_CLOSE_DELAY=-1";
        try (Connection c = DriverManager.getConnection(url, "sa", "");
             Statement st = c.createStatement()) {
            st.execute("CREATE TABLE IF NOT EXISTS SALES_SUMMARY (ID INT PRIMARY KEY, REGION VARCHAR(50), AMOUNT DECIMAL(10,2))");
            st.execute("MERGE INTO SALES_SUMMARY KEY(ID) VALUES (1, 'Mersin', 450.00), (2, 'Adana', 320.50)");
        }

        DatabaseEntity db = new DatabaseEntity();
        db.setDbName("sched_h2_test");
        db.setDbType("h2");
        db.setConnectionUrl(url + ";USER=sa;PASSWORD=");
        db = databaseRepository.save(db);

        ScheduledReport created = scheduledReportService.createSchedule(
                "admin",
                "Weekly Sales H2",
                db.getId(),
                "SELECT ID, REGION, AMOUNT FROM SALES_SUMMARY ORDER BY ID",
                "0 0 9 * * MON",
                "EMAIL",
                "yonetim@sirket.com",
                null,
                "XLSX"
        );
        assertNotNull(created.getId());
        assertTrue(created.isEnabled());

        Map<String, Object> execRes = scheduledReportService.executeReport(created);
        assertEquals(2, execRes.get("rowCount"));
        assertNotNull(execRes.get("outputFile"));
        assertTrue(String.valueOf(execRes.get("outputFile")).endsWith(".xlsx"));
        assertEquals("SMTP_NOT_CONFIGURED", execRes.get("status"));

        scheduledReportRepository.deleteById(created.getId());
        databaseRepository.deleteById(db.getId());
    }
}
