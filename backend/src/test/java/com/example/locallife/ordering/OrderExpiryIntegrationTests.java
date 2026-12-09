package com.example.locallife.ordering;

import com.example.locallife.integration.OrderExpiryRocketMq;
import com.example.locallife.inventory.InventoryService;
import com.example.locallife.review.ReviewVectorSyncClient;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.test.context.bean.override.mockito.MockitoSpyBean;
import java.time.LocalDateTime;
import java.time.ZoneOffset;
import java.util.UUID;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.Mockito.*;
import static org.mockito.ArgumentMatchers.*;

@SpringBootTest(properties={"local-life.order.expiry-delay-enabled=true","local-life.order.expiry-enabled=false",
        "spring.datasource.url=jdbc:h2:mem:expiry_test;MODE=MySQL;DATABASE_TO_LOWER=TRUE;CASE_INSENSITIVE_IDENTIFIERS=TRUE"})
class OrderExpiryIntegrationTests {
    @Autowired OrderService orders;
    @Autowired InventoryService inventory;
    @Autowired JdbcTemplate jdbc;
    @MockitoBean OrderExpiryRocketMq broker;
    @MockitoBean ReviewVectorSyncClient reviews;
    @MockitoBean CommerceCatalogPort catalog;
    @MockitoSpyBean OrderExpirySchedule schedule;
    String user;long product;
    @BeforeEach void setup(){
        user=UUID.randomUUID().toString();product=Math.abs(UUID.randomUUID().getLeastSignificantBits()%100000000)+100000;
        jdbc.update("INSERT INTO user_account(id,username,password_hash,enabled,token_version) VALUES(?,?,'unused',TRUE,0)",user,user);
        inventory.createStock("PRODUCT",product,5);
        when(catalog.requireItem("PRODUCT",product)).thenReturn(new CommerceItemSnapshot("PRODUCT",product,"Expiry fixture",100,"CNY",1,"{}"));
    }
    OrderResponse create(){return orders.create(new CreateOrderRequest("PRODUCT",product,1,null),user,"expiry-fixture");}
    int count(String id,String type){return jdbc.queryForObject("SELECT COUNT(*) FROM outbox_event WHERE aggregate_id=? AND event_type=?",Integer.class,id,type);}
    void due(String id){jdbc.update("UPDATE customer_order SET expires_at=? WHERE id=?",LocalDateTime.now(ZoneOffset.UTC).minusSeconds(1),id);}
    @Test void creationAndIdempotentReplayKeepOneDurableSchedule() throws Exception {
        var order=create();assertThat(create().id()).isEqualTo(order.id());
        assertThat(count(order.id(),OrderExpirySchedule.EVENT_TYPE)).isEqualTo(1);
        String payload=jdbc.queryForObject("SELECT payload_json FROM outbox_event WHERE aggregate_id=? AND event_type=?",String.class,order.id(),OrderExpirySchedule.EVENT_TYPE);
        assertThat(new com.fasterxml.jackson.databind.ObjectMapper().readTree(payload).path("deliverAtEpochMs").asLong())
                .isEqualTo(order.expiresAt().toInstant(ZoneOffset.UTC).toEpochMilli());
        assertThat(inventory.getStock("PRODUCT",product).reservedQuantity()).isEqualTo(1);
        orders.cancel(order.id(),user,false);
    }
    @Test void failureAfterWritingIntentRollsBackOrderIntentAndStock(){
        OrderExpirySchedule target=org.springframework.test.util.AopTestUtils.getUltimateTargetObject(schedule);
        doAnswer(call->{call.callRealMethod();throw new IllegalStateException("injected after schedule insert");}).when(target).schedule(anyString(),any());
        assertThatThrownBy(this::create).isInstanceOf(IllegalStateException.class);
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM customer_order WHERE user_id=?",Integer.class,user)).isZero();
        assertThat(inventory.getStock("PRODUCT",product).availableQuantity()).isEqualTo(5);
        assertThat(inventory.getStock("PRODUCT",product).reservedQuantity()).isZero();
        // No schedule can commit without its order: its order ID is absent from this join.
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM outbox_event e LEFT JOIN customer_order o ON o.id=e.aggregate_id WHERE e.event_type=? AND o.id IS NULL",Integer.class,OrderExpirySchedule.EVENT_TYPE)).isZero();
    }
    @Test void earlyDeliveryRetriesThenDuplicateAndFallbackReleaseOnlyOnce(){
        var order=create();assertThatThrownBy(()->orders.expireFromMessage(order.id())).hasMessageContaining("before the database deadline");
        assertThat(orders.get(order.id(),user,false).status()).isEqualTo("PENDING_PAYMENT");
        due(order.id());orders.expireFromMessage(order.id());orders.expireFromMessage(order.id());orders.expireBatch(200);
        assertThat(orders.get(order.id(),user,false).status()).isEqualTo("EXPIRED");
        assertThat(inventory.getStock("PRODUCT",product).availableQuantity()).isEqualTo(5);
        assertThat(count(order.id(),"order.expired.v1")).isEqualTo(1);
        assertThat(jdbc.queryForObject("SELECT payload_json FROM outbox_event WHERE aggregate_id=? AND event_type='order.expired.v1'",String.class,order.id())).contains("DELAY_MESSAGE");
    }
    @Test void paidAndCancelledOrdersIgnoreLateMessages(){
        var paid=create();orders.markPaid(paid.id());due(paid.id());orders.expireFromMessage(paid.id());
        assertThat(orders.get(paid.id(),user,false).status()).isEqualTo("PAID");assertThat(count(paid.id(),"order.expired.v1")).isZero();
        var cancelled=orders.create(new CreateOrderRequest("PRODUCT",product,1,null),user,"cancelled-fixture");
        orders.cancel(cancelled.id(),user,false);due(cancelled.id());orders.expireFromMessage(cancelled.id());
        assertThat(orders.get(cancelled.id(),user,false).status()).isEqualTo("CANCELLED");
    }
    @Test void scannerClosesOrderWithUnpublishedSchedule(){
        var order=create();due(order.id());assertThat(orders.expireBatch(200)).isPositive();
        assertThat(orders.get(order.id(),user,false).status()).isEqualTo("EXPIRED");
        assertThat(jdbc.queryForObject("SELECT status FROM outbox_event WHERE aggregate_id=? AND event_type=?",String.class,order.id(),OrderExpirySchedule.EVENT_TYPE)).isEqualTo("PENDING");
        assertThat(jdbc.queryForObject("SELECT payload_json FROM outbox_event WHERE aggregate_id=? AND event_type='order.expired.v1'",String.class,order.id())).contains("FALLBACK_SCAN");
        orders.expireFromMessage(order.id());assertThat(count(order.id(),"order.expired.v1")).isEqualTo(1);
    }
    @Test void concurrentMessagesAndFallbackHaveOneBusinessEffect() throws Exception {
        var order=create();due(order.id());
        var pool=java.util.concurrent.Executors.newFixedThreadPool(3);
        var start=new java.util.concurrent.CountDownLatch(1);
        try {
            var jobs=new java.util.ArrayList<java.util.concurrent.Future<?>>();
            for(int i=0;i<2;i++)jobs.add(pool.submit(()->{start.await();orders.expireFromMessage(order.id());return null;}));
            jobs.add(pool.submit(()->{start.await();orders.expireBatch(200);return null;}));start.countDown();
            for(var job:jobs)job.get(10,java.util.concurrent.TimeUnit.SECONDS);
        } finally {pool.shutdownNow();}
        assertThat(count(order.id(),"order.expired.v1")).isEqualTo(1);
        assertThat(inventory.getStock("PRODUCT",product).availableQuantity()).isEqualTo(5);
        assertThat(inventory.getStock("PRODUCT",product).reservedQuantity()).isZero();
    }
}
