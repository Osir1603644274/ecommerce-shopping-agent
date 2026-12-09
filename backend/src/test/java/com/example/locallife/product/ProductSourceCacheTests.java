package com.example.locallife.product;

import com.example.locallife.diagnostics.BackendTrace;
import com.example.locallife.product.ProductSourceResolutionController.Identity;
import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import org.junit.jupiter.api.Test;
import org.springframework.data.redis.RedisConnectionFailureException;
import org.springframework.data.redis.connection.RedisConnection;
import org.springframework.data.redis.connection.RedisStringCommands;
import org.springframework.data.redis.core.RedisCallback;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.ValueOperations;

import java.nio.charset.StandardCharsets;
import java.util.*;

import static org.assertj.core.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class ProductSourceCacheTests {
    @Test void coldReadUsesOneMgetThenPipelineAndWarmL1AvoidsRedis() {
        var redis = new SourceRedisFixture();
        var a = identity(1); var b = identity(2);
        var cache = redis.cache();
        assertThat(cache.getIds(List.of(a, b, a))).isEmpty();
        verify(redis.values).multiGet(List.of(ProductSourceCache.key(a), ProductSourceCache.key(b)));
        cache.putIds(Map.of(a, 101L, b, 102L));
        assertThat(cache.getIds(List.of(b, a))).containsExactlyInAnyOrderEntriesOf(Map.of(a, 101L, b, 102L));
        verify(redis.redis).executePipelined(any(RedisCallback.class));
        verifyNoMoreInteractions(redis.values);
        assertThat(redis.data).containsEntry(ProductSourceCache.key(a), "101");
        assertThat(redis.ttls).allSatisfy(ttl -> assertThat(ttl).isBetween(2_880_000L, 4_320_000L));
    }

    @Test void freshInstanceReusesL2AndRequestsOnlyUncachedKeysInMixedBatch() {
        var redis = new SourceRedisFixture();
        var a = identity(1); var b = identity(2); var c = identity(3);
        redis.cache().putIds(Map.of(a, 101L, b, 102L));
        var another = redis.cache();
        assertThat(another.getIds(List.of(a))).containsEntry(a, 101L);
        assertThat(another.getIds(List.of(a, b, c))).containsExactlyInAnyOrderEntriesOf(Map.of(a, 101L, b, 102L));
        verify(redis.values).multiGet(List.of(ProductSourceCache.key(b), ProductSourceCache.key(c)));
    }

    @Test void corruptAndUnavailableRedisAreMissesAndDoNotDisableLocalBackfill() {
        var redis = new SourceRedisFixture();
        var a = identity(1); var b = identity(2);
        redis.data.put(ProductSourceCache.key(a), "not-an-id");
        redis.data.put(ProductSourceCache.key(b), "-2");
        var cache = redis.cache();
        assertThat(cache.getIds(List.of(a, b))).isEmpty();
        when(redis.values.multiGet(anyCollection())).thenThrow(new RedisConnectionFailureException("isolated fixture outage"));
        when(redis.redis.executePipelined(any(RedisCallback.class))).thenThrow(new RedisConnectionFailureException("isolated fixture outage"));
        assertThat(cache.getIds(List.of(a))).isEmpty();
        cache.putIds(Map.of(a, 101L));
        assertThat(cache.getIds(List.of(a))).containsEntry(a, 101L);
    }

    @Test void rejectedHintEvictsBothTiersWithoutTouchingDetailNamespace() {
        var redis = new SourceRedisFixture();
        var a = identity(1);
        var cache = redis.cache();
        redis.data.put(ProductCache.key(101L), "existing full detail");
        cache.putIds(Map.of(a, 101L));
        cache.evict(List.of(a));
        assertThat(cache.getIds(List.of(a))).isEmpty();
        assertThat(redis.data).containsEntry(ProductCache.key(101L), "existing full detail");
        verify(redis.redis).delete(List.of(ProductSourceCache.key(a)));
        assertThatThrownBy(() -> cache.getIds(Collections.nCopies(21, a))).isInstanceOf(IllegalArgumentException.class);
    }

    @Test void observationsReportActualTierCountsAndRealCacheSource() {
        var redis = new SourceRedisFixture();
        var cache = redis.cache();
        var a = identity(1); var b = identity(2);
        var trace = BackendTrace.begin("POST", "/api/products/resolve-sources");
        try {
            cache.getIds(List.of(a, b));
            cache.putIds(Map.of(a, 101L, b, 102L));
            cache.getIds(List.of(a));
            assertThat(trace.events).filteredOn(e -> "hit".equals(e.outcome))
                    .singleElement().satisfies(e -> {
                        assertThat(e.input).containsEntry("tier", "l1").containsEntry("count", 1);
                        assertThat(e.source.get("symbol")).isEqualTo(ProductSourceCache.class.getName() + ".getIds");
                        assertThat(e.source.get("snippet").toString()).contains("multiGet");
                    });
            assertThat(redis.meters.counter("local_life.cache.lookup", "entity", "product_source", "tier", "l1", "outcome", "miss").count()).isEqualTo(2);
            assertThat(redis.meters.counter("local_life.cache.lookup", "entity", "product_source", "tier", "l2", "outcome", "miss").count()).isEqualTo(2);
        } finally { BackendTrace.clear(); }
    }

    @Test void existingProductCacheSwitchControlsOptionalSourceCacheInjection() {
        var context = new org.springframework.boot.test.context.runner.ApplicationContextRunner()
                .withUserConfiguration(ProductSourceCache.class, ProductSourceResolutionController.class)
                .withBean(StringRedisTemplate.class, () -> mock(StringRedisTemplate.class))
                .withBean(io.micrometer.core.instrument.MeterRegistry.class, SimpleMeterRegistry::new)
                .withBean(org.springframework.jdbc.core.JdbcTemplate.class, () -> mock(org.springframework.jdbc.core.JdbcTemplate.class));
        context.run(beans -> {
            assertThat(beans).hasSingleBean(ProductSourceCache.class);
            assertThat(org.springframework.test.util.ReflectionTestUtils.getField(
                    beans.getBean(ProductSourceResolutionController.class), "cache")).isSameAs(beans.getBean(ProductSourceCache.class));
        });
        context.withPropertyValues("local-life.cache.product.enabled=false").run(beans -> {
            assertThat(beans).doesNotHaveBean(ProductSourceCache.class);
            assertThat(org.springframework.test.util.ReflectionTestUtils.getField(
                    beans.getBean(ProductSourceResolutionController.class), "cache")).isNull();
        });
    }

    static Identity identity(long id) { return new Identity("kuaisearch", Long.toString(id), "a".repeat(64)); }
}

