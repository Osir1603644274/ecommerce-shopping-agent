package com.example.locallife.payment;

import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.stereotype.Component;

@Component
@ConditionalOnProperty(name="ordinary-payment.role",havingValue="trade")
record RemoteFlashPayments(TradePaymentClient client,TradePaymentOrders orders) implements FlashPayments {
    public PaymentRecord createFlash(Quote quote) { return client.createFlash(quote); }
    public void payFlash(Quote quote) {
        // Use the same durable event as MQ to preserve the existing synchronous UI response.
        orders.apply(client.simulateFlash(quote));
    }
}
