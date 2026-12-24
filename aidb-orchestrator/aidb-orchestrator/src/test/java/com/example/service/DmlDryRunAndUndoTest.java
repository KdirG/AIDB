package com.example.service;

import com.example.core.command.BaseCommand;
import com.example.core.command.DryRunDmlCommand;
import com.example.core.command.SqlQueryCommand;
import com.example.core.strategy.DatabaseStrategy;
import com.example.core.strategy.DatabaseStrategyFactory;
import com.example.core.strategy.FirebirdStrategy;
import com.example.core.strategy.MsSqlStrategy;
import com.example.core.strategy.MySqlStrategy;
import com.example.core.strategy.OracleStrategy;
import com.example.core.strategy.PostgreSqlStrategy;
import com.example.database.entity.DmlAuditLog;
import com.example.database.repository.DmlAuditLogRepository;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.Before;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.mock.mockito.MockBean;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.listener.RedisMessageListenerContainer;
import org.springframework.http.MediaType;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.junit4.SpringRunner;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.MvcResult;

import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.ResultSet;
import java.sql.Statement;
import java.util.List;
import java.util.Map;

import static org.junit.Assert.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

@RunWith(SpringRunner.class)
@SpringBootTest
@AutoConfigureMockMvc
@ActiveProfiles("test")
public class DmlDryRunAndUndoTest {

    private static final String TARGET_DB_URL = "jdbc:h2:mem:dml_target_test;DB_CLOSE_DELAY=-1;MODE=PostgreSQL";

    @Autowired
    private DmlDryRunService dmlDryRunService;

    @Autowired
    private DmlAuditLogRepository auditLogRepository;

    @Autowired
    private MockMvc mockMvc;

    @Autowired
    private com.example.database.repository.UserRepository userRepository;

    @Autowired
    private org.springframework.security.crypto.password.PasswordEncoder passwordEncoder;

    @MockBean
    private RedisMessageListenerContainer redisMessageListenerContainer;

    @MockBean
    private StringRedisTemplate stringRedisTemplate;

    private final ObjectMapper objectMapper = new ObjectMapper();

    @Before
    public void setUpTargetDb() throws Exception {
        if (userRepository.findByUsername("admin").isEmpty()) {
            com.example.database.entity.User admin = new com.example.database.entity.User("admin", passwordEncoder.encode("admin123"));
            admin.setCanModify(true);
            admin.setRoles(new java.util.HashSet<>(java.util.Collections.singletonList(com.example.database.entity.ERole.ROLE_ADMIN)));
            userRepository.save(admin);
        }
        try (Connection conn = DriverManager.getConnection(TARGET_DB_URL);
             Statement st = conn.createStatement()) {
            st.execute("DROP TABLE IF EXISTS \"CUSTOMERS\"");
            st.execute("CREATE TABLE \"CUSTOMERS\" (\"ID\" INT PRIMARY KEY, \"NAME\" VARCHAR(100), \"CITY\" VARCHAR(100))");
            st.execute("INSERT INTO \"CUSTOMERS\" (\"ID\", \"NAME\", \"CITY\") VALUES (1, 'Ali', 'Istanbul')");
            st.execute("INSERT INTO \"CUSTOMERS\" (\"ID\", \"NAME\", \"CITY\") VALUES (2, 'Ayse', 'Ankara')");
            st.execute("INSERT INTO \"CUSTOMERS\" (\"ID\", \"NAME\", \"CITY\") VALUES (3, 'Mehmet', 'Istanbul')");
        }
    }

    @Test
    public void strategyBuildPreviewQueryMatchesEachDialect() {
        DatabaseStrategy pg = new PostgreSqlStrategy();
        DatabaseStrategy mssql = new MsSqlStrategy();
        DatabaseStrategy mysql = new MySqlStrategy();
        DatabaseStrategy oracle = new OracleStrategy();
        DatabaseStrategy firebird = new FirebirdStrategy();

        assertEquals("SELECT * FROM \"orders\" WHERE status = 'OPEN' LIMIT 25",
                pg.buildPreviewQuery("orders", "status = 'OPEN'", 25));
        assertEquals("SELECT TOP 25 * FROM [orders] WHERE status = 'OPEN'",
                mssql.buildPreviewQuery("orders", "status = 'OPEN'", 25));
        assertEquals("SELECT * FROM `orders` WHERE status = 'OPEN' LIMIT 25",
                mysql.buildPreviewQuery("orders", "status = 'OPEN'", 25));
        assertEquals("SELECT * FROM \"orders\" WHERE status = 'OPEN' FETCH FIRST 25 ROWS ONLY",
                oracle.buildPreviewQuery("orders", "status = 'OPEN'", 25));
        assertEquals("SELECT FIRST 25 * FROM \"orders\" WHERE status = 'OPEN'",
                firebird.buildPreviewQuery("orders", "status = 'OPEN'", 25));

        assertEquals("firebird", DatabaseStrategyFactory.resolve("firebird", null).getDbType());
        assertEquals("mssql", DatabaseStrategyFactory.resolve("mssql", null).getDbType());
        assertEquals("oracle", DatabaseStrategyFactory.resolve("oracle", null).getDbType());
        assertEquals("mysql", DatabaseStrategyFactory.resolve("mysql", null).getDbType());
        assertEquals("postgresql", DatabaseStrategyFactory.resolve("postgresql", null).getDbType());
    }

    @Test
    public void sqlQueryCommandRoutesUpdateAndDeleteToDryRunDmlCommand() {
        SqlQueryCommand updateCmd = new SqlQueryCommand();
        updateCmd.setRawPrompt("UPDATE CUSTOMERS SET CITY = 'Izmir' WHERE ID = 1");
        updateCmd.setConnectionUrl(TARGET_DB_URL);
        updateCmd.setTargetDbType("postgresql");

        BaseCommand resolvedUpdate = updateCmd.resolveExecutionCommand();
        assertTrue(resolvedUpdate instanceof DryRunDmlCommand);
        assertEquals("DRY_RUN_DML", resolvedUpdate.getType());

        SqlQueryCommand deleteCmd = new SqlQueryCommand();
        deleteCmd.setGeneratedSql("DELETE FROM CUSTOMERS WHERE ID = 2");
        BaseCommand resolvedDelete = deleteCmd.resolveExecutionCommand();
        assertTrue(resolvedDelete instanceof DryRunDmlCommand);

        SqlQueryCommand selectCmd = new SqlQueryCommand();
        selectCmd.setRawPrompt("SELECT * FROM CUSTOMERS");
        assertSame(selectCmd, selectCmd.resolveExecutionCommand());

        SqlQueryCommand nlpCmd = new SqlQueryCommand();
        nlpCmd.setRawPrompt("Update customer 1 city to Izmir");
        assertSame(nlpCmd, nlpCmd.resolveExecutionCommand());
    }

