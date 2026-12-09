package com.example.locallife.payment;

import jakarta.annotation.PreDestroy;
import org.apache.rocketmq.client.producer.*;
import org.apache.rocketmq.common.message.Message;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import java.nio.charset.StandardCharsets;
import java.util.UUID;

public class PaymentPublisher {
    private final JdbcTemplate jdbc;
    private final DefaultMQProducer producer;
    private final String topic;
    private boolean started;
    public PaymentPublisher(JdbcTemplate jdbc,@Value("${ROCKETMQ_NAMESERVER:localhost:9876}") String address,
            @Value("${ordinary-payment.topic:ordinary-payment-events-v1}") String topic) {
        this.jdbc=jdbc; this.topic=topic;
        producer=new DefaultMQProducer("ordinary-payment-outbox");
        producer.setNamesrvAddr(address); producer.setInstanceName(UUID.randomUUID().toString()); producer.setVipChannelEnabled(false);
    }
    @Scheduled(fixedDelayString="${ordinary-payment.relay-ms:1000}")
    public synchronized void send() throws Exception {
        for(String id:jdbc.queryForList("""
                SELECT id FROM payment_delivery WHERE outcome IS NULL AND next_send_at<=CURRENT_TIMESTAMP
                ORDER BY next_send_at,id LIMIT 50
                """,String.class)) {
            if(!started) { producer.start(); started=true; }
            Message message=new Message(topic,id.getBytes(StandardCharsets.US_ASCII)); message.setKeys(id);
            if(producer.send(message).getSendStatus()!=SendStatus.SEND_OK) throw new IllegalStateException("No broker acknowledgement");
            jdbc.update("""
                UPDATE payment_delivery SET sends=sends+1,next_send_at=TIMESTAMPADD(SECOND,30,CURRENT_TIMESTAMP)
                WHERE id=?
                """,id);
        }
    }
    @PreDestroy public synchronized void close() { producer.shutdown(); }
}
