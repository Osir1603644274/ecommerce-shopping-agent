package com.example.locallife.identity;

import jakarta.annotation.PreDestroy;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.data.redis.connection.RedisStandaloneConfiguration;
import org.springframework.data.redis.connection.lettuce.LettuceClientConfiguration;
import org.springframework.data.redis.connection.lettuce.LettuceConnectionFactory;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import org.springframework.stereotype.Component;
import java.net.URI;
import java.time.Duration;
import java.util.List;

/** Separate browser store: does not replace the business Redis connection. */
@Component
@ConditionalOnProperty(name="local-life.browser.enabled", havingValue="true")
public class BrowserSessionStore {
    private static final DefaultRedisScript<Long> CAS = new DefaultRedisScript<>("""
        if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
        if ARGV[2] == '' then return redis.call('DEL', KEYS[1]) end
        redis.call('SET', KEYS[1], ARGV[2], 'EX', ARGV[3])
        return 1
        """, Long.class);
    private final LettuceConnectionFactory connection;
    private final StringRedisTemplate redis;
    public BrowserSessionStore(@Value("${local-life.browser.redis-url:${LOCAL_LIFE_BROWSER_REDIS_URL:redis://localhost:6379/14}}") String url) {
        URI uri = URI.create(url);
        if (!List.of("redis", "rediss").contains(uri.getScheme())) throw new IllegalArgumentException("Invalid browser Redis scheme");
        RedisStandaloneConfiguration config = new RedisStandaloneConfiguration(uri.getHost(), uri.getPort() < 0 ? 6379 : uri.getPort());
        config.setDatabase(uri.getPath().length() > 1 ? Integer.parseInt(uri.getPath().substring(1)) : 0);
        if (uri.getUserInfo() != null) {
            String[] parts = uri.getUserInfo().split(":", 2);
            if (parts.length == 2) { if (!parts[0].isEmpty()) config.setUsername(parts[0]); config.setPassword(parts[1]); }
            else config.setPassword(parts[0]);
        }
        var builder = LettuceClientConfiguration.builder().commandTimeout(Duration.ofSeconds(2));
        if ("rediss".equals(uri.getScheme())) builder.useSsl();
        connection = new LettuceConnectionFactory(config, builder.build());
        connection.afterPropertiesSet();
        redis = new StringRedisTemplate(connection);
    }
    public StringRedisTemplate redis() { return redis; }
    String get(String key) { return redis.opsForValue().get(key); }
    void put(String key, String value, long ttl) { redis.opsForValue().set(key, value, Duration.ofSeconds(ttl)); }
    boolean cas(String key, String expected, String value, long ttl) {
        return Long.valueOf(1).equals(redis.execute(CAS, List.of(key), expected, value == null ? "" : value, Long.toString(Math.max(ttl, 1))));
    }
    void delete(String key) { redis.delete(key); }
    @PreDestroy void close() { connection.destroy(); }
}
