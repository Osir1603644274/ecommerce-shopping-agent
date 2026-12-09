package com.example.locallife.payment;

import com.example.locallife.ordering.*;
import com.example.locallife.flashsale.FlashSaleOrderLifecycle;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.stereotype.Component;

@Component
@ConditionalOnProperty(name="ordinary-payment.role", havingValue="local", matchIfMissing=true)
record LocalPaymentOrders(OrderService orders, PaymentMapper mapper, FlashSaleOrderLifecycle flash,
                          org.springframework.jdbc.core.JdbcTemplate jdbc) implements PaymentOrders {
    public CustomerOrder owned(String id,String user) { return orders.requireOwnedOrder(id,user); }
    public int cartLines(String id) { return mapper.cartLines(id); }
    public void flashPaid(PaymentRecord p) {
        if ("LATE_REFUND".equals(flash.acceptPayment(p.orderId(),p.userId(),p.amountMinor(),p.currency())))
            PaymentEventStore.settleLateRefund(mapper,mapper.findById(p.id()),true);
    }
    public void paid(PaymentRecord payment) {
        if (PaymentCheckout.PROVIDER.equals(payment.provider())) {
            String status=jdbc.queryForObject("SELECT status FROM customer_order WHERE id=? FOR UPDATE",String.class,payment.orderId());
            if ("CANCELLED".equals(status) || "EXPIRED".equals(status)) {
                PaymentEventStore.settleLateRefund(mapper,mapper.findById(payment.id()),false);
                return;
            }
        }
        orders.markPaid(payment.orderId());
    }
    public void beginRefund(String id,String user,String reason) { orders.markRefunding(id); }
    public void refunded(RefundRecord refund) { orders.markRefunded(refund.orderId()); }
}
