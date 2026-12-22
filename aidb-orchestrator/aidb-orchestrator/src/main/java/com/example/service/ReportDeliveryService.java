package com.example.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;

import javax.net.ssl.SSLSocket;
import javax.net.ssl.SSLSocketFactory;
import java.io.*;
import java.net.HttpURLConnection;
import java.net.Socket;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.zip.ZipEntry;
import java.util.zip.ZipOutputStream;

/**
 * Handles deterministic report file export (XLSX, CSV, JSON) and delivery via SMTP Email or Webhook.
 */
@Service
public class ReportDeliveryService {

    private final ObjectMapper objectMapper = new ObjectMapper();

    @Value("${aidb.smtp.host:${AIDB_SMTP_HOST:}}")
    private String smtpHost;

    @Value("${aidb.smtp.port:${AIDB_SMTP_PORT:587}}")
    private int smtpPort;

    @Value("${aidb.smtp.username:${AIDB_SMTP_USERNAME:}}")
    private String smtpUsername;

    @Value("${aidb.smtp.password:${AIDB_SMTP_PASSWORD:}}")
    private String smtpPassword;

    @Value("${aidb.smtp.from:${AIDB_SMTP_FROM:}}")
    private String smtpFrom;

    @Value("${aidb.smtp.starttls:${AIDB_SMTP_STARTTLS:true}}")
    private boolean smtpStartTls;

    public boolean isSmtpConfigured() {
        return smtpHost != null && !smtpHost.trim().isEmpty();
    }

    /**
     * Defense-in-depth PII masking for outgoing email body text (TR IBAN, 11-digit TCKN, phone numbers).
     */
    public String maskSensitiveText(String text) {
        if (text == null || text.isEmpty()) return "";
        String out = text;
        // TR IBAN (26 chars: TR + 24 digits, optional spaces)
        out = out.replaceAll("\\bTR\\d{2}(?:\\s?\\d{4}){5}\\s?\\d{2}\\b", "[IBAN_MASKED]");
        // 11-digit Turkish National ID (TCKN)
        out = out.replaceAll("\\b[1-9]\\d{10}\\b", "[TCKN_MASKED]");
        // Turkish mobile / phone numbers
        out = out.replaceAll("(?:\\+90|0)?\\s?5\\d{2}[\\s-]?\\d{3}[\\s-]?\\d{2}[\\s-]?\\d{2}\\b", "[PHONE_MASKED]");
        return out;
    }

    public byte[] exportCsv(List<String> columns, List<Map<String, Object>> rows) {
        StringBuilder sb = new StringBuilder();
        // UTF-8 BOM for clean Turkish character display in Excel
        sb.append('\uFEFF');
        for (int i = 0; i < columns.size(); i++) {
            if (i > 0) sb.append(',');
            sb.append(escapeCsv(columns.get(i)));
        }
        sb.append("\r\n");
        for (Map<String, Object> row : rows) {
            for (int i = 0; i < columns.size(); i++) {
                if (i > 0) sb.append(',');
                Object val = row.get(columns.get(i));
                sb.append(escapeCsv(val == null ? "" : String.valueOf(val)));
            }
            sb.append("\r\n");
        }
        return sb.toString().getBytes(StandardCharsets.UTF_8);
    }

    public byte[] exportJson(List<Map<String, Object>> rows) throws IOException {
        return objectMapper.writerWithDefaultPrettyPrinter().writeValueAsBytes(rows);
    }

