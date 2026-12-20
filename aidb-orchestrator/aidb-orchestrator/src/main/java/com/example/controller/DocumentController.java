package com.example.controller;

import org.springframework.core.io.Resource;
import org.springframework.core.io.UrlResource;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.multipart.MultipartFile;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.nio.file.StandardCopyOption;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.stream.Stream;

@RestController
@RequestMapping("/api/docs")
@CrossOrigin(origins = {"http://localhost:3000", "http://localhost:3001", "tauri://localhost"})
public class DocumentController {

    private static final Set<String> ALLOWED_EXTENSIONS = new HashSet<>(Arrays.asList(
            ".txt", ".csv", ".json", ".xml", ".md", ".log", ".pdf", ".png", ".jpg", ".jpeg"
    ));

    private Path resolveSharedDocsRoot() throws IOException {
        String envDir = System.getenv("AIDB_SHARED_DOCS_DIR");
        Path root;
        if (envDir != null && !envDir.trim().isEmpty()) {
            root = Paths.get(envDir.trim()).toAbsolutePath().normalize();
        } else {
            Path cwdShared = Paths.get("shared-docs").toAbsolutePath().normalize();
            Path repoShared = Paths.get("..", "..", "shared-docs").toAbsolutePath().normalize();
            if (Files.isDirectory(cwdShared)) {
                root = cwdShared;
            } else if (Files.isDirectory(repoShared)) {
                root = repoShared;
            } else if (Files.isDirectory(Paths.get("..", "..").toAbsolutePath().normalize().resolve("aidb-orchestrator"))) {
                root = repoShared;
            } else {
                root = cwdShared;
            }
        }
        if (!Files.exists(root)) {
            Files.createDirectories(root);
        }
        return root;
    }

    private Path resolveSafeFilePath(Path root, String filename) {
        if (filename == null || filename.trim().isEmpty()) {
            throw new SecurityException("Geçersiz dosya adı.");
        }
        String trimmed = filename.trim();
        if (trimmed.contains("..") || trimmed.contains("/") || trimmed.contains("\\") || trimmed.contains("\0")) {
            throw new SecurityException("Güvenlik ihlali: Geçersiz dosya yolu (Path Traversal engellendi).");
        }
        Path resolved = root.resolve(trimmed).normalize();
        if (!resolved.startsWith(root) || !root.equals(resolved.getParent())) {
            throw new SecurityException("Güvenlik ihlali: İzin verilen belge dizini dışına erişilemez.");
        }
        return resolved;
    }

    private String sanitizeFilename(String originalFilename) {
        if (originalFilename == null || originalFilename.trim().isEmpty()) {
            throw new SecurityException("Dosya adı boş olamaz.");
        }
        String raw = originalFilename.trim();
        if (raw.contains("..") || raw.contains("/") || raw.contains("\\") || raw.contains("\0")) {
            throw new SecurityException("Güvenlik ihlali: Dosya adı geçersiz karakter içeriyor.");
        }
        return raw;
    }

    private String extractExtension(String filename) {
        int dot = filename.lastIndexOf('.');
        return dot >= 0 ? filename.substring(dot).toLowerCase() : "";
    }

    @PostMapping("/upload")
    public ResponseEntity<?> uploadDocument(@RequestParam("file") MultipartFile file) {
        try {
            if (file == null || file.isEmpty()) {
                return ResponseEntity.badRequest()
                        .body(Collections.singletonMap("error", "Yüklenecek dosya boş olamaz."));
            }
            String filename = sanitizeFilename(file.getOriginalFilename());
            String ext = extractExtension(filename);
            if (!ALLOWED_EXTENSIONS.contains(ext)) {
                return ResponseEntity.badRequest()
                        .body(Collections.singletonMap(
                                "error",
                                "Desteklenmeyen dosya türü (" + ext + "). İzin verilenler: .txt, .csv, .json, .xml, .md, .log, .pdf, .png, .jpg, .jpeg"
                        ));
            }

            Path root = resolveSharedDocsRoot();
            Path target = resolveSafeFilePath(root, filename);
            Files.copy(file.getInputStream(), target, StandardCopyOption.REPLACE_EXISTING);

            Map<String, Object> result = new LinkedHashMap<>();
            result.put("status", "UPLOADED");
            result.put("filename", filename);
            result.put("size", Files.size(target));
            result.put("lastModified", Files.getLastModifiedTime(target).toInstant().toString());
            return ResponseEntity.ok(result);
        } catch (SecurityException se) {
            return ResponseEntity.status(HttpStatus.FORBIDDEN)
                    .body(Collections.singletonMap("error", se.getMessage()));
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(Collections.singletonMap("error", "Dosya yüklenemedi: " + e.getMessage()));
        }
    }

