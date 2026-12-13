package com.example.database.converter;

import org.junit.Test;

import static org.junit.Assert.*;

public class CryptoConverterTest {

    @Test
    public void encryptsAndDecryptsConnectionUrl() {
        CryptoConverter converter = new CryptoConverter();
        String plain = "jdbc:sqlserver://localhost:1433;databaseName=Chinook;user=sa;password=SuperSecret!123;";

        String encrypted = converter.convertToDatabaseColumn(plain);
        assertNotNull(encrypted);
        assertTrue(encrypted.startsWith("ENC:v1:"));
        assertFalse(encrypted.contains("SuperSecret!123"));

        String decrypted = converter.convertToEntityAttribute(encrypted);
        assertEquals(plain, decrypted);
    }

    @Test
    public void preservesLegacyPlaintextRows() {
        CryptoConverter converter = new CryptoConverter();
        String legacy = "jdbc:sqlserver://localhost:1433;databaseName=LegacyDB;";
        assertEquals(legacy, converter.convertToEntityAttribute(legacy));
    }
}
