package com.example.locallife.product;

import com.example.locallife.inventory.InventoryReadPort;
import com.example.locallife.inventory.InventoryStock;
import org.junit.jupiter.api.Test;
import org.mybatis.spring.SqlSessionFactoryBean;
import org.mybatis.spring.SqlSessionTemplate;
import org.springframework.data.redis.RedisConnectionFailureException;
import org.springframework.data.redis.core.RedisCallback;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.AbstractDataSource;
import org.springframework.jdbc.datasource.DriverManagerDataSource;

import javax.sql.DataSource;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Proxy;
import java.sql.Connection;
import java.sql.SQLException;
import java.util.*;

import static com.example.locallife.product.ProductSourceCacheTests.identity;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

/** Real isolated H2 SQL + MyBatis; the Redis command fixture is in-memory and offline. */
class ProductSourceBatchCacheTests {
    @Test void nativeDisplayQuoteUsesProductKeysFromColdFillThroughWarmHit() throws Exception {
        var f = new Fixture();
        var snapshots = new BrowseQuoteCache(f.redis.redis, new com.fasterxml.jackson.databind.ObjectMapper());
        org.springframework.test.util.ReflectionTestUtils.setField(f.controller, "browseCache", snapshots);
        f.controller.setCache(null);
        var request = new ProductSourceResolutionController.Request(f.request(1,2).identities(), true, true, true);
        try {
            var cold = f.controller.resolve(request).data();
            assertThat(cold).extracting(ProductSourceResolutionController.Resolved::productId).containsExactly("1","2");
            assertThat(f.sql.sourceLookups()).isZero();
            assertThat(f.sql.idChecks()).isOne();
            f.sql.statements.clear();
            assertThat(f.controller.resolve(request).data()).isEqualTo(cold);
            assertThat(f.sql.selects()).isEmpty();
        } finally { snapshots.stop(); }
    }

    @Test void onlyDisplayRequestsUseSharedQuoteSnapshots() throws Exception {
        var f = new Fixture();
        var snapshots = new BrowseQuoteCache(f.redis.redis, new com.fasterxml.jackson.databind.ObjectMapper());
        org.springframework.test.util.ReflectionTestUtils.setField(f.controller, "browseCache", snapshots);
        var request = new ProductSourceResolutionController.Request(f.request(1,2).identities(), true, true);
        var cold = f.controller.resolve(request).data();
        assertThat(cold).hasSize(2);
        assertThat(f.sql.readers).containsOnly("browse-quote-fill");
        f.controller.setCache(f.redis.cache());
        f.sql.statements.clear();
        assertThat(f.controller.resolve(request).data()).isEqualTo(cold);
        assertThat(f.sql.selects()).isEmpty();
        f.jdbc.update("UPDATE product SET price_minor=7777 WHERE id=1");
        assertThat(f.controller.resolve(f.request(1,2)).data().get(0).offer().priceMinor()).isEqualTo(7777);
        assertThat(f.sql.readers).contains(Thread.currentThread().getName());
        f.redis.data.remove(BrowseQuoteCache.key(1L));
        var mixed = f.controller.resolve(request).data();
        assertThat(mixed.get(0).offer().priceMinor()).isEqualTo(7777);
        assertThat(mixed.get(1)).isEqualTo(cold.get(1));
    }

    @Test void coldWarmAndMixedBatchesAvoidWholeProductLoadsAndOnlyResolveMissingSources() throws Exception {
        var f = new Fixture();
        var request = f.request(1, 2);
        var cold = f.controller.resolve(request).data();
        assertThat(cold).hasSize(2).allSatisfy(row -> assertThat(row.offer().canPurchase()).isTrue());
        assertThat(f.sql.sourceLookups()).isEqualTo(1);
        assertThat(f.sql.idChecks()).isZero();
        assertThat(f.sql.selects()).hasSize(2); // identity with price + live inventory
        verify(f.products, never()).findByIds(anyList());
        f.sql.statements.clear();
        assertThat(f.controller.resolve(request).data()).isEqualTo(cold);
        assertThat(f.sql.sourceLookups()).isZero();
        assertThat(f.sql.idChecks()).isEqualTo(1);
        assertThat(f.sql.selects()).hasSize(2);

        f.sql.statements.clear();
        var mixed = f.controller.resolve(f.request(1, 2, 3)).data();
        assertThat(mixed).hasSize(3);
        assertThat(f.sql.sourceLookups()).isEqualTo(1);
        assertThat(f.sql.idChecks()).isEqualTo(1);
        assertThat(f.sql.sourceSql()).singleElement().satisfies(sql ->
                assertThat(sql.split("p.source=\\?", -1)).hasSize(2)); // one source miss, not all three
        verify(f.products, never()).findByIds(anyList());
        verify(f.mapper, never()).findById(anyLong());
        verify(f.mapper, never()).findAttributes(anyLong());
    }

