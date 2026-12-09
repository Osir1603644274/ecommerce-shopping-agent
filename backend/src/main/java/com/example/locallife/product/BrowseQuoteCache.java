package com.example.locallife.product;

import com.example.locallife.diagnostics.BackendTrace;
import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.RedisCallback;
import org.springframework.data.redis.core.types.Expiration;
import org.springframework.data.redis.connection.RedisStringCommands.SetOption;
import org.springframework.stereotype.Component;

import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.concurrent.*;
import java.util.function.Function;
import jakarta.annotation.PreDestroy;
import org.springframework.http.HttpStatus;
import org.springframework.web.server.ResponseStatusException;
import static com.example.locallife.product.ProductSourceResolutionController.*;

/** Short-lived display snapshots. Checkout never consults this cache. */
@Component
@ConditionalOnProperty(prefix="local-life.cache.product",name="enabled",havingValue="true",matchIfMissing=true)
public class BrowseQuoteCache {
    private static final long TTL_MS = 30_000;
    private static final Logger log = LoggerFactory.getLogger(BrowseQuoteCache.class);
    private final StringRedisTemplate redis;
    private final ObjectMapper json;
    private final ThreadPoolExecutor loaders = new ThreadPoolExecutor(2, 2, 30, TimeUnit.SECONDS,
        new ArrayBlockingQueue<>(8), task -> {
            var thread = new Thread(task, "browse-quote-fill");
            thread.setDaemon(true);
            return thread;
        });
    private final ConcurrentMap<FillKey, CompletableFuture<BackendTrace.Context>> inFlight = new ConcurrentHashMap<>();
    private record FillKey(Set<Identity> identities, boolean nativeKeys) {}
    public BrowseQuoteCache(StringRedisTemplate redis, ObjectMapper json) {
        this.redis = redis;
        this.json = json;
    }
    public static String key(long id) { return "local-life:product:browse-offer:v1:" + id; }

    @PreDestroy
    void stop() { loaders.shutdown(); }

    List<Resolved> lookup(List<Identity> identities, Function<List<Identity>,Map<Identity,Long>> keys,
                          Function<List<Identity>,List<Resolved>> load, boolean nativeKeys) {
        var snapshots = cached(identities, keys);
        var missing = identities.stream().filter(id -> !snapshots.containsKey(id)).toList();
        if (!missing.isEmpty()) {
            var wait = BackendTrace.start("cache", "等待后台填充展示报价");
            var future = schedule(missing, load, BackendTrace.current() != null, nativeKeys);
            try {
                // The request reads Redis again after publication. A slow fill survives its caller.
                var fill = future.get(1300, TimeUnit.MILLISECONDS);
                BackendTrace.attach(fill, wait);
                snapshots.putAll(cached(missing, keys));
                BackendTrace.finish(wait, "returned", snapshots.size());
            } catch (InterruptedException ex) {
                Thread.currentThread().interrupt();
                BackendTrace.finish(wait, "interrupted", null);
                if (snapshots.isEmpty()) throw unavailable();
            } catch (TimeoutException | ExecutionException ex) {
                BackendTrace.finish(wait, ex instanceof TimeoutException ? "pending" : "failed", null);
                if (snapshots.isEmpty()) throw unavailable();
            }
        }
        return identities.stream().map(snapshots::get).filter(Objects::nonNull).toList();
    }

    private Map<Identity,Resolved> cached(List<Identity> ids, Function<List<Identity>,Map<Identity,Long>> keys) {
        var lookup = BackendTrace.start("cache", "导购报价快照");
        try {
            var rows = read(keys.apply(ids));
            if (lookup != null) lookup.input = Map.of("hits", rows.size(), "misses", ids.size()-rows.size());
            BackendTrace.finish(lookup, "lookup", rows.size());
            return rows;
        } catch (RuntimeException ex) {
            BackendTrace.finish(lookup, "failed", null);
            throw ex;
        }
    }

    private CompletableFuture<BackendTrace.Context> schedule(List<Identity> missing,
            Function<List<Identity>,List<Resolved>> load, boolean observed, boolean nativeKeys) {
        var key = new FillKey(Set.copyOf(missing), nativeKeys);
        var future = new CompletableFuture<BackendTrace.Context>();
        var existing = inFlight.putIfAbsent(key, future);
        if (existing != null) return existing;
        try {
            loaders.execute(() -> {
                var trace = observed ? BackendTrace.begin("BACKGROUND", "browse-quote-fill") : null;
                try (var ignored = CatalogReadBudget.open(2)) {
                    long started = System.currentTimeMillis();
                    write(load.apply(missing), started);
                    future.complete(trace);
                } catch (RuntimeException ex) {
                    future.completeExceptionally(ex);
                } finally {
                    BackendTrace.clear();
                    inFlight.remove(key, future);
                }
            });
        } catch (RejectedExecutionException ex) {
            inFlight.remove(key, future);
            future.completeExceptionally(ex);
        }
        return future;
    }

    private static ResponseStatusException unavailable() {
        return new ResponseStatusException(HttpStatus.SERVICE_UNAVAILABLE, "展示报价暂未就绪");
    }

    Map<Identity,Resolved> read(Map<Identity,Long> hints) {
        var hits = new HashMap<Identity,Resolved>();
        if (!hints.isEmpty()) {
            var entries = List.copyOf(hints.entrySet());
            try {
                var values = redis.opsForValue().multiGet(entries.stream().map(e -> key(e.getValue())).toList());
                if (values != null && values.size() == entries.size()) {
                    for (int i = 0; i < entries.size(); i++) {
                        if (values.get(i) == null) continue;
                        var e = entries.get(i);
                        try {
                            var row = json.readValue(values.get(i), Resolved.class);
                            if (row != null && row.offer() != null && e.getValue().toString().equals(row.productId())
                                    && e.getKey().equals(new Identity(row.source(),row.sourceItemId(),row.rawSha256())))
                                hits.put(e.getKey(),row);
                        } catch (JsonProcessingException ignored) { /* Refresh malformed entries from the catalog. */ }
                    }
                }
            } catch (RuntimeException ex) { log.warn("Browse offer cache read failed",ex); throw unavailable(); }
        }
        return hits;
    }

    void write(List<Resolved> rows, long startedMs) {
        long remaining = startedMs + TTL_MS - System.currentTimeMillis();
        if (rows.isEmpty() || remaining <= 0) return;
        try {
            redis.executePipelined((RedisCallback<Object>) connection -> {
                for (Resolved row : rows) {
                    if (row.offer() == null || row.offer().available() == null) continue;
                    try {
                        connection.stringCommands().set(key(Long.parseLong(row.productId())).getBytes(StandardCharsets.UTF_8),
                            json.writeValueAsBytes(row), Expiration.milliseconds(remaining), SetOption.SET_IF_ABSENT);
                    } catch (JsonProcessingException ex) { throw new IllegalStateException(ex); }
                }
                return null;
            });
        } catch (RuntimeException ex) { log.warn("Browse offer cache fill failed",ex); throw ex; }
    }
}
