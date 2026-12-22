package com.example.controller;

import com.example.auth.JwtUtils;
import com.example.database.entity.ERole;
import com.example.database.entity.User;
import com.example.database.repository.UserRepository;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.web.bind.annotation.*;

import java.util.*;

@RestController
@RequestMapping("/api/v1/auth")
public class AuthController {

    @Autowired
    private UserRepository userRepository;

    @Autowired
    private PasswordEncoder passwordEncoder;

    @Autowired
    private JwtUtils jwtUtils;

    /**
     * Checks whether the system requires initial admin account creation (no users exist yet).
     */
    @GetMapping("/setup-status")
    public ResponseEntity<?> getSetupStatus() {
        boolean needsSetup = userRepository.count() == 0;
        return ResponseEntity.ok(Collections.singletonMap("needsSetup", needsSetup));
    }

    /**
     * First-run admin account setup. Permitted ONLY when zero users exist in the database.
     */
    @PostMapping("/setup")
    public ResponseEntity<?> setupInitialAdmin(@RequestBody Map<String, String> setupRequest) {
        if (userRepository.count() > 0) {
            return ResponseEntity.status(HttpStatus.FORBIDDEN)
                    .body(Collections.singletonMap("message", "İlk kurulum zaten tamamlanmıştır."));
        }

        String username = setupRequest.get("username") != null ? setupRequest.get("username").trim() : "";
        String password = setupRequest.get("password") != null ? setupRequest.get("password") : "";

        if (username.length() < 3) {
            return ResponseEntity.badRequest()
                    .body(Collections.singletonMap("message", "Kullanıcı adı en az 3 karakter olmalıdır."));
        }
        if (password.length() < 8) {
            return ResponseEntity.badRequest()
                    .body(Collections.singletonMap("message", "Şifre en az 8 karakter olmalıdır."));
        }

        User admin = new User(username, passwordEncoder.encode(password));
        admin.setCanModify(true);
        Set<ERole> roles = new HashSet<>();
        roles.add(ERole.ROLE_ADMIN);
        admin.setRoles(roles);
        userRepository.save(admin);

        String jwt = jwtUtils.generateJwtToken(username, ERole.ROLE_ADMIN.name());
        Map<String, Object> response = new LinkedHashMap<>();
        response.put("token", jwt);
        response.put("username", username);
        response.put("role", ERole.ROLE_ADMIN.name());
        response.put("status", "SUCCESS");

        System.out.println("[AIDB Auth] İlk yönetici hesabı oluşturuldu: " + username);
        return ResponseEntity.ok(response);
    }

    /**
     * LOGIN: Kullanıcı adı ve şifre kontrolü yapar, başarılıysa JWT Token döner.
     */
    @PostMapping("/login")
    public ResponseEntity<?> authenticateUser(@RequestBody Map<String, String> loginRequest) {
        String username = loginRequest.get("username");
        String password = loginRequest.get("password");

        Optional<User> userOptional = userRepository.findByUsername(username);

        if (userOptional.isPresent()) {
            User user = userOptional.get();
            if (passwordEncoder.matches(password, user.getPassword())) {
                ERole role = user.getRoles().iterator().next();
                String jwt = jwtUtils.generateJwtToken(username, role.name());

                Map<String, Object> response = new HashMap<>();
                response.put("token", jwt);
                response.put("username", username);
                response.put("role", role.name());
                response.put("status", "SUCCESS");

                System.out.println("[AIDB Auth] Giriş Başarılı: " + username + " (" + role.name() + ")");
                return ResponseEntity.ok(response);
            }
        }

        return ResponseEntity.status(HttpStatus.UNAUTHORIZED)
                .body(Collections.singletonMap("message", "Hata: Kullanıcı adı veya şifre geçersiz!"));
    }

    /**
     * SIGNUP: Yeni standart kullanıcı kaydı oluşturur (herkese açık kayıtta ADMIN rolü verilemez).
     */
    @PostMapping("/signup")
    public ResponseEntity<?> registerUser(@RequestBody Map<String, Object> signUpRequest) {
        if (userRepository.count() == 0) {
            return ResponseEntity.status(HttpStatus.FORBIDDEN)
                    .body(Collections.singletonMap("message", "Önce ilk yönetici kurulumunu (/api/v1/auth/setup) tamamlayın."));
        }

        String username = signUpRequest.get("username") != null ? String.valueOf(signUpRequest.get("username")).trim() : "";
        String password = signUpRequest.get("password") != null ? String.valueOf(signUpRequest.get("password")) : "";

        if (username.length() < 3 || password.length() < 8) {
            return ResponseEntity.badRequest()
                    .body(Collections.singletonMap("message", "Kullanıcı adı en az 3, şifre en az 8 karakter olmalıdır."));
        }

        if (userRepository.findByUsername(username).isPresent()) {
            return ResponseEntity.badRequest()
                    .body(Collections.singletonMap("message", "Hata: Bu kullanıcı adı zaten alınmış!"));
        }

        User user = new User();
        user.setUsername(username);
        user.setPassword(passwordEncoder.encode(password));
        Set<ERole> roles = new HashSet<>();
        roles.add(ERole.ROLE_USER);
        user.setRoles(roles);

        userRepository.save(user);

        System.out.println("[AIDB Auth] Yeni Kayıt: " + username + " - Rol: ROLE_USER");
        return ResponseEntity.ok(Collections.singletonMap("message", "Kullanıcı başarıyla kaydedildi!"));
    }
}