    @Test(expected = SecurityException.class)
    public void dryRunThrowsSecurityExceptionWhenUpdateHasNoWhereClause() {
        DryRunDmlCommand cmd = new DryRunDmlCommand();
        cmd.setSql("UPDATE \"CUSTOMERS\" SET \"CITY\" = 'Izmir'");
        cmd.setConnectionUrl(TARGET_DB_URL);
        cmd.setTargetDbType("postgresql");
        dmlDryRunService.dryRun(cmd);
    }

    @Test(expected = SecurityException.class)
    public void dryRunThrowsSecurityExceptionWhenDeleteHasNoWhereClause() {
        DryRunDmlCommand cmd = new DryRunDmlCommand();
        cmd.setSql("DELETE FROM \"CUSTOMERS\"");
        cmd.setConnectionUrl(TARGET_DB_URL);
        cmd.setTargetDbType("postgresql");
        dmlDryRunService.dryRun(cmd);
    }

    @Test
    @SuppressWarnings("unchecked")
    public void nonLockingDryRunConfirmAndUndoUpdateWorkflow() throws Exception {
        DryRunDmlCommand cmd = new DryRunDmlCommand();
        cmd.setSql("UPDATE \"CUSTOMERS\" SET \"CITY\" = 'Izmir' WHERE \"CITY\" = 'Istanbul'");
        cmd.setConnectionUrl(TARGET_DB_URL);
        cmd.setTargetDbType("postgresql");
        cmd.setPreviewLimit(10);

        // 1. Kilitlemesiz Dry-Run
        Map<String, Object> dryRunRes = dmlDryRunService.dryRun(cmd);
        assertEquals("DRY_RUN_READY", dryRunRes.get("status"));
        assertEquals(2L, dryRunRes.get("affectedRowCount"));
        String token = (String) dryRunRes.get("dryRunToken");
        assertNotNull(token);

        List<Map<String, Object>> diffs = (List<Map<String, Object>>) dryRunRes.get("diffs");
        assertEquals(2, diffs.size());
        Map<String, Object> firstBefore = (Map<String, Object>) diffs.get(0).get("before");
        Map<String, Object> firstAfter = (Map<String, Object>) diffs.get(0).get("after");
        assertEquals("Istanbul", firstBefore.get("CITY"));
        assertEquals("Izmir", firstAfter.get("CITY"));

        // Dry-Run sırasında DB değiştirilmemiş olmalı
        assertEquals("Istanbul", queryCityById(1));
        assertEquals("Istanbul", queryCityById(3));

        // 2. Confirm (@Transactional + DmlAuditLog JSON kaydı)
        Map<String, Object> confirmRes = dmlDryRunService.confirm(token, "admin");
        assertEquals("CONFIRMED", confirmRes.get("status"));
        assertEquals(2, confirmRes.get("affectedRowCount"));
        Long auditId = ((Number) confirmRes.get("auditId")).longValue();

        assertEquals("Izmir", queryCityById(1));
        assertEquals("Izmir", queryCityById(3));

        DmlAuditLog savedAudit = auditLogRepository.findById(auditId).orElse(null);
        assertNotNull(savedAudit);
        assertFalse(savedAudit.isUndone());
        assertTrue(savedAudit.getBeforeDataJson().contains("Istanbul"));

        // 2b. Tablo Gecmisini Gor ([SYSTEM_ARCHIVE]) entegrasyonu
        assertEquals("CUSTOMERS", dmlDryRunService.extractTableNameFromSql(cmd.getSql()));
        List<Map<String, Object>> archiveRows = dmlDryRunService.getTableArchiveRows("CUSTOMERS", 100);
        assertTrue(archiveRows.size() >= 2);
        assertNotNull(archiveRows.get(0).get("SysEndTime"));

        // 3. 1-Click Undo
        Map<String, Object> undoRes = dmlDryRunService.undo(auditId, "admin");
        assertEquals("UNDONE", undoRes.get("status"));
        assertEquals(2, undoRes.get("restoredRowCount"));
        assertEquals("Istanbul", queryCityById(1));
        assertEquals("Istanbul", queryCityById(3));

        DmlAuditLog updatedAudit = auditLogRepository.findById(auditId).orElse(null);
        assertNotNull(updatedAudit);
        assertTrue(updatedAudit.isUndone());
    }

    @Test
    public void controllerConfirmAndUndoDeleteEndpointsWorkEndToEnd() throws Exception {
        String adminToken = loginAndGetToken("admin", "admin123");

        // 1. Dry-Run (DELETE)
        String dryRunPayload = "{"
                + "\"sql\":\"DELETE FROM \\\"CUSTOMERS\\\" WHERE \\\"ID\\\" = 2\","
                + "\"connectionUrl\":\"" + TARGET_DB_URL + "\","
                + "\"targetDbType\":\"postgresql\""
                + "}";
        MvcResult dryRunMvc = mockMvc.perform(post("/api/dml/dry-run")
                        .header("Authorization", "Bearer " + adminToken)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(dryRunPayload))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.status").value("DRY_RUN_READY"))
                .andExpect(jsonPath("$.affectedRowCount").value(1))
                .andExpect(jsonPath("$.dryRunToken").isNotEmpty())
                .andReturn();

        JsonNode dryRunJson = objectMapper.readTree(dryRunMvc.getResponse().getContentAsString());
        String dryRunToken = dryRunJson.get("dryRunToken").asText();

        // 2. Confirm endpoint (/api/dml/confirm/{token})
        MvcResult confirmMvc = mockMvc.perform(post("/api/dml/confirm/" + dryRunToken)
                        .header("Authorization", "Bearer " + adminToken))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.status").value("CONFIRMED"))
                .andExpect(jsonPath("$.affectedRowCount").value(1))
                .andExpect(jsonPath("$.auditId").isNumber())
                .andReturn();

        long auditId = objectMapper.readTree(confirmMvc.getResponse().getContentAsString()).get("auditId").asLong();
        assertNull(queryCityById(2));

        // 3. Undo endpoint (/api/dml/undo/{auditId})
        mockMvc.perform(post("/api/dml/undo/" + auditId)
                        .header("Authorization", "Bearer " + adminToken))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.status").value("UNDONE"))
                .andExpect(jsonPath("$.restoredRowCount").value(1));

        assertEquals("Ankara", queryCityById(2));

        // 4. WHERE koşulu olmadan dry-run -> 403 Forbidden (SecurityException)
        String unsafePayload = "{"
                + "\"sql\":\"DELETE FROM \\\"CUSTOMERS\\\"\","
                + "\"connectionUrl\":\"" + TARGET_DB_URL + "\","
                + "\"targetDbType\":\"postgresql\""
                + "}";
        mockMvc.perform(post("/api/dml/dry-run")
                        .header("Authorization", "Bearer " + adminToken)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(unsafePayload))
                .andExpect(status().isForbidden());
    }

