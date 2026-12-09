package com.example.locallife.integration;

import com.example.locallife.ordering.OrderExpirySchedule;
import com.example.locallife.ordering.OrderService;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import java.time.LocalDateTime;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.Mockito.*;

class OrderExpiryRocketMqTests {
    ObjectMapper json=new ObjectMapper().findAndRegisterModules();
    OutboxMapper store=mock(OutboxMapper.class);OrderService orders=mock(OrderService.class);
    OrderExpiryRocketMq mq=new OrderExpiryRocketMq(json,store,orders,"unused","test-expiry","test-group");
    EventEnvelope event(){return new EventEnvelope("event-1","ORDER","order-1",OrderExpirySchedule.EVENT_TYPE,
            "{\"orderId\":\"order-1\",\"deliverAtEpochMs\":1000000}",LocalDateTime.now());}
    @Test void retriesUseOriginalAbsoluteDeadlineAndOverdueMessagesRunSoon() throws Exception {
        assertThat(mq.message(event(),1000).getDeliverTimeMs()).isEqualTo(1000000);
        assertThat(mq.message(event(),900000).getDeliverTimeMs()).isEqualTo(1000000);
        assertThat(mq.message(event(),1100000).getDeliverTimeMs()).isEqualTo(1101000);
    }
    @Test void messageMustMatchDurableIntentBeforeCallingOrderService() throws Exception {
        var e=event();assertThatThrownBy(()->mq.consume(e)).isInstanceOf(IllegalArgumentException.class);verifyNoInteractions(orders);
        when(store.findById(e.id())).thenReturn(new OutboxEvent(e.id(),e.aggregateType(),e.aggregateId(),e.eventType(),e.payloadJson(),"PROCESSING",0,e.occurredAt(),null,null,null,null,e.occurredAt()));
        mq.consume(e);verify(orders).expireFromMessage("order-1");
        var tampered=new EventEnvelope(e.id(),"ORDER","other",e.eventType(),e.payloadJson(),e.occurredAt());
        assertThatThrownBy(()->mq.consume(tampered)).isInstanceOf(IllegalArgumentException.class);verifyNoMoreInteractions(orders);
    }
    @Test void retryableConsumerFailureIsNotSwallowed() throws Exception {
        var e=event();when(store.findById(e.id())).thenReturn(new OutboxEvent(e.id(),e.aggregateType(),e.aggregateId(),e.eventType(),e.payloadJson(),"PUBLISHED",0,e.occurredAt(),null,null,null,null,e.occurredAt()));
        doThrow(new IllegalStateException("database unavailable")).when(orders).expireFromMessage(e.aggregateId());
        assertThatThrownBy(()->mq.consume(e)).hasMessage("database unavailable");
    }
}
