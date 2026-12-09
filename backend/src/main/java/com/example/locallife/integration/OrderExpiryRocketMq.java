package com.example.locallife.integration;

import com.example.locallife.ordering.OrderExpirySchedule;
import com.example.locallife.ordering.OrderService;
import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.annotation.PreDestroy;
import org.apache.rocketmq.client.consumer.DefaultMQPushConsumer;
import org.apache.rocketmq.client.consumer.listener.ConsumeConcurrentlyStatus;
import org.apache.rocketmq.client.consumer.listener.MessageListenerConcurrently;
import org.apache.rocketmq.client.producer.DefaultMQProducer;
import org.apache.rocketmq.client.producer.SendStatus;
import org.apache.rocketmq.common.consumer.ConsumeFromWhere;
import org.apache.rocketmq.common.message.Message;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import java.util.UUID;

/** Dedicated delayed topic alongside the normal RocketMQ domain-event topic. */
@Component
@ConditionalOnProperty(name="local-life.order.expiry-delay-enabled",havingValue="true")
public class OrderExpiryRocketMq {
    private static final Logger log=LoggerFactory.getLogger(OrderExpiryRocketMq.class);
    private final ObjectMapper json;
    private final OutboxMapper outbox;
    private final OrderService orders;
    private final String address,topic,group;
    private DefaultMQProducer producer;
    private DefaultMQPushConsumer consumer;
    public OrderExpiryRocketMq(ObjectMapper json,OutboxMapper outbox,OrderService orders,
            @Value("${local-life.order.expiry-nameserver:${local-life.flash-sale.rocketmq.nameserver:localhost:9876}}") String address,
            @Value("${local-life.order.expiry-topic:order-expiry-check-v1}") String topic,
            @Value("${local-life.order.expiry-consumer-group:order-expiry-check-v1}") String group) {
        this.json=json;this.outbox=outbox;this.orders=orders;this.address=address;this.topic=topic;this.group=group;
    }
    private synchronized DefaultMQProducer producer() throws Exception {
        if(producer==null) {
            var p=new DefaultMQProducer(group+"-producer");p.setNamesrvAddr(address);p.setInstanceName(UUID.randomUUID().toString());
            p.setVipChannelEnabled(false);p.setSendMsgTimeout(3000);p.setRetryTimesWhenSendFailed(0);
            try {p.start();producer=p;} catch(Exception e){p.shutdown();throw e;}
        }
        return producer;
    }
    @Scheduled(fixedDelayString="${local-life.order.expiry-consumer-start-delay:PT5S}")
    public synchronized void startConsumer() {
        if(consumer!=null) return;
        var c=new DefaultMQPushConsumer(group);c.setNamesrvAddr(address);c.setInstanceName(UUID.randomUUID().toString());
        c.setVipChannelEnabled(false);c.setConsumeFromWhere(ConsumeFromWhere.CONSUME_FROM_FIRST_OFFSET);
        c.setConsumeMessageBatchMaxSize(1);c.setConsumeThreadMin(1);c.setConsumeThreadMax(2);
        c.setMaxReconsumeTimes(8);c.setPersistConsumerOffsetInterval(1000);
        try {
            c.subscribe(topic,"*");
            c.registerMessageListener((MessageListenerConcurrently)(messages,context)->{
                context.setDelayLevelWhenNextConsume(1);
                try {for(var message:messages) consume(json.readValue(message.getBody(),EventEnvelope.class));return ConsumeConcurrentlyStatus.CONSUME_SUCCESS;}
                catch(Exception e){log.warn("Order expiry delivery will retry; database scan remains a fallback",e);return ConsumeConcurrentlyStatus.RECONSUME_LATER;}
            });
            c.start();consumer=c;
        } catch(Exception e){c.shutdown();log.warn("Order expiry consumer startup will retry",e);}
    }
    public void publish(EventEnvelope event) {
        try {
            Message message=message(event,System.currentTimeMillis());
            if(producer().send(message).getSendStatus()!=SendStatus.SEND_OK) throw new IllegalStateException("Delay broker did not acknowledge send");
        } catch(Exception e){if(e instanceof InterruptedException) Thread.currentThread().interrupt();throw new IllegalStateException("Order expiry publication failed",e);}
    }
    Message message(EventEnvelope event,long now) throws Exception {
        if(!OrderExpirySchedule.EVENT_TYPE.equals(event.eventType()) || !"ORDER".equals(event.aggregateType())) throw new IllegalArgumentException("Unexpected expiry event");
        var payload=json.readTree(event.payloadJson());
        if(!event.aggregateId().equals(payload.path("orderId").asText()) || !payload.path("deliverAtEpochMs").canConvertToLong()
                || payload.path("deliverAtEpochMs").asLong()<=0) throw new IllegalArgumentException("Invalid expiry schedule");
        Message message=new Message(topic,json.writeValueAsBytes(event));message.setKeys(event.id());
        // Use the ORIGINAL absolute deadline on retries. Overdue events become due immediately.
        message.setDeliverTimeMs(Math.max(now+1000,payload.path("deliverAtEpochMs").asLong()));
        return message;
    }
    void consume(EventEnvelope event) throws Exception {
        if(event==null || event.id()==null || !OrderExpirySchedule.EVENT_TYPE.equals(event.eventType()) || !"ORDER".equals(event.aggregateType()))
            throw new IllegalArgumentException("Unexpected expiry message");
        var durable=outbox.findById(event.id());
        if(durable==null || !event.aggregateId().equals(durable.aggregateId()) || !event.eventType().equals(durable.eventType())
                || !event.aggregateType().equals(durable.aggregateType()) || !json.readTree(event.payloadJson()).equals(json.readTree(durable.payloadJson())))
            throw new IllegalArgumentException("Expiry message does not match durable intent");
        // SQL status/deadline check, inventory release command and expiry Outbox commit together.
        orders.expireFromMessage(event.aggregateId());
    }
    @PreDestroy public synchronized void close(){if(consumer!=null)consumer.shutdown();if(producer!=null)producer.shutdown();}
}
