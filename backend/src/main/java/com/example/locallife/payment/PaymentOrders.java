package com.example.locallife.payment;

import com.example.locallife.ordering.CustomerOrder;

interface PaymentOrders {
    CustomerOrder owned(String orderId, String userId);
    int cartLines(String orderId);
    void flashPaid(PaymentRecord payment);
    void paid(PaymentRecord payment);
    void beginRefund(String orderId, String user, String reason);
    void refunded(RefundRecord refund);
}