    @Test
    public void documentImportHandlesAutoIncrementAndManualPkAndTypedDates() throws Exception {
        // 1. DURUM A: Auto-Increment (H2 AUTO_INCREMENT) -> PK INSERT'ten cikarilir, RETURN_GENERATED_KEYS child FK'ya baglanir
        // 2. DURUM B: Manuel PK (Chinook tarzi) -> COALESCE(MAX(PK), 0) + 1 ve DATE/TIMESTAMP/DECIMAL tip baglama
        try (Connection conn = DriverManager.getConnection(TARGET_DB_URL);
             Statement st = conn.createStatement()) {
            st.execute("DROP TABLE IF EXISTS \"AUTO_ITEMS\"");
            st.execute("DROP TABLE IF EXISTS \"AUTO_ORDERS\"");
            st.execute("CREATE TABLE \"AUTO_ORDERS\" (\"ID\" INT AUTO_INCREMENT PRIMARY KEY, \"CUSTOMER\" VARCHAR(100), \"ORDER_DATE\" TIMESTAMP)");
            st.execute("CREATE TABLE \"AUTO_ITEMS\" (\"ITEM_ID\" INT AUTO_INCREMENT PRIMARY KEY, \"ORDER_ID\" INT NOT NULL, \"AMOUNT\" DECIMAL(10,2))");

            st.execute("DROP TABLE IF EXISTS \"CHINOOK_LINE\"");
            st.execute("DROP TABLE IF EXISTS \"CHINOOK_INVOICE\"");
            st.execute("CREATE TABLE \"CHINOOK_INVOICE\" (\"INVOICEID\" INT PRIMARY KEY, \"CUSTOMERID\" INT, \"INVOICEDATE\" DATE, \"TOTAL\" DECIMAL(10,2))");
            st.execute("CREATE TABLE \"CHINOOK_LINE\" (\"INVOICELINEID\" INT PRIMARY KEY, \"INVOICEID\" INT NOT NULL, \"TRACKID\" INT, \"UNITPRICE\" DECIMAL(10,2))");
            st.execute("INSERT INTO \"CHINOOK_INVOICE\" VALUES (412, 1, DATE '2026-01-01', 5.00)");
            st.execute("INSERT INTO \"CHINOOK_LINE\" VALUES (2240, 412, 1, 0.99)");
        }

        // DURUM A testi
        java.util.List<Map<String, Object>> autoOps = new java.util.ArrayList<>();
        Map<String, Object> autoParent = new java.util.LinkedHashMap<>();
        autoParent.put("role", "parent");
        autoParent.put("table", "AUTO_ORDERS");
        autoParent.put("action", "INSERT");
        autoParent.put("pk_column", "ID");
        Map<String, Object> autoParentRec = new java.util.LinkedHashMap<>();
        autoParentRec.put("ID", ""); // PK bos geldiginde DB otomatik uretir -> RETURN_GENERATED_KEYS devrede
        autoParentRec.put("CUSTOMER", "Embraer");
        autoParentRec.put("ORDER_DATE", "17 / 12 / 2026 14:30");
        autoParent.put("record", autoParentRec);
        autoOps.add(autoParent);

        Map<String, Object> autoChild = new java.util.LinkedHashMap<>();
        autoChild.put("role", "child");
        autoChild.put("table", "AUTO_ITEMS");
        autoChild.put("action", "INSERT");
        autoChild.put("fk_column", "ORDER_ID");
        autoChild.put("parent_table", "AUTO_ORDERS");
        java.util.List<Map<String, Object>> autoChildRecs = new java.util.ArrayList<>();
        Map<String, Object> item1 = new java.util.LinkedHashMap<>();
        item1.put("ITEM_ID", null); // Bos PK -> DB uretecek
        item1.put("AMOUNT", "8,92 $");
        autoChildRecs.add(item1);
        autoChild.put("records", autoChildRecs);
        autoOps.add(autoChild);

        Map<String, Object> autoRes = dmlDryRunService.executeDocumentImport(
                TARGET_DB_URL, "postgresql", "auto_order.pdf", autoOps, "admin", "en");
        assertEquals("CONFIRMED", autoRes.get("status"));
        assertEquals(2, autoRes.get("affectedRowCount"));
        assertTrue(String.valueOf(autoRes.get("message")).contains("successfully"));

        try (Connection conn = DriverManager.getConnection(TARGET_DB_URL);
             Statement st = conn.createStatement()) {
            try (ResultSet rs = st.executeQuery("SELECT \"ID\", \"CUSTOMER\" FROM \"AUTO_ORDERS\"")) {
                assertTrue(rs.next());
                int genOrderId = rs.getInt(1);
                assertEquals(1, genOrderId); // 999 degil, DB'nin urettigi gercek ID = 1
                try (ResultSet rsItem = st.executeQuery("SELECT \"ORDER_ID\", \"AMOUNT\" FROM \"AUTO_ITEMS\"")) {
                    assertTrue(rsItem.next());
                    assertEquals(genOrderId, rsItem.getInt(1));
                    assertEquals(0, new java.math.BigDecimal("8.92").compareTo(rsItem.getBigDecimal(2)));
                }
            }
        }

        // DURUM B testi (Chinook: otomatik sayac yok -> MAX(PK)+1, cakisan 1/2/412 otomatik cozulmeli)
        java.util.List<Map<String, Object>> chinookOps = new java.util.ArrayList<>();
        Map<String, Object> invParent = new java.util.LinkedHashMap<>();
        invParent.put("role", "parent");
        invParent.put("table", "CHINOOK_INVOICE");
        invParent.put("action", "INSERT");
        invParent.put("pk_column", "INVOICEID");
        Map<String, Object> invRec = new java.util.LinkedHashMap<>();
        invRec.put("INVOICEID", 412); // Mevcut 412 ile cakisiyor -> 413 hesaplanmali
        invRec.put("CUSTOMERID", "1");
        invRec.put("INVOICEDATE", "17 / 12 / 2026");
        invRec.put("TOTAL", "8.92 $");
        invParent.put("record", invRec);
        chinookOps.add(invParent);

        Map<String, Object> invChild = new java.util.LinkedHashMap<>();
        invChild.put("role", "child");
        invChild.put("table", "CHINOOK_LINE");
        invChild.put("action", "INSERT");
        invChild.put("fk_column", "INVOICEID");
        invChild.put("parent_table", "CHINOOK_INVOICE");
        java.util.List<Map<String, Object>> lineRecs = new java.util.ArrayList<>();
        Map<String, Object> line1 = new java.util.LinkedHashMap<>();
        line1.put("INVOICELINEID", 2240); // Cakisiyor -> 2241
        line1.put("TRACKID", "1");
        line1.put("UNITPRICE", "0.99");
        Map<String, Object> line2 = new java.util.LinkedHashMap<>();
        line2.put("INVOICELINEID", ""); // Bos -> 2242
        line2.put("TRACKID", "2");
        line2.put("UNITPRICE", "0.99");
        lineRecs.add(line1);
        lineRecs.add(line2);
        invChild.put("records", lineRecs);
        chinookOps.add(invChild);

        Map<String, Object> chinookRes = dmlDryRunService.executeDocumentImport(
                TARGET_DB_URL, "postgresql", "sevk_irsaliyesi.pdf", chinookOps, "admin", "tr");
        assertEquals("CONFIRMED", chinookRes.get("status"));
        assertEquals(3, chinookRes.get("affectedRowCount"));

        try (Connection conn = DriverManager.getConnection(TARGET_DB_URL);
             Statement st = conn.createStatement()) {
            try (ResultSet rs = st.executeQuery("SELECT \"INVOICEID\", \"TOTAL\" FROM \"CHINOOK_INVOICE\" WHERE \"INVOICEID\" = 413")) {
                assertTrue(rs.next());
                assertEquals(0, new java.math.BigDecimal("8.92").compareTo(rs.getBigDecimal(2)));
            }
            try (ResultSet rs = st.executeQuery("SELECT \"INVOICELINEID\", \"INVOICEID\" FROM \"CHINOOK_LINE\" WHERE \"INVOICEID\" = 413 ORDER BY \"INVOICELINEID\"")) {
                assertTrue(rs.next());
                assertEquals(2241, rs.getInt(1));
                assertTrue(rs.next());
                assertEquals(2242, rs.getInt(1));
            }
        }
    }

