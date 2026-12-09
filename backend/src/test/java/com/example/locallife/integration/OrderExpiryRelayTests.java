package com.example.locallife.integration;
import com.example.locallife.ordering.OrderExpirySchedule;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.ObjectProvider;
import java.time.LocalDateTime;
import static org.mockito.Mockito.*;
import static org.mockito.ArgumentMatchers.*;

class OrderExpiryRelayTests {
    OutboxClaimService claims=mock(OutboxClaimService.class);
    EventTransport kafka=mock(EventTransport.class);
    OrderExpiryRocketMq delay=mock(OrderExpiryRocketMq.class);
    @SuppressWarnings("unchecked") ObjectProvider<OrderExpiryRocketMq> provider=mock(ObjectProvider.class);
    OutboxRelay relay=new OutboxRelay(claims,kafka,provider);
    OutboxEvent event(String type){return new OutboxEvent("e","ORDER","o",type,"{}","PROCESSING",0,LocalDateTime.now(),null,null,null,null,LocalDateTime.now());}
    @Test void delayedEventMarksPublishedOnlyAfterBrokerSuccess(){
        when(provider.getIfAvailable()).thenReturn(delay);relay.publish(event(OrderExpirySchedule.EVENT_TYPE));
        var ordered=inOrder(delay,claims);ordered.verify(delay).publish(any());ordered.verify(claims).published(eq("e"),anyString());verifyNoInteractions(kafka);
    }
    @Test void failedDelaySendKeepsDurableRetryWithoutKafkaFallback(){
        when(provider.getIfAvailable()).thenReturn(delay);doThrow(new IllegalStateException("broker down")).when(delay).publish(any());
        var e=event(OrderExpirySchedule.EVENT_TYPE);relay.publish(e);
        verify(claims).failed(eq(e),anyString(),any());verify(claims,never()).published(anyString(),anyString());verifyNoInteractions(kafka);
    }
    @Test void normalDomainEventsKeepKafkaTransport(){
        relay.publish(event("order.created.v1"));verify(kafka).publish(any());verifyNoInteractions(delay);verify(claims).published(eq("e"),anyString());
    }
}