    /**
     * Generates a standards-compliant OOXML (.xlsx) workbook with zero external dependencies.
     */
    public byte[] exportXlsx(String sheetName, List<String> columns, List<Map<String, Object>> rows) throws IOException {
        String safeSheet = (sheetName == null || sheetName.trim().isEmpty())
                ? "Report"
                : sheetName.replaceAll("[\\\\/?*\\[\\]:]", "_").trim();
        if (safeSheet.length() > 31) safeSheet = safeSheet.substring(0, 31);

        ByteArrayOutputStream baos = new ByteArrayOutputStream();
        try (ZipOutputStream zos = new ZipOutputStream(baos, StandardCharsets.UTF_8)) {
            writeZipEntry(zos, "[Content_Types].xml",
                    "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>"
                            + "<Types xmlns=\"http://schemas.openxmlformats.org/package/2006/content-types\">"
                            + "<Default Extension=\"rels\" ContentType=\"application/vnd.openxmlformats-package.relationships+xml\"/>"
                            + "<Default Extension=\"xml\" ContentType=\"application/xml\"/>"
                            + "<Override PartName=\"/xl/workbook.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml\"/>"
                            + "<Override PartName=\"/xl/worksheets/sheet1.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml\"/>"
                            + "</Types>");

            writeZipEntry(zos, "_rels/.rels",
                    "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>"
                            + "<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\">"
                            + "<Relationship Id=\"rId1\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument\" Target=\"xl/workbook.xml\"/>"
                            + "</Relationships>");

            writeZipEntry(zos, "xl/workbook.xml",
                    "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>"
                            + "<workbook xmlns=\"http://schemas.openxmlformats.org/spreadsheetml/2006/main\" "
                            + "xmlns:r=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships\">"
                            + "<sheets><sheet name=\"" + escapeXml(safeSheet) + "\" sheetId=\"1\" r:id=\"rId1\"/></sheets>"
                            + "</workbook>");

            writeZipEntry(zos, "xl/_rels/workbook.xml.rels",
                    "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>"
                            + "<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\">"
                            + "<Relationship Id=\"rId1\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet\" Target=\"worksheets/sheet1.xml\"/>"
                            + "</Relationships>");

            StringBuilder sheetXml = new StringBuilder();
            sheetXml.append("<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>")
                    .append("<worksheet xmlns=\"http://schemas.openxmlformats.org/spreadsheetml/2006/main\">")
                    .append("<sheetData>");

            // Header row (row 1)
            sheetXml.append("<row r=\"1\">");
            for (int c = 0; c < columns.size(); c++) {
                String ref = colRef(c) + "1";
                sheetXml.append("<c r=\"").append(ref).append("\" t=\"inlineStr\"><is><t>")
                        .append(escapeXml(columns.get(c)))
                        .append("</t></is></c>");
            }
            sheetXml.append("</row>");

            // Data rows
            for (int r = 0; r < rows.size(); r++) {
                int rowNum = r + 2;
                Map<String, Object> row = rows.get(r);
                sheetXml.append("<row r=\"").append(rowNum).append("\">");
                for (int c = 0; c < columns.size(); c++) {
                    Object val = row.get(columns.get(c));
                    if (val == null) continue;
                    String ref = colRef(c) + rowNum;
                    if (val instanceof Number) {
                        sheetXml.append("<c r=\"").append(ref).append("\"><v>")
                                .append(val.toString())
                                .append("</v></c>");
                    } else {
                        sheetXml.append("<c r=\"").append(ref).append("\" t=\"inlineStr\"><is><t>")
                                .append(escapeXml(String.valueOf(val)))
                                .append("</t></is></c>");
                    }
                }
                sheetXml.append("</row>");
            }

            sheetXml.append("</sheetData></worksheet>");
            writeZipEntry(zos, "xl/worksheets/sheet1.xml", sheetXml.toString());
        }
        return baos.toByteArray();
    }

