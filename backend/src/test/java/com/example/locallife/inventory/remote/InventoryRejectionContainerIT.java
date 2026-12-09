package com.example.locallife.inventory.remote;

import com.example.locallife.common.BusinessConflictException;
import com.example.locallife.inventory.InventoryStock;
import com.example.locallife.ordering.*;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.testcontainers.containers.MySQLContainer;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;

import java.util.List;
import java.util.UUID;

import static org.assertj.core.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

@Testcontainers
@SpringBootTest(properties = {"spring.sql.init.mode=never", "spring.flyway.enabled=true",
        "local-life.inventory.remote-enabled=true", "local-life.inventory.recovery-enabled=false",
        "local-life.fulfillment.enabled=true", "local-life.fulfillment.worker-enabled=false"})
class InventoryRejectionContainerIT {
    @Container static final MySQLContainer<?> mysql = new MySQLContainer<>("mysql:8.4");

    @DynamicPropertySource
    static void database(DynamicPropertyRegistry registry) {
        registry.add("spring.datasource.url", mysql::getJdbcUrl);
        registry.add("spring.datasource.username", mysql::getUsername);
        registry.add("spring.datasource.password", mysql::getPassword);
        registry.add("spring.datasource.driver-class-name", mysql::getDriverClassName);
    }

    @Autowired JdbcTemplate jdbc;
    @Autowired ObjectMapper json;
    @Autowired OrderService orders;
    @Autowired CartOrderService carts;
    @Autowired InventoryCommandDelivery delivery;
    @Autowired InventoryJournal journal;
    @MockitoBean RemoteInventoryClient inventory;
    @MockitoBean CommerceCatalogPort catalog;
    final String user = UUID.randomUUID().toString();
    String orderId;

    @BeforeEach void prepare() {
        jdbc.update("INSERT INTO user_account(id,username,password_hash,enabled,token_version) VALUES(?,?,'x',TRUE,0)", user, user);
        when(catalog.requireItem(eq("PRODUCT"), anyLong())).thenAnswer(call ->
                new CommerceItemSnapshot("PRODUCT", call.getArgument(1), "test", 100, "CNY", 1, "{}"));
        when(inventory.stock(eq("PRODUCT"), anyLong())).thenAnswer(call -> {
            Long item = call.getArgument(1);
            return new InventoryStock(item, "PRODUCT", item, 1, 1, 0, 0, 0L);
        });
    }

    private ObjectNode receipt(StockCommand command, String status) {
        return json.createObjectNode().put("commandId", command.commandId()).put("orderId", command.orderId())
                .put("requestHash", command.hash()).put("status", status);
    }

    private void rejectSingle() {
        when(inventory.apply(any())).thenAnswer(call -> {
            StockCommand command = call.getArgument(0);
            orderId = command.orderId();
            return receipt(command, "REJECTED").put("reason", "insufficient_stock");
        });
        assertThatThrownBy(() -> orders.create(new CreateOrderRequest("PRODUCT", 1L, 1, null), user, "single"))
                .isInstanceOf(BusinessConflictException.class).hasMessageContaining("insufficient_stock");
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM customer_order WHERE id=?", Integer.class, orderId)).isZero();
    }

    private String reserveId(long item) { return "reserve:" + orderId + ":PRODUCT:" + item; }
    private String state(String commandId) {
        return jdbc.queryForObject("SELECT status FROM inventory_command_journal WHERE command_id=?", String.class, commandId);
    }
    private int notifications() {
        return jdbc.queryForObject("SELECT COUNT(*) FROM outbox_event WHERE aggregate_id=? AND event_type=?",
                Integer.class, orderId, InventoryJournal.EVENT);
    }

    @Test void rejectionSurvivesOrderRollbackWithoutRelease() {
        rejectSingle();
        assertThat(state(reserveId(1))).isEqualTo("REJECTED");
        assertThat(jdbc.queryForObject("SELECT response_json->>'$.reason' FROM inventory_command_journal WHERE command_id=?",
                String.class, reserveId(1))).isEqualTo("insufficient_stock");
        delivery.reconcileTry(reserveId(1), orderId);
        assertThat(journal.settled(orderId)).isTrue();
        assertThat(jdbc.queryForList("SELECT command_id FROM inventory_command_journal WHERE order_id=?", String.class, orderId))
                .containsExactly(reserveId(1));
        assertThat(notifications()).isZero();
    }

    @Test void legacyTryWithMatchingRejectionClosesWithoutRelease() {
        rejectSingle();
        jdbc.update("UPDATE inventory_command_journal SET status='TRY' WHERE command_id=?", reserveId(1));
        delivery.reconcileTry(reserveId(1), orderId);
        assertThat(state(reserveId(1))).isEqualTo("REJECTED");
        assertThat(notifications()).isZero();
    }

    @Test void missingReceiptStillSchedulesOneRelease() {
        when(inventory.apply(any())).thenAnswer(call -> {
            orderId = call.<StockCommand>getArgument(0).orderId();
            throw new InventoryUnavailableException("unresolved");
        });
        assertThatThrownBy(() -> orders.create(new CreateOrderRequest("PRODUCT", 1L, 1, null), user, "unknown"))
                .isInstanceOf(InventoryUnavailableException.class);
        assertThat(state(reserveId(1))).isEqualTo("TRY");
        delivery.reconcileTry(reserveId(1), orderId);
        delivery.reconcileTry(reserveId(1), orderId);
        assertThat(state("release:" + orderId)).isEqualTo("PENDING");
        assertThat(notifications()).isOne();
    }

    @Test void rejectedCartLineDoesNotBlockReleaseOfAppliedLine() {
        when(inventory.apply(any())).thenAnswer(call -> {
            StockCommand command = call.getArgument(0);
            orderId = command.orderId();
            if ("RELEASE".equals(command.kind())) return receipt(command, "APPLIED");
            long item = command.items().get(0).itemId();
            if (item == 2) return receipt(command, "REJECTED").put("reason", "insufficient_stock");
            var applied = receipt(command, "APPLIED");
            applied.putArray("reservations").addObject().put("id", "reserved").put("stockId", item).put("status", "RESERVED");
            return applied;
        });
        var cart = new CreateCartOrderRequest(List.of(new CreateCartOrderRequest.Line("PRODUCT", 1L, 1),
                new CreateCartOrderRequest.Line("PRODUCT", 2L, 1)), null);
        assertThatThrownBy(() -> carts.create(cart, user, "cart")).isInstanceOf(BusinessConflictException.class)
                .hasMessageContaining("insufficient_stock");
        assertThat(state(reserveId(1))).isEqualTo("TRY");
        assertThat(state(reserveId(2))).isEqualTo("REJECTED");
        delivery.reconcileTry(reserveId(1), orderId);
        assertThat(notifications()).isOne();
        assertThat(delivery.deliver("release:" + orderId)).isTrue();
        assertThat(state("release:" + orderId)).isEqualTo("ACK");
        assertThat(journal.settled(orderId)).isTrue();
    }
}