    @GetMapping("/list")
    public ResponseEntity<?> listDocuments() {
        try {
            Path root = resolveSharedDocsRoot();
            List<Map<String, Object>> files = new ArrayList<>();
            try (Stream<Path> stream = Files.list(root)) {
                stream.filter(Files::isRegularFile).forEach(path -> {
                    try {
                        Map<String, Object> item = new LinkedHashMap<>();
                        item.put("filename", path.getFileName().toString());
                        item.put("size", Files.size(path));
                        Instant modified = Files.getLastModifiedTime(path).toInstant();
                        item.put("lastModified", modified.toString());
                        files.add(item);
                    } catch (IOException ignored) {
                    }
                });
            }
            files.sort(Comparator.comparing((Map<String, Object> m) -> String.valueOf(m.get("lastModified"))).reversed());
            return ResponseEntity.ok(files);
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(Collections.singletonMap("error", "Belgeler listelenemedi: " + e.getMessage()));
        }
    }

    @GetMapping("/download/{filename:.+}")
    public ResponseEntity<?> downloadDocument(@PathVariable("filename") String filename) {
        try {
            Path root = resolveSharedDocsRoot();
            Path target = resolveSafeFilePath(root, filename);
            if (!Files.exists(target) || !Files.isRegularFile(target)) {
                return ResponseEntity.status(HttpStatus.NOT_FOUND)
                        .body(Collections.singletonMap("error", "Belge bulunamadı: " + filename));
            }
            Resource resource = new UrlResource(target.toUri());
            String contentType = Files.probeContentType(target);
            if (contentType == null) {
                contentType = MediaType.APPLICATION_OCTET_STREAM_VALUE;
            }
            return ResponseEntity.ok()
                    .contentType(MediaType.parseMediaType(contentType))
                    .header(HttpHeaders.CONTENT_DISPOSITION, "attachment; filename=\"" + target.getFileName().toString() + "\"")
                    .body(resource);
        } catch (SecurityException se) {
            return ResponseEntity.status(HttpStatus.FORBIDDEN)
                    .body(Collections.singletonMap("error", se.getMessage()));
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(Collections.singletonMap("error", "Dosya indirilemedi: " + e.getMessage()));
        }
    }

    @DeleteMapping("/{filename:.+}")
    public ResponseEntity<?> deleteDocument(@PathVariable("filename") String filename) {
        try {
            Path root = resolveSharedDocsRoot();
            Path target = resolveSafeFilePath(root, filename);
            if (!Files.exists(target) || !Files.isRegularFile(target)) {
                return ResponseEntity.status(HttpStatus.NOT_FOUND)
                        .body(Collections.singletonMap("error", "Silinecek belge bulunamadı: " + filename));
            }
            Files.delete(target);
            Map<String, Object> res = new LinkedHashMap<>();
            res.put("status", "DELETED");
            res.put("filename", filename);
            return ResponseEntity.ok(res);
        } catch (SecurityException se) {
            return ResponseEntity.status(HttpStatus.FORBIDDEN)
                    .body(Collections.singletonMap("error", se.getMessage()));
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(Collections.singletonMap("error", "Dosya silinemedi: " + e.getMessage()));
        }
    }
}