/** Offline Redis command fixture: executes the real cache's MGET/pipeline code, never opens a socket. */
class SourceRedisFixture {
    final StringRedisTemplate redis = mock(StringRedisTemplate.class);
    @SuppressWarnings("unchecked") final ValueOperations<String, String> values = mock(ValueOperations.class);
    final Map<String, String> data = new HashMap<>();
    final List<Long> ttls = new ArrayList<>();
    final SimpleMeterRegistry meters = new SimpleMeterRegistry();

    SourceRedisFixture() {
        when(redis.opsForValue()).thenReturn(values);
        when(values.multiGet(anyCollection())).thenAnswer(call -> {
            Collection<String> keys = call.getArgument(0);
            return keys.stream().map(data::get).toList();
        });
        var connection = mock(RedisConnection.class);
        var commands = mock(RedisStringCommands.class);
        when(connection.stringCommands()).thenReturn(commands);
        when(commands.set(any(byte[].class), any(byte[].class), any(), any())).thenAnswer(call -> {
            data.put(new String(call.getArgument(0), StandardCharsets.UTF_8), new String(call.getArgument(1), StandardCharsets.UTF_8));
            ttls.add(((org.springframework.data.redis.core.types.Expiration) call.getArgument(2)).getExpirationTimeInMilliseconds());
            return true;
        });
        when(redis.executePipelined(any(RedisCallback.class))).thenAnswer(call -> {
            ((RedisCallback<?>) call.getArgument(0)).doInRedis(connection);
            return List.of();
        });
        when(redis.delete(anyCollection())).thenAnswer(call -> {
            Collection<String> keys = call.getArgument(0);
            long removed = keys.stream().filter(key -> data.remove(key) != null).count();
            return removed;
        });
    }

    ProductSourceCache cache() { return new ProductSourceCache(redis, meters, 60); }
}