    @Test
    public void multiOperationDmlBatchPreviewAndAtomicRollback() throws Exception {
        try (Connection conn = DriverManager.getConnection(TARGET_DB_URL);
             Statement st = conn.createStatement()) {
            st.execute("DROP TABLE IF EXISTS \"M_TRACK\"");
            st.execute("DROP TABLE IF EXISTS \"M_ALBUM\"");
            st.execute("DROP TABLE IF EXISTS \"M_ARTIST\"");
            st.execute("CREATE TABLE \"M_ARTIST\" (\"ARTISTID\" INT AUTO_INCREMENT PRIMARY KEY, \"NAME\" VARCHAR(100))");
            st.execute("CREATE TABLE \"M_ALBUM\" (\"ALBUMID\" INT AUTO_INCREMENT PRIMARY KEY, \"TITLE\" VARCHAR(100), \"ARTISTID\" INT NOT NULL)");
            st.execute("CREATE TABLE \"M_TRACK\" (\"TRACKID\" INT AUTO_INCREMENT PRIMARY KEY, \"NAME\" VARCHAR(100), \"ALBUMID\" INT NOT NULL, \"UNITPRICE\" DECIMAL(10,2))");
            st.execute("INSERT INTO \"M_ARTIST\" (\"NAME\") VALUES ('Existing Artist')");
            st.execute("INSERT INTO \"M_ALBUM\" (\"TITLE\", \"ARTISTID\") VALUES ('Old Album', 1)");
            st.execute("INSERT INTO \"M_TRACK\" (\"NAME\", \"ALBUMID\", \"UNITPRICE\") VALUES ('Classic Song', 1, 0.99)");
        }

        java.util.List<Map<String, Object>> batchOps = new java.util.ArrayList<>();

        Map<String, Object> step1 = new java.util.LinkedHashMap<>();
        step1.put("step_order", 1);
        step1.put("role", "parent");
        step1.put("table", "M_ARTIST");
        step1.put("action", "INSERT");
        Map<String, Object> artistRec = new java.util.LinkedHashMap<>();
        artistRec.put("NAME", "Nova Band");
        step1.put("record", artistRec);
        batchOps.add(step1);

        Map<String, Object> step2 = new java.util.LinkedHashMap<>();
        step2.put("step_order", 2);
        step2.put("role", "child");
        step2.put("table", "M_ALBUM");
        step2.put("action", "INSERT");
        step2.put("fk_column", "ARTISTID");
        step2.put("parent_table", "M_ARTIST");
        java.util.List<Map<String, Object>> albumRecs = new java.util.ArrayList<>();
        Map<String, Object> albumRec = new java.util.LinkedHashMap<>();
        albumRec.put("TITLE", "Midnight");
        albumRecs.add(albumRec);
        step2.put("records", albumRecs);
        batchOps.add(step2);

        Map<String, Object> step3 = new java.util.LinkedHashMap<>();
        step3.put("step_order", 3);
        step3.put("role", "child");
        step3.put("table", "M_TRACK");
        step3.put("action", "INSERT");
        step3.put("fk_column", "ALBUMID");
        step3.put("parent_table", "M_ALBUM");
        java.util.List<Map<String, Object>> trackRecs = new java.util.ArrayList<>();
        for (int i = 1; i <= 3; i++) {
            Map<String, Object> tr = new java.util.LinkedHashMap<>();
            tr.put("NAME", "New Track " + i);
            tr.put("UNITPRICE", "1.29");
            trackRecs.add(tr);
        }
        step3.put("records", trackRecs);
        batchOps.add(step3);

        Map<String, Object> step4 = new java.util.LinkedHashMap<>();
        step4.put("step_order", 4);
        step4.put("role", "mutation");
        step4.put("table", "M_TRACK");
        step4.put("action", "UPDATE");
        step4.put("description", "Fiyat Güncelleme");
        Map<String, Object> setVals = new java.util.LinkedHashMap<>();
        setVals.put("UNITPRICE", "1.49");
        step4.put("set_values", setVals);
        java.util.List<Map<String, Object>> filters = new java.util.ArrayList<>();
        Map<String, Object> flt = new java.util.LinkedHashMap<>();
        flt.put("sutun", "NAME");
        flt.put("deger", "Classic Song");
        filters.add(flt);
        step4.put("filters", filters);
        batchOps.add(step4);

        // 1. Kilitlemesiz coklu onizleme testi
        Map<String, Object> preview = dmlDryRunService.previewDocumentImportBatch(
                TARGET_DB_URL, "postgresql", "multi_ops.pdf", batchOps, "tr");
        assertEquals("BATCH_PREVIEW_READY", preview.get("status"));
        assertEquals(4, preview.get("totalSteps"));
        @SuppressWarnings("unchecked")
        java.util.List<Map<String, Object>> previewSteps = (java.util.List<Map<String, Object>>) preview.get("steps");
        assertTrue(String.valueOf(previewSteps.get(0).get("label")).contains("1. M_ARTIST"));
        assertEquals(3, previewSteps.get(2).get("affectedRowCount"));
        assertEquals(1, previewSteps.get(3).get("affectedRowCount"));

        // 2. Atomik rollback testi: 4. adimda WHERE yoksa ilk 3 adim da geri alinmali
        java.util.List<Map<String, Object>> brokenBatch = new java.util.ArrayList<>(batchOps.subList(0, 3));
        Map<String, Object> badStep4 = new java.util.LinkedHashMap<>(step4);
        badStep4.put("filters", java.util.Collections.emptyList());
        brokenBatch.add(badStep4);
        boolean threw = false;
        try {
            dmlDryRunService.executeDocumentImport(TARGET_DB_URL, "postgresql", "bad.pdf", brokenBatch, "admin", "tr");
        } catch (RuntimeException expected) {
            threw = true;
        }
        assertTrue(threw);
        try (Connection conn = DriverManager.getConnection(TARGET_DB_URL);
             Statement st = conn.createStatement();
             ResultSet rs = st.executeQuery("SELECT COUNT(*) FROM \"M_ARTIST\" WHERE \"NAME\" = 'Nova Band'")) {
            assertTrue(rs.next());
            assertEquals(0, rs.getInt(1)); // Atomik rollback sayesinde 1. adim geri alindi
        }

        // 3. Gecerli 4 adimli atomik yurutme testi
        Map<String, Object> execRes = dmlDryRunService.executeDocumentImport(
                TARGET_DB_URL, "postgresql", "multi_ops.pdf", batchOps, "admin", "tr");
        assertEquals("CONFIRMED", execRes.get("status"));
        assertEquals(6, execRes.get("affectedRowCount")); // 1 artist + 1 album + 3 tracks + 1 updated track

        try (Connection conn = DriverManager.getConnection(TARGET_DB_URL);
             Statement st = conn.createStatement()) {
            int midnightAlbumId;
            try (ResultSet rs = st.executeQuery("SELECT \"ALBUMID\" FROM \"M_ALBUM\" WHERE \"TITLE\" = 'Midnight'")) {
                assertTrue(rs.next());
                midnightAlbumId = rs.getInt(1);
                assertTrue(midnightAlbumId >= 2);
            }
            try (ResultSet rs = st.executeQuery("SELECT COUNT(*) FROM \"M_TRACK\" WHERE \"NAME\" LIKE 'New Track%' AND \"ALBUMID\" = " + midnightAlbumId)) {
                assertTrue(rs.next());
                assertEquals(3, rs.getInt(1));
            }
            try (ResultSet rs = st.executeQuery("SELECT \"UNITPRICE\" FROM \"M_TRACK\" WHERE \"NAME\" = 'Classic Song'")) {
                assertTrue(rs.next());
                assertEquals(0, new java.math.BigDecimal("1.49").compareTo(rs.getBigDecimal(1)));
            }
        }
    }

