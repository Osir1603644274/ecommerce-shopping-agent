package com.example.locallife.product;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;

import java.util.List;
import java.util.Optional;
import java.util.Map;
import java.util.Set;
import java.util.Objects;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CompletionException;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.Semaphore;
import java.util.concurrent.TimeUnit;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.web.server.ResponseStatusException;
import java.util.function.Function;
import java.util.stream.Collectors;

@Service
public class ProductService {
    private static final int DEFAULT_LIMIT = 20;
    private static final int MAX_LIMIT = 1500;
    private static final int CACHE_REBUILD_WAIT_ATTEMPTS = 3;
    private static final long CACHE_REBUILD_WAIT_MILLIS = 50L;
    private final ProductRepository repository;
    private final Optional<ProductCache> cache;
    private final Optional<ProductSearchPort> search;
    private Semaphore originSlots;
    private long originWaitMillis;
    private final ConcurrentHashMap<Long, CompletableFuture<Optional<ProductDetailResponse>>> rebuilding =
            new ConcurrentHashMap<>();

    public ProductService(ProductRepository repository, Optional<ProductCache> cache) {
        this(repository, cache, Optional.empty());
    }

    @Autowired
    public ProductService(
            ProductRepository repository,
            Optional<ProductCache> cache,
            Optional<ProductSearchPort> search
    ) {
        this.repository = repository;
        this.cache = cache;
        this.search = search;
    }

    @Autowired
    void configureOriginLimit(@Value("${spring.datasource.hikari.maximum-pool-size:10}") int poolSize,
            @Value("${local-life.cache.product.origin-wait-ms:1000}") long waitMillis) {
        if (waitMillis < 0) throw new IllegalArgumentException("Negative product origin wait");
        originSlots = new Semaphore(Math.max(1, poolSize - 2), true);
        originWaitMillis = waitMillis;
    }


    public List<ProductSummaryResponse> list(
            String query,
            String category,
            String brand,
            Long minPriceMinor,
            Long maxPriceMinor,
            Integer limit
    ) {
        return searchWithTrace(
                query, category, brand, minPriceMinor, maxPriceMinor, limit
        ).products();
    }

    public ProductSearchResult searchWithTrace(
            String query,
            String category,
            String brand,
            Long minPriceMinor,
            Long maxPriceMinor,
            Integer limit
    ) {
        return searchWithTrace(query,category,brand,minPriceMinor,maxPriceMinor,limit,null);
    }

    public ProductSearchResult searchWithTrace(String query,String category,String brand,
            Long minPriceMinor,Long maxPriceMinor,Integer limit,String catalogVersion) {
        String normalizedQuery = normalize(query);
        String normalizedCategory = normalize(category);
        String normalizedBrand = normalize(brand);
        int normalizedLimit = normalizeLimit(limit);
        String version = normalize(catalogVersion);
        Set<Long> members = version == null ? null : repository.findPublishedByIdAfter(version,0L,MAX_LIMIT)
                .stream().map(Product::id).collect(Collectors.toSet());
        if (normalizedQuery != null && search.isPresent()) {
            Optional<List<Long>> searchIds = search.get().search(
                    normalizedQuery,
                    normalizedCategory,
                    normalizedBrand,
                    minPriceMinor,
                    maxPriceMinor,
                    normalizedLimit
            );
            if (searchIds.isPresent()) {
                List<Long> recalled = searchIds.get().stream()
                        .filter(id -> members == null || members.contains(id)).toList();
                Map<Long, Product> byId = repository.findByIds(recalled).stream()
                        .collect(Collectors.toMap(Product::id, Function.identity()));
                // SQL IN does not preserve ES rank; restore it, including repeated IDs.
                List<Product> ordered = recalled.stream().map(byId::get).filter(Objects::nonNull).toList();
                List<ProductSummaryResponse> products = authoritativeProducts(ordered).stream()
                        .filter(product -> matchesHardConstraints(
                                product,
                                normalizedCategory,
                                normalizedBrand,
                                minPriceMinor,
                                maxPriceMinor
                        ))
                        .map(this::toSummary)
                        .toList();
                return new ProductSearchResult(
                        products, "elasticsearch", List.of(), recalled.size(),
                        products.size(), "mysql_product_inventory"
                );
            }
        }
        boolean controlledSearchFallback = normalizedQuery != null && search.isPresent();
        List<Product> candidates = version != null
                ? repository.findByCatalogFilters(version,normalizedQuery,normalizedCategory,normalizedBrand,
                        minPriceMinor,maxPriceMinor,normalizedLimit)
                : repository.findByFilters(
                        normalizedQuery,
                        normalizedCategory,
                        normalizedBrand,
                        minPriceMinor,
                        maxPriceMinor,
                        normalizedLimit);
        List<ProductSummaryResponse> products = (controlledSearchFallback
                ? authoritativeProducts(candidates) : candidates).stream()
                .map(this::toSummary)
                .toList();
        List<String> degraded = normalizedQuery != null && search.isPresent()
                ? List.of("elasticsearch")
                : List.of();
        return new ProductSearchResult(
                products, "mysql", degraded, products.size(), products.size(),
                "mysql_structured_fallback"
        );
    }