    @Test void newJavaInstanceUsesL2HintsAndStillChecksAuthoritativeIdentity() throws Exception {
        var f = new Fixture();
        var first = f.controller.resolve(f.request(1, 2)).data();
        f.controller.setCache(f.redis.cache());
        f.sql.statements.clear();
        assertThat(f.controller.resolve(f.request(1, 2)).data()).isEqualTo(first);
        assertThat(f.sql.sourceLookups()).isZero();
        assertThat(f.sql.idChecks()).isEqualTo(1);
        assertThat(f.redis.meters.counter("local_life.cache.lookup", "entity", "product_source", "tier", "l2", "outcome", "hit").count()).isEqualTo(2);
    }

    @Test void priceCurrencyStatusAndInventoryChangesRemainFreshEvenWithoutEntityVersionUpdate() throws Exception {
        var f = new Fixture();
        f.controller.resolve(f.request(1, 2));
        f.jdbc.update("UPDATE product SET price_minor=7777,currency='USD' WHERE id=1");
        f.jdbc.update("UPDATE product SET price_minor=NULL WHERE id=2");
        f.jdbc.update("UPDATE inventory_stock SET available_quantity=0 WHERE item_id=1");
        var rows = f.controller.resolve(f.request(1, 2)).data();
        assertThat(rows.get(0).offer().priceMinor()).isEqualTo(7777);
        assertThat(rows.get(0).offer().currency()).isEqualTo("USD");
        assertThat(rows.get(0).offer().available()).isZero();
        assertThat(rows.get(0).offer().canPurchase()).isFalse();
        assertThat(rows.get(1).offer().priceMinor()).isNull();
        assertThat(rows.get(1).offer().canPurchase()).isFalse();

        f.jdbc.update("UPDATE product SET price_minor=1234,currency='CNY' WHERE id=1");
        assertThat(f.controller.resolve(f.request(1)).data().get(0).offer().priceMinor()).isEqualTo(1234);
        f.jdbc.update("UPDATE product SET price_minor=4567,entity_version=2 WHERE id=1");
        assertThat(f.controller.resolve(f.request(1)).data().get(0).offer().priceMinor()).isEqualTo(4567);
    }

    @Test void entityVersionChangeAndUnpublishDoNotServeOldPurchaseState() throws Exception {
        var f = new Fixture();
        f.controller.resolve(f.request(1, 2));
        f.jdbc.update("UPDATE product SET price_minor=9999,entity_version=entity_version+1 WHERE id=1");
        f.jdbc.update("UPDATE product SET lifecycle_status='ARCHIVED' WHERE id=2");
        f.sql.statements.clear();
        var rows = f.controller.resolve(f.request(1, 2)).data();
        assertThat(rows).singleElement().satisfies(row -> assertThat(row.offer().priceMinor()).isEqualTo(9999));
        assertThat(f.redis.data).doesNotContainKey(ProductSourceCache.key(identity(2)));
        f.sql.statements.clear();
        assertThat(f.controller.resolve(f.request(2)).data()).isEmpty();
        assertThat(f.sql.idChecks()).isZero(); // rejected hint was evicted, no repeated extra ID check
    }

