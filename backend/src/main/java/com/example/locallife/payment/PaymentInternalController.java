package com.example.locallife.payment;

import com.example.locallife.common.ForbiddenOperationException;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.web.bind.annotation.*;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;

@RestController
@ConditionalOnProperty(name="ordinary-payment.role",havingValue="payment")
@RequestMapping("/internal/ordinary-payment")
class PaymentInternalController {
    private final byte[] token;
    private final PaymentFacts facts;
    private final PaymentEventStore events;
    private final PaymentService service;
    private final PaymentCheckout checkout;
    PaymentInternalController(@Value("${local-life.deployment.internal-token}") String token,
            PaymentFacts facts,PaymentEventStore events,PaymentService service,PaymentCheckout checkout) {
        this.checkout=checkout;
        this.token=token.getBytes(StandardCharsets.UTF_8); this.facts=facts; this.events=events; this.service=service;
    }
    private void verify(String supplied) {
        if(!MessageDigest.isEqual(token,supplied.getBytes(StandardCharsets.UTF_8)))
            throw new ForbiddenOperationException("内部服务凭证无效");
    }
    @PostMapping("/flash/orders")
    PaymentRecord createFlash(@RequestHeader("X-Internal-Service-Token") String token,
            @RequestBody FlashPayments.Quote quote) {
        verify(token);
        return service.createFlash(quote);
    }
    @PostMapping("/flash/simulate")
    PaymentEventStore.Event simulateFlash(@RequestHeader("X-Internal-Service-Token") String token,
            @RequestBody FlashPayments.Quote quote) {
        verify(token);
        checkout.payFlash(quote);
        return events.flashPaidEvent(quote.orderId());
    }
    @GetMapping("/orders/{id}") PaymentFacts.Facts facts(@RequestHeader("X-Internal-Service-Token") String token,@PathVariable String id) {
        verify(token); return facts.forOrder(id);
    }
    @PostMapping("/orders/{id}/refund") RefundRecord refund(@RequestHeader("X-Internal-Service-Token") String token,
            @PathVariable String id,@RequestBody RemotePaymentOrders.Intent intent) {
        verify(token); return service.deliverRefundIntent(id,intent.user(),intent.reason());
    }
    @GetMapping("/events/{id}") PaymentEventStore.Event event(@RequestHeader("X-Internal-Service-Token") String token,@PathVariable String id) {
        verify(token); return events.event(id);
    }
    @PostMapping("/events/{id}/ack/{outcome}") void ack(@RequestHeader("X-Internal-Service-Token") String token,
            @PathVariable String id,@PathVariable String outcome) {
        verify(token); events.acknowledge(id,outcome);
    }
}