    @Test
    public void dryRunAndConfirmSupportsInsertAndMultiStatementBatch() throws Exception {
        try (Connection conn = DriverManager.getConnection(TARGET_DB_URL);
             Statement st = conn.createStatement()) {
            st.execute("DROP TABLE IF EXISTS \"B_TRACK\"");
            st.execute("DROP TABLE IF EXISTS \"B_ARTIST\"");
            st.execute("CREATE TABLE \"B_ARTIST\" (\"ARTISTID\" INT PRIMARY KEY, \"NAME\" VARCHAR(100))");
            st.execute("CREATE TABLE \"B_TRACK\" (\"TRACKID\" INT PRIMARY KEY, \"NAME\" VARCHAR(100), \"ARTISTID\" INT, \"UNITPRICE\" DECIMAL(10,2))");
            st.execute("INSERT INTO \"B_ARTIST\" VALUES (1, 'AC/DC')");
            st.execute("INSERT INTO \"B_TRACK\" VALUES (10, 'Highway', 1, 0.99)");
        }

        String batchSql =
                "INSERT INTO \"B_ARTIST\" (\"ARTISTID\", \"NAME\") VALUES (276, 'Bosphorus Anatolian Rock');\n" +
                "INSERT INTO \"B_TRACK\" (\"TRACKID\", \"NAME\", \"ARTISTID\", \"UNITPRICE\") VALUES (3504, 'Mediterranean Breeze', 276, 1.29);\n" +
                "UPDATE \"B_TRACK\" SET \"UNITPRICE\" = 1.49 WHERE \"ARTISTID\" = 1";

        DryRunDmlCommand cmd = new DryRunDmlCommand();
        cmd.setSql(batchSql);
        cmd.setConnectionUrl(TARGET_DB_URL);
        cmd.setTargetDbType("postgresql");
        cmd.setPreviewLimit(50);
        Map<String, Object> dryRes = dmlDryRunService.dryRun(cmd);
        assertEquals("DRY_RUN_READY", dryRes.get("status"));
        assertEquals("BATCH", dryRes.get("operationType"));
        assertEquals(3L, ((Number) dryRes.get("affectedRowCount")).longValue());
        @SuppressWarnings("unchecked")
        java.util.List<Map<String, Object>> steps = (java.util.List<Map<String, Object>>) dryRes.get("steps");
        assertEquals(3, steps.size());
        assertEquals("INSERT", steps.get(0).get("operationType"));
        assertEquals("UPDATE", steps.get(2).get("operationType"));

        // Dry-Run sirasinda DB degistirilmemis olmali (kilitlemesiz)
        try (Connection conn = DriverManager.getConnection(TARGET_DB_URL);
             Statement st = conn.createStatement();
             ResultSet rs = st.executeQuery("SELECT COUNT(*) FROM \"B_ARTIST\" WHERE \"ARTISTID\" = 276")) {
            assertTrue(rs.next());
            assertEquals(0, rs.getInt(1));
        }

        // Confirm -> tek @Transactional blokta 3 adim atomik uygulanmali
        String token = String.valueOf(dryRes.get("dryRunToken"));
        Map<String, Object> confRes = dmlDryRunService.confirm(token, "admin");
        assertEquals("CONFIRMED", confRes.get("status"));
        assertEquals(3, confRes.get("affectedRowCount"));

        try (Connection conn = DriverManager.getConnection(TARGET_DB_URL);
             Statement st = conn.createStatement()) {
            try (ResultSet rs = st.executeQuery("SELECT \"NAME\" FROM \"B_ARTIST\" WHERE \"ARTISTID\" = 276")) {
                assertTrue(rs.next());
                assertEquals("Bosphorus Anatolian Rock", rs.getString(1));
            }
            try (ResultSet rs = st.executeQuery("SELECT \"UNITPRICE\" FROM \"B_TRACK\" WHERE \"TRACKID\" = 10")) {
                assertTrue(rs.next());
                assertEquals(0, new java.math.BigDecimal("1.49").compareTo(rs.getBigDecimal(1)));
            }
        }
    }

