package com.example.locallife.ordering;

import com.example.locallife.integration.OutboxService;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;
import java.time.LocalDateTime;
import java.time.ZoneOffset;
import java.util.Map;

/** An intent to check an order later, not a statement that it has expired. */
@Service
public class OrderExpirySchedule {
    public static final String EVENT_TYPE="order.expiry.check.v1";
    private final OutboxService outbox;
    private final boolean enabled;
    public OrderExpirySchedule(OutboxService outbox,
            @Value("${local-life.order.expiry-delay-enabled:false}") boolean enabled) {
        this.outbox=outbox;this.enabled=enabled;
    }
    @Transactional(propagation=Propagation.MANDATORY)
    public void schedule(String orderId,LocalDateTime expiresAt) {
        if(enabled) outbox.appendIdempotent("order-expiry:"+orderId,"ORDER",orderId,EVENT_TYPE,
                Map.of("orderId",orderId,"deliverAtEpochMs",expiresAt.toInstant(ZoneOffset.UTC).toEpochMilli()));
    }
}
