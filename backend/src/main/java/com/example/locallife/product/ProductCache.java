package com.example.locallife.product;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.github.benmanes.caffeine.cache.Cache;
import com.github.benmanes.caffeine.cache.Caffeine;
import io.micrometer.core.instrument.MeterRegistry;
import io.micrometer.core.instrument.Metrics;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import org.springframework.stereotype.Component;

import java.time.Duration;
import java.util.List;
import java.util.Optional;
import java.util.UUID;
import java.util.concurrent.ThreadLocalRandom;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicLong;

@Component
@ConditionalOnProperty(prefix = "local-life.cache.product", name = "enabled", havingValue = "true", matchIfMissing = true)
public class ProductCache {
    private static final Logger log = LoggerFactory.getLogger(ProductCache.class);
    public static final String INVALIDATION_CHANNEL = "local-life.cache-invalidation.v1";
    private static final String KEY_PREFIX = "local-life:product:detail:v2:";
    private static final String LOCK_KEY_PREFIX = "local-life:lock:product:detail:";
    private static final DefaultRedisScript<Long> UNLOCK_SCRIPT = new DefaultRedisScript<>(
            """
            if redis.call('get', KEYS[1]) == ARGV[1] then
                return redis.call('del', KEYS[1])
            end
            return 0
            """,
            Long.class
    );
    private final StringRedisTemplate redisTemplate;
    private final ObjectMapper objectMapper;
    private final Duration detailTtl;
    private final Duration emptyTtl;
    private final Duration lockTtl;
    private final Cache<Long, ProductCacheLookup> localCache;
    private final Cache<Long, ProductCacheLookup> fallback = Caffeine.newBuilder()
            .maximumSize(2_048).expireAfterWrite(Duration.ofSeconds(2)).build();
    private final AtomicLong retryRedisAt = new AtomicLong();
    private static final long COOLDOWN = TimeUnit.SECONDS.toNanos(1);
    @Value("${local-life.cache.product.slow-redis-ms:75}")
    private long slowRedisMillis = 75;
    // Bounded even for expired/missing products. A collision only skips an unrelated fill.
    private final long[] generations = new long[256];
    private static final DefaultRedisScript<Long> FILL_IF_OWNER = new DefaultRedisScript<>("""
            if redis.call('get', KEYS[1]) ~= ARGV[1] then return 0 end
            redis.call('psetex', KEYS[2], ARGV[2], ARGV[3])
            return 1
            """, Long.class);
    private final MeterRegistry meters;

    public ProductCache(
            StringRedisTemplate redisTemplate,
            ObjectMapper objectMapper,
            @Value("${local-life.cache.product.detail-ttl-minutes:60}") long detailTtlMinutes,
            @Value("${local-life.cache.product.empty-detail-ttl-minutes:2}") long emptyTtlMinutes,
            @Value("${local-life.cache.product.lock-ttl-seconds:10}") long lockTtlSeconds
    ) {
        this(redisTemplate, objectMapper, detailTtlMinutes, emptyTtlMinutes,
                lockTtlSeconds, Metrics.globalRegistry);
    }

    @Autowired
    public ProductCache(
            StringRedisTemplate redisTemplate,
            ObjectMapper objectMapper,
            @Value("${local-life.cache.product.detail-ttl-minutes:60}") long detailTtlMinutes,
            @Value("${local-life.cache.product.empty-detail-ttl-minutes:2}") long emptyTtlMinutes,
            @Value("${local-life.cache.product.lock-ttl-seconds:10}") long lockTtlSeconds,
            MeterRegistry meters
    ) {
        this.redisTemplate = redisTemplate;
        this.objectMapper = objectMapper;
        this.detailTtl = Duration.ofMinutes(detailTtlMinutes);
        this.emptyTtl = Duration.ofMinutes(emptyTtlMinutes);
        this.lockTtl = Duration.ofSeconds(lockTtlSeconds);
        this.meters = meters;
        this.localCache = Caffeine.newBuilder()
                .maximumSize(10_000)
                .expireAfterWrite(30, TimeUnit.SECONDS)
                .build();
    }