    @Test
    public void documentImportPreservesExplicitPkAndPropagatesAutoGeneratedFkToInsertAndUpdate() throws Exception {
        try (Connection conn = DriverManager.getConnection(TARGET_DB_URL);
             Statement st = conn.createStatement()) {
            st.execute("DROP TABLE IF EXISTS \"FK_CUSTOMER\"");
            st.execute("DROP TABLE IF EXISTS \"FK_EMPLOYEE\"");
            st.execute("CREATE TABLE \"FK_EMPLOYEE\" (\"EMPLOYEEID\" INT AUTO_INCREMENT PRIMARY KEY, \"NAME\" VARCHAR(100))");
            st.execute("CREATE TABLE \"FK_CUSTOMER\" (\"CUSTOMERID\" INT AUTO_INCREMENT PRIMARY KEY, \"COMPANY\" VARCHAR(100), \"SUPPORTREPID\" INT NOT NULL, " +
                    "CONSTRAINT \"FK_CUST_EMP\" FOREIGN KEY (\"SUPPORTREPID\") REFERENCES \"FK_EMPLOYEE\"(\"EMPLOYEEID\"))");
            st.execute("INSERT INTO \"FK_EMPLOYEE\" (\"EMPLOYEEID\", \"NAME\") VALUES (1, 'Existing Rep')");
            st.execute("INSERT INTO \"FK_CUSTOMER\" (\"COMPANY\", \"SUPPORTREPID\") VALUES ('Legacy Corp', 1)");
        }

        // Senaryo 1: Kullanici acikca EMPLOYEEID=9 gonderdi -> 9 korunmali (ORA-02291 olmamali!)
        java.util.List<Map<String, Object>> explicitOps = new java.util.ArrayList<>();
        Map<String, Object> emp1 = new java.util.LinkedHashMap<>();
        emp1.put("step_order", 1);
        emp1.put("role", "parent");
        emp1.put("table", "FK_EMPLOYEE");
        emp1.put("action", "INSERT");
        Map<String, Object> emp1Rec = new java.util.LinkedHashMap<>();
        emp1Rec.put("EMPLOYEEID", 9);
        emp1Rec.put("NAME", "Deniz Karahan");
        emp1.put("record", emp1Rec);
        explicitOps.add(emp1);

        Map<String, Object> cust1 = new java.util.LinkedHashMap<>();
        cust1.put("step_order", 2);
        cust1.put("role", "child");
        cust1.put("table", "FK_CUSTOMER");
        cust1.put("action", "INSERT");
        java.util.List<Map<String, Object>> cust1Recs = new java.util.ArrayList<>();
        Map<String, Object> cRow = new java.util.LinkedHashMap<>();
        cRow.put("COMPANY", "Toros Lojistik");
        cRow.put("SUPPORTREPID", 9);
        cust1Recs.add(cRow);
        cust1.put("records", cust1Recs);
        explicitOps.add(cust1);

        Map<String, Object> upd1 = new java.util.LinkedHashMap<>();
        upd1.put("step_order", 3);
        upd1.put("role", "mutation");
        upd1.put("table", "FK_CUSTOMER");
        upd1.put("action", "UPDATE");
        Map<String, Object> set1 = new java.util.LinkedHashMap<>();
        set1.put("SUPPORTREPID", 9);
        upd1.put("set_values", set1);
        java.util.List<Map<String, Object>> flt1 = new java.util.ArrayList<>();
        Map<String, Object> f1 = new java.util.LinkedHashMap<>();
        f1.put("sutun", "COMPANY");
        f1.put("deger", "Legacy Corp");
        flt1.add(f1);
        upd1.put("filters", flt1);
        explicitOps.add(upd1);

        Map<String, Object> res1 = dmlDryRunService.executeDocumentImport(
                TARGET_DB_URL, "postgresql", "ik.pdf", explicitOps, "admin", "tr");
        assertEquals("CONFIRMED", res1.get("status"));
        assertEquals(3, res1.get("affectedRowCount"));

        // 1-Click Undo (Ters FK Sirasi: once Legacy Corp SUPPORTREPID=1'e doner, sonra Toros silinir, en son Deniz Karahan silinir)
        Long docAuditId = ((Number) res1.get("auditId")).longValue();
        Map<String, Object> undoDocRes = dmlDryRunService.undo(docAuditId, "admin");
        assertEquals("UNDONE", undoDocRes.get("status"));
        assertEquals(3, undoDocRes.get("restoredRowCount"));

        try (Connection conn = DriverManager.getConnection(TARGET_DB_URL);
             Statement st = conn.createStatement()) {
            try (ResultSet rs = st.executeQuery("SELECT \"SUPPORTREPID\" FROM \"FK_CUSTOMER\" WHERE \"COMPANY\" = 'Legacy Corp'")) {
                assertTrue(rs.next());
                assertEquals(1, rs.getInt(1));
            }
            try (ResultSet rs = st.executeQuery("SELECT COUNT(*) FROM \"FK_CUSTOMER\" WHERE \"COMPANY\" = 'Toros Lojistik'")) {
                assertTrue(rs.next());
                assertEquals(0, rs.getInt(1));
            }
            try (ResultSet rs = st.executeQuery("SELECT COUNT(*) FROM \"FK_EMPLOYEE\" WHERE \"EMPLOYEEID\" = 9")) {
                assertTrue(rs.next());
                assertEquals(0, rs.getInt(1));
            }
        }

        // Senaryo 2: EMPLOYEEID bos geldiginde -> RETURN_GENERATED_KEYS ile uretilen gercek ID hem child INSERT hem UPDATE'e dinamik baglanmali
        java.util.List<Map<String, Object>> autoOps = new java.util.ArrayList<>();
        Map<String, Object> emp2 = new java.util.LinkedHashMap<>();
        emp2.put("step_order", 1);
        emp2.put("role", "parent");
        emp2.put("table", "FK_EMPLOYEE");
        emp2.put("action", "INSERT");
        Map<String, Object> emp2Rec = new java.util.LinkedHashMap<>();
        emp2Rec.put("EMPLOYEEID", "");
        emp2Rec.put("NAME", "Auto Generated Rep");
        emp2.put("record", emp2Rec);
        autoOps.add(emp2);

        Map<String, Object> cust2 = new java.util.LinkedHashMap<>();
        cust2.put("step_order", 2);
        cust2.put("role", "child");
        cust2.put("table", "FK_CUSTOMER");
        cust2.put("action", "INSERT");
        java.util.List<Map<String, Object>> cust2Recs = new java.util.ArrayList<>();
        Map<String, Object> cRow2 = new java.util.LinkedHashMap<>();
        cRow2.put("COMPANY", "Akdeniz Enerji");
        cRow2.put("SUPPORTREPID", 9999); // Placeholder -> gercek uretilen ID ile degismeli!
        cust2Recs.add(cRow2);
        cust2.put("records", cust2Recs);
        autoOps.add(cust2);

        Map<String, Object> upd2 = new java.util.LinkedHashMap<>();
        upd2.put("step_order", 3);
        upd2.put("role", "mutation");
        upd2.put("table", "FK_CUSTOMER");
        upd2.put("action", "UPDATE");
        Map<String, Object> set2 = new java.util.LinkedHashMap<>();
        set2.put("SUPPORTREPID", 9999); // Placeholder -> gercek uretilen ID ile degismeli!
        upd2.put("set_values", set2);
        upd2.put("filters", flt1);
        autoOps.add(upd2);

        Map<String, Object> res2 = dmlDryRunService.executeDocumentImport(
                TARGET_DB_URL, "postgresql", "ik_auto.pdf", autoOps, "admin", "tr");
        assertEquals("CONFIRMED", res2.get("status"));
        assertEquals(3, res2.get("affectedRowCount"));

        try (Connection conn = DriverManager.getConnection(TARGET_DB_URL);
             Statement st = conn.createStatement()) {
            int autoEmpId;
            try (ResultSet rs = st.executeQuery("SELECT \"EMPLOYEEID\" FROM \"FK_EMPLOYEE\" WHERE \"NAME\" = 'Auto Generated Rep'")) {
                assertTrue(rs.next());
                autoEmpId = rs.getInt(1);
            }
            try (ResultSet rs = st.executeQuery("SELECT \"SUPPORTREPID\" FROM \"FK_CUSTOMER\" WHERE \"COMPANY\" = 'Akdeniz Enerji'")) {
                assertTrue(rs.next());
                assertEquals(autoEmpId, rs.getInt(1));
            }
            try (ResultSet rs = st.executeQuery("SELECT \"SUPPORTREPID\" FROM \"FK_CUSTOMER\" WHERE \"COMPANY\" = 'Legacy Corp'")) {
                assertTrue(rs.next());
                assertEquals(autoEmpId, rs.getInt(1));
            }
        }
    }

