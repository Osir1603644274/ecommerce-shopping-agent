package com.example.locallife.payment;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;

@Component
@ConditionalOnProperty(name="ordinary-payment.role",havingValue="trade")
class TradePaymentClient extends PaymentPeer implements PaymentFacts {
    TradePaymentClient(@Value("${ordinary-payment.url}") String url,@Value("${local-life.deployment.internal-token}") String token) {
        super(url,token);
    }
    public Facts forOrder(String id) {
        return call(()->http.get().uri("/internal/ordinary-payment/orders/{id}",id).retrieve().body(Facts.class));
    }
    PaymentRecord createFlash(FlashPayments.Quote quote) {
        return call(()->http.post().uri("/internal/ordinary-payment/flash/orders").body(quote)
                .retrieve().body(PaymentRecord.class));
    }
    PaymentEventStore.Event simulateFlash(FlashPayments.Quote quote) {
        return call(()->http.post().uri("/internal/ordinary-payment/flash/simulate").body(quote)
                .retrieve().body(PaymentEventStore.Event.class));
    }
    PaymentEventStore.Event event(String id) {
        return call(()->http.get().uri("/internal/ordinary-payment/events/{id}",id).retrieve().body(PaymentEventStore.Event.class));
    }
    void ack(String id,String outcome) {
        http.post().uri("/internal/ordinary-payment/events/{id}/ack/{outcome}",id,outcome).retrieve().toBodilessEntity();
    }
    void deliver(String order,String user,String reason) {
        http.post().uri("/internal/ordinary-payment/orders/{id}/refund",order).body(new RemotePaymentOrders.Intent(user,reason))
                .retrieve().toBodilessEntity();
    }
}
