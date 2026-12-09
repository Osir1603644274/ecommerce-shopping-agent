package com.example.locallife.flashsale;

import com.example.locallife.inventory.remote.RemoteInventoryClient;
import com.example.locallife.inventory.remote.StockCommand;
import com.example.locallife.review.ReviewVectorSyncClient;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.*;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;
import java.time.LocalDateTime;
import java.time.ZoneOffset;
import java.util.*;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.Mockito.*;
import static org.mockito.ArgumentMatchers.*;

@SpringBootTest
class FlashSaleRemoteInventoryTests {
    @Autowired FlashSaleOrderPersistenceService orders;
    @Autowired FlashSaleRequestStore requests;
    @Autowired FlashSaleMapper mapper;
    @Autowired FlashSaleInventory inventory;
    @Autowired FlashSaleStockReservations stockReservations;
    @Autowired JdbcTemplate jdbc;
    @Autowired PlatformTransactionManager transactions;
    @Autowired ObjectMapper json;
    @MockitoBean RemoteInventoryClient client;
    @MockitoBean com.example.locallife.inventory.remote.InventoryJournal journal;
    @Autowired FlashSaleOrderLifecycle paymentLifecycle;
    @MockitoBean FlashSaleRedisGateway redis;
    @MockitoBean ReviewVectorSyncClient reviewSync;
    String id,user; Long campaign;
    List<StockCommand> calls;
    Map<String,String> receiptHashes;
    int[] available,reserved,sold;
    FlashSaleOrderLifecycle lifecycle;

    @BeforeEach void setup() {
        id=UUID.randomUUID().toString(); user=UUID.randomUUID().toString();
        jdbc.update("INSERT INTO user_account(id,username,password_hash,enabled,token_version) VALUES(?,?,'x',TRUE,0)",user,"flash-remote-"+user);
        jdbc.update("""
                INSERT INTO flash_sale_campaign(item_type,item_id,title,sale_price_minor,total_stock,available_stock,starts_at,ends_at,status,version)
                VALUES('PRODUCT',1001,'remote-test',100,3,3,?,?,'ACTIVE',0)
                """,LocalDateTime.now().minusMinutes(1),LocalDateTime.now().plusHours(1));
        campaign=jdbc.queryForObject("SELECT MAX(id) FROM flash_sale_campaign",Long.class);
        requests.accept(id,campaign,user,100);
        jdbc.update("UPDATE flash_sale_request SET inventory_managed=TRUE WHERE id=?",id);
        calls=new ArrayList<>(); receiptHashes=new HashMap<>();
        available=new int[]{2};reserved=new int[]{0};sold=new int[]{0};
        when(client.apply(any())).thenAnswer(invocation -> {
            StockCommand command=invocation.getArgument(0);calls.add(command);
            String previous=receiptHashes.putIfAbsent(command.commandId(),command.hash());
            if(previous!=null) assertThat(command.hash()).isEqualTo(previous);
            if(previous==null) switch(command.kind()) {
                case "RESERVE" -> { available[0]--; reserved[0]++; }
                case "RELEASE" -> { available[0]+=reserved[0]; reserved[0]=0; }
                case "CONFIRM" -> { sold[0]+=reserved[0]; reserved[0]=0; }
                default -> throw new AssertionError(command.kind());
            }
            return json.createObjectNode().put("status","APPLIED");
        });
        lifecycle=new FlashSaleOrderLifecycle(new FlashSaleLifecycleStore(jdbc),mapper,requests,inventory,redis,transactions,true);
    }
    @AfterEach void cleanup() {
        jdbc.update("DELETE FROM flash_sale_request WHERE campaign_id=?",campaign);
        jdbc.update("DELETE FROM flash_sale_order WHERE campaign_id=?",campaign);
        jdbc.update("DELETE FROM flash_sale_campaign WHERE id=?",campaign);
        jdbc.update("DELETE FROM user_account WHERE id=?",user);
    }
    FlashSaleOrder persist(){return orders.persist(id,campaign,user,100L,"msg-"+id);}
    String state(){return jdbc.queryForObject("SELECT status FROM flash_sale_request WHERE id=?",String.class,id);}

    private FlashSaleStockReservations.Receipt prepareMqReserve(String outcome) {
        jdbc.update("UPDATE flash_sale_request SET inventory_reserve_state='NEW' WHERE id=?", id);
        assertThat(persist()).isNull();
        // A database with whole-second timestamps can round the next dispatch into the next second.
        var body = org.awaitility.Awaitility.await().atMost(java.time.Duration.ofSeconds(3)).until(
                () -> stockReservations.due().stream().filter(p -> id.equals(p.orderId())).findFirst(),
                java.util.Optional::isPresent).orElseThrow().body();
        try {
            var command = json.readValue(body, StockCommand.class);
            assertThat(command.items()).containsExactly(new StockCommand.Item("PRODUCT",1001L,1));
            return new FlashSaleStockReservations.Receipt(command.commandId(), id, command.hash(), outcome);
        } catch (com.fasterxml.jackson.core.JsonProcessingException invalid) {
            throw new AssertionError(invalid);
        }
    }

