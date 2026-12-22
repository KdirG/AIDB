package com.example.controller;

import com.example.core.command.BaseCommand;
import com.example.core.command.ConnectionCommand;
import com.example.core.command.DryRunDmlCommand;
import com.example.core.command.SqlQueryCommand;
import com.example.database.entity.User;
import com.example.database.entity.DatabaseEntity;
import com.example.database.entity.SystemAiConfig;
import com.example.database.repository.UserRepository;
import com.example.database.repository.DatabaseRepository;
import com.example.database.repository.SystemAiConfigRepository;
import com.example.messaging.MessageProducer;
import com.example.service.DmlDryRunService;
import com.example.service.QueryService;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.web.bind.annotation.*;

import java.util.Map;
import java.util.Set;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.DatabaseMetaData;
import java.sql.ResultSet;
import java.sql.PreparedStatement;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.List;
@RestController
@RequestMapping("/api/v1")
public class QueryController {

    @Autowired
    private MessageProducer messageProducer;

    @Autowired
    private QueryService queryService;

    @Autowired
    private DmlDryRunService dmlDryRunService;

    private final ObjectMapper objectMapper = new ObjectMapper();

    @Autowired
    private UserRepository userRepository;

    @Autowired
    private DatabaseRepository databaseRepository;

    @Autowired
    private SystemAiConfigRepository aiConfigRepository;

    @GetMapping("/databases/me")
    public ResponseEntity<?> getMyDatabases() {
        String username = SecurityContextHolder.getContext().getAuthentication().getName();
        User user = userRepository.findByUsername(username)
                .orElseThrow(() -> new RuntimeException("Kullanıcı bulunamadı."));
        return ResponseEntity.ok(user.getAllowedDatabases());
    }

    @PostMapping("/connect")
    public ResponseEntity<?> connect(@RequestBody ConnectionCommand command) {
        String username = SecurityContextHolder.getContext().getAuthentication().getName();
        String role = SecurityContextHolder.getContext().getAuthentication().getAuthorities().iterator().next().getAuthority();
        
        User user = userRepository.findByUsername(username)
                .orElseThrow(() -> new RuntimeException("Kullanıcı bulunamadı."));

        if (command.getDbId() != null) {
            DatabaseEntity selectedDb = databaseRepository.findById(command.getDbId())
                    .orElseThrow(() -> new RuntimeException("Seçilen veritabanı sistemde kayıtlı değil."));

            boolean hasAccess = role.contains("ADMIN") || user.getAllowedDatabases().stream()
                    .anyMatch(db -> db.getId().equals(selectedDb.getId()));

            if (!hasAccess) {
                return ResponseEntity.status(HttpStatus.FORBIDDEN)
                        .body(Map.of("error", "Bu veritabanına erişim yetkiniz bulunmamaktadır."));
            }
            
            command.setConnectionUrl(selectedDb.getConnectionUrl());
            command.setDbType(selectedDb.getDbType());
            command.setDatabaseName(selectedDb.getDbName());
        }

        command.setUserRole(role);
        command.setType("CONNECT");
        messageProducer.sendCommand(command);
        return ResponseEntity.ok(Map.of("requestId", command.getRequestId(), "status", "PENDING"));
    }

    @PostMapping("/drivers/status")
    public ResponseEntity<?> getDriverStatus() {
        ConnectionCommand command = new ConnectionCommand();
        command.setType("DRIVER_STATUS");
        messageProducer.sendCommand(command);
        return ResponseEntity.ok(Map.of("requestId", command.getRequestId(), "status", "PENDING"));
    }

    @PostMapping("/drivers/install")
    public ResponseEntity<?> installDriver(@RequestBody Map<String, String> payload) {
        String dbType = payload.getOrDefault("dbType", "");
        ConnectionCommand command = new ConnectionCommand();
        command.setType("INSTALL_DRIVER");
        command.setDbType(dbType);
        messageProducer.sendCommand(command);
        return ResponseEntity.ok(Map.of("requestId", command.getRequestId(), "status", "PENDING"));
    }

