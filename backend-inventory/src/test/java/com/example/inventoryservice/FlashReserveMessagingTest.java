package com.example.inventoryservice;

import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.validation.Validation;
import jakarta.validation.ValidatorFactory;
import org.apache.rocketmq.client.producer.DefaultMQProducer;
import org.apache.rocketmq.client.producer.SendResult;
import org.apache.rocketmq.client.producer.SendStatus;
import org.apache.rocketmq.common.message.Message;
import org.apache.rocketmq.common.message.MessageExt;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.core.io.ByteArrayResource;
import org.springframework.core.io.ClassPathResource;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.springframework.jdbc.datasource.init.ResourceDatabasePopulator;

import java.nio.charset.StandardCharsets;
import java.time.LocalDateTime;
import java.util.List;
import java.util.UUID;

import static com.example.inventoryservice.InventoryProtocol.*;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.Mockito.*;

class FlashReserveMessagingTest {
    private static final ValidatorFactory validation = Validation.buildDefaultValidatorFactory();
    private final ObjectMapper json = new ObjectMapper().findAndRegisterModules();
    private final DefaultMQProducer sender = mock(DefaultMQProducer.class);
    private InventoryCommands inventory;
    private FlashReserveMessaging consumer;

    @AfterAll static void closeValidation() { validation.close(); }

    @BeforeEach void setUp() throws Exception {
        var db = new DriverManagerDataSource("jdbc:h2:mem:" + UUID.randomUUID()
                + ";MODE=MySQL;DATABASE_TO_LOWER=TRUE;DB_CLOSE_DELAY=-1", "sa", "");
        for (String file : List.of("V1__owned_inventory.sql", "V2__returned_inventory.sql")) {
            var sql = new ClassPathResource("db/migration/" + file).getContentAsString(StandardCharsets.UTF_8)
                    .replace("response_json JSON", "response_json CLOB");
            new ResourceDatabasePopulator(new ByteArrayResource(sql.getBytes(StandardCharsets.UTF_8))).execute(db);
        }
        inventory = new InventoryCommands(new JdbcTemplate(db), json, new DataSourceTransactionManager(db));
        inventory.createStock(new Item("PRODUCT", 1L, 1));
        consumer = new FlashReserveMessaging(json, validation.getValidator(), inventory,
                "unused", "commands", "receipts", "test-group");
    }

    private MessageExt request(String order) throws Exception {
        var message = new MessageExt();
        message.setKeys(order);
        message.setBody(json.writeValueAsBytes(new Command("flash-reserve:" + order, order, "RESERVE",
                List.of(new Item("PRODUCT", 1L, 1)), LocalDateTime.now().plusMinutes(15).withNano(0))));
        return message;
    }

    private SendResult sendResult(SendStatus status) {
        var result = new SendResult();
        result.setSendStatus(status);
        return result;
    }

    @Test void replyFailureThenRedeliveryPublishesSameCommittedReceiptAndReservesOnlyOnce() throws Exception {
        var message = request("first");
        when(sender.send(any(Message.class))).thenReturn(sendResult(SendStatus.FLUSH_DISK_TIMEOUT),
                sendResult(SendStatus.SEND_OK), sendResult(SendStatus.SEND_OK));
        assertThatThrownBy(() -> consumer.reserveAndReply(message, sender)).hasMessage("flash_reserve_receipt_not_confirmed");
        consumer.reserveAndReply(message, sender);
        consumer.reserveAndReply(request("shortage"), sender);

        var sent = ArgumentCaptor.forClass(Message.class);
        verify(sender, times(3)).send(sent.capture());
        var replies = sent.getAllValues();
        assertThat(replies.get(0).getBody()).isEqualTo(replies.get(1).getBody());
        assertThat(replies.get(1).getKeys()).isEqualTo("first");
        assertThat(replies.get(1).getTopic()).isEqualTo("receipts");
        assertThat(json.readValue(replies.get(1).getBody(), Receipt.class))
                .isEqualTo(inventory.receipt("flash-reserve:first").orElseThrow());
        assertThat(json.readValue(replies.get(2).getBody(), Receipt.class).status()).isEqualTo("REJECTED");
        assertThat(inventory.stock("PRODUCT", 1L).orElseThrow().reservedQuantity()).isEqualTo(1);
    }

    @Test void mismatchedKeyCannotReserveStock() throws Exception {
        var message = request("first");
        message.setKeys("another");
        assertThatThrownBy(() -> consumer.reserveAndReply(message, sender)).hasMessage("invalid_flash_reserve_command");
        assertThat(inventory.receipt("flash-reserve:first")).isEmpty();
        verifyNoInteractions(sender);
    }
}
