package com.example.locallife.payment;

import java.time.LocalDateTime;

/** Only trade constructs a quote after checking order ownership and the reservation. */
public interface FlashPayments {
    record Quote(String orderId, String userId, long amount, LocalDateTime expiresAt) {}
    PaymentRecord createFlash(Quote quote);
    void payFlash(Quote quote);
}