    @Test void mqRecoveryWaitsForMatchingReceiptAndReplaysWithoutHttp() {
        var receipt = prepareMqReserve("APPLIED");
        assertThat(orders.persist(id,campaign,user,100L,"recovery:"+id)).isNull();
        assertThat(mapper.findCampaign(campaign).availableStock()).isEqualTo(3);
        var wrong = new FlashSaleStockReservations.Receipt(receipt.commandId(),id,"wrong","APPLIED");
        assertThatThrownBy(() -> stockReservations.recordReceipt(id,wrong)).isInstanceOf(IllegalArgumentException.class);
        assertThat(stockReservations.recordReceipt(id,receipt).orderId()).isEqualTo(id);
        stockReservations.published(id); // Receipt can arrive before SEND_OK is stored.
        new TransactionTemplate(transactions).executeWithoutResult(tx -> {
            assertThat(persist()).isNotNull();
            tx.setRollbackOnly();
        });
        assertThat(orders.persist(id,campaign,user,100L,"recovery:"+id).id()).isEqualTo(id);
        assertThat(stockReservations.recordReceipt(id,receipt)).isNull();
        assertThat(mapper.findCampaign(campaign).availableStock()).isEqualTo(2);
        assertThat(state()).isEqualTo("COMPLETED");
        verifyNoInteractions(client);
    }

    @Test void mqRejectedRestoresOnlyRedisAndNeverCreatesOrder() {
        var receipt = prepareMqReserve("REJECTED");
        stockReservations.published(id);
        assertThat(stockReservations.recordReceipt(id,receipt)).isNull();
        assertThat(state()).isEqualTo("COMPENSATING");
        orders.compensate(id,campaign,user);
        assertThat(stockReservations.recordReceipt(id,receipt)).isNull();
        verify(redis,times(1)).compensate(campaign,user,id);
        verifyNoInteractions(client);
        assertThat(state()).isEqualTo("DEAD");
        assertThat(mapper.findOrder(id)).isNull();
        assertThat(mapper.findCampaign(campaign).availableStock()).isEqualTo(3);
    }

    @Test void mqTimeoutReleasesInDoubtReservationAndLateAppliedCannotReopen() {
        var receipt = prepareMqReserve("APPLIED");
        jdbc.update("UPDATE flash_sale_request SET inventory_expires_at=? WHERE id=?",
                LocalDateTime.now(ZoneOffset.UTC).minusMinutes(1),id);
        assertThat(persist()).isNull();
        assertThat(state()).isEqualTo("COMPENSATING");
        orders.compensate(id,campaign,user);
        verify(client).apply(argThat(c -> c.commandId().equals("flash-release:"+id)));
        assertThat(stockReservations.recordReceipt(id,receipt)).isNull();
        assertThat(state()).isEqualTo("DEAD");
        assertThat(mapper.findOrder(id)).isNull();
    }

