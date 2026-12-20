package com.example.controller;

import org.springframework.web.bind.annotation.*;
import org.springframework.web.servlet.mvc.method.annotation.SseEmitter;
import org.springframework.http.MediaType;
import java.io.IOException;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;

@RestController
@RequestMapping("/api/sse")
@CrossOrigin(origins = "*") // Frontend erişimi için
public class SseController {

    // requestId ile SseEmitter nesnelerini eşleştiriyoruz
    public static final Map<String, SseEmitter> emitters = new ConcurrentHashMap<>();

    // Frontend SSE'ye abone olmadan önce gelen yanıtları kaybetmemek için kısa süreli tampon
    private static final Map<String, List<String>> pendingEvents = new ConcurrentHashMap<>();
    private static final Map<String, Long> pendingEventTimestamps = new ConcurrentHashMap<>();
    private static final long PENDING_TTL_MS = 60_000L;

    @GetMapping(value = "/subscribe/{requestId}", produces = MediaType.TEXT_EVENT_STREAM_VALUE)
    public SseEmitter subscribe(@PathVariable String requestId) {
        // 10 dakikalık bir zaman aşımı (timeout) belirliyoruz
        SseEmitter emitter = new SseEmitter(600_000L); 
        
        emitters.put(requestId, emitter);

        // Bağlantı bittiğinde veya hata aldığında listeden sil
        emitter.onCompletion(() -> emitters.remove(requestId));
        emitter.onTimeout(() -> emitters.remove(requestId));
        emitter.onError((e) -> emitters.remove(requestId));

        System.out.println("[SSE] Yeni abonelik başlatıldı. ID: " + requestId);

        // Abonelik açılmadan önce tamponlanmış yanıt varsa hemen ilet
        List<String> buffered = pendingEvents.remove(requestId);
        pendingEventTimestamps.remove(requestId);
        if (buffered != null) {
            synchronized (buffered) {
                for (String data : buffered) {
                    sendToEmitter(requestId, emitter, data);
                }
            }
        }

        return emitter;
    }

    // Python'dan veri geldiğinde MessageConsumer bu metodu çağıracak
    public static void sendNotification(String requestId, String data) {
        SseEmitter emitter = emitters.get(requestId);
        if (emitter != null) {
            sendToEmitter(requestId, emitter, data);
        } else {
            pruneExpiredPending();
            pendingEvents
                    .computeIfAbsent(requestId, k -> Collections.synchronizedList(new ArrayList<>()))
                    .add(data);
            pendingEventTimestamps.put(requestId, System.currentTimeMillis());
            System.out.println("[SSE] Abonelik henüz hazır değil, yanıt tamponlandı. ID: " + requestId);
        }
    }

    private static void sendToEmitter(String requestId, SseEmitter emitter, String data) {
        try {
            emitter.send(SseEmitter.event()
                    .name("query_result") // Frontend bu isimle dinleyecek
                    .data(data)
                    .id(requestId));
        } catch (IOException e) {
            emitters.remove(requestId);
            System.err.println("[SSE] Gönderim hatası: " + e.getMessage());
        }
    }

    private static void pruneExpiredPending() {
        long now = System.currentTimeMillis();
        pendingEventTimestamps.entrySet().removeIf(entry -> {
            if (now - entry.getValue() > PENDING_TTL_MS) {
                pendingEvents.remove(entry.getKey());
                return true;
            }
            return false;
        });
    }

    public static void completeAndRemove(String requestId) {
        pendingEvents.remove(requestId);
        pendingEventTimestamps.remove(requestId);
        SseEmitter emitter = emitters.remove(requestId);
        if (emitter != null) {
            try {
                emitter.complete();
            } catch (Exception ignored) {
            }
        }
    }
}