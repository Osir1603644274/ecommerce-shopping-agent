package com.example.locallife.payment;

import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Positive;
import java.nio.charset.StandardCharsets;

public record RefundChannelReceipt(@NotBlank String refundNo, @NotBlank String paymentNo,
                                   @NotNull @Positive Long amountMinor, @NotBlank String currency,
                                   @NotBlank String status, @NotNull @Positive Long timestamp) {
    String signedPayload() {
        var payload = new StringBuilder("refund-v1|");
        for (String field : new String[]{refundNo,paymentNo,amountMinor.toString(),currency,status,timestamp.toString()}) {
            payload.append(field.getBytes(StandardCharsets.UTF_8).length).append(':').append(field);
        }
        return payload.toString();
    }
}
