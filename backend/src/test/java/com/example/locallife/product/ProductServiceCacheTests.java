package com.example.locallife.product;

import org.junit.jupiter.api.Test;

import java.time.LocalDateTime;
import java.util.List;
import java.util.Optional;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

class ProductServiceCacheTests {
    private final ProductRepository repository = mock(ProductRepository.class);
    private final ProductCache cache = mock(ProductCache.class);
    private final ProductService service = new ProductService(repository, Optional.of(cache));

    @Test
    void cacheHitDoesNotQueryMysql() {
        ProductDetailResponse detail = detail();
        when(cache.getDetail(1001L)).thenReturn(ProductCacheLookup.hit(detail));

        assertThat(service.get(1001L)).contains(detail);
        verifyNoInteractions(repository);
    }

    @Test
    void cacheMissQueriesMysqlAndCachesAuthoritativeDetail() {
        Product product = product();
        when(cache.getDetail(1001L)).thenReturn(ProductCacheLookup.miss());
        when(cache.tryLockDetail(1001L)).thenReturn(Optional.of("product-lock"));
        when(repository.findById(1001L)).thenReturn(Optional.of(product));
        when(repository.findAttributes(1001L)).thenReturn(List.of());

        ProductDetailResponse result = service.get(1001L).orElseThrow();

        assertThat(result.id()).isEqualTo(1001L);
        verify(repository).findById(1001L);
        verify(cache).finishRebuild(1001L, "product-lock", 0L, Optional.of(result));
        verify(cache).unlockDetail(1001L, "product-lock");
    }

    @Test
    void emptySentinelDoesNotQueryMysql() {
        when(cache.getDetail(999L)).thenReturn(ProductCacheLookup.empty());

        assertThat(service.get(999L)).isEmpty();
        verifyNoInteractions(repository);
    }

    @Test
    void overlappingMissesShareTheSameMysqlRead() throws Exception {
        var readers = new java.util.concurrent.CountDownLatch(128);
        var stored = new java.util.concurrent.atomic.AtomicReference<>(ProductCacheLookup.miss());
        when(cache.getDetail(1001L)).thenAnswer(call -> {
            readers.countDown();
            return stored.get();
        });
        when(cache.tryLockDetail(1001L)).thenReturn(Optional.of("owner"));
        when(repository.findById(1001L)).thenAnswer(call -> {
            assertThat(readers.await(15, java.util.concurrent.TimeUnit.SECONDS)).isTrue();
            return Optional.of(product());
        });
        // Once the first reader populates the cache, a late reader sees the published value.
        org.mockito.Mockito.doAnswer(call -> {
            Optional<ProductDetailResponse> detail = call.getArgument(3);
            stored.set(ProductCacheLookup.hit(detail.orElseThrow()));
            return null;
        }).when(cache).finishRebuild(org.mockito.ArgumentMatchers.eq(1001L), org.mockito.ArgumentMatchers.eq("owner"),
                org.mockito.ArgumentMatchers.anyLong(), org.mockito.ArgumentMatchers.any());
        var pool = java.util.concurrent.Executors.newFixedThreadPool(128);
        try {
            var results = java.util.stream.IntStream.range(0, 128)
                    .mapToObj(i -> pool.submit(() -> service.get(1001L))).toList();
            for (var result : results) assertThat(result.get()).isPresent();
            verify(repository).findById(1001L);
        } finally {
            pool.shutdownNow();
        }
    }

    private Product product() {
        return new Product(
                1001L, "kuaisearch", "fixture-phone-1", "测试手机", "测试品牌",
                "测试卖家", "手机/数码/电脑办公", "手机通讯", "智能手机",
                299900L, "CNY", "ACTIVE", 1L,
                "12GB内存", "test_fixture",
                "fixture-v1", "MIT",
                "https://huggingface.co/datasets/benchen4395/KuaiSearch",
                LocalDateTime.of(2026, 7, 28, 0, 0)
        );
    }

    private ProductDetailResponse detail() {
        Product product = product();
        return new ProductDetailResponse(
                product.id(), product.source(), product.sourceItemId(), product.title(),
                product.brand(), product.seller(), product.categoryL1(), product.categoryL2(),
                product.categoryL3(), product.priceMinor(), product.currency(), product.lifecycleStatus(), product.entityVersion(),
                null, null,
                product.attributeText(), product.dataNature(),
                product.datasetRevision(), product.sourceLicense(), product.provenanceUrl(),
                product.importedAt(), List.of()
        );
    }
}