    /**
     * Sends an email with an optional binary attachment over SMTP (supports STARTTLS on 587 and SSL on 465).
     */
    public String sendSmtpEmail(
            String to,
            String subject,
            String bodyText,
            String attachmentName,
            byte[] attachmentBytes,
            String mimeType
    ) throws IOException {
        if (!isSmtpConfigured()) {
            return "SMTP_NOT_CONFIGURED";
        }
        String recipient = (to == null) ? "" : to.trim();
        if (recipient.isEmpty() || !recipient.contains("@")) {
            throw new IllegalArgumentException("Valid recipient email address is required.");
        }
        String sender = (smtpFrom != null && !smtpFrom.trim().isEmpty())
                ? smtpFrom.trim()
                : (smtpUsername != null && !smtpUsername.trim().isEmpty() ? smtpUsername.trim() : "aidb@localhost");

        Socket socket = null;
        try {
            if (smtpPort == 465) {
                SSLSocketFactory sf = (SSLSocketFactory) SSLSocketFactory.getDefault();
                socket = sf.createSocket(smtpHost.trim(), smtpPort);
            } else {
                socket = new Socket(smtpHost.trim(), smtpPort);
            }
            socket.setSoTimeout(20000);

            BufferedReader reader = new BufferedReader(new InputStreamReader(socket.getInputStream(), StandardCharsets.UTF_8));
            BufferedWriter writer = new BufferedWriter(new OutputStreamWriter(socket.getOutputStream(), StandardCharsets.UTF_8));

            expectSmtpCode(reader, "220");
            sendSmtpCommand(writer, reader, "EHLO aidb.local", "250");

            if (smtpPort != 465 && smtpStartTls) {
                sendSmtpCommand(writer, reader, "STARTTLS", "220");
                SSLSocketFactory sf = (SSLSocketFactory) SSLSocketFactory.getDefault();
                SSLSocket tlsSocket = (SSLSocket) sf.createSocket(socket, smtpHost.trim(), smtpPort, true);
                tlsSocket.startHandshake();
                socket = tlsSocket;
                reader = new BufferedReader(new InputStreamReader(socket.getInputStream(), StandardCharsets.UTF_8));
                writer = new BufferedWriter(new OutputStreamWriter(socket.getOutputStream(), StandardCharsets.UTF_8));
                sendSmtpCommand(writer, reader, "EHLO aidb.local", "250");
            }

            if (smtpUsername != null && !smtpUsername.trim().isEmpty()) {
                sendSmtpCommand(writer, reader, "AUTH LOGIN", "334");
                sendSmtpCommand(writer, reader, Base64.getEncoder().encodeToString(smtpUsername.trim().getBytes(StandardCharsets.UTF_8)), "334");
                sendSmtpCommand(writer, reader, Base64.getEncoder().encodeToString((smtpPassword == null ? "" : smtpPassword).getBytes(StandardCharsets.UTF_8)), "235");
            }

            sendSmtpCommand(writer, reader, "MAIL FROM:<" + sender + ">", "250");
            for (String addr : recipient.split("[,;]")) {
                String cleanAddr = addr.trim();
                if (!cleanAddr.isEmpty()) {
                    sendSmtpCommand(writer, reader, "RCPT TO:<" + cleanAddr + ">", "250");
                }
            }
            sendSmtpCommand(writer, reader, "DATA", "354");

            String boundary = "----=_AIDB_PART_" + UUID.randomUUID().toString().replace("-", "");
            StringBuilder mime = new StringBuilder();
            mime.append("From: ").append(sender).append("\r\n");
            mime.append("To: ").append(recipient).append("\r\n");
            mime.append("Subject: =?UTF-8?B?")
                    .append(Base64.getEncoder().encodeToString(subject.getBytes(StandardCharsets.UTF_8)))
                    .append("?=\r\n");
            mime.append("MIME-Version: 1.0\r\n");

            if (attachmentBytes != null && attachmentName != null && !attachmentName.isEmpty()) {
                mime.append("Content-Type: multipart/mixed; boundary=\"").append(boundary).append("\"\r\n\r\n");
                mime.append("--").append(boundary).append("\r\n");
                mime.append("Content-Type: text/plain; charset=UTF-8\r\n");
                mime.append("Content-Transfer-Encoding: base64\r\n\r\n");
                mime.append(Base64.getMimeEncoder(76, "\r\n".getBytes(StandardCharsets.US_ASCII))
                        .encodeToString(bodyText.getBytes(StandardCharsets.UTF_8))).append("\r\n");

                mime.append("--").append(boundary).append("\r\n");
                mime.append("Content-Type: ").append(mimeType != null ? mimeType : "application/octet-stream")
                        .append("; name=\"").append(attachmentName).append("\"\r\n");
                mime.append("Content-Disposition: attachment; filename=\"").append(attachmentName).append("\"\r\n");
                mime.append("Content-Transfer-Encoding: base64\r\n\r\n");
                mime.append(Base64.getMimeEncoder(76, "\r\n".getBytes(StandardCharsets.US_ASCII))
                        .encodeToString(attachmentBytes)).append("\r\n");
                mime.append("--").append(boundary).append("--\r\n");
            } else {
                mime.append("Content-Type: text/plain; charset=UTF-8\r\n");
                mime.append("Content-Transfer-Encoding: base64\r\n\r\n");
                mime.append(Base64.getMimeEncoder(76, "\r\n".getBytes(StandardCharsets.US_ASCII))
                        .encodeToString(bodyText.getBytes(StandardCharsets.UTF_8))).append("\r\n");
            }

            writer.write(mime.toString());
            writer.write("\r\n.\r\n");
            writer.flush();
            expectSmtpCode(reader, "250");

            try {
                writer.write("QUIT\r\n");
                writer.flush();
            } catch (Exception ignored) {}

            return "EMAIL_SENT";
        } finally {
            if (socket != null) {
                try { socket.close(); } catch (Exception ignored) {}
            }
        }
    }