    @PostMapping("/query")
    public ResponseEntity<?> ask(@RequestBody SqlQueryCommand command) {
        // 1. Kullanıcı bilgilerini al
        String username = SecurityContextHolder.getContext().getAuthentication().getName();
        String role = SecurityContextHolder.getContext().getAuthentication().getAuthorities().iterator().next().getAuthority();
        
        // 2. Kullanıcıyı ve Seçtiği Veritabanını DB'den çek
        User user = userRepository.findByUsername(username)
                .orElseThrow(() -> new RuntimeException("Kullanıcı bulunamadı."));

        // Frontend'den gelen dbId'yi SqlQueryCommand içinden alıyoruz
        if (command.getDbId() == null && !role.contains("ADMIN")) {
            return ResponseEntity.badRequest().body(Map.of("error", "Veritabanı seçimi zorunludur."));
        }

        if (command.getDbId() != null) {
            DatabaseEntity selectedDb = databaseRepository.findById(command.getDbId())
                    .orElseThrow(() -> new RuntimeException("Seçilen veritabanı sistemde kayıtlı değil."));

            // 3. ✨ YETKİ KONTROLÜ (Chinook Filtresi) ✨
            // Kullanıcının allowedDatabases listesinde bu DB var mı?
            boolean hasAccess = role.contains("ADMIN") || user.getAllowedDatabases().stream()
                    .anyMatch(db -> db.getId().equals(selectedDb.getId()));

            if (!hasAccess) {
                System.out.println("[SECURITY ALERT] Yetkisiz Erişim Denemesi! Kullanıcı: " + username + " DB: " + selectedDb.getDbName());
                return ResponseEntity.status(HttpStatus.FORBIDDEN)
                        .body(Map.of("error", "Bu veritabanına erişim yetkiniz bulunmamaktadır. Lütfen yöneticiye başvurun."));
            }

            // 4. Komutu Zenginleştir (Python Worker için gerekli bilgiler)
            command.setConnectionUrl(selectedDb.getConnectionUrl()); // Python'un bağlanacağı URL
            command.setTargetDbType(selectedDb.getDbType()); // "mssql" veya "postgresql"
        }

        command.setUserId(username);
        command.setUserRole(role);
        command.setAllowDdl(user.isCanModify()); // Admin panelinden gelen DML/DDL izni
        command.setType("QUERY");

        // Dry-Run Onay (DmlAuditLog) gecmisi varsa [SYSTEM_ARCHIVE] istegini aninda yanitla
        if (command.getRawPrompt() != null && command.getRawPrompt().startsWith("[SYSTEM_ARCHIVE]")) {
            try {
                long startTs = System.currentTimeMillis();
                String payloadStr = command.getRawPrompt().replace("[SYSTEM_ARCHIVE]", "").trim();
                JsonNode node = objectMapper.readTree(payloadStr);
                String originalSql = node.path("originalSql").asText("");
                String tableName = dmlDryRunService.extractTableNameFromSql(originalSql);
                List<Map<String, Object>> auditRows = dmlDryRunService.getTableArchiveRows(tableName, 200);
                if (!auditRows.isEmpty()) {
                    long elapsed = System.currentTimeMillis() - startTs;
                    Map<String, Object> ssePayload = new java.util.LinkedHashMap<>();
                    ssePayload.put("requestId", command.getRequestId());
                    ssePayload.put("status", "SUCCESS");
                    ssePayload.put("type", "QUERY");
                    ssePayload.put("sqlType", "DQL");
                    ssePayload.put("generatedSql", "-- " + tableName + " tablosu sistem arşivi (" + auditRows.size() + " geçmiş kayıt)");
                    ssePayload.put("resultData", auditRows);
                    ssePayload.put("executionTime", elapsed);
                    ssePayload.put("answer", tableName + " tablosuna ait geçmiş kayıtlar getirildi. Listeden dilediğiniz satırı 'Geri Yükle' ile kurtarabilirsiniz.");
                    SseController.sendNotification(command.getRequestId(), objectMapper.writeValueAsString(ssePayload));
                    return ResponseEntity.ok(Map.of("requestId", command.getRequestId(), "status", "SENT"));
                }
            } catch (Exception ignored) {
                // Audit kaydi okunamazsa mevcut Python Temporal History akisina devam et
            }
        }

        // Sorgu doğrudan UPDATE veya DELETE ise kilitlemesiz DryRunDmlCommand akışına yönlendir
        BaseCommand resolvedCommand = command.resolveExecutionCommand();
        if (resolvedCommand instanceof DryRunDmlCommand) {
            if (!role.contains("ADMIN") && !user.isCanModify()) {
                return ResponseEntity.status(HttpStatus.FORBIDDEN)
                        .body(Map.of("error", "DML (UPDATE/DELETE) işlemleri için yazma yetkiniz bulunmamaktadır."));
            }
            try {
                Map<String, Object> dryRunResult = dmlDryRunService.dryRun((DryRunDmlCommand) resolvedCommand);
                return ResponseEntity.ok(dryRunResult);
            } catch (SecurityException se) {
                return ResponseEntity.status(HttpStatus.FORBIDDEN)
                        .body(Map.of("error", se.getMessage()));
            } catch (IllegalArgumentException iae) {
                return ResponseEntity.badRequest()
                        .body(Map.of("error", iae.getMessage()));
            }
        }

        // Admin tarafından belirlenen aktif AI model yapılandırmasını sunucu tarafında zorunlu uygula
        SystemAiConfig activeAi = aiConfigRepository.findFirstByActiveTrue().orElseGet(SystemAiConfig::new);
        command.setLlmProvider(activeAi.getProvider());
        command.setLlmModel(activeAi.getModelName());
        command.setLlmBaseUrl(activeAi.getBaseUrl() != null ? activeAi.getBaseUrl() : "");
        command.setLlmApiKey(activeAi.getApiKey() != null ? activeAi.getApiKey() : "");

        // Follow-up konusma gecmisini guvenli boyut ve alanlarla sinirla (maksimum son 5 tur, ham satir verisi yok)
        command.setConversationHistory(sanitizeConversationHistory(command.getConversationHistory()));

        System.out.println("[AIDB-LOG] Sorgu Yönlendiriliyor: " + command.getRawPrompt() + " | Model: " + activeAi.getProvider() + "/" + activeAi.getModelName());

        // 5. Mesajı Redis'e fırlat
        messageProducer.sendCommand(command);

        return ResponseEntity.ok(Map.of("requestId", command.getRequestId(), "status", "SENT"));
    }

