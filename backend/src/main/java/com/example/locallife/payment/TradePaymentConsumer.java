package com.example.locallife.payment;

import jakarta.annotation.PreDestroy;
import org.apache.rocketmq.client.consumer.DefaultMQPushConsumer;
import org.apache.rocketmq.client.consumer.listener.*;
import org.apache.rocketmq.common.consumer.ConsumeFromWhere;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Component;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import java.nio.charset.StandardCharsets;
import java.util.UUID;

@Component
@ConditionalOnProperty(name="ordinary-payment.role",havingValue="trade")
class TradePaymentConsumer {
    private final TradePaymentOrders orders;
    private final TradePaymentClient payments;
    private final JdbcTemplate jdbc;
    private final String address,topic,group;
    private DefaultMQPushConsumer consumer;
    TradePaymentConsumer(TradePaymentOrders orders,TradePaymentClient payments,JdbcTemplate jdbc,
            @Value("${ROCKETMQ_NAMESERVER:localhost:9876}") String address,
            @Value("${ordinary-payment.topic:ordinary-payment-events-v1}") String topic,
            @Value("${ordinary-payment.group:ordinary-payment-trade-v1}") String group) {
        this.orders=orders; this.payments=payments; this.jdbc=jdbc; this.address=address; this.topic=topic; this.group=group;
    }
    @Scheduled(fixedDelay=5000) public synchronized void connect() throws Exception {
        if(consumer!=null) return;
        var c=new DefaultMQPushConsumer(group);
        c.setNamesrvAddr(address); c.setInstanceName(UUID.randomUUID().toString()); c.setVipChannelEnabled(false);
        c.setConsumeThreadMin(1); c.setConsumeThreadMax(2); c.setConsumeMessageBatchMaxSize(1);
        c.setConsumeFromWhere(ConsumeFromWhere.CONSUME_FROM_FIRST_OFFSET);
        try {
            c.subscribe(topic,"*");
            c.registerMessageListener((MessageListenerConcurrently)(messages,context)->{
                try {
                    for(var message:messages) {
                        var event=payments.event(new String(message.getBody(),StandardCharsets.US_ASCII));
                        payments.ack(event.id(),orders.apply(event));
                    }
                    return ConsumeConcurrentlyStatus.CONSUME_SUCCESS;
                } catch(RuntimeException ex) {
                    org.slf4j.LoggerFactory.getLogger(getClass()).warn("Payment delivery will retry",ex);
                    return ConsumeConcurrentlyStatus.RECONSUME_LATER;
                }
            });
            c.start(); consumer=c;
        } catch(Exception e) { c.shutdown(); throw e; }
    }
    @Scheduled(fixedDelay=5000) public void recoverRefundRequests() {
        var intents=jdbc.queryForList("SELECT order_id,user_id,reason FROM trade_refund_intent WHERE delivered=FALSE LIMIT 50");
        for(var i:intents) {
            String order=(String)i.get("order_id");
            payments.deliver(order,(String)i.get("user_id"),(String)i.get("reason"));
            jdbc.update("UPDATE trade_refund_intent SET delivered=TRUE WHERE order_id=?",order);
        }
    }
    @PreDestroy public synchronized void close() { if(consumer!=null) consumer.shutdown(); }
}