    public ProductCacheLookup getDetail(Long id) {
        ProductCacheLookup local = localCache.getIfPresent(id);
        if (local != null) {
            record("l1", local.isHit() ? "hit" : "empty");
            return local;
        }
        ProductCacheLookup recent = fallback.getIfPresent(id);
        if (recent != null) {
            record("fallback", "hit");
            return recent;
        }
        long started = System.nanoTime();
        long retryAt = retryRedisAt.get();
        long probeDeadline = started + COOLDOWN;
        if (retryAt != 0 && (started - retryAt < 0 || !retryRedisAt.compareAndSet(retryAt, probeDeadline))) {
            return ProductCacheLookup.miss();
        }
        long generation = generation(id);
        try {
            String json = redisTemplate.opsForValue().get(key(id));
            if (System.nanoTime() - started >= TimeUnit.MILLISECONDS.toNanos(slowRedisMillis)) {
                backOffRedis();
            } else if (retryAt != 0) {
                retryRedisAt.compareAndSet(probeDeadline, 0);
            }
            if (json == null) {
                record("l2", "miss");
                return ProductCacheLookup.miss();
            }
            if (json.isBlank()) {
                ProductCacheLookup empty = ProductCacheLookup.empty();
                putLocal(id, generation, empty);
                record("l2", "empty");
                return empty;
            }
            ProductCacheLookup hit = ProductCacheLookup.hit(
                    objectMapper.readValue(json, ProductDetailResponse.class)
            );
            putLocal(id, generation, hit);
            record("l2", "hit");
            return hit;
        } catch (JsonProcessingException ex) {
            deleteDetail(id);
            record("l2", "corrupt");
            return ProductCacheLookup.miss();
        } catch (RuntimeException ex) {
            backOffRedis();
            log.warn("Failed to read product cache for id={}", id, ex);
            record("l2", "error");
            return ProductCacheLookup.miss();
        }
    }

    private void backOffRedis() {
        retryRedisAt.set(System.nanoTime() + COOLDOWN);
    }

    boolean bypassRedis() {
        return retryRedisAt.get() != 0;
    }

    synchronized void rememberFallback(Long id, long observed, ProductDetailResponse value) {
        if (generation(id) == observed) fallback.put(id, ProductCacheLookup.hit(value));
    }

    synchronized long generation(Long id) {
        return generations[Long.hashCode(id) & 255];
    }

    private synchronized void putLocal(Long id, long observed, ProductCacheLookup value) {
        if (generation(id) == observed) localCache.put(id, value);
    }

    void finishRebuild(Long id, String owner, long generation, Optional<ProductDetailResponse> result) {
        try {
            String json = result.isPresent() ? objectMapper.writeValueAsString(result.get()) : "";
            long ttl = jitter(result.isPresent() ? detailTtl : emptyTtl).toMillis();
            Long written = redisTemplate.execute(FILL_IF_OWNER, List.of(lockKey(id), key(id)),
                    owner, Long.toString(ttl), json);
            if (Long.valueOf(1L).equals(written)) {
                putLocal(id, generation, result.map(ProductCacheLookup::hit).orElseGet(ProductCacheLookup::empty));
            }
        } catch (JsonProcessingException | RuntimeException ex) {
            log.warn("Failed to write product cache for id={}", id, ex);
        }
    }

    public static List<String> invalidationKeys(long id) {
        return List.of(key(id), BrowseQuoteCache.key(id), lockKey(id));
    }

    public void deleteDetail(Long id) {
        invalidateLocal(id);
        try {
            redisTemplate.delete(invalidationKeys(id));
        } catch (RuntimeException ex) {
            log.warn("Failed to delete product cache for id={}", id, ex);
        }
    }

    public synchronized void invalidateLocal(Long id) {
        generations[Long.hashCode(id) & 255]++;
        fallback.invalidate(id);
        localCache.invalidate(id);
    }

    public synchronized void invalidateAllLocal() {
        for (int i = 0; i < generations.length; i++) generations[i]++;
        fallback.invalidateAll();
        localCache.invalidateAll();
    }

    public Optional<String> tryLockDetail(Long id) {
        String ownerToken = UUID.randomUUID().toString();
        try {
            Boolean locked = redisTemplate.opsForValue()
                    .setIfAbsent(lockKey(id), ownerToken, lockTtl);
            if (!Boolean.TRUE.equals(locked)) {
                meters.counter(
                        "local_life.cache.lock",
                        "entity", "product",
                        "outcome", "contended"
                ).increment();
            }
            return Boolean.TRUE.equals(locked) ? Optional.of(ownerToken) : Optional.empty();
        } catch (RuntimeException exception) {
            log.warn("Failed to acquire product cache rebuild lock for id={}", id, exception);
            return Optional.of(ownerToken);
        }
    }

    public void unlockDetail(Long id, String ownerToken) {
        try {
            redisTemplate.execute(UNLOCK_SCRIPT, List.of(lockKey(id)), ownerToken);
        } catch (RuntimeException exception) {
            log.warn("Failed to release product cache rebuild lock for id={}", id, exception);
        }
    }

    private static Duration jitter(Duration base) {
        long baseSeconds = Math.max(1, base.toSeconds());
        long range = Math.max(1, Math.round(baseSeconds * 0.2));
        return Duration.ofSeconds(baseSeconds + ThreadLocalRandom.current().nextLong(-range, range + 1));
    }

    public static String key(Long id) {
        return KEY_PREFIX + id;
    }

    private static String lockKey(Long id) {
        return LOCK_KEY_PREFIX + id;
    }

    private void record(String tier, String outcome) {
        com.example.locallife.diagnostics.BackendTrace.mark("cache", "商品详情 " + tier, outcome);
        meters.counter(
                "local_life.cache.lookup",
                "entity", "product",
                "tier", tier,
                "outcome", outcome
        ).increment();
    }
}