    private List<Map<String, Object>> sanitizeConversationHistory(List<Map<String, Object>> rawHistory) {
        List<Map<String, Object>> clean = new java.util.ArrayList<>();
        if (rawHistory == null || rawHistory.isEmpty()) {
            return clean;
        }
        int start = Math.max(0, rawHistory.size() - 5);
        for (int i = start; i < rawHistory.size(); i++) {
            Map<String, Object> item = rawHistory.get(i);
            if (item == null) continue;
            String prompt = item.get("prompt") != null ? String.valueOf(item.get("prompt")).trim() : "";
            String sql = item.get("generatedSql") != null ? String.valueOf(item.get("generatedSql")).trim() : "";
            if (prompt.isEmpty() && sql.isEmpty()) continue;
            if (prompt.length() > 500) prompt = prompt.substring(0, 500);
            if (sql.length() > 2000) sql = sql.substring(0, 2000);
            Map<String, Object> turn = new java.util.LinkedHashMap<>();
            turn.put("prompt", prompt);
            turn.put("generatedSql", sql);
            Object colsObj = item.get("columns");
            if (colsObj instanceof List<?>) {
                List<String> cols = new java.util.ArrayList<>();
                for (Object c : (List<?>) colsObj) {
                    if (c != null && cols.size() < 25) {
                        String cs = String.valueOf(c).trim();
                        if (!cs.isEmpty()) cols.add(cs.length() > 80 ? cs.substring(0, 80) : cs);
                    }
                }
                turn.put("columns", cols);
            }
            Object rowCountObj = item.get("rowCount");
            if (rowCountObj instanceof Number) {
                turn.put("rowCount", ((Number) rowCountObj).intValue());
            }
            clean.add(turn);
        }
        return clean;
    }

    @PostMapping("/history")
    public ResponseEntity<?> getHistory(@RequestBody SqlQueryCommand command) {
        String username = SecurityContextHolder.getContext().getAuthentication().getName();
        String role = SecurityContextHolder.getContext().getAuthentication().getAuthorities().iterator().next().getAuthority();
        
        User user = userRepository.findByUsername(username)
                .orElseThrow(() -> new RuntimeException("Kullanıcı bulunamadı."));

        if (command.getDbId() == null && !role.contains("ADMIN")) {
            return ResponseEntity.badRequest().body(Map.of("error", "Veritabanı seçimi zorunludur."));
        }

        if (command.getDbId() != null) {
            DatabaseEntity selectedDb = databaseRepository.findById(command.getDbId())
                    .orElseThrow(() -> new RuntimeException("Seçilen veritabanı sistemde kayıtlı değil."));

            boolean hasAccess = role.contains("ADMIN") || user.getAllowedDatabases().stream()
                    .anyMatch(db -> db.getId().equals(selectedDb.getId()));

            if (!hasAccess) {
                return ResponseEntity.status(HttpStatus.FORBIDDEN)
                        .body(Map.of("error", "Bu veritabanına erişim yetkiniz bulunmamaktadır."));
            }

            command.setConnectionUrl(selectedDb.getConnectionUrl());
            command.setTargetDbType(selectedDb.getDbType());
        }

        command.setUserRole(role);
        command.setAllowDdl(false); // Sadece okuma (FOR SYSTEM_TIME) yapılacak
        command.setType("HISTORY_QUERY");

        System.out.println("[AIDB-LOG] Temporal History Sorgusu Yönlendiriliyor. Hedef DB: " + (command.getDbId() != null ? command.getDbId() : "Manuel"));

        // Dry-Run Onay (DmlAuditLog) gecmisi varsa satir zaman cizelgesini aninda dondur
        try {
            String tableName = dmlDryRunService.extractTableNameFromSql(command.getOriginalSql());
            List<Map<String, Object>> rowHistory = dmlDryRunService.getRowHistoryRows(tableName, command.getRowData());
            if (!rowHistory.isEmpty()) {
                Map<String, Object> ssePayload = new java.util.LinkedHashMap<>();
                ssePayload.put("requestId", command.getRequestId());
                ssePayload.put("status", "SUCCESS");
                ssePayload.put("type", "HISTORY_QUERY");
                ssePayload.put("resultData", rowHistory);
                ssePayload.put("generatedSql", "-- " + tableName + " satır geçmişi (" + rowHistory.size() + " versiyon)");
                SseController.sendNotification(command.getRequestId(), objectMapper.writeValueAsString(ssePayload));
                return ResponseEntity.ok(Map.of("requestId", command.getRequestId(), "status", "SENT"));
            }
        } catch (Exception ignored) {
        }

        messageProducer.sendCommand(command);

        return ResponseEntity.ok(Map.of("requestId", command.getRequestId(), "status", "SENT"));
    }

