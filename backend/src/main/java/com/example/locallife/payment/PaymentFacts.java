package com.example.locallife.payment;

import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Component;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;

public interface PaymentFacts {
    record Facts(String id, long amount, String currency, boolean wholeRefund) {}
    Facts forOrder(String orderId);

    @Component
    @ConditionalOnProperty(name="ordinary-payment.role", havingValue="local", matchIfMissing=true)
    record Storage(JdbcTemplate jdbc) implements PaymentFacts {
        public Facts forOrder(String id) {
            return jdbc.queryForObject("""
                SELECT p.id, p.amount_minor, p.currency,
                     EXISTS(SELECT 1 FROM refund_record r WHERE r.order_id=?) AS refunded
                FROM (SELECT 1 AS anchor) a LEFT JOIN payment_record p
                  ON p.order_id=? AND p.status='SUCCESS'
                """, (rs,n)->new Facts(rs.getString(1),rs.getLong(2),rs.getString(3),rs.getBoolean(4)),id,id);
        }
    }
}
