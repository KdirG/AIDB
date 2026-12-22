package com.example.auth;

import io.jsonwebtoken.*;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import javax.annotation.PostConstruct;
import java.security.SecureRandom;
import java.util.Base64;
import java.util.Date;

@Component
public class JwtUtils {

    @Value("${aidb.security.jwt-secret:${AIDB_JWT_SECRET:}}")
    private String configuredSecret;

    @Value("${aidb.security.jwt-expiration-ms:86400000}")
    private long jwtExpirationMs = 86400000L;

    private volatile String jwtSecret;

    @PostConstruct
    public void init() {
        String candidate = configuredSecret;
        if (candidate == null || candidate.trim().isEmpty()) {
            candidate = System.getenv("AIDB_JWT_SECRET");
        }
        if (candidate == null || candidate.trim().length() < 32) {
            byte[] randomBytes = new byte[64];
            new SecureRandom().nextBytes(randomBytes);
            this.jwtSecret = Base64.getEncoder().encodeToString(randomBytes);
            System.err.println(
                    "[SECURITY WARNING] AIDB_JWT_SECRET is not configured (or shorter than 32 chars). "
                            + "Generated an ephemeral random signing key for this session. "
                            + "Set AIDB_JWT_SECRET in your environment for persistent sessions across restarts."
            );
        } else {
            this.jwtSecret = candidate.trim();
        }
    }

    private String resolveSecret() {
        if (jwtSecret == null) {
            init();
        }
        return jwtSecret;
    }

    public String generateJwtToken(String username, String role) {
        return Jwts.builder()
                .setSubject(username)
                .claim("role", role)
                .setIssuedAt(new Date())
                .setExpiration(new Date(System.currentTimeMillis() + jwtExpirationMs))
                .signWith(SignatureAlgorithm.HS512, resolveSecret())
                .compact();
    }

    public String getUserNameFromJwtToken(String token) {
        return Jwts.parser().setSigningKey(resolveSecret()).parseClaimsJws(token).getBody().getSubject();
    }

    public String getRoleFromJwtToken(String token) {
        return (String) Jwts.parser().setSigningKey(resolveSecret()).parseClaimsJws(token).getBody().get("role");
    }

    public boolean validateJwtToken(String authToken) {
        try {
            Jwts.parser().setSigningKey(resolveSecret()).parseClaimsJws(authToken);
            return true;
        } catch (Exception e) {
            System.err.println("[AIDB Auth] Invalid JWT: " + e.getMessage());
        }
        return false;
    }
}