    // ✨ NATIVE RECOVERY SERVICE ✨
    // AI veya mesaj kuyruğu kullanmadan, doğrudan JDBC üzerinden deterministik geri yükleme.
    @PostMapping("/restore")
    public ResponseEntity<?> restoreTemporalData(@RequestBody Map<String, Object> payload) {
        try {
            String username = SecurityContextHolder.getContext().getAuthentication().getName();
            String role = SecurityContextHolder.getContext().getAuthentication().getAuthorities().iterator().next().getAuthority();
            
            User user = userRepository.findByUsername(username)
                    .orElseThrow(() -> new RuntimeException("Kullanıcı bulunamadı."));

            Number dbIdNum = (Number) payload.get("dbId");
            if (dbIdNum == null) return ResponseEntity.badRequest().body(Map.of("error", "Veritabanı seçimi zorunludur."));
            
            Long dbId = dbIdNum.longValue();
            DatabaseEntity selectedDb = databaseRepository.findById(dbId)
                    .orElseThrow(() -> new RuntimeException("Veritabanı bulunamadı."));

            boolean hasAccess = role.contains("ADMIN") || user.getAllowedDatabases().stream()
                    .anyMatch(db -> db.getId().equals(selectedDb.getId()));

            if (!hasAccess) {
                return ResponseEntity.status(HttpStatus.FORBIDDEN).body(Map.of("error", "Erişim yetkiniz yok."));
            }

            String originalSql = (String) payload.get("originalSql");
            Map<String, Object> rowData = (Map<String, Object>) payload.get("rowData");

            // 1. Tablo ismini Regex ile bul
            Pattern pattern = Pattern.compile("FROM\\s+\\[?([\\w\\u00C0-\\u017F]+)\\]?", Pattern.CASE_INSENSITIVE);
            Matcher matcher = pattern.matcher(originalSql);
            if (!matcher.find()) throw new RuntimeException("Tablo adı bulunamadı.");
            String tableName = matcher.group(1);

            // 2. Doğrudan JDBC Bağlantısı Kur (Native)
            try (Connection conn = DriverManager.getConnection(selectedDb.getConnectionUrl())) {
                
                // 3. PK (Primary Key) Bul (DatabaseMetaData üzerinden kesin sonuç)
                DatabaseMetaData meta = conn.getMetaData();
                ResultSet pkRs = meta.getPrimaryKeys(null, null, tableName);
                String pkColumn = null;
                if (pkRs.next()) {
                    pkColumn = pkRs.getString("COLUMN_NAME");
                } else {
                    pkColumn = rowData.keySet().iterator().next(); // Fallback
                }
                
                Object pkValue = rowData.get(pkColumn);
                if (pkValue == null) throw new RuntimeException("Primary Key değeri eksik.");

                // 4. PreparedStatement İnşası (SQL Injection İmkansız, Çoklu DB Quoting)
                String dbTypeLower = selectedDb.getDbType() != null ? selectedDb.getDbType().toLowerCase() : "mssql";
                String qStart = dbTypeLower.contains("mysql") ? "`" : (dbTypeLower.contains("postgres") || dbTypeLower.contains("oracle") || dbTypeLower.contains("firebird")) ? "\"" : "[";
                String qEnd = dbTypeLower.contains("mysql") ? "`" : (dbTypeLower.contains("postgres") || dbTypeLower.contains("oracle") || dbTypeLower.contains("firebird")) ? "\"" : "]";

                StringBuilder sqlBuilder = new StringBuilder("UPDATE " + qStart + tableName + qEnd + " SET ");
                List<String> keys = new java.util.ArrayList<>();
                
                for (String key : rowData.keySet()) {
                    if (key.equalsIgnoreCase("SysStartTime") || key.equalsIgnoreCase("SysEndTime") || key.equalsIgnoreCase(pkColumn)) {
                        continue;
                    }
                    keys.add(key);
                    sqlBuilder.append(qStart).append(key).append(qEnd).append(" = ?, ");
                }
                
                // Son virgülü sil
                sqlBuilder.setLength(sqlBuilder.length() - 2);
                sqlBuilder.append(" WHERE ").append(qStart).append(pkColumn).append(qEnd).append(" = ?");

                System.out.println("[Native Recovery] Executing: " + sqlBuilder.toString());

                // 5. Parametreleri Yükle ve Çalıştır (Data Object Mapping)
                try (PreparedStatement pstmt = conn.prepareStatement(sqlBuilder.toString())) {
                    int paramIndex = 1;
                    for (String key : keys) {
                        pstmt.setObject(paramIndex++, rowData.get(key));
                    }
                    pstmt.setObject(paramIndex, pkValue); // WHERE PK = ?
                    
                    int affectedRows = pstmt.executeUpdate();
                    
                    return ResponseEntity.ok(Map.of(
                        "status", "SUCCESS", 
                        "message", affectedRows + " satır başarıyla sistem arşivinden (Native) geri yüklendi."
                    ));
                }
            }
        } catch (Exception e) {
            System.err.println("[Native Recovery Error] " + e.getMessage());
            return ResponseEntity.status(500).body(Map.of("error", e.getMessage()));
        }
    }