    public Optional<ProductDetailResponse> get(Long id) {
        if (cache.isEmpty()) {
            return queryProduct(id);
        }

        ProductCache productCache = cache.get();
        ProductCacheLookup lookup = productCache.getDetail(id);
        if (lookup.isHit()) {
            return Optional.of(lookup.detail());
        }
        if (lookup.isEmpty()) {
            return Optional.empty();
        }

        var result = new CompletableFuture<Optional<ProductDetailResponse>>();
        var ongoing = rebuilding.putIfAbsent(id, result);
        if (ongoing != null) {
            try {
                return ongoing.join();
            } catch (CompletionException failure) {
                if (failure.getCause() instanceof RuntimeException cause) throw cause;
                if (failure.getCause() instanceof Error cause) throw cause;
                throw failure;
            }
        }
        try {
            var detail = rebuildDetail(id, productCache);
            result.complete(detail);
            return detail;
        } catch (RuntimeException | Error failure) {
            result.completeExceptionally(failure);
            throw failure;
        } finally {
            rebuilding.remove(id, result);
        }
    }

    private Optional<ProductDetailResponse> rebuildDetail(Long id, ProductCache productCache) {
        long generation = productCache.generation(id);
        if (productCache.bypassRedis()) {
            var fresh = queryProduct(id);
            fresh.ifPresent(value -> productCache.rememberFallback(id, generation, value));
            return fresh;
        }
        Optional<String> lockToken = productCache.tryLockDetail(id);
        if (lockToken.isEmpty()) {
            return waitForCacheRebuild(id, productCache);
        }
        try {
            ProductCacheLookup latest = productCache.getDetail(id);
            if (latest.isHit()) {
                return Optional.of(latest.detail());
            }
            if (latest.isEmpty()) {
                return Optional.empty();
            }
            Optional<ProductDetailResponse> result = queryProduct(id);
            productCache.finishRebuild(id, lockToken.get(), generation, result);
            return result;
        } finally {
            productCache.unlockDetail(id, lockToken.get());
        }
    }

    public List<ProductDetailResponse> resolve(List<Long> ids) {
        List<Long> unique = ids.stream().distinct().toList();
        if (unique.isEmpty()) return List.of();
        Map<Long, Product> products = repository.findByIds(unique).stream()
                .filter(p -> !"DELETED".equalsIgnoreCase(p.lifecycleStatus()))
                .collect(Collectors.toMap(Product::id, Function.identity()));
        List<Long> present = unique.stream().filter(products::containsKey).toList();
        if (present.isEmpty()) return List.of();
        // This endpoint verifies a recalled candidate batch. Read inventory once
        // for the batch, not once per product over the remote service. Do not
        // treat a dependency failure as empty/zero stock or use stale cache.
        Map<Long, ProductCommerceFacts> facts = repository.findCommerceFactsByIds(present).stream()
                .collect(Collectors.toMap(ProductCommerceFacts::productId, Function.identity()));
        return present.stream().map(id -> toDetail(products.get(id), facts.get(id))).toList();
    }

    private Optional<ProductDetailResponse> waitForCacheRebuild(Long id, ProductCache productCache) {
        for (int attempt = 0; attempt < CACHE_REBUILD_WAIT_ATTEMPTS; attempt++) {
            if (!sleepBeforeRetry()) {
                break;
            }
            ProductCacheLookup lookup = productCache.getDetail(id);
            if (lookup.isHit()) {
                return Optional.of(lookup.detail());
            }
            if (lookup.isEmpty()) {
                return Optional.empty();
            }
        }
        return queryProduct(id);
    }

    private Optional<ProductDetailResponse> queryProduct(Long id) {
        if (originSlots == null) return loadDetail(id);
        try {
            if (!originSlots.tryAcquire(originWaitMillis, TimeUnit.MILLISECONDS))
                throw new ResponseStatusException(HttpStatus.SERVICE_UNAVAILABLE, "商品详情回源繁忙");
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            throw new ResponseStatusException(HttpStatus.SERVICE_UNAVAILABLE, "商品详情回源已中断", interrupted);
        }
        try {
            return loadDetail(id);
        } finally {
            originSlots.release();
        }
    }

