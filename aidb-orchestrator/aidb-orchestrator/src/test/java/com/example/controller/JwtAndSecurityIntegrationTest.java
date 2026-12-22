package com.example.controller;

import com.example.database.entity.ERole;
import com.example.database.entity.User;
import com.example.database.repository.UserRepository;
import com.fasterxml.jackson.databind.JsonNode;
import org.springframework.security.crypto.password.PasswordEncoder;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.Before;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.mock.mockito.MockBean;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.ValueOperations;
import org.springframework.data.redis.listener.RedisMessageListenerContainer;
import org.springframework.http.MediaType;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.junit4.SpringRunner;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.MvcResult;

import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

@RunWith(SpringRunner.class)
@SpringBootTest
@AutoConfigureMockMvc
@ActiveProfiles("test")
public class JwtAndSecurityIntegrationTest {

    @Autowired
    private MockMvc mockMvc;

    @Autowired
    private UserRepository userRepository;

    @Autowired
    private PasswordEncoder passwordEncoder;

    @MockBean
    private RedisMessageListenerContainer redisMessageListenerContainer;

    @MockBean
    private StringRedisTemplate stringRedisTemplate;

    private final ObjectMapper objectMapper = new ObjectMapper();

    @Before
    public void setupRedisMocks() {
        @SuppressWarnings("unchecked")
        ValueOperations<String, String> valueOps = mock(ValueOperations.class);
        when(stringRedisTemplate.opsForValue()).thenReturn(valueOps);
        if (userRepository.findByUsername("admin").isEmpty()) {
            User admin = new User("admin", passwordEncoder.encode("admin123"));
            admin.setCanModify(true);
            admin.setRoles(new java.util.HashSet<>(java.util.Collections.singletonList(ERole.ROLE_ADMIN)));
            userRepository.save(admin);
        }
        if (userRepository.findByUsername("kadir").isEmpty()) {
            User user = new User("kadir", passwordEncoder.encode("kadir123"));
            user.setRoles(new java.util.HashSet<>(java.util.Collections.singletonList(ERole.ROLE_USER)));
            userRepository.save(user);
        }
    }

    private String loginAndGetToken(String username, String password) throws Exception {
        String body = String.format("{\"username\":\"%s\",\"password\":\"%s\"}", username, password);
        MvcResult result = mockMvc.perform(post("/api/v1/auth/login")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(body))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.token").isNotEmpty())
                .andReturn();

        JsonNode json = objectMapper.readTree(result.getResponse().getContentAsString());
        return json.get("token").asText();
    }

    @Test
    public void rejectsUnauthenticatedRequests() throws Exception {
        mockMvc.perform(get("/api/v1/history"))
                .andExpect(status().isUnauthorized());
    }

    @Test
    public void firstRunSetupIsBlockedOnceUsersExist() throws Exception {
        mockMvc.perform(get("/api/v1/auth/setup-status"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.needsSetup").value(false));

        mockMvc.perform(post("/api/v1/auth/setup")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"username\":\"hacker\",\"password\":\"StrongPass123\"}"))
                .andExpect(status().isForbidden());
    }

    @Test
    public void enforcesAdminRbacOnAdminEndpoints() throws Exception {
        String userToken = loginAndGetToken("kadir", "kadir123");
        mockMvc.perform(get("/api/admin/users")
                        .header("Authorization", "Bearer " + userToken))
                .andExpect(status().isForbidden());

        String adminToken = loginAndGetToken("admin", "admin123");
        mockMvc.perform(get("/api/admin/users")
                        .header("Authorization", "Bearer " + adminToken))
                .andExpect(status().isOk());
    }

    @Test
    public void cancelRunningQueryPublishesToRedis() throws Exception {
        String userToken = loginAndGetToken("kadir", "kadir123");
        mockMvc.perform(post("/api/v1/query/cancel/req-123")
                        .header("Authorization", "Bearer " + userToken))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.status").value("CANCELLED"))
                .andExpect(jsonPath("$.requestId").value("req-123"));

        verify(stringRedisTemplate).convertAndSend("aidb_cancel_queue", "req-123");
        verify(stringRedisTemplate.opsForValue()).set(eq("aidb_cancel:req-123"), eq("1"), anyLong(), org.mockito.ArgumentMatchers.any());
    }

    @Test
    public void onlyAdminCanUpdateSystemAiModelConfig() throws Exception {
        String userToken = loginAndGetToken("kadir", "kadir123");
        String body = "{\"provider\":\"gemini\",\"modelName\":\"gemini-2.5-flash\",\"baseUrl\":\"https://generativelanguage.googleapis.com/v1beta/openai/\",\"apiKey\":\"secret-key-123\"}";

        // Standart kullanıcı değiştiremez (403)
        mockMvc.perform(org.springframework.test.web.servlet.request.MockMvcRequestBuilders.put("/api/admin/ai-config")
                        .header("Authorization", "Bearer " + userToken)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(body))
                .andExpect(status().isForbidden());

        // Admin değiştirebilir (200) ve API anahtarı yanıtta sızmaz
        String adminToken = loginAndGetToken("admin", "admin123");
        mockMvc.perform(org.springframework.test.web.servlet.request.MockMvcRequestBuilders.put("/api/admin/ai-config")
                        .header("Authorization", "Bearer " + adminToken)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(body))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.provider").value("gemini"))
                .andExpect(jsonPath("$.modelName").value("gemini-2.5-flash"))
                .andExpect(jsonPath("$.hasApiKey").value(true))
                .andExpect(jsonPath("$.apiKey").doesNotExist());

        // Standart kullanıcı aktif modeli okuyabilir (API anahtarı olmadan)
        mockMvc.perform(get("/api/v1/ai-config")
                        .header("Authorization", "Bearer " + userToken))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.provider").value("gemini"))
                .andExpect(jsonPath("$.modelName").value("gemini-2.5-flash"));
    }
}
