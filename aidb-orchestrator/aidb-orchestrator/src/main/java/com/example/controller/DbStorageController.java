package com.example.controller;

import com.example.database.entity.DatabaseEntity;
import com.example.database.entity.User;
import com.example.database.repository.DatabaseRepository;
import com.example.database.repository.UserRepository;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.web.bind.annotation.*;

import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;

@RestController
@RequestMapping("/api/v1/db-storage")
@CrossOrigin(origins = {"http://localhost:3000", "http://localhost:3001", "tauri://localhost"})
public class DbStorageController {

    @Autowired
    private DatabaseRepository databaseRepository;

    @Autowired
    private UserRepository userRepository;

    @GetMapping("/metrics")
    public ResponseEntity<?> getStorageMetrics(
            @RequestParam(value = "dbId", required = false) Long dbId,
            @RequestParam(value = "dbName", required = false) String dbName,
            @RequestParam(value = "connectionUrl", required = false) String connectionUrl) {
        try {
            // Admin manuel bağlantısı: connectionUrl doğrudan sağlanmışsa, DB kayıt araması ATLA
            String jdbcUrl;
            String displayName;
            String dbType = "mssql"; // varsayılan

            if (connectionUrl != null && !connectionUrl.isEmpty()) {
                // Sadece ADMIN yetkisi kontrol et
                String role = SecurityContextHolder.getContext().getAuthentication()
                        .getAuthorities().iterator().next().getAuthority();
                if (!role.contains("ADMIN")) {
                    return ResponseEntity.status(HttpStatus.FORBIDDEN)
                            .body(Map.of("error", "Doğrudan bağlantı yalnızca yöneticiler içindir."));
                }
                jdbcUrl = connectionUrl;
                displayName = dbName != null ? dbName : "Manuel Bağlantı";
                dbType = detectDbTypeFromUrl(connectionUrl, "mssql");
                System.out.println("[Storage] Admin doğrudan bağlantı: " + displayName + " (" + dbType + ")");
            } else {
                // Kayıtlı veritabanı üzerinden bağlan
                DatabaseEntity db = getAuthorizedDatabase(dbId, dbName);
                jdbcUrl = db.getConnectionUrl();
                displayName = db.getDbName();
                dbType = detectDbTypeFromUrl(jdbcUrl, db.getDbType());
            }

            StorageMetricsDto responseDto = new StorageMetricsDto();
            responseDto.setDatabaseName(displayName);
            responseDto.setDbType(dbType);
            responseDto.setFiles(new ArrayList<>());
            responseDto.setTables(new ArrayList<>());

            if (!"mssql".equalsIgnoreCase(dbType)) {
                populateNonMssqlStorageMetrics(jdbcUrl, dbType, responseDto);
                return ResponseEntity.ok(responseDto);
            }

            System.out.println("[Storage] Bağlantı kuruluyor: " + displayName);

            boolean isWindowsAuth = jdbcUrl.contains("integratedSecurity=true");
            List<FileMetricsDto> files = new ArrayList<>();

            if (isWindowsAuth) {
                // ========== WINDOWS AUTH: sqlcmd ile bağlan (DLL gerektirmez) ==========
                String serverHost = "localhost";
                String dbNameParsed = displayName;
                try {
                    String clean = jdbcUrl.replace("jdbc:sqlserver://", "");
                    String[] urlParts = clean.split(";");
                    serverHost = urlParts[0].contains(":") ? urlParts[0].split(":")[0] : urlParts[0];
                    for (String p : urlParts) {
                        if (p.toLowerCase().startsWith("databasename=")) {
                            dbNameParsed = p.split("=", 2)[1];
                        }
                    }
                } catch (Exception ignore) {}

                System.out.println("[Storage] Windows Auth algılandı. sqlcmd ile bağlanılıyor: " + serverHost + "/" + dbNameParsed);

                String sql = "SELECT " +
                    "f.name, f.physical_name, f.type_desc, " +
                    "(f.size * 8) / 1024, " +
                    "ISNULL(CAST(FILEPROPERTY(f.name, 'SpaceUsed') AS BIGINT), 0) * 8 / 1024, " +
                    "f.max_size, f.growth, f.is_percent_growth, d.collation_name " +
                    "FROM sys.database_files f CROSS JOIN sys.databases d WHERE d.name = DB_NAME()";

                ProcessBuilder pb = new ProcessBuilder(
                    "sqlcmd", "-S", serverHost, "-d", dbNameParsed, "-E",
                    "-Q", sql, "-h", "-1", "-W", "-s", "|"
                );
                pb.redirectErrorStream(true);
                Process process = pb.start();

                java.io.BufferedReader reader = new java.io.BufferedReader(
                    new java.io.InputStreamReader(process.getInputStream(), "CP850")
                );
                String line;
                while ((line = reader.readLine()) != null) {
                    line = line.trim();
                    if (line.isEmpty() || line.startsWith("(") || line.startsWith("-")) continue;
                    String[] cols = line.split("\\|", -1);
                    if (cols.length < 9) continue;
                    try {
                        FileMetricsDto fileDto = new FileMetricsDto();
                        fileDto.setLogicalName(cols[0].trim());
                        fileDto.setPhysicalName(cols[1].trim());
                        fileDto.setFileType(cols[2].trim());
                        long sizeMb = Long.parseLong(cols[3].trim());
                        long usedMb = Long.parseLong(cols[4].trim());
                        fileDto.setSizeMb(sizeMb);
                        fileDto.setUsedMb(usedMb);
                        fileDto.setUsedPercentage(sizeMb > 0 ? Math.round(((double) usedMb / sizeMb) * 100.0) : 0);
                        int maxSize = Integer.parseInt(cols[5].trim());
                        fileDto.setMaxSize(formatMaxSize(maxSize));
                        int growth = Integer.parseInt(cols[6].trim());
                        boolean isPercent = "1".equals(cols[7].trim());
                        fileDto.setGrowth(isPercent ? growth + "%" : ((growth * 8) / 1024) + " MB");
                        if (responseDto.getCollation() == null) responseDto.setCollation(cols[8].trim());
                        files.add(fileDto);
                    } catch (NumberFormatException nfe) {
                        System.err.println("[Storage] Satır ayrıştırma hatası: " + line);
                    }
                }
                process.waitFor();
                reader.close();
                System.out.println("[Storage] sqlcmd ile " + files.size() + " dosya bulundu.");

            } else {
                // ========== SQL AUTH: JDBC ile bağlan ==========
                try (Connection conn = DriverManager.getConnection(jdbcUrl)) {
                    System.out.println("[Storage] JDBC bağlantısı başarılı. Catalog: " + conn.getCatalog());
                    String sql = "SELECT " +
                            "f.name AS logical_name, f.physical_name, f.type_desc AS file_type, " +
                            "(f.size * 8) / 1024 AS size_mb, " +
                            "ISNULL(CAST(FILEPROPERTY(f.name, 'SpaceUsed') AS BIGINT), 0) * 8 / 1024 AS used_mb, " +
                            "f.max_size, f.growth, f.is_percent_growth, d.collation_name " +
                            "FROM sys.database_files f CROSS JOIN sys.databases d WHERE d.name = DB_NAME()";
                    try (PreparedStatement pstmt = conn.prepareStatement(sql)) {
                        ResultSet rs = pstmt.executeQuery();
                        while (rs.next()) {
                            FileMetricsDto fileDto = new FileMetricsDto();
                            fileDto.setLogicalName(rs.getString("logical_name"));
                            fileDto.setPhysicalName(rs.getString("physical_name"));
                            fileDto.setFileType(rs.getString("file_type"));
                            long sizeMb = rs.getLong("size_mb");
                            long usedMb = rs.getLong("used_mb");
                            fileDto.setSizeMb(sizeMb);
                            fileDto.setUsedMb(usedMb);
                            fileDto.setUsedPercentage(sizeMb > 0 ? Math.round(((double) usedMb / sizeMb) * 100.0) : 0);
                            int maxSize = rs.getInt("max_size");
                            fileDto.setMaxSize(formatMaxSize(maxSize));
                            int growth = rs.getInt("growth");
                            boolean isPercent = rs.getBoolean("is_percent_growth");
                            fileDto.setGrowth(isPercent ? growth + "%" : ((growth * 8) / 1024) + " MB");
                            if (responseDto.getCollation() == null) responseDto.setCollation(rs.getString("collation_name"));
                            files.add(fileDto);
                        }
                    }
                    System.out.println("[Storage] JDBC ile " + files.size() + " dosya bulundu.");

                    // MSSQL Tablo Boyutları & Satır Sayıları
                    try {
                        String tblSql = "SELECT TOP 50 t.name AS table_name, SUM(p.rows) AS row_count, " +
                                "ROUND(SUM(a.total_pages) * 8.0 / 1024.0, 3) AS total_mb, " +
                                "ROUND((SUM(a.used_pages) - SUM(a.data_pages)) * 8.0 / 1024.0, 3) AS index_mb " +
                                "FROM sys.tables t " +
                                "INNER JOIN sys.indexes i ON t.object_id = i.object_id " +
                                "INNER JOIN sys.partitions p ON i.object_id = p.object_id AND i.index_id = p.index_id " +
                                "INNER JOIN sys.allocation_units a ON p.partition_id = a.container_id " +
                                "WHERE t.is_ms_shipped = 0 AND i.index_id IN (0, 1) " +
                                "GROUP BY t.name ORDER BY total_mb DESC";
                        List<TableMetricsDto> tables = new ArrayList<>();
                        try (PreparedStatement tp = conn.prepareStatement(tblSql); ResultSet trs = tp.executeQuery()) {
                            while (trs.next()) {
                                TableMetricsDto td = new TableMetricsDto();
                                td.setTableName(trs.getString("table_name"));
                                td.setRowCount(trs.getLong("row_count"));
                                td.setSizeMb(Math.max(0, trs.getDouble("total_mb")));
                                td.setIndexSizeMb(Math.max(0, trs.getDouble("index_mb")));
                                tables.add(td);
                            }
                        }
                        responseDto.setTables(tables);
                    } catch (Exception ignored) {}
                }
            }

            double totalFilesMb = 0;
            for (FileMetricsDto f : files) totalFilesMb += f.getSizeMb();
            responseDto.setTotalSizeMb(Math.round(totalFilesMb * 100.0) / 100.0);
            responseDto.setFiles(files);
            return ResponseEntity.ok(responseDto);

        } catch (RuntimeException e) {
            System.err.println("[Storage Error] Yetki hatası: " + e.getMessage());
            return ResponseEntity.status(HttpStatus.FORBIDDEN).body(Map.of("error", e.getMessage()));
        } catch (Exception e) {
            System.err.println("[Storage Error] Bağlantı/SQL hatası: " + e.getMessage());
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR).body(Map.of("error", "Depolama metrikleri alınamadı: " + e.getMessage()));
        }
    }

    /** max_size (8KB page sayısı) değerini okunabilir formata çevirir */
    private String formatMaxSize(int maxSize) {
        if (maxSize == -1) return "Unlimited";
        long totalMb = ((long) maxSize * 8) / 1024;
        if (totalMb >= 1024 * 1024) {
            return (totalMb / (1024 * 1024)) + " TB";
        } else if (totalMb >= 1024) {
            return (totalMb / 1024) + " GB";
        }
        return totalMb + " MB";
    }

    @PostMapping("/optimize-growth")
    public ResponseEntity<?> optimizeGrowth(@RequestBody OptimizeGrowthRequest request) {
        try {
            String role = SecurityContextHolder.getContext().getAuthentication()
                    .getAuthorities().iterator().next().getAuthority();
            if (!role.contains("ADMIN")) {
                return ResponseEntity.status(HttpStatus.FORBIDDEN).body(Map.of("error", "Bu işlem yalnızca yöneticiler içindir."));
            }

            String logicalName = request.getLogicalName();
            String dbNameForAlter = request.getDbName();
            String connUrl = request.getConnectionUrl();

            if (logicalName == null || logicalName.isEmpty()) {
                logicalName = "ROWS".equals(request.getFileType()) ? dbNameForAlter : dbNameForAlter + "_log";
            }

            String alterSql = "ALTER DATABASE [" + dbNameForAlter + "] MODIFY FILE (NAME = N'" + logicalName.replace("'", "''") + "', FILEGROWTH = " + request.getNewGrowthSizeMB() + "MB)";
            System.out.println("[Storage] Optimize SQL: " + alterSql);

            boolean isWindowsAuth = connUrl != null && connUrl.contains("integratedSecurity=true");
            if (isWindowsAuth) {
                runSqlCmd(parseServerHost(connUrl), dbNameForAlter, alterSql);
            } else if (connUrl != null && !connUrl.isEmpty()) {
                try (Connection conn = DriverManager.getConnection(connUrl)) { conn.createStatement().executeUpdate(alterSql); }
            } else {
                DatabaseEntity db = getAuthorizedDatabase(request.getDbId(), request.getDbName());
                try (Connection conn = DriverManager.getConnection(db.getConnectionUrl())) { conn.createStatement().executeUpdate(alterSql); }
            }
            return ResponseEntity.ok(Map.of("message", logicalName + " dosyasının FILEGROWTH değeri " + request.getNewGrowthSizeMB() + " MB olarak güncellendi."));
        } catch (Exception e) {
            System.err.println("[Storage Error] Optimize hatası: " + e.getMessage());
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR).body(Map.of("error", "Optimizasyon başarısız: " + e.getMessage()));
        }
    }

    @PostMapping("/shrink-log")
    public ResponseEntity<?> shrinkLog(@RequestBody ShrinkLogRequest request) {
        try {
            String role = SecurityContextHolder.getContext().getAuthentication()
                    .getAuthorities().iterator().next().getAuthority();
            if (!role.contains("ADMIN")) {
                return ResponseEntity.status(HttpStatus.FORBIDDEN).body(Map.of("error", "Bu işlem yalnızca yöneticiler içindir."));
            }
            String logicalName = request.getLogicalName();
            int targetSize = request.getTargetSizeMB();
            String connUrl = request.getConnectionUrl();
            String dbNameForCmd = request.getDbName();

            String shrinkSql = "DBCC SHRINKFILE (N'" + logicalName.replace("'", "''") + "', " + targetSize + ")";
            System.out.println("[Storage] Shrink SQL: " + shrinkSql);

            boolean isWindowsAuth = connUrl != null && connUrl.contains("integratedSecurity=true");
            if (isWindowsAuth) {
                runSqlCmd(parseServerHost(connUrl), dbNameForCmd, shrinkSql);
            } else if (connUrl != null && !connUrl.isEmpty()) {
                try (Connection conn = DriverManager.getConnection(connUrl)) { conn.createStatement().execute(shrinkSql); }
            } else {
                DatabaseEntity db = getAuthorizedDatabase(request.getDbId(), request.getDbName());
                try (Connection conn = DriverManager.getConnection(db.getConnectionUrl())) { conn.createStatement().execute(shrinkSql); }
            }
            return ResponseEntity.ok(Map.of("message", logicalName + " log dosyası " + targetSize + " MB hedefine küçültüldü."));
        } catch (Exception e) {
            System.err.println("[Storage Error] Shrink hatası: " + e.getMessage());
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR).body(Map.of("error", "Shrink başarısız: " + e.getMessage()));
        }
    }

    private String parseServerHost(String jdbcUrl) {
        try {
            String clean = jdbcUrl.replace("jdbc:sqlserver://", "");
            String hostPart = clean.split(";")[0];
            return hostPart.contains(":") ? hostPart.split(":")[0] : hostPart;
        } catch (Exception e) { return "localhost"; }
    }

    private void runSqlCmd(String server, String dbName, String sql) throws Exception {
        ProcessBuilder pb = new ProcessBuilder("sqlcmd", "-S", server, "-d", dbName, "-E", "-Q", sql);
        pb.redirectErrorStream(true);
        Process process = pb.start();
        java.io.BufferedReader reader = new java.io.BufferedReader(new java.io.InputStreamReader(process.getInputStream(), "CP850"));
        StringBuilder output = new StringBuilder();
        String line;
        while ((line = reader.readLine()) != null) { output.append(line).append("\n"); }
        int exitCode = process.waitFor();
        reader.close();
        System.out.println("[Storage] sqlcmd çıktısı: " + output.toString().trim());
        if (exitCode != 0 && output.toString().contains("Msg")) { throw new RuntimeException("sqlcmd hatası: " + output.toString().trim()); }
    }

    private DatabaseEntity getAuthorizedDatabase(Long dbId, String dbName) {
        String username = SecurityContextHolder.getContext().getAuthentication().getName();
        String role = SecurityContextHolder.getContext().getAuthentication().getAuthorities().iterator().next().getAuthority();
        User user = userRepository.findByUsername(username).orElseThrow(() -> new RuntimeException("Kullanıcı bulunamadı."));
        DatabaseEntity selectedDb;
        if (dbId != null) {
            selectedDb = databaseRepository.findById(dbId).orElseThrow(() -> new RuntimeException("Veritabanı ID ile bulunamadı."));
        } else if (dbName != null && !dbName.isEmpty()) {
            selectedDb = databaseRepository.findByDbName(dbName).orElseThrow(() -> new RuntimeException("'" + dbName + "' sistemde kayıtlı değil."));
        } else { throw new RuntimeException("Veritabanı ID'si veya adı belirtilmeli."); }
        boolean hasAccess = role.contains("ADMIN") || user.getAllowedDatabases().stream().anyMatch(db -> db.getId().equals(selectedDb.getId()));
        if (!hasAccess) { throw new RuntimeException("Bu veritabanına erişim yetkiniz yok."); }
        return selectedDb;
    }

    private String detectDbTypeFromUrl(String url, String fallback) {
        if (url != null) {
            String lower = url.toLowerCase();
            if (lower.startsWith("jdbc:postgresql:")) return "postgresql";
            if (lower.startsWith("jdbc:mysql:")) return "mysql";
            if (lower.startsWith("jdbc:oracle:")) return "oracle";
            if (lower.startsWith("jdbc:firebirdsql:")) return "firebird";
            if (lower.startsWith("jdbc:sqlserver:")) return "mssql";
        }
        return (fallback != null && !fallback.isEmpty()) ? fallback.toLowerCase() : "mssql";
    }

    private Connection openMultiDbConnection(String jdbcUrl, String dbType) throws Exception {
        if ("oracle".equalsIgnoreCase(dbType) && jdbcUrl.contains("?")) {
            String baseUrl = jdbcUrl.substring(0, jdbcUrl.indexOf("?"));
            String query = jdbcUrl.substring(jdbcUrl.indexOf("?") + 1);
            String user = "";
            String pass = "";
            for (String pair : query.split("&")) {
                String[] kv = pair.split("=", 2);
                if (kv.length == 2) {
                    if ("user".equalsIgnoreCase(kv[0])) user = java.net.URLDecoder.decode(kv[1], "UTF-8");
                    if ("password".equalsIgnoreCase(kv[0])) pass = java.net.URLDecoder.decode(kv[1], "UTF-8");
                }
            }
            return DriverManager.getConnection(baseUrl, user, pass);
        }
        return DriverManager.getConnection(jdbcUrl);
    }

    private void populateNonMssqlStorageMetrics(String jdbcUrl, String dbType, StorageMetricsDto dto) throws Exception {
        List<TableMetricsDto> tables = new ArrayList<>();
        double totalMb = 0.0;

        try (Connection conn = openMultiDbConnection(jdbcUrl, dbType)) {
            if ("postgresql".equalsIgnoreCase(dbType)) {
                try (PreparedStatement ps = conn.prepareStatement(
                        "SELECT ROUND(pg_database_size(current_database()) / (1024.0 * 1024.0), 2) AS total_mb, datcollate " +
                        "FROM pg_database WHERE datname = current_database()");
                     ResultSet rs = ps.executeQuery()) {
                    if (rs.next()) {
                        totalMb = rs.getDouble("total_mb");
                        dto.setCollation(rs.getString("datcollate"));
                    }
                }
                String sql = "SELECT relname AS table_name, COALESCE(n_live_tup, 0) AS row_count, " +
                        "ROUND(pg_total_relation_size(relid) / (1024.0 * 1024.0), 3) AS total_mb, " +
                        "ROUND(pg_indexes_size(relid) / (1024.0 * 1024.0), 3) AS index_mb " +
                        "FROM pg_stat_user_tables ORDER BY pg_total_relation_size(relid) DESC LIMIT 50";
                try (PreparedStatement ps = conn.prepareStatement(sql); ResultSet rs = ps.executeQuery()) {
                    while (rs.next()) {
                        TableMetricsDto t = new TableMetricsDto();
                        t.setTableName(rs.getString("table_name"));
                        t.setRowCount(rs.getLong("row_count"));
                        t.setSizeMb(rs.getDouble("total_mb"));
                        t.setIndexSizeMb(rs.getDouble("index_mb"));
                        tables.add(t);
                    }
                }
            } else if ("mysql".equalsIgnoreCase(dbType)) {
                try (PreparedStatement ps = conn.prepareStatement("SELECT @@collation_database");
                     ResultSet rs = ps.executeQuery()) {
                    if (rs.next()) dto.setCollation(rs.getString(1));
                }
                String sql = "SELECT table_name, COALESCE(table_rows, 0) AS row_count, " +
                        "ROUND((COALESCE(data_length, 0) + COALESCE(index_length, 0)) / (1024.0 * 1024.0), 3) AS total_mb, " +
                        "ROUND(COALESCE(index_length, 0) / (1024.0 * 1024.0), 3) AS index_mb " +
                        "FROM information_schema.tables WHERE table_schema = DATABASE() AND table_type = 'BASE TABLE' " +
                        "ORDER BY (COALESCE(data_length, 0) + COALESCE(index_length, 0)) DESC LIMIT 50";
                try (PreparedStatement ps = conn.prepareStatement(sql); ResultSet rs = ps.executeQuery()) {
                    while (rs.next()) {
                        TableMetricsDto t = new TableMetricsDto();
                        t.setTableName(rs.getString("table_name"));
                        t.setRowCount(rs.getLong("row_count"));
                        double sz = rs.getDouble("total_mb");
                        t.setSizeMb(sz);
                        t.setIndexSizeMb(rs.getDouble("index_mb"));
                        totalMb += sz;
                        tables.add(t);
                    }
                }
            } else if ("oracle".equalsIgnoreCase(dbType)) {
                try (PreparedStatement ps = conn.prepareStatement(
                        "SELECT value FROM nls_database_parameters WHERE parameter = 'NLS_CHARACTERSET'");
                     ResultSet rs = ps.executeQuery()) {
                    if (rs.next()) dto.setCollation(rs.getString(1));
                }
                String sql = "SELECT t.table_name, COALESCE(t.num_rows, 0) AS row_count, " +
                        "ROUND(COALESCE(s.bytes, 0) / (1024.0 * 1024.0), 3) AS total_mb " +
                        "FROM user_tables t " +
                        "LEFT JOIN (SELECT segment_name, SUM(bytes) AS bytes FROM user_segments WHERE segment_type LIKE 'TABLE%' GROUP BY segment_name) s " +
                        "ON t.table_name = s.segment_name ORDER BY total_mb DESC, t.table_name ASC";
                try (PreparedStatement ps = conn.prepareStatement(sql); ResultSet rs = ps.executeQuery()) {
                    while (rs.next()) {
                        TableMetricsDto t = new TableMetricsDto();
                        String tblName = rs.getString("table_name");
                        long rc = rs.getLong("row_count");
                        double sz = rs.getDouble("total_mb");
                        t.setTableName(tblName);
                        t.setRowCount(rc);
                        t.setSizeMb(sz);
                        t.setIndexSizeMb(0);
                        totalMb += sz;
                        tables.add(t);
                    }
                }
                // İstatistik toplanmamış Oracle tabloları için ilk 25 tabloda gerçek satır sayısını al
                for (int i = 0; i < Math.min(tables.size(), 25); i++) {
                    TableMetricsDto t = tables.get(i);
                    if (t.getRowCount() == 0) {
                        try (PreparedStatement cps = conn.prepareStatement("SELECT COUNT(*) FROM \"" + t.getTableName() + "\"");
                             ResultSet crs = cps.executeQuery()) {
                            if (crs.next()) t.setRowCount(crs.getLong(1));
                        } catch (Exception ignored) {}
                    }
                }
            } else if ("firebird".equalsIgnoreCase(dbType)) {
                dto.setCollation("UTF8");
                try (PreparedStatement ps = conn.prepareStatement("SELECT MON$PAGE_SIZE, MON$PAGES FROM MON$DATABASE");
                     ResultSet rs = ps.executeQuery()) {
                    if (rs.next()) {
                        long pageSize = rs.getLong(1);
                        long pages = rs.getLong(2);
                        totalMb = Math.round(((pageSize * (double) pages) / (1024.0 * 1024.0)) * 100.0) / 100.0;
                    }
                } catch (Exception ignored) {}
                String sql = "SELECT TRIM(RDB$RELATION_NAME) AS table_name FROM RDB$RELATIONS " +
                        "WHERE COALESCE(RDB$SYSTEM_FLAG, 0) = 0 AND RDB$VIEW_BLR IS NULL ORDER BY 1";
                try (PreparedStatement ps = conn.prepareStatement(sql); ResultSet rs = ps.executeQuery()) {
                    while (rs.next()) {
                        TableMetricsDto t = new TableMetricsDto();
                        t.setTableName(rs.getString("table_name"));
                        t.setRowCount(0);
                        t.setSizeMb(0);
                        t.setIndexSizeMb(0);
                        tables.add(t);
                    }
                }
                for (int i = 0; i < Math.min(tables.size(), 25); i++) {
                    TableMetricsDto t = tables.get(i);
                    try (PreparedStatement cps = conn.prepareStatement("SELECT COUNT(*) FROM \"" + t.getTableName() + "\"");
                         ResultSet crs = cps.executeQuery()) {
                        if (crs.next()) t.setRowCount(crs.getLong(1));
                    } catch (Exception ignored) {}
                }
            }
        }

        dto.setTotalSizeMb(Math.round(totalMb * 100.0) / 100.0);
        dto.setTables(tables);
    }

    // --- DTOs ---
    public static class StorageMetricsDto {
        private String databaseName; private String dbType; private String collation; private double totalSizeMb;
        private List<FileMetricsDto> files; private List<TableMetricsDto> tables;
        public String getDatabaseName() { return databaseName; } public void setDatabaseName(String v) { this.databaseName = v; }
        public String getDbType() { return dbType; } public void setDbType(String v) { this.dbType = v; }
        public String getCollation() { return collation; } public void setCollation(String v) { this.collation = v; }
        public double getTotalSizeMb() { return totalSizeMb; } public void setTotalSizeMb(double v) { this.totalSizeMb = v; }
        public List<FileMetricsDto> getFiles() { return files; } public void setFiles(List<FileMetricsDto> v) { this.files = v; }
        public List<TableMetricsDto> getTables() { return tables; } public void setTables(List<TableMetricsDto> v) { this.tables = v; }
    }
    public static class TableMetricsDto {
        private String tableName; private long rowCount; private double sizeMb; private double indexSizeMb;
        public String getTableName() { return tableName; } public void setTableName(String v) { this.tableName = v; }
        public long getRowCount() { return rowCount; } public void setRowCount(long v) { this.rowCount = v; }
        public double getSizeMb() { return sizeMb; } public void setSizeMb(double v) { this.sizeMb = v; }
        public double getIndexSizeMb() { return indexSizeMb; } public void setIndexSizeMb(double v) { this.indexSizeMb = v; }
    }
    public static class FileMetricsDto {
        private String logicalName; private String physicalName; private String fileType;
        private long sizeMb; private long usedMb; private long usedPercentage; private String maxSize; private String growth;
        public String getLogicalName() { return logicalName; } public void setLogicalName(String v) { this.logicalName = v; }
        public String getPhysicalName() { return physicalName; } public void setPhysicalName(String v) { this.physicalName = v; }
        public String getFileType() { return fileType; } public void setFileType(String v) { this.fileType = v; }
        public long getSizeMb() { return sizeMb; } public void setSizeMb(long v) { this.sizeMb = v; }
        public long getUsedMb() { return usedMb; } public void setUsedMb(long v) { this.usedMb = v; }
        public long getUsedPercentage() { return usedPercentage; } public void setUsedPercentage(long v) { this.usedPercentage = v; }
        public String getMaxSize() { return maxSize; } public void setMaxSize(String v) { this.maxSize = v; }
        public String getGrowth() { return growth; } public void setGrowth(String v) { this.growth = v; }
    }
    public static class OptimizeGrowthRequest {
        private Long dbId; private String dbName; private String connectionUrl; private String fileType; private String logicalName; private int newGrowthSizeMB;
        public Long getDbId() { return dbId; } public void setDbId(Long v) { this.dbId = v; }
        public String getDbName() { return dbName; } public void setDbName(String v) { this.dbName = v; }
        public String getConnectionUrl() { return connectionUrl; } public void setConnectionUrl(String v) { this.connectionUrl = v; }
        public String getFileType() { return fileType; } public void setFileType(String v) { this.fileType = v; }
        public String getLogicalName() { return logicalName; } public void setLogicalName(String v) { this.logicalName = v; }
        public int getNewGrowthSizeMB() { return newGrowthSizeMB; } public void setNewGrowthSizeMB(int v) { this.newGrowthSizeMB = v; }
    }
    public static class ShrinkLogRequest {
        private Long dbId; private String dbName; private String connectionUrl; private String logicalName; private int targetSizeMB;
        public Long getDbId() { return dbId; } public void setDbId(Long v) { this.dbId = v; }
        public String getDbName() { return dbName; } public void setDbName(String v) { this.dbName = v; }
        public String getConnectionUrl() { return connectionUrl; } public void setConnectionUrl(String v) { this.connectionUrl = v; }
        public String getLogicalName() { return logicalName; } public void setLogicalName(String v) { this.logicalName = v; }
        public int getTargetSizeMB() { return targetSizeMB; } public void setTargetSizeMB(int v) { this.targetSizeMB = v; }
    }
}

