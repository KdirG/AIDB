package com.example.controller;

import com.example.core.command.DryRunDmlCommand;
import com.example.database.entity.DatabaseEntity;
import com.example.database.entity.User;
import com.example.database.repository.DatabaseRepository;
import com.example.database.repository.UserRepository;
import com.example.service.DmlDryRunService;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.web.bind.annotation.*;

import java.util.Collections;
import java.util.Map;

@RestController
@RequestMapping("/api/dml")
@CrossOrigin(origins = {"http://localhost:3000", "http://localhost:3001", "tauri://localhost"})
public class DmlController {

    @Autowired
    private DmlDryRunService dmlDryRunService;

    @Autowired
    private UserRepository userRepository;

    @Autowired
    private DatabaseRepository databaseRepository;

    /**
     * Kilitlemesiz DML Dry-Run önizleme endpoint'i.
     */
    @PostMapping("/dry-run")
    public ResponseEntity<?> dryRun(@RequestBody DryRunDmlCommand command) {
        try {
            User user = resolveCurrentUser();
            String role = resolveCurrentRole();

            if (!canModify(role, user)) {
                return ResponseEntity.status(HttpStatus.FORBIDDEN)
                        .body(Collections.singletonMap("error", "DML işlemleri için yazma (canModify) veya ADMIN yetkisi gereklidir."));
            }

            if (command.getDbId() != null) {
                DatabaseEntity selectedDb = databaseRepository.findById(command.getDbId())
                        .orElseThrow(() -> new IllegalArgumentException("Seçilen veritabanı bulunamadı."));
                boolean hasAccess = role.toUpperCase().contains("ADMIN") || user.getAllowedDatabases().stream()
                        .anyMatch(db -> db.getId().equals(selectedDb.getId()));
                if (!hasAccess) {
                    return ResponseEntity.status(HttpStatus.FORBIDDEN)
                            .body(Collections.singletonMap("error", "Bu veritabanına erişim yetkiniz bulunmamaktadır."));
                }
                command.setConnectionUrl(selectedDb.getConnectionUrl());
                command.setTargetDbType(selectedDb.getDbType());
            }

            command.setUserId(user.getUsername());
            command.setUserRole(role);

            Map<String, Object> result = dmlDryRunService.dryRun(command);
            return ResponseEntity.ok(result);
        } catch (SecurityException se) {
            return ResponseEntity.status(HttpStatus.FORBIDDEN)
                    .body(Collections.singletonMap("error", se.getMessage()));
        } catch (IllegalArgumentException iae) {
            return ResponseEntity.badRequest()
                    .body(Collections.singletonMap("error", iae.getMessage()));
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(Collections.singletonMap("error", e.getMessage()));
        }
    }

    /**
     * Dry-Run sonrası kullanıcı onayı ile DML sorgusunu kısa @Transactional blokta yürütür
     * ve eski satırları JSON olarak DmlAuditLog tablosuna kaydeder.
     */
    @PostMapping("/confirm/{token}")
    public ResponseEntity<?> confirm(@PathVariable("token") String token) {
        try {
            User user = resolveCurrentUser();
            String role = resolveCurrentRole();

            if (!canModify(role, user)) {
                return ResponseEntity.status(HttpStatus.FORBIDDEN)
                        .body(Collections.singletonMap("error", "Bu işlemi onaylamak için yetkiniz bulunmamaktadır."));
            }

            Map<String, Object> result = dmlDryRunService.confirm(token, user.getUsername());
            return ResponseEntity.ok(result);
        } catch (IllegalArgumentException iae) {
            return ResponseEntity.badRequest()
                    .body(Collections.singletonMap("error", iae.getMessage()));
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(Collections.singletonMap("error", e.getMessage()));
        }
    }

    /**
     * 1-Click Undo: DmlAuditLog kaydındaki eski JSON verisini kullanarak
     * onaylanmış UPDATE veya DELETE işlemini tek tıkla geri alır.
     */
    @PostMapping("/undo/{auditId}")
    public ResponseEntity<?> undo(@PathVariable("auditId") Long auditId) {
        try {
            User user = resolveCurrentUser();
            String role = resolveCurrentRole();

            if (!canModify(role, user)) {
                return ResponseEntity.status(HttpStatus.FORBIDDEN)
                        .body(Collections.singletonMap("error", "Geri alma (Undo) işlemi için yetkiniz bulunmamaktadır."));
            }

            Map<String, Object> result = dmlDryRunService.undo(auditId, user.getUsername());
            return ResponseEntity.ok(result);
        } catch (IllegalArgumentException | IllegalStateException ex) {
            return ResponseEntity.badRequest()
                    .body(Collections.singletonMap("error", ex.getMessage()));
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(Collections.singletonMap("error", e.getMessage()));
        }
    }