    @Test
    public void batchAutoIncrementInsertConfirmAndUndoRestoresState() throws Exception {
        try (Connection conn = DriverManager.getConnection(TARGET_DB_URL);
             Statement st = conn.createStatement()) {
            st.execute("DROP TABLE IF EXISTS \"AUTO_TRACK\"");
            st.execute("DROP TABLE IF EXISTS \"AUTO_ALBUM\"");
            st.execute("CREATE TABLE \"AUTO_ALBUM\" (\"ID\" INT AUTO_INCREMENT PRIMARY KEY, \"TITLE\" VARCHAR(100) NOT NULL)");
            st.execute("CREATE TABLE \"AUTO_TRACK\" (\"ID\" INT AUTO_INCREMENT PRIMARY KEY, \"NAME\" VARCHAR(100) NOT NULL, \"ALBUM_ID\" INT NOT NULL, FOREIGN KEY (\"ALBUM_ID\") REFERENCES \"AUTO_ALBUM\"(\"ID\"))");
            st.execute("INSERT INTO \"AUTO_ALBUM\" (\"TITLE\") VALUES ('Existing Album')");
        }

        DryRunDmlCommand cmd = new DryRunDmlCommand();
        cmd.setSql(
                "INSERT INTO \"AUTO_ALBUM\" (\"TITLE\") VALUES ('New Album');\n"
                + "INSERT INTO \"AUTO_TRACK\" (\"NAME\", \"ALBUM_ID\") VALUES ('Intro Track', (SELECT MAX(\"ID\") FROM \"AUTO_ALBUM\"))"
        );
        cmd.setConnectionUrl(TARGET_DB_URL);
        cmd.setTargetDbType("postgresql");

        Map<String, Object> dryRunRes = dmlDryRunService.dryRun(cmd);
        assertEquals("DRY_RUN_READY", dryRunRes.get("status"));
        String token = (String) dryRunRes.get("dryRunToken");
        assertNotNull(token);

        Map<String, Object> confirmRes = dmlDryRunService.confirm(token, "admin");
        assertEquals("CONFIRMED", confirmRes.get("status"));
        assertEquals(2, confirmRes.get("affectedRowCount"));
        Long auditId = ((Number) confirmRes.get("auditId")).longValue();

        // Verify both rows were inserted
        try (Connection conn = DriverManager.getConnection(TARGET_DB_URL);
             Statement st = conn.createStatement()) {
            try (ResultSet rs = st.executeQuery("SELECT COUNT(*) FROM \"AUTO_ALBUM\"")) {
                assertTrue(rs.next());
                assertEquals(2, rs.getInt(1));
            }
            try (ResultSet rs = st.executeQuery("SELECT COUNT(*) FROM \"AUTO_TRACK\"")) {
                assertTrue(rs.next());
                assertEquals(1, rs.getInt(1));
            }
        }

        // 1-Click Undo must delete child AUTO_TRACK first, then parent AUTO_ALBUM
        Map<String, Object> undoRes = dmlDryRunService.undo(auditId, "admin");
        assertEquals("UNDONE", undoRes.get("status"));
        assertEquals(2, undoRes.get("restoredRowCount"));

        try (Connection conn = DriverManager.getConnection(TARGET_DB_URL);
             Statement st = conn.createStatement()) {
            try (ResultSet rs = st.executeQuery("SELECT COUNT(*) FROM \"AUTO_ALBUM\"")) {
                assertTrue(rs.next());
                assertEquals(1, rs.getInt(1));
            }
            try (ResultSet rs = st.executeQuery("SELECT COUNT(*) FROM \"AUTO_TRACK\"")) {
                assertTrue(rs.next());
                assertEquals(0, rs.getInt(1));
            }
        }
    }