    @PostMapping("/query/confirm")
    public ResponseEntity<?> confirmQuery(@RequestBody Map<String, String> request) {
        String requestId = request.get("requestId");
        String editedSql = request.get("editedSql");
        String username = SecurityContextHolder.getContext().getAuthentication().getName();
        String role = SecurityContextHolder.getContext().getAuthentication().getAuthorities().iterator().next().getAuthority();

        User user = userRepository.findByUsername(username)
                .orElseThrow(() -> new RuntimeException("Kullanıcı bulunamadı."));

        boolean success = queryService.confirmAndExecute(requestId, role, user.isCanModify(), editedSql);

        if (success) {
            return ResponseEntity.ok(Map.of("message", "İşlem onaylandı, yürütülüyor..."));
        } else {
            return ResponseEntity.status(HttpStatus.FORBIDDEN)
                    .body(Map.of("error", "Bu işlem için yetkiniz yok veya sorgu süresi doldu."));
        }
    }

    @PostMapping("/query/reject")
    public ResponseEntity<?> rejectQuery(@RequestBody Map<String, String> request) {
        String requestId = request.get("requestId");
        String username = SecurityContextHolder.getContext().getAuthentication().getName();
        String role = SecurityContextHolder.getContext().getAuthentication().getAuthorities().iterator().next().getAuthority();

        User user = userRepository.findByUsername(username)
                .orElseThrow(() -> new RuntimeException("Kullanıcı bulunamadı."));

        boolean success = queryService.rejectQuery(requestId, role, user.isCanModify());

        if (success) {
            return ResponseEntity.ok(Map.of("message", "İşlem başarıyla iptal edildi."));
        } else {
            return ResponseEntity.status(HttpStatus.FORBIDDEN)
                    .body(Map.of("error", "Bu işlem için yetkiniz yok veya işlem zaten iptal edilmiş."));
        }
    }

    @PostMapping("/query/cancel/{requestId}")
    public ResponseEntity<?> cancelRunningQuery(@PathVariable String requestId) {
        if (requestId == null || requestId.trim().isEmpty()) {
            return ResponseEntity.badRequest().body(Map.of("error", "Geçersiz requestId."));
        }
        String username = SecurityContextHolder.getContext().getAuthentication().getName();
        System.out.println("[AIDB-CANCEL] Kullanıcı sorguyu durdurdu: " + username + " | ID: " + requestId);

        queryService.cancelRunningQuery(requestId);
        SseController.completeAndRemove(requestId);

        return ResponseEntity.ok(Map.of("requestId", requestId, "status", "CANCELLED"));
    }
}