package com.example;

import org.junit.Test;
import org.junit.runner.RunWith;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.mock.mockito.MockBean;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.listener.RedisMessageListenerContainer;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.junit4.SpringRunner;

@RunWith(SpringRunner.class)
@SpringBootTest
@ActiveProfiles("test")
public class BasicApplicationTests {

    @MockBean
    private RedisMessageListenerContainer redisMessageListenerContainer;

    @MockBean
    private StringRedisTemplate stringRedisTemplate;

    @Test
    public void contextLoads() {
    }
}