    public int sendWebhook(String webhookUrl, Map<String, Object> payload) throws IOException {
        if (webhookUrl == null || webhookUrl.trim().isEmpty()) {
            throw new IllegalArgumentException("Webhook URL is required.");
        }
        String trimmed = webhookUrl.trim();
        if (!trimmed.startsWith("http://") && !trimmed.startsWith("https://")) {
            throw new IllegalArgumentException("Webhook URL must start with http:// or https://");
        }
        URL url = new URL(trimmed);
        HttpURLConnection conn = (HttpURLConnection) url.openConnection();
        conn.setRequestMethod("POST");
        conn.setConnectTimeout(10000);
        conn.setReadTimeout(15000);
        conn.setDoOutput(true);
        conn.setRequestProperty("Content-Type", "application/json; charset=UTF-8");
        conn.setRequestProperty("User-Agent", "AIDB-ReportScheduler/1.0");

        byte[] jsonBytes = objectMapper.writeValueAsBytes(payload);
        try (OutputStream os = conn.getOutputStream()) {
            os.write(jsonBytes);
        }
        int status = conn.getResponseCode();
        conn.disconnect();
        if (status < 200 || status >= 300) {
            throw new IOException("Webhook returned HTTP status " + status);
        }
        return status;
    }

    private void sendSmtpCommand(BufferedWriter writer, BufferedReader reader, String cmd, String expectedPrefix) throws IOException {
        writer.write(cmd + "\r\n");
        writer.flush();
        expectSmtpCode(reader, expectedPrefix);
    }

    private void expectSmtpCode(BufferedReader reader, String expectedPrefix) throws IOException {
        String line;
        String lastLine = null;
        while ((line = reader.readLine()) != null) {
            lastLine = line;
            if (line.length() >= 4 && line.charAt(3) == ' ') {
                break;
            }
        }
        if (lastLine == null || !lastLine.startsWith(expectedPrefix)) {
            throw new IOException("SMTP error (expected " + expectedPrefix + "): " + lastLine);
        }
    }

    private static void writeZipEntry(ZipOutputStream zos, String name, String content) throws IOException {
        zos.putNextEntry(new ZipEntry(name));
        zos.write(content.getBytes(StandardCharsets.UTF_8));
        zos.closeEntry();
    }

    private static String colRef(int index) {
        StringBuilder sb = new StringBuilder();
        int n = index;
        while (n >= 0) {
            sb.insert(0, (char) ('A' + (n % 26)));
            n = (n / 26) - 1;
        }
        return sb.toString();
    }

    private static String escapeXml(String s) {
        if (s == null) return "";
        return s.replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
                .replace("\"", "&quot;")
                .replace("'", "&apos;");
    }

    private static String escapeCsv(String s) {
        if (s == null) return "";
        if (s.contains(",") || s.contains("\"") || s.contains("\n") || s.contains("\r")) {
            return "\"" + s.replace("\"", "\"\"") + "\"";
        }
        return s;
    }
}