    private Optional<ProductDetailResponse> loadDetail(Long id) {
        return repository.findById(id)
                .filter(product -> !"DELETED".equalsIgnoreCase(product.lifecycleStatus()))
                .map(this::toDetail);
    }

    private boolean sleepBeforeRetry() {
        try {
            Thread.sleep(CACHE_REBUILD_WAIT_MILLIS);
            return true;
        } catch (InterruptedException exception) {
            Thread.currentThread().interrupt();
            return false;
        }
    }

    private ProductSummaryResponse toSummary(Product product) {
        return new ProductSummaryResponse(
                product.id(), product.source(), product.sourceItemId(), product.title(), product.brand(),
                product.seller(), product.categoryL1(), product.categoryL2(), product.categoryL3(),
                product.priceMinor(), product.currency(),
                product.lifecycleStatus(), product.entityVersion(), product.attributeText(),
                product.dataNature(), product.datasetRevision(), product.sourceLicense(),
                product.provenanceUrl(), product.importedAt());
    }

    private ProductDetailResponse toDetail(Product product) {
        ProductCommerceFacts commerce = repository.findCommerceFacts(product.id()).orElse(null);
        return toDetail(product, commerce);
    }

    private ProductDetailResponse toDetail(Product product, ProductCommerceFacts commerce) {
        List<ProductAttributeResponse> attributes = repository.findAttributes(product.id()).stream()
                .map(attribute -> new ProductAttributeResponse(
                        attribute.key(), attribute.valueType(), attribute.rawValue(), attribute.normalizedText(),
                        attribute.normalizedNumber(), attribute.normalizedBoolean(), attribute.unit(),
                        attribute.evidenceField(), attribute.extractionMethod(), attribute.confidence()))
                .toList();
        return new ProductDetailResponse(
                product.id(), product.source(), product.sourceItemId(), product.title(), product.brand(),
                product.seller(), product.categoryL1(), product.categoryL2(), product.categoryL3(),
                product.priceMinor(), product.currency(),
                product.lifecycleStatus(), product.entityVersion(),
                commerce == null ? null : commerce.availableQuantity(),
                commerce == null ? null : commerce.inventoryVersion(),
                product.attributeText(),
                product.dataNature(), product.datasetRevision(), product.sourceLicense(),
                product.provenanceUrl(), product.importedAt(), attributes);
    }

    private String normalize(String value) {
        return value == null || value.isBlank() ? null : value.strip();
    }

    private int normalizeLimit(Integer limit) {
        return limit == null || limit <= 0 ? DEFAULT_LIMIT : Math.min(limit, MAX_LIMIT);
    }

    private static boolean matchesHardConstraints(
            Product product,
            String category,
            String brand,
            Long minPriceMinor,
            Long maxPriceMinor
    ) {
        if (!"ACTIVE".equalsIgnoreCase(product.lifecycleStatus())) {
            return false;
        }
        if (brand != null && (product.brand() == null
                || !product.brand().equalsIgnoreCase(brand))) {
            return false;
        }
        if (category != null && !categoryMatches(product, category)) {
            return false;
        }
        if (minPriceMinor == null && maxPriceMinor == null) {
            return true;
        }
        if (product.priceMinor() == null || product.priceMinor() <= 0) {
            return false;
        }
        return (minPriceMinor == null || product.priceMinor() >= minPriceMinor)
                && (maxPriceMinor == null || product.priceMinor() <= maxPriceMinor);
    }

    private List<Product> authoritativeProducts(List<Product> products) {
        if (products.isEmpty()) return List.of();
        List<Long> activeIds = products.stream().filter(p -> "ACTIVE".equals(p.lifecycleStatus()))
                .map(Product::id).distinct().toList();
        Map<Long, ProductCommerceFacts> factsById = repository.findCommerceFactsByIds(activeIds).stream()
                .collect(Collectors.toMap(ProductCommerceFacts::productId, Function.identity()));
        return products.stream().filter(product -> {
            return Optional.ofNullable(factsById.get(product.id()))
                .filter(facts -> facts.entityVersion().equals(product.entityVersion()))
                .filter(facts -> "ACTIVE".equalsIgnoreCase(facts.lifecycleStatus()))
                .filter(facts -> facts.priceMinor() != null)
                .filter(facts -> facts.availableQuantity() != null && facts.availableQuantity() > 0)
                .isPresent();
        }).toList();
    }

    private static boolean categoryMatches(Product product, String category) {
        return category.equals(product.categoryL1())
                || contains(product.categoryL2(), category)
                || contains(product.categoryL3(), category);
    }

    private static boolean contains(String value, String expected) {
        return value != null && value.contains(expected);
    }
}