    @Test
    public void updateAndDeleteUndoWithMicrosecondTimestampAndLegacyDateMap() throws Exception {
        // 1) Fractional-second & legacy Map/List parsing checks
        java.time.LocalDateTime parsedUs = DmlSchemaHelper.parseFlexibleDateTime("2026-12-23T23:54:36.271311");
        assertNotNull(parsedUs);
        assertEquals(271311000, parsedUs.getNano());

        java.time.LocalDateTime parsedTz = DmlSchemaHelper.parseFlexibleDateTime("2026-12-23T20:50:18.123+0000");
        assertNotNull(parsedTz);
        assertEquals(123000000, parsedTz.getNano());

        Map<String, Object> legacyMap = new java.util.LinkedHashMap<>();
        legacyMap.put("year", 2026);
        legacyMap.put("monthValue", 6);
        legacyMap.put("dayOfMonth", 1);
        legacyMap.put("hour", 12);
        legacyMap.put("minute", 30);
        legacyMap.put("second", 45);
        legacyMap.put("nano", 0);
        java.time.LocalDateTime fromMap = DmlSchemaHelper.coerceToLocalDateTime(legacyMap);
        assertEquals(java.time.LocalDateTime.of(2026, 6, 1, 12, 30, 45), fromMap);

        // 2) End-to-end UPDATE + DELETE 1-Click Undo on a table with TIMESTAMP column
        try (Connection conn = DriverManager.getConnection(TARGET_DB_URL);
             Statement st = conn.createStatement()) {
            st.execute("DROP TABLE IF EXISTS \"TS_EVENTS\"");
            st.execute("CREATE TABLE \"TS_EVENTS\" (\"ID\" INT PRIMARY KEY, \"STATUS\" VARCHAR(20), \"AMOUNT\" DECIMAL(10,2), \"CREATED_AT\" TIMESTAMP)");
            st.execute("INSERT INTO \"TS_EVENTS\" VALUES (1, 'PENDING', 100.00, TIMESTAMP '2026-12-23 23:54:36.271311')");
        }

        // UPDATE -> confirm -> undo
        DryRunDmlCommand updCmd = new DryRunDmlCommand();
        updCmd.setSql("UPDATE \"TS_EVENTS\" SET \"STATUS\" = 'ARCHIVED', \"AMOUNT\" = 200.00 WHERE \"ID\" = 1");
        updCmd.setConnectionUrl(TARGET_DB_URL);
        updCmd.setTargetDbType("postgresql");

        Map<String, Object> updDry = dmlDryRunService.dryRun(updCmd);
        Map<String, Object> updConfirm = dmlDryRunService.confirm((String) updDry.get("dryRunToken"), "admin");
        Long updAuditId = ((Number) updConfirm.get("auditId")).longValue();

        Map<String, Object> updUndo = dmlDryRunService.undo(updAuditId, "admin");
        assertEquals("UNDONE", updUndo.get("status"));
        assertEquals(1, updUndo.get("restoredRowCount"));

        // DELETE -> confirm -> undo
        DryRunDmlCommand delCmd = new DryRunDmlCommand();
        delCmd.setSql("DELETE FROM \"TS_EVENTS\" WHERE \"ID\" = 1");
        delCmd.setConnectionUrl(TARGET_DB_URL);
        delCmd.setTargetDbType("postgresql");

        Map<String, Object> delDry = dmlDryRunService.dryRun(delCmd);
        Map<String, Object> delConfirm = dmlDryRunService.confirm((String) delDry.get("dryRunToken"), "admin");
        Long delAuditId = ((Number) delConfirm.get("auditId")).longValue();

        Map<String, Object> delUndo = dmlDryRunService.undo(delAuditId, "admin");
        assertEquals("UNDONE", delUndo.get("status"));
        assertEquals(1, delUndo.get("restoredRowCount"));

        try (Connection conn = DriverManager.getConnection(TARGET_DB_URL);
             Statement st = conn.createStatement();
             ResultSet rs = st.executeQuery("SELECT \"STATUS\", \"CREATED_AT\" FROM \"TS_EVENTS\" WHERE \"ID\" = 1")) {
            assertTrue(rs.next());
            assertEquals("PENDING", rs.getString(1));
            assertEquals(java.sql.Timestamp.valueOf("2026-12-23 23:54:36.271311"), rs.getTimestamp(2));
        }
    }

    private String loginAndGetToken(String username, String password) throws Exception {
        String body = String.format("{\"username\":\"%s\",\"password\":\"%s\"}", username, password);
        MvcResult result = mockMvc.perform(post("/api/v1/auth/login")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(body))
                .andExpect(status().isOk())
                .andReturn();
        return objectMapper.readTree(result.getResponse().getContentAsString()).get("token").asText();
    }

    private String queryCityById(int id) throws Exception {
        try (Connection conn = DriverManager.getConnection(TARGET_DB_URL);
             Statement st = conn.createStatement();
             ResultSet rs = st.executeQuery("SELECT \"CITY\" FROM \"CUSTOMERS\" WHERE \"ID\" = " + id)) {
            return rs.next() ? rs.getString(1) : null;
        }
    }
}
