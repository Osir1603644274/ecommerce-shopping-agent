package com.example.locallife.search;

import com.example.locallife.integration.DomainEventDeadLetters;
import jakarta.annotation.PreDestroy;
import org.apache.rocketmq.client.consumer.DefaultMQPushConsumer;
import org.apache.rocketmq.client.consumer.listener.*;
import org.apache.rocketmq.client.producer.*;
import org.apache.rocketmq.common.consumer.ConsumeFromWhere;
import org.apache.rocketmq.common.message.Message;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.actuate.health.*;
import org.springframework.boot.autoconfigure.condition.ConditionalOnExpression;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import java.nio.charset.StandardCharsets;
import java.util.UUID;

/** One durable clustering group PER INSTANCE supplies reliable L1 fan-out. */
@Component
@ConditionalOnExpression("(${local-life.cache.shop.enabled:true} or ${local-life.cache.product.enabled:true}) and '${local-life.messaging.transport:rocketmq}' == 'rocketmq'")
class CacheInvalidationRocketMq implements CacheInvalidationTransport,HealthIndicator {
    private static final org.slf4j.Logger log=org.slf4j.LoggerFactory.getLogger(CacheInvalidationRocketMq.class);
    private final String nameserver,topic,group;private final CacheInvalidationSubscriber subscriber;private final DomainEventDeadLetters deadLetters;
    private final String clientInstanceName="cache-"+UUID.randomUUID();
    private DefaultMQProducer producer;private DefaultMQPushConsumer consumer,dead;private volatile boolean connected;
    CacheInvalidationRocketMq(CacheInvalidationSubscriber subscriber,DomainEventDeadLetters deadLetters,
        @Value("${local-life.messaging.rocketmq.nameserver:${local-life.flash-sale.rocketmq.nameserver:localhost:9876}}") String nameserver,
        @Value("${CACHE_INVALIDATION_TOPIC:cache-invalidation-v1}") String topic,
        @Value("${CACHE_INVALIDATION_CONSUMER_GROUP:cache-invalidation-${HOSTNAME:local}}") String group){
        this.subscriber=subscriber;this.deadLetters=deadLetters;this.nameserver=nameserver;this.topic=topic;this.group=group;
    }
    private synchronized DefaultMQProducer producer() throws Exception{
        if(producer==null){var p=new DefaultMQProducer(group+"-producer");p.setNamesrvAddr(nameserver);p.setInstanceName(clientInstanceName);p.setVipChannelEnabled(false);p.setSendMsgTimeout(3000);p.setRetryTimesWhenSendFailed(0);
            try{p.start();producer=p;}catch(Exception e){p.shutdown();throw e;}}
        return producer;
    }
    @Override public void publish(String id,String value){
        try{var message=new Message(topic,value.getBytes(StandardCharsets.UTF_8));message.setKeys(id);message.setWaitStoreMsgOK(true);
            if(producer().send(message).getSendStatus()!=SendStatus.SEND_OK)throw new IllegalStateException("cache_send_not_acknowledged");
        }catch(Exception e){if(e instanceof InterruptedException)Thread.currentThread().interrupt();throw new IllegalStateException("Cache broadcast unresolved",e);}
    }
    private DefaultMQPushConsumer start(boolean archive) throws Exception{
        var c=new DefaultMQPushConsumer(archive?group+"-dead-letter-archive":group);c.setNamesrvAddr(nameserver);c.setInstanceName(clientInstanceName);c.setVipChannelEnabled(false);
        c.setConsumeFromWhere(ConsumeFromWhere.CONSUME_FROM_FIRST_OFFSET);c.setConsumeThreadMin(1);c.setConsumeThreadMax(2);c.setConsumeMessageBatchMaxSize(1);c.setPersistConsumerOffsetInterval(1000);c.setMaxReconsumeTimes(archive?Integer.MAX_VALUE:7);
        c.subscribe(archive?"%DLQ%"+group:topic,"*");
        c.setMessageQueueListener((t,all,assigned)->subscriber.invalidateAll());
        c.registerMessageListener((MessageListenerConcurrently)(messages,context)->{
            context.setDelayLevelWhenNextConsume(1);
            try{for(var m:messages){if(archive)deadLetters.recordRocket(group,m);else subscriber.accept(new String(m.getBody(),StandardCharsets.UTF_8));}return ConsumeConcurrentlyStatus.CONSUME_SUCCESS;}
            catch(Exception failure){subscriber.invalidateAll();return ConsumeConcurrentlyStatus.RECONSUME_LATER;}
        });
        try{c.start();subscriber.invalidateAll();return c;}catch(Exception e){c.shutdown();throw e;}
    }
    @Scheduled(fixedDelayString="${local-life.cache.rocketmq-connectivity-delay-ms:3000}")
    public synchronized void maintain(){
        try{
            if(consumer==null)consumer=start(false);if(dead==null)dead=start(true);
            var api=consumer.getDefaultMQPushConsumerImpl().getmQClientFactory().getMQClientAPIImpl();
            var route=api.getTopicRouteInfoFromNameServer(topic,500);if(route.getBrokerDatas().isEmpty())throw new IllegalStateException("cache_topic_has_no_broker");
            for(var broker:route.getBrokerDatas())api.getBrokerRuntimeInfo(broker.selectBrokerAddr(),500);
            if(!connected)subscriber.invalidateAll();connected=true;
        }catch(Exception failure){connected=false;subscriber.invalidateAll();log.warn("Cache broadcast unavailable; local L1 cleared and durable deliveries retained",failure);}
    }
    @Override public Health health(){return (connected?Health.up():Health.outOfService()).withDetail("topic",topic).withDetail("instanceGroup",group).build();}
    @PreDestroy public synchronized void close(){connected=false;if(consumer!=null)consumer.shutdown();if(dead!=null)dead.shutdown();if(producer!=null)producer.shutdown();subscriber.invalidateAll();}
}
