package com.example.inventoryservice;

import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.annotation.PreDestroy;
import jakarta.validation.Validator;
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
import org.springframework.scheduling.annotation.EnableScheduling;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

import java.util.UUID;

@Component
@EnableScheduling
@ConditionalOnProperty(prefix = "local-life.flash-sale", name = "inventory-transport", havingValue = "rocketmq")
class FlashReserveMessaging {
    private static final Logger log = LoggerFactory.getLogger(FlashReserveMessaging.class);
    private final ObjectMapper json;
    private final Validator validator;
    private final InventoryCommands inventory;
    private final String nameserver, commandTopic, receiptTopic, commandGroup;
    private DefaultMQProducer producer;
    private DefaultMQPushConsumer consumer;

    FlashReserveMessaging(ObjectMapper json, Validator validator, InventoryCommands inventory,
            @Value("${local-life.flash-sale.rocketmq.nameserver}") String nameserver,
            @Value("${local-life.flash-sale.inventory-command-topic}") String commandTopic,
            @Value("${local-life.flash-sale.inventory-receipt-topic}") String receiptTopic,
            @Value("${local-life.flash-sale.inventory-command-group}") String commandGroup) {
        this.json = json;
        this.validator = validator;
        this.inventory = inventory;
        this.nameserver = nameserver;
        this.commandTopic = commandTopic;
        this.receiptTopic = receiptTopic;
        this.commandGroup = commandGroup;
    }

    @Scheduled(fixedDelay = 5000)
    synchronized void connect() {
        if (consumer != null) return;
        var sender = new DefaultMQProducer(commandGroup + "-receipts");
        sender.setNamesrvAddr(nameserver);
        sender.setInstanceName(UUID.randomUUID().toString());
        sender.setVipChannelEnabled(false);
        var receiver = new DefaultMQPushConsumer(commandGroup);
        receiver.setNamesrvAddr(nameserver);
        receiver.setInstanceName(UUID.randomUUID().toString());
        receiver.setVipChannelEnabled(false);
        receiver.setConsumeFromWhere(ConsumeFromWhere.CONSUME_FROM_FIRST_OFFSET);
        receiver.setConsumeThreadMin(1);
        receiver.setConsumeThreadMax(2);
        receiver.setConsumeMessageBatchMaxSize(1);
        receiver.setPersistConsumerOffsetInterval(1000);
        try {
            sender.start();
            receiver.subscribe(commandTopic, "*");
            receiver.registerMessageListener((MessageListenerConcurrently) (messages, context) -> {
                context.setDelayLevelWhenNextConsume(1);
                try {
                    for (var message : messages) reserveAndReply(message, sender);
                    return ConsumeConcurrentlyStatus.CONSUME_SUCCESS;
                } catch (Exception failure) {
                    log.warn("Flash reserve delivery will retry, messageId={}", messages.get(0).getMsgId(), failure);
                    return ConsumeConcurrentlyStatus.RECONSUME_LATER;
                }
            });
            receiver.start();
            producer = sender;
            consumer = receiver;
        } catch (Exception failure) {
            receiver.shutdown();
            sender.shutdown();
            log.warn("Flash reserve listener could not start and will retry", failure);
        }
    }

    void reserveAndReply(MessageExt message, DefaultMQProducer sender) throws Exception {
        var command = json.readValue(message.getBody(), InventoryProtocol.Command.class);
        if (command == null || !validator.validate(command).isEmpty() ||
                !"RESERVE".equals(command.kind()) || !command.orderId().equals(message.getKeys()) ||
                !("flash-reserve:" + command.orderId()).equals(command.commandId()) ||
                command.items().size() != 1 || command.items().get(0) == null || command.items().get(0).quantity() != 1)
            throw new IllegalArgumentException("invalid_flash_reserve_command");

        // apply() commits once per command ID and returns the same stored receipt on redelivery.
        var receipt = inventory.apply(command);
        var reply = new Message(receiptTopic, json.writeValueAsBytes(receipt));
        reply.setKeys(command.orderId());
        if (sender.send(reply).getSendStatus() != SendStatus.SEND_OK)
            throw new IllegalStateException("flash_reserve_receipt_not_confirmed");
    }

    @PreDestroy
    synchronized void close() {
        if (consumer != null) consumer.shutdown();
        if (producer != null) producer.shutdown();
    }
}
