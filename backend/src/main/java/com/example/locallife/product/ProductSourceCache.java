package com.example.locallife.product;

import com.example.locallife.diagnostics.BackendTrace;
import com.example.locallife.product.ProductSourceResolutionController.Identity;
import com.github.benmanes.caffeine.cache.Cache;
import com.github.benmanes.caffeine.cache.Caffeine;
import io.micrometer.core.instrument.MeterRegistry;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.data.redis.connection.RedisStringCommands.SetOption;
import org.springframework.data.redis.core.RedisCallback;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.types.Expiration;
import org.springframework.stereotype.Component;

import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.*;
import java.util.concurrent.ThreadLocalRandom;
import java.util.concurrent.TimeUnit;

/** Cached location hints only. Every hit must be checked against current SQL identity and lifecycle. */
@Component
@ConditionalOnProperty(prefix = "local-life.cache.product", name = "enabled", havingValue = "true", matchIfMissing = true)
public class ProductSourceCache {
    private static final Logger log = LoggerFactory.getLogger(ProductSourceCache.class);
    private static final String PREFIX = "local-life:product:source:v1:";
    private final StringRedisTemplate redis;
    private final MeterRegistry meters;
    private final Duration ttl;
    private final Cache<Identity, Long> local = Caffeine.newBuilder()
            .maximumSize(10_000).expireAfterWrite(30, TimeUnit.SECONDS).build();

    public ProductSourceCache(StringRedisTemplate redis, MeterRegistry meters,
            @Value("${local-life.cache.product.detail-ttl-minutes:60}") long ttlMinutes) {
        this.redis = redis;
        this.meters = meters;
        this.ttl = Duration.ofMinutes(Math.max(1, ttlMinutes));
    }

    public Map<Identity, Long> getIds(List<Identity> identities) {
        if (identities.size() > 20) throw new IllegalArgumentException("source cache batch exceeds 20");
        var unique = identities.stream().distinct().toList();
        var hits = new LinkedHashMap<>(local.getAllPresent(unique));
        record("getIds", "lookup", "l1", "hit", hits.size());
        var misses = unique.stream().filter(identity -> !hits.containsKey(identity)).toList();
        record("getIds", "lookup", "l1", "miss", misses.size());
        if (misses.isEmpty()) return hits;
        try {
            var values = redis.opsForValue().multiGet(misses.stream().map(ProductSourceCache::key).toList());
            if (values == null || values.size() != misses.size()) {
                record("getIds", "lookup", "l2", "error", misses.size());
                return hits;
            }
            int found = 0, corrupt = 0;
            for (int i = 0; i < misses.size(); i++) {
                if (values.get(i) == null) continue;
                try {
                    long id = Long.parseLong(values.get(i));
                    if (id <= 0) throw new NumberFormatException("nonpositive id");
                    hits.put(misses.get(i), id);
                    local.put(misses.get(i), id);
                    found++;
                } catch (NumberFormatException ignored) { corrupt++; }
            }
            record("getIds", "lookup", "l2", "hit", found);
            record("getIds", "lookup", "l2", "miss", misses.size() - found - corrupt);
            record("getIds", "lookup", "l2", "corrupt", corrupt);
        } catch (RuntimeException ex) {
            log.warn("Failed to read product source cache; using authoritative source lookup", ex);
            record("getIds", "lookup", "l2", "error", misses.size());
        }
        return hits;
    }

    public void putIds(Map<Identity, Long> ids) {
        if (ids.isEmpty()) return;
        if (ids.size() > 20) throw new IllegalArgumentException("source cache batch exceeds 20");
        local.putAll(ids);
        record("putIds", "write", "l1", "filled", ids.size());
        try {
            redis.executePipelined((RedisCallback<Object>) connection -> {
                ids.forEach((identity, id) -> connection.stringCommands().set(
                        key(identity).getBytes(StandardCharsets.UTF_8),
                        id.toString().getBytes(StandardCharsets.UTF_8),
                        Expiration.from(jitterTtl()), SetOption.UPSERT));
                return null;
            });
            record("putIds", "write", "l2", "filled", ids.size());
        } catch (RuntimeException ex) {
            log.warn("Failed to fill product source cache; SQL results remain authoritative", ex);
            record("putIds", "write", "l2", "error", ids.size());
        }
    }

    public void evict(List<Identity> identities) {
        if (identities.isEmpty()) return;
        if (identities.size() > 20) throw new IllegalArgumentException("source cache batch exceeds 20");
        local.invalidateAll(identities);
        record("evict", "write", "l1", "evicted", identities.size());
        try {
            redis.delete(identities.stream().map(ProductSourceCache::key).toList());
            record("evict", "write", "l2", "evicted", identities.size());
        } catch (RuntimeException ex) {
            log.warn("Failed to evict rejected product source hints", ex);
            record("evict", "write", "l2", "error", identities.size());
        }
    }

    private Duration jitterTtl() {
        long seconds = ttl.toSeconds(), range = Math.max(1, seconds / 5);
        return Duration.ofSeconds(seconds + ThreadLocalRandom.current().nextLong(-range, range + 1));
    }

    static String key(Identity identity) {
        return PREFIX + identity.source() + ":" + identity.sourceItemId() + ":" + identity.rawSha256();
    }

    private void record(String method, String operation, String tier, String outcome, int count) {
        if (count == 0) return;
        BackendTrace.mark("cache", "商品来源批量 " + tier, outcome,
                ProductSourceCache.class, method, Map.of("operation", operation, "tier", tier, "count", count));
        meters.counter("local_life.cache." + operation, "entity", "product_source", "tier", tier,
                "outcome", outcome).increment(count);
    }
}
