package com.example.locallife.payment;

import com.example.locallife.ordering.*;
import com.example.locallife.flashsale.FlashSaleOrderLifecycle;
import com.example.locallife.common.BusinessConflictException;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.bind.annotation.*;

@RestController
@ConditionalOnProperty(name="ordinary-payment.role",havingValue="trade")
@RequestMapping("/internal/payment-orders")
public class TradePaymentOrders {
    private final JdbcTemplate jdbc;
    private final OrderService orders;
    private final FlashSaleOrderLifecycle flash;
    TradePaymentOrders(JdbcTemplate jdbc,OrderService orders,FlashSaleOrderLifecycle flash) {
        this.jdbc=jdbc; this.orders=orders; this.flash=flash;
    }
    @GetMapping("/{id}/owned/{user}") public CustomerOrder owned(@PathVariable String id,@PathVariable String user) {
        return orders.requireOwnedOrder(id,user);
    }
    @GetMapping("/{id}/cart-lines") public int cartLines(@PathVariable String id) {
        return jdbc.queryForObject("SELECT COUNT(*) FROM order_line_allocation WHERE order_id=?",Integer.class,id);
    }
    private void lock(String id) {
        jdbc.queryForObject("SELECT id FROM customer_order WHERE id=? FOR UPDATE",String.class,id);
    }
    @PostMapping("/{id}/refund") @Transactional
    public void refund(@PathVariable String id,@RequestBody RemotePaymentOrders.Intent intent) {
        lock(id);
        var order=orders.requireOwnedOrder(id,intent.user());
        if(cartLines(id)>0) throw new BusinessConflictException("购物车订单请使用按数量退款接口");
        if("REFUNDING".equals(order.status()) && jdbc.queryForObject(
                "SELECT COUNT(*) FROM trade_refund_intent WHERE order_id=?",Integer.class,id)>0) return;
        orders.markRefunding(id);
        jdbc.update("INSERT INTO trade_refund_intent(order_id,user_id,reason) VALUES(?,?,?)",id,intent.user(),intent.reason());
    }
    @Transactional
    public String apply(PaymentEventStore.Event e) {
        if ("FLASH_PAID".equals(e.kind())) {
            String outcome=flash.acceptPayment(e.orderId(),e.userId(),e.amount(),e.currency());
            // Locking read sees a concurrent fast-path/MQ receipt after the order lock is acquired.
            var prior=jdbc.queryForList("SELECT outcome FROM trade_payment_receipt WHERE event_id=? FOR UPDATE",String.class,e.id());
            if(!prior.isEmpty()) return prior.get(0);
            jdbc.update("INSERT INTO trade_payment_receipt(event_id,order_id,outcome) VALUES(?,?,?)",e.id(),e.orderId(),outcome);
            return outcome;
        }
        lock(e.orderId());
        var existing=jdbc.queryForList("SELECT outcome FROM trade_payment_receipt WHERE event_id=?",String.class,e.id());
        if(!existing.isEmpty()) return existing.get(0);
        var order=orders.requireOwnedOrder(e.orderId(),e.userId());
        if(order.payableMinor()!=e.amount() || !order.currency().equals(e.currency()))
            throw new IllegalStateException("Payment and order totals disagree");
        String outcome="APPLIED";
        switch(e.kind()) {
            case "PAID" -> {
                if("CANCELLED".equals(order.status()) || "EXPIRED".equals(order.status())) outcome="LATE_REFUND";
                else orders.markPaid(order.id());
            }
            case "REFUNDED" -> orders.markRefunded(order.id());
            default -> throw new IllegalStateException("Unknown payment event");
        }
        jdbc.update("INSERT INTO trade_payment_receipt(event_id,order_id,outcome) VALUES(?,?,?)",e.id(),order.id(),outcome);
        return outcome;
    }
}