    @Test void hashSourceAndIdentifierMismatchRejectHintsAndRebindingResolvesNewProduct() throws Exception {
        var f = new Fixture();
        f.controller.resolve(f.request(1, 2, 3));
        f.jdbc.update("UPDATE external_catalog_identity SET raw_sha=? WHERE product_id=1", HexFormat.of().parseHex("b".repeat(64)));
        f.jdbc.update("UPDATE product SET source='multicpr' WHERE id=2");
        f.jdbc.update("UPDATE product SET source_item_id='999' WHERE id=3");
        assertThat(f.controller.resolve(f.request(1, 2, 3)).data()).isEmpty();
        assertThat(f.controller.resolve(new ProductSourceResolutionController.Request(List.of(
                new ProductSourceResolutionController.Identity("kuaisearch", "1", "b".repeat(64))), true)).data()).hasSize(1);

        // Simulate a stale location after the same exact source record was reimported under another ID.
        f.redis.cache().putIds(Map.of(identity(4), 1L));
        var another = f.redis.cache();
        f.controller.setCache(another);
        var rows = f.controller.resolve(f.request(4)).data();
        assertThat(rows).singleElement().satisfies(row -> assertThat(row.productId()).isEqualTo("4"));
        assertThat(f.redis.data).containsEntry(ProductSourceCache.key(identity(4)), "4");
    }

    @Test void redisReadWriteAndEvictionFailureFallBackToSqlWithoutChangingResults() throws Exception {
        var f = new Fixture();
        var expected = f.controller.resolve(f.request(1, 2)).data();
        f.controller.setCache(f.redis.cache());
        when(f.redis.values.multiGet(anyCollection())).thenThrow(new RedisConnectionFailureException("isolated outage"));
        when(f.redis.redis.executePipelined(any(RedisCallback.class))).thenThrow(new RedisConnectionFailureException("isolated outage"));
        assertThat(f.controller.resolve(f.request(1, 2)).data()).isEqualTo(expected);
        when(f.redis.redis.delete(anyCollection())).thenThrow(new RedisConnectionFailureException("isolated outage"));
        f.jdbc.update("UPDATE product SET lifecycle_status='DELETED' WHERE id=1");
        assertThat(f.controller.resolve(f.request(1, 2)).data()).singleElement()
                .satisfies(row -> assertThat(row.productId()).isEqualTo("2"));
    }

    @Test void optionalCacheAndOffersPreserveLegacyAndSingleItemContracts() throws Exception {
        var f = new Fixture();
        var original = f.controller.resolve(f.request(1, 2)).data();
        f.controller.setCache(null);
        assertThat(f.controller.resolve(f.request(1, 2)).data()).isEqualTo(original);
        assertThat(f.controller.resolve(new ProductSourceResolutionController.Request(List.of(identity(1)))).data())
                .singleElement().satisfies(row -> assertThat(row.offer()).isNull());
        assertThat(f.offers.get(1).data()).isEqualTo(original.get(0).offer());
        assertThat(f.offers.batch(List.of(1L, 2L))).containsEntry(1L, original.get(0).offer());
        verify(f.products).findByIds(List.of(1L, 2L));
    }

    @Test void remoteInventoryBatchRemainsCurrentAndIsNeverCached() throws Exception {
        var f = new Fixture();
        var remote = mock(InventoryReadPort.class);
        f.offers.setRemoteInventory(remote);
        when(remote.stocks("PRODUCT", List.of(1L, 2L)))
                .thenReturn(List.of(stock(1, 3), stock(2, 2)))
                .thenReturn(List.of(stock(1, 0), stock(2, 1)));
        assertThat(f.controller.resolve(f.request(1, 2)).data().get(0).offer().canPurchase()).isTrue();
        assertThat(f.controller.resolve(f.request(1, 2)).data().get(0).offer().canPurchase()).isFalse();
        verify(remote, times(2)).stocks("PRODUCT", List.of(1L, 2L));
        assertThat(f.redis.data.values()).allSatisfy(value -> assertThat(value).matches("[1-4]"));
    }

    private static InventoryStock stock(long id, int available) {
        return new InventoryStock(id, "PRODUCT", id, 5, available, 0, 5-available, 1L);
    }

