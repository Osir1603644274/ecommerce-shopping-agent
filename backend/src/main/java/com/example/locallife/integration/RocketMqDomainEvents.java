package com.example.locallife.integration;

import com.example.locallife.deployment.DeploymentProperties;
import com.example.locallife.fulfillment.FulfillmentEvents;
import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.annotation.PreDestroy;
import org.apache.rocketmq.client.consumer.DefaultMQPushConsumer;
import org.apache.rocketmq.client.consumer.listener.*;
import org.apache.rocketmq.client.producer.*;
import org.apache.rocketmq.common.consumer.ConsumeFromWhere;
import org.apache.rocketmq.common.message.*;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnExpression;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import java.nio.charset.StandardCharsets;
import java.util.*;

/** Each logical subscriber keeps its OWN broker group and durable Inbox identity. */
@Component
@ConditionalOnExpression("${local-life.messaging.enabled:true} and '${local-life.messaging.transport:rocketmq}' == 'rocketmq'")
public class RocketMqDomainEvents implements EventTransport, org.springframework.boot.actuate.health.HealthIndicator {
    private static final Logger log=LoggerFactory.getLogger(RocketMqDomainEvents.class);
    private final ObjectMapper json;private final MessagingProperties properties;private final InboundEventProcessor generic;
    private final FulfillmentEvents fulfillment;private final DomainEventDeadLetters deadLetters;
    private final String address,fulfillmentGroup;private final boolean fulfillmentEnabled;
    private final String clientInstanceName="domain-"+UUID.randomUUID();
    private DefaultMQProducer producer;private final Map<String,DefaultMQPushConsumer> consumers=new LinkedHashMap<>();
    public RocketMqDomainEvents(ObjectMapper json,MessagingProperties properties,InboundEventProcessor generic,
            FulfillmentEvents fulfillment,DomainEventDeadLetters deadLetters,DeploymentProperties deployment,
            @Value("${local-life.messaging.rocketmq.nameserver:${local-life.flash-sale.rocketmq.nameserver:localhost:9876}}") String address,
            @Value("${local-life.fulfillment.consumer-group:local-life-fulfillment-v1}") String fulfillmentGroup,
            @Value("${local-life.fulfillment.event-consumer-enabled:true}") boolean enabled){
        this.json=json;this.properties=properties;this.generic=generic;this.fulfillment=fulfillment;this.deadLetters=deadLetters;
        this.address=address;this.fulfillmentGroup=fulfillmentGroup;
        this.fulfillmentEnabled=enabled && !"catalog".equals(deployment.role());
    }
    private synchronized DefaultMQProducer producer() throws Exception{
        if(producer==null){
            var p=new DefaultMQProducer("domain-outbox-"+properties.consumerGroup());p.setNamesrvAddr(address);
            p.setInstanceName(clientInstanceName);p.setVipChannelEnabled(false);p.setSendMsgTimeout(3000);p.setRetryTimesWhenSendFailed(0);
            try{p.start();producer=p;}catch(Exception failure){p.shutdown();throw failure;}
        }
        return producer;
    }
    @Override public void publish(EventEnvelope event){
        try{
            Message message=new Message(properties.topic(),json.writeValueAsBytes(event));message.setKeys(event.id());message.setWaitStoreMsgOK(true);
            if(producer().send(message).getSendStatus()!=SendStatus.SEND_OK)throw new IllegalStateException("domain_send_not_acknowledged");
        }catch(Exception failure){if(failure instanceof InterruptedException)Thread.currentThread().interrupt();throw new IllegalStateException("RocketMQ domain publication unresolved",failure);}
    }
    @Override public String name(){return "rocketmq";}
    @Scheduled(fixedDelayString="${local-life.messaging.consumer-start-delay-ms:3000}")
    public synchronized void startConsumers(){
        try{
            start(properties.consumerGroup(),properties.topic(),false,false);
            start(properties.consumerGroup()+"-dead-letter-archive","%DLQ%"+properties.consumerGroup(),false,true);
            if(fulfillmentEnabled){
                start(fulfillmentGroup,properties.topic(),true,false);
                start(fulfillmentGroup+"-dead-letter-archive","%DLQ%"+fulfillmentGroup,true,true);
            }
        }catch(Exception failure){log.warn("RocketMQ domain consumer startup will retry",failure);}
    }
    private void start(String group,String topic,boolean fulfillmentConsumer,boolean dead) throws Exception{
        if(consumers.containsKey(group))return;
        var c=new DefaultMQPushConsumer(group);c.setNamesrvAddr(address);c.setInstanceName(clientInstanceName);
        c.setVipChannelEnabled(false);c.setConsumeFromWhere(ConsumeFromWhere.CONSUME_FROM_FIRST_OFFSET);
        c.setConsumeThreadMin(1);c.setConsumeThreadMax(2);c.setConsumeMessageBatchMaxSize(1);
        // A crashed/live Inbox claim must be allowed to reach its stale lease,
        // rather than being quarantined by a short broker retry budget first.
        int attempts=Math.max(properties.maxAttempts(),(int)Math.min(60,properties.staleClaimAfter().toMinutes()+3));
        c.setMaxReconsumeTimes(dead?Integer.MAX_VALUE:attempts-1);c.setPersistConsumerOffsetInterval(1000);c.subscribe(topic,"*");
        c.registerMessageListener((MessageListenerConcurrently)(messages,context)->{
            context.setDelayLevelWhenNextConsume(1);
            try{
                for(var message:messages){
                    if(dead)deadLetters.recordRocket(fulfillmentConsumer?fulfillmentGroup:properties.consumerGroup(),message);
                    else{
                        var event=json.readValue(message.getBody(),EventEnvelope.class);
                        if(fulfillmentConsumer)fulfillment.accept(event);else generic.process(properties.consumerId(),event);
                    }
                }
                return ConsumeConcurrentlyStatus.CONSUME_SUCCESS;
            }catch(Exception failure){
                for(Throwable cause=failure;cause!=null;cause=cause.getCause())if(cause instanceof InboxBusyException)context.setDelayLevelWhenNextConsume(7);
                log.warn("RocketMQ domain delivery retained for retry, group={}",group,failure);return ConsumeConcurrentlyStatus.RECONSUME_LATER;
            }
        });
        try{c.start();consumers.put(group,c);}catch(Exception failure){c.shutdown();throw failure;}
    }
    public synchronized Set<String> activeGroups(){return Set.copyOf(consumers.keySet());}
    @Override public synchronized org.springframework.boot.actuate.health.Health health(){
        int expected=fulfillmentEnabled?4:2;
        return (consumers.size()==expected?org.springframework.boot.actuate.health.Health.up():org.springframework.boot.actuate.health.Health.outOfService())
                .withDetail("transport","rocketmq").withDetail("topic",properties.topic()).withDetail("groups",activeGroups()).build();
    }
    @PreDestroy public synchronized void close(){consumers.values().forEach(DefaultMQPushConsumer::shutdown);if(producer!=null)producer.shutdown();}
}
