package com.example.controller;

import com.example.database.entity.ERole;
import com.example.database.entity.User;
import com.example.database.repository.UserRepository;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.Before;
import org.junit.Test;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.junit.runner.RunWith;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.mock.mockito.MockBean;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.listener.RedisMessageListenerContainer;
import org.springframework.http.MediaType;
import org.springframework.mock.web.MockMultipartFile;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.junit4.SpringRunner;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.MvcResult;

import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.delete;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.multipart;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.content;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.header;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

@RunWith(SpringRunner.class)
@SpringBootTest
@AutoConfigureMockMvc
@ActiveProfiles("test")
public class DocumentControllerTest {

    @Autowired
    private MockMvc mockMvc;

    @Autowired
    private UserRepository userRepository;

    @Autowired
    private PasswordEncoder passwordEncoder;

    @Before
    public void ensureTestUser() {
        if (userRepository.findByUsername("kadir").isEmpty()) {
            User u = new User("kadir", passwordEncoder.encode("kadir123"));
            u.setRoles(new java.util.HashSet<>(java.util.Collections.singletonList(ERole.ROLE_USER)));
            userRepository.save(u);
        }
    }

    @MockBean
    private RedisMessageListenerContainer redisMessageListenerContainer;

    @MockBean
    private StringRedisTemplate stringRedisTemplate;

    private final ObjectMapper objectMapper = new ObjectMapper();

    private String loginAsUser() throws Exception {
        MvcResult res = mockMvc.perform(post("/api/v1/auth/login")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"username\":\"kadir\",\"password\":\"kadir123\"}"))
                .andExpect(status().isOk())
                .andReturn();
        return objectMapper.readTree(res.getResponse().getContentAsString()).get("token").asText();
    }

    @Test
    public void uploadListDownloadDeleteAndBlockPathTraversal() throws Exception {
        String token = loginAsUser();
        String testFile = "aidb_unit_test_sample.csv";

        // 1. Upload valid CSV
        MockMultipartFile csv = new MockMultipartFile(
                "file", testFile, "text/csv", "id,name\n1,TestRow\n".getBytes("UTF-8")
        );
        mockMvc.perform(multipart("/api/docs/upload")
                        .file(csv)
                        .header("Authorization", "Bearer " + token))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.status").value("UPLOADED"))
                .andExpect(jsonPath("$.filename").value(testFile));

        // 2. List contains uploaded file
        mockMvc.perform(get("/api/docs/list")
                        .header("Authorization", "Bearer " + token))
                .andExpect(status().isOk())
                .andExpect(content().string(org.hamcrest.Matchers.containsString(testFile)));

        // 3. Download returns exact file content
        mockMvc.perform(get("/api/docs/download/" + testFile)
                        .header("Authorization", "Bearer " + token))
                .andExpect(status().isOk())
                .andExpect(header().string("Content-Disposition", org.hamcrest.Matchers.containsString(testFile)))
                .andExpect(content().string("id,name\n1,TestRow\n"));

        // 4. Reject disallowed extension (.exe)
        MockMultipartFile badExt = new MockMultipartFile(
                "file", "malware.exe", "application/octet-stream", "MZ".getBytes("UTF-8")
        );
        mockMvc.perform(multipart("/api/docs/upload")
                        .file(badExt)
                        .header("Authorization", "Bearer " + token))
                .andExpect(status().isBadRequest());

        // 5. Reject Path Traversal on upload
        MockMultipartFile traversal = new MockMultipartFile(
                "file", "../evil.txt", "text/plain", "hack".getBytes("UTF-8")
        );
        mockMvc.perform(multipart("/api/docs/upload")
                        .file(traversal)
                        .header("Authorization", "Bearer " + token))
                .andExpect(status().isForbidden());

        // 6. Delete uploaded test file
        mockMvc.perform(delete("/api/docs/" + testFile)
                        .header("Authorization", "Bearer " + token))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.status").value("DELETED"));
    }
}