    static class Fixture {
        final CountingDataSource sql;
        final JdbcTemplate jdbc;
        final ProductMapper mapper;
        final ProductRepository products;
        final ProductOfferController offers;
        final ProductSourceResolutionController controller;
        final SourceRedisFixture redis = new SourceRedisFixture();
        Fixture() throws Exception {
            sql = new CountingDataSource(new DriverManagerDataSource("jdbc:h2:mem:" + UUID.randomUUID() + ";DB_CLOSE_DELAY=-1", "sa", ""));
            jdbc = new JdbcTemplate(sql);
            jdbc.execute("CREATE TABLE product(id BIGINT PRIMARY KEY,source VARCHAR(32),source_item_id VARCHAR(128),title VARCHAR(255),brand VARCHAR(64),seller VARCHAR(64),category_l1 VARCHAR(64),category_l2 VARCHAR(64),category_l3 VARCHAR(64),price_minor BIGINT,currency VARCHAR(8),lifecycle_status VARCHAR(32),entity_version BIGINT,attribute_text TEXT,data_nature VARCHAR(64),dataset_revision VARCHAR(64),source_license VARCHAR(128),provenance_url VARCHAR(255),imported_at TIMESTAMP,UNIQUE(source,source_item_id))");
            jdbc.execute("CREATE TABLE external_catalog_identity(product_id BIGINT PRIMARY KEY,raw_sha BINARY(32))");
            jdbc.execute("CREATE TABLE inventory_stock(item_type VARCHAR(32),item_id BIGINT,available_quantity INT)");
            for (long id = 1; id <= 4; id++) {
                jdbc.update("INSERT INTO product(id,source,source_item_id,title,price_minor,currency,lifecycle_status,entity_version) VALUES(?,'kuaisearch',?,'离线测试商品',?,'CNY','ACTIVE',1)", id, Long.toString(id), 1000 + id);
                jdbc.update("INSERT INTO external_catalog_identity VALUES(?,?)", id, HexFormat.of().parseHex("a".repeat(64)));
                jdbc.update("INSERT INTO inventory_stock VALUES('PRODUCT',?,5)", id);
            }
            var factory = new SqlSessionFactoryBean();
            factory.setDataSource(sql);
            var configuration = new org.apache.ibatis.session.Configuration();
            configuration.setMapUnderscoreToCamelCase(true);
            configuration.addMapper(ProductMapper.class);
            factory.setConfiguration(configuration);
            mapper = spy(new SqlSessionTemplate(Objects.requireNonNull(factory.getObject())).getMapper(ProductMapper.class));
            products = spy(new ProductRepository(mapper));
            offers = new ProductOfferController(products, jdbc);
            controller = new ProductSourceResolutionController(jdbc);
            controller.setOffers(offers);
            controller.setCache(redis.cache());
            sql.statements.clear();
            sql.readers.clear();
        }
        ProductSourceResolutionController.Request request(long... ids) {
            return new ProductSourceResolutionController.Request(Arrays.stream(ids).mapToObj(ProductSourceCacheTests::identity).toList(), true);
        }
    }

    static class CountingDataSource extends AbstractDataSource {
        final DataSource delegate;
        final List<String> statements = new ArrayList<>();
        final Set<String> readers = java.util.concurrent.ConcurrentHashMap.newKeySet();
        CountingDataSource(DataSource delegate) { this.delegate = delegate; }
        public Connection getConnection() throws SQLException { return wrap(delegate.getConnection()); }
        public Connection getConnection(String user, String password) throws SQLException { return wrap(delegate.getConnection(user, password)); }
        private Connection wrap(Connection raw) {
            return (Connection) Proxy.newProxyInstance(Connection.class.getClassLoader(), new Class<?>[]{Connection.class}, (proxy, method, args) -> {
                if ("prepareStatement".equals(method.getName())) {
                    statements.add((String) args[0]);
                    readers.add(Thread.currentThread().getName());
                }
                try { return method.invoke(raw, args); }
                catch (InvocationTargetException ex) { throw ex.getCause(); }
            });
        }
        List<String> selects() { return statements.stream().filter(s -> s.startsWith("SELECT")).toList(); }
        List<String> sourceSql() { return selects().stream().filter(s -> s.contains("p.source=?")).toList(); }
        long sourceLookups() { return sourceSql().size(); }
        long idChecks() { return selects().stream().filter(s -> s.contains("WHERE p.id IN")).count(); }
    }
}