    /**
     * Document-to-DB kilitlemesiz coklu islem (Multi-Operation Batch) onizleme endpoint'i.
     */
    @PostMapping("/document-import/preview")
    @SuppressWarnings("unchecked")
    public ResponseEntity<?> previewDocumentImportBatch(@RequestBody Map<String, Object> payload) {
        try {
            String language = payload.get("language") != null ? String.valueOf(payload.get("language")) : "tr";
            boolean isEn = "en".equalsIgnoreCase(language);

            User user = resolveCurrentUser();
            String role = resolveCurrentRole();
            if (!canModify(role, user)) {
                return ResponseEntity.status(HttpStatus.FORBIDDEN)
                        .body(Collections.singletonMap("error", isEn
                                ? "Permission denied: Write access is required."
                                : "Yetki reddedildi: Yazma yetkisi gereklidir."));
            }

            String connectionUrl = payload.get("connectionUrl") != null ? String.valueOf(payload.get("connectionUrl")) : null;
            String dbType = payload.get("targetDbType") != null ? String.valueOf(payload.get("targetDbType")) : null;
            if (payload.get("dbId") instanceof Number) {
                Long dbId = ((Number) payload.get("dbId")).longValue();
                DatabaseEntity selectedDb = databaseRepository.findById(dbId)
                        .orElseThrow(() -> new IllegalArgumentException(isEn
                                ? "Selected database not found."
                                : "Seçilen veritabanı bulunamadı."));
                connectionUrl = selectedDb.getConnectionUrl();
                dbType = selectedDb.getDbType();
            }

            String filename = payload.get("filename") != null ? String.valueOf(payload.get("filename")) : "document";
            java.util.List<Map<String, Object>> operations = (java.util.List<Map<String, Object>>) payload.get("operations");

            Map<String, Object> result = dmlDryRunService.previewDocumentImportBatch(
                    connectionUrl, dbType, filename, operations, language
            );
            return ResponseEntity.ok(result);
        } catch (SecurityException se) {
            return ResponseEntity.status(HttpStatus.FORBIDDEN)
                    .body(Collections.singletonMap("error", se.getMessage()));
        } catch (IllegalArgumentException iae) {
            return ResponseEntity.badRequest()
                    .body(Collections.singletonMap("error", iae.getMessage()));
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(Collections.singletonMap("error", e.getMessage()));
        }
    }

    /**
     * Document-to-DB onay endpoint'i: Kullanicinin onizleyip duzelttigi belge verilerini
     * FK sirasina gore kisa @Transactional blokta veritabanina aktarir.
     */
    @PostMapping("/document-import/confirm")
    @SuppressWarnings("unchecked")
    public ResponseEntity<?> confirmDocumentImport(@RequestBody Map<String, Object> payload) {
        try {
            String language = payload.get("language") != null ? String.valueOf(payload.get("language")) : "tr";
            boolean isEn = "en".equalsIgnoreCase(language);

            User user = resolveCurrentUser();
            String role = resolveCurrentRole();
            if (!canModify(role, user)) {
                return ResponseEntity.status(HttpStatus.FORBIDDEN)
                        .body(Collections.singletonMap("error", isEn
                                ? "Permission denied: You do not have write permission for document-to-database import."
                                : "Belgeden veritabanına aktarım için yazma yetkiniz bulunmamaktadır."));
            }

            String connectionUrl = payload.get("connectionUrl") != null ? String.valueOf(payload.get("connectionUrl")) : null;
            String dbType = payload.get("targetDbType") != null ? String.valueOf(payload.get("targetDbType")) : null;
            if (payload.get("dbId") instanceof Number) {
                Long dbId = ((Number) payload.get("dbId")).longValue();
                DatabaseEntity selectedDb = databaseRepository.findById(dbId)
                        .orElseThrow(() -> new IllegalArgumentException(isEn
                                ? "Selected database not found."
                                : "Seçilen veritabanı bulunamadı."));
                boolean hasAccess = role.toUpperCase().contains("ADMIN") || user.getAllowedDatabases().stream()
                        .anyMatch(db -> db.getId().equals(selectedDb.getId()));
                if (!hasAccess) {
                    return ResponseEntity.status(HttpStatus.FORBIDDEN)
                            .body(Collections.singletonMap("error", isEn
                                    ? "You do not have access to this database."
                                    : "Bu veritabanına erişim yetkiniz bulunmamaktadır."));
                }
                connectionUrl = selectedDb.getConnectionUrl();
                dbType = selectedDb.getDbType();
            }

            String filename = payload.get("filename") != null ? String.valueOf(payload.get("filename")) : "document";
            java.util.List<Map<String, Object>> operations = (java.util.List<Map<String, Object>>) payload.get("operations");

            Map<String, Object> result = dmlDryRunService.executeDocumentImport(
                    connectionUrl, dbType, filename, operations, user.getUsername(), language
            );
            return ResponseEntity.ok(result);
        } catch (IllegalArgumentException iae) {
            return ResponseEntity.badRequest()
                    .body(Collections.singletonMap("error", iae.getMessage()));
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(Collections.singletonMap("error", e.getMessage()));
        }
    }

    private User resolveCurrentUser() {
        Authentication auth = SecurityContextHolder.getContext().getAuthentication();
        String username = auth.getName();
        return userRepository.findByUsername(username)
                .orElseThrow(() -> new RuntimeException("Kullanıcı bulunamadı: " + username));
    }

    private String resolveCurrentRole() {
        Authentication auth = SecurityContextHolder.getContext().getAuthentication();
        return auth.getAuthorities().iterator().next().getAuthority();
    }

    private boolean canModify(String role, User user) {
        return (role != null && role.toUpperCase().contains("ADMIN")) || (user != null && user.isCanModify());
    }
}
