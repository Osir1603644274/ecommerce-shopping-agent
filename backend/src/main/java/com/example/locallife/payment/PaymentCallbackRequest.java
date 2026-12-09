package com.example.locallife.payment;

import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.PositiveOrZero;

public record PaymentCallbackRequest(
        @NotBlank String eventId,
        @NotBlank String paymentNo,
        @NotBlank String providerTradeNo,
        @NotNull @PositiveOrZero Long amountMinor,
        @NotBlank String status,
        @NotNull Long timestamp,
        @jakarta.validation.constraints.Pattern(regexp = "[A-Z]{3}") String currency
) {
    public PaymentCallbackRequest(String eventId, String paymentNo, String providerTradeNo,
                                  Long amountMinor, String status, Long timestamp) {
        this(eventId, paymentNo, providerTradeNo, amountMinor, status, timestamp, null);
    }

    // Notification rows written before currency was signed used the six-field record representation.
    String legacyPayload(long stamp) {
        return "PaymentCallbackRequest[eventId=" + eventId + ", paymentNo=" + paymentNo
                + ", providerTradeNo=" + providerTradeNo + ", amountMinor=" + amountMinor
                + ", status=" + status + ", timestamp=" + stamp + "]";
    }

    String signedPayload(long stamp) {
        if (currency == null) {
            return String.join("|", eventId, paymentNo, providerTradeNo, amountMinor.toString(),
                    status, Long.toString(stamp));
        }
        var text = new StringBuilder("v2|");
        for (String field : new String[]{eventId, paymentNo, providerTradeNo, amountMinor.toString(),
                status, Long.toString(stamp), currency}) {
            text.append(field.getBytes(java.nio.charset.StandardCharsets.UTF_8).length).append(':').append(field);
        }
        return text.toString();
    }
}