    @Test void successfulOrderAndDuplicateDeliveryReservePhysicalStockOnce() {
        persist();persist();
        assertThat(calls).hasSize(1);
        assertThat(calls.get(0).items()).containsExactly(new StockCommand.Item("PRODUCT",1001L,1));
        assertThat(available[0]).isEqualTo(1);assertThat(reserved[0]).isEqualTo(1);
        assertThat(state()).isEqualTo("COMPLETED");
    }
    @Test void tradeRollbackAfterRemoteCommitRetriesTheOriginalCommand() {
        var tx=new TransactionTemplate(transactions);
        tx.executeWithoutResult(status -> {persist();status.setRollbackOnly();});
        assertThat(mapper.findOrder(id)).isNull();assertThat(reserved[0]).isEqualTo(1);
        assertThat(state()).isEqualTo("PENDING");
        persist();
        assertThat(calls).hasSize(2);
        assertThat(calls.get(1)).isEqualTo(calls.get(0));
        assertThat(reserved[0]).isEqualTo(1);assertThat(available[0]).isEqualTo(1);
    }
    @Test void deadLetterReleasesRemoteReservationBeforeRedisAndBlocksLateOrder() {
        new TransactionTemplate(transactions).executeWithoutResult(status->{persist();status.setRollbackOnly();});
        assertThat(orders.deadLetterOrder("dead-"+id,"{}",8,new IllegalStateException("disk"),id,campaign,user)).isTrue();
        orders.compensate(id,campaign,user);orders.compensate(id,campaign,user);
        var sequence=inOrder(client,redis);
        sequence.verify(client).apply(argThat(c->"RESERVE".equals(c.kind())));
        sequence.verify(client).apply(argThat(c->"RELEASE".equals(c.kind())));
        sequence.verify(redis).compensate(campaign,user,id);
        assertThat(available[0]).isEqualTo(2);assertThat(state()).isEqualTo("DEAD");
        assertThatThrownBy(this::persist).isInstanceOf(RuntimeException.class);
    }
    @Test void unavailableInventoryCannotCreateAnOrderOrFinishCompensation() {
        doThrow(new IllegalStateException("inventory offline")).when(client).apply(any());
        assertThatThrownBy(this::persist).isInstanceOf(RuntimeException.class);
        assertThat(mapper.findOrder(id)).isNull();assertThat(state()).isEqualTo("PENDING");
        orders.deadLetterOrder("dead-"+id,"{}",8,new IllegalStateException(),id,campaign,user);
        assertThatThrownBy(()->orders.compensate(id,campaign,user)).isInstanceOf(RuntimeException.class);
        assertThat(state()).isEqualTo("COMPENSATING");verifyNoInteractions(redis);
    }
    @Test void cancelIsDurableReplaySafeAndOwnershipChecked() {
        persist();
        assertThatThrownBy(()->lifecycle.cancel(id,"another-user")).isInstanceOf(RuntimeException.class);
        assertThat(lifecycle.cancel(id,user).status()).isEqualTo("CANCELLED");
        lifecycle.cancel(id,user);
        assertThat(available[0]).isEqualTo(2);assertThat(mapper.findCampaign(campaign).availableStock()).isEqualTo(3);
        assertThat(calls.stream().filter(c->c.kind().equals("RELEASE"))).hasSize(1);
        assertThat(lifecycle.acceptPayment(id,user,100L,"CNY")).isEqualTo("LATE_REFUND");
    }
    @Test void paidOrderQueuesOneConfirmWithoutWaitingForInventory() {
        persist();
        assertThat(paymentLifecycle.acceptPayment(id,user,100L,"CNY")).isEqualTo("APPLIED");
        assertThat(paymentLifecycle.acceptPayment(id,user,100L,"CNY")).isEqualTo("APPLIED");
        assertThat(mapper.findOrder(id).status()).isEqualTo("PAID");
        assertThat(reserved[0]).isEqualTo(1);
        verify(journal).enqueue(new StockCommand("flash-confirm:"+id,id,"CONFIRM",List.of(),null));
        assertThatThrownBy(()->lifecycle.cancel(id,user)).isInstanceOf(RuntimeException.class);
    }
    @Test void failedCommandWriteRollsBackPaymentDecision() {
        persist();
        doThrow(new IllegalStateException("journal unavailable")).when(journal).enqueue(any());
        assertThatThrownBy(()->paymentLifecycle.acceptPayment(id,user,100L,"CNY")).isInstanceOf(IllegalStateException.class);
        assertThat(mapper.findOrder(id).status()).isEqualTo("PENDING_PAYMENT");
    }
    @Test void legacyPayingResumesWithOriginalStockCommand() {
        persist();
        jdbc.update("UPDATE flash_sale_order SET status='PAYING' WHERE id=?",id);
        lifecycle.recover();
        lifecycle.recover();
        assertThat(mapper.findOrder(id).status()).isEqualTo("PAID");
        verify(journal).enqueue(new StockCommand("flash-confirm:"+id,id,"CONFIRM",List.of(),null));
    }
    @Test void expiredOrderReturnsPhysicalStockAndQuota() {
        persist();
        jdbc.update("UPDATE flash_sale_request SET inventory_expires_at=? WHERE id=?",LocalDateTime.now(ZoneOffset.UTC).minusMinutes(1),id);
        lifecycle.recover();
        assertThat(mapper.findOrder(id).status()).isEqualTo("CANCELLED");
        assertThat(available[0]).isEqualTo(2);assertThat(mapper.findCampaign(campaign).availableStock()).isEqualTo(3);
    }
    @Test void redisRebuildKeepsCompensatingRequestsReservedUntilReleaseSucceeds() {
        orders.deadLetterOrder("dead-"+id,"{}",8,new IllegalStateException(),id,campaign,user);
        assertThat(mapper.pendingReservations(campaign)).isEqualTo(1);
        assertThat(mapper.findReservedBuyerIds(campaign)).contains(user);
        assertThat(mapper.reservations(campaign)).containsExactly(new FlashSaleMapper.Reservation(id,user));
        orders.compensate(id,campaign,user);
        assertThat(mapper.pendingReservations(campaign)).isZero();
        assertThat(mapper.reservations(campaign)).isEmpty();
    }
}
