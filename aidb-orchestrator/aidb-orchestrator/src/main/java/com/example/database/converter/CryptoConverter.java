package com.example.database.converter;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import javax.annotation.PostConstruct;
import javax.crypto.Cipher;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;
import javax.persistence.AttributeConverter;
import javax.persistence.Converter;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.Base64;

@Converter
@Component
public class CryptoConverter implements AttributeConverter<String, String> {

    private static final String PREFIX = "ENC:v1:";
    private static final String ALGORITHM = "AES/GCM/NoPadding";
    private static final int IV_LENGTH = 12;
    private static final int TAG_LENGTH_BIT = 128;
    private static final SecureRandom SECURE_RANDOM = new SecureRandom();

    private static volatile byte[] staticKeyBytes;

    @Value("${aidb.security.db-encryption-key:${AIDB_DB_ENCRYPTION_KEY:}}")
    private String configuredSecret;

    public CryptoConverter() {}

    public CryptoConverter(String explicitSecret) {
        if (explicitSecret != null && !explicitSecret.trim().isEmpty()) {
            staticKeyBytes = deriveKey(explicitSecret.trim());
        }
    }

    @PostConstruct
    public void init() {
        String candidate = configuredSecret;
        if (candidate == null || candidate.trim().isEmpty()) {
            candidate = System.getenv("AIDB_DB_ENCRYPTION_KEY");
        }
        if (candidate == null || candidate.trim().isEmpty()) {
            throw new IllegalStateException(
                    "AIDB_DB_ENCRYPTION_KEY is not configured. Set AIDB_DB_ENCRYPTION_KEY in environment or .env.local."
            );
        }
        staticKeyBytes = deriveKey(candidate.trim());
    }

    private static byte[] getKeyBytes() {
        if (staticKeyBytes == null) {
            String envKey = System.getenv("AIDB_DB_ENCRYPTION_KEY");
            if (envKey != null && !envKey.trim().isEmpty()) {
                staticKeyBytes = deriveKey(envKey.trim());
            } else {
                throw new IllegalStateException(
                        "CryptoConverter encryption key is not initialized. Set AIDB_DB_ENCRYPTION_KEY."
                );
            }
        }
        return staticKeyBytes;
    }

    private static byte[] deriveKey(String secret) {
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            return digest.digest(secret.getBytes(StandardCharsets.UTF_8));
        } catch (Exception e) {
            throw new IllegalStateException("Failed to derive AES key", e);
        }
    }

    @Override
    public String convertToDatabaseColumn(String attribute) {
        if (attribute == null || attribute.isEmpty() || attribute.startsWith(PREFIX)) {
            return attribute;
        }
        try {
            byte[] iv = new byte[IV_LENGTH];
            SECURE_RANDOM.nextBytes(iv);

            Cipher cipher = Cipher.getInstance(ALGORITHM);
            SecretKeySpec keySpec = new SecretKeySpec(getKeyBytes(), "AES");
            cipher.init(Cipher.ENCRYPT_MODE, keySpec, new GCMParameterSpec(TAG_LENGTH_BIT, iv));

            byte[] encrypted = cipher.doFinal(attribute.getBytes(StandardCharsets.UTF_8));
            byte[] combined = new byte[IV_LENGTH + encrypted.length];
            System.arraycopy(iv, 0, combined, 0, IV_LENGTH);
            System.arraycopy(encrypted, 0, combined, IV_LENGTH, encrypted.length);

            return PREFIX + Base64.getEncoder().encodeToString(combined);
        } catch (Exception e) {
            throw new IllegalStateException("Failed to encrypt attribute", e);
        }
    }

    @Override
    public String convertToEntityAttribute(String dbData) {
        if (dbData == null || dbData.isEmpty() || !dbData.startsWith(PREFIX)) {
            return dbData;
        }
        try {
            byte[] combined = Base64.getDecoder().decode(dbData.substring(PREFIX.length()));
            byte[] iv = new byte[IV_LENGTH];
            byte[] ciphertext = new byte[combined.length - IV_LENGTH];
            System.arraycopy(combined, 0, iv, 0, IV_LENGTH);
            System.arraycopy(combined, IV_LENGTH, ciphertext, 0, ciphertext.length);

            Cipher cipher = Cipher.getInstance(ALGORITHM);
            SecretKeySpec keySpec = new SecretKeySpec(getKeyBytes(), "AES");
            cipher.init(Cipher.DECRYPT_MODE, keySpec, new GCMParameterSpec(TAG_LENGTH_BIT, iv));

            byte[] decrypted = cipher.doFinal(ciphertext);
            return new String(decrypted, StandardCharsets.UTF_8);
        } catch (Exception e) {
            throw new IllegalStateException("Failed to decrypt attribute", e);
        }
    }
}
