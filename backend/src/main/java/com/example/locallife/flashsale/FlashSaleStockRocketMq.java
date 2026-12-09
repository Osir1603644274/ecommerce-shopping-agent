package com.example.locallife.flashsale;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.annotation.PreDestroy;
import org.apache.rocketmq.client.consumer.DefaultMQPushConsumer;
import org.apache.rocketmq.client.consumer.listener.ConsumeConcurrentlyStatus;
import org.apache.rocketmq.client.consumer.listener.MessageListenerConcurrently;
import org.apache.rocketmq.client.producer.DefaultMQProducer;
import org.apache.rocketmq.client.producer.SendStatus;
import org.apache.rocketmq.common.consumer.ConsumeFromWhere;
import org.apache.rocketmq.common.message.Message;
import org.apache.rocketmq.common.message.MessageExt;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

import java.nio.charset.StandardCharsets;
import java.util.UUID;

@Component
@ConditionalOnProperty(prefix="local-life.flash-sale", name="enabled", havingValue="true")
class FlashSaleStockRocketMq {
    private static final Logger log = LoggerFactory.getLogger(FlashSaleStockRocketMq.class);
    private final FlashSaleStockReservations reservations;
    private final FlashSaleOrderPersistenceService orders;
    private final ObjectMapper json;
    private final String address, commandTopic, receiptTopic, receiptGroup;
    private final boolean enabledForNew;
    private long nextBacklogCheck;
    private DefaultMQProducer producer;
    private DefaultMQPushConsumer consumer;

    FlashSaleStockRocketMq(FlashSaleStockReservations reservations, FlashSaleOrderPersistenceService orders,
            ObjectMapper json, @Value("${local-life.flash-sale.inventory-transport:http}") FlashSaleStockTransport mode,
            @Value("${local-life.inventory.remote-enabled:false}") boolean remoteInventory,
            @Value("${local-life.flash-sale.rocketmq.nameserver:localhost:9876}") String address,
            @Value("${local-life.flash-sale.inventory-command-topic:flash-stock-reserve-v1}") String commandTopic,
            @Value("${local-life.flash-sale.inventory-receipt-topic:flash-stock-receipts-v1}") String receiptTopic,
            @Value("${local-life.flash-sale.inventory-receipt-group:flash-stock-receipts-group-v1}") String receiptGroup) {
        this.reservations = reservations;
        this.orders = orders;
        this.json = json;
        this.enabledForNew = remoteInventory && mode == FlashSaleStockTransport.ROCKETMQ;
        this.address = address;
        this.commandTopic = commandTopic;
        this.receiptTopic = receiptTopic;
        this.receiptGroup = receiptGroup;
    }

    @Scheduled(fixedDelayString="${local-life.flash-sale.dispatch-delay:PT1S}")
    void dispatch() {
        try {
            // After switching admission to HTTP, finish work accepted under the MQ protocol.
            if (!enabledForNew && consumer == null) {
                long now = System.currentTimeMillis();
                if (now < nextBacklogCheck) return;
                nextBacklogCheck = now + 30_000;
                if (!reservations.hasInflight()) return;
            }
            ensureStarted();
            for (var pending : reservations.due()) {
                var command = new Message(commandTopic, pending.body().getBytes(StandardCharsets.UTF_8));
                command.setKeys(pending.orderId());
                if (producer.send(command).getSendStatus() != SendStatus.SEND_OK)
                    throw new IllegalStateException("Unconfirmed flash stock command");
                reservations.published(pending.orderId());
            }
        } catch (Exception failure) {
            log.warn("Flash stock dispatcher will retry durable commands", failure);
        }
    }

    private synchronized void ensureStarted() throws Exception {
        if (producer == null) {
            var candidate = new DefaultMQProducer(receiptGroup + "-commands");
            candidate.setNamesrvAddr(address);
            candidate.setInstanceName(UUID.randomUUID().toString());
            candidate.setVipChannelEnabled(false);
            candidate.setRetryTimesWhenSendFailed(0);
            try { candidate.start(); producer = candidate; }
            catch (Exception failure) { candidate.shutdown(); throw failure; }
        }
        if (consumer != null) return;
        var candidate = new DefaultMQPushConsumer(receiptGroup);
        candidate.setNamesrvAddr(address);
        candidate.setInstanceName(UUID.randomUUID().toString());
        candidate.setVipChannelEnabled(false);
        candidate.setConsumeFromWhere(ConsumeFromWhere.CONSUME_FROM_FIRST_OFFSET);
        candidate.setConsumeMessageBatchMaxSize(1);
        candidate.setConsumeThreadMin(1);
        candidate.setConsumeThreadMax(2);
        candidate.setPersistConsumerOffsetInterval(1000);
        try {
            candidate.subscribe(receiptTopic, "*");
            candidate.registerMessageListener((MessageListenerConcurrently) (messages, context) -> {
                context.setDelayLevelWhenNextConsume(1);
                try {
                    for (var message : messages) consumeReceipt(message);
                    return ConsumeConcurrentlyStatus.CONSUME_SUCCESS;
                } catch (Exception failure) {
                    log.warn("Flash stock receipt will retry", failure);
                    return ConsumeConcurrentlyStatus.RECONSUME_LATER;
                }
            });
            candidate.start();
            consumer = candidate;
        } catch (Exception failure) {
            candidate.shutdown();
            throw failure;
        }
    }

    void consumeReceipt(MessageExt message) throws Exception {
        var payload = new String(message.getBody(), StandardCharsets.UTF_8);
        FlashSaleStockReservations.Accepted accepted;
        try {
            var receipt = json.readValue(payload, FlashSaleStockReservations.Receipt.class);
            accepted = reservations.recordReceipt(message.getKeys(), receipt);
        } catch (JsonProcessingException | IllegalArgumentException malformed) {
            orders.deadLetter("stock-receipt:" + message.getMsgId(), json.writeValueAsString(payload),
                    message.getReconsumeTimes() + 1, malformed);
            return;
        }
        // Receipt commit precedes order creation. If this process dies here, both
        // broker redelivery and SQL recovery can resume from APPLIED without reserving again.
        if (accepted != null) orders.persist(accepted.orderId(), accepted.campaignId(), accepted.userId(),
                accepted.amountMinor(), message.getMsgId());
    }

    @PreDestroy
    synchronized void close() {
        if (consumer != null) consumer.shutdown();
        if (producer != null) producer.shutdown();
    }
}
