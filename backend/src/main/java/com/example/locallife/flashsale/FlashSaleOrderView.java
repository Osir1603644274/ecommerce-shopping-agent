package com.example.locallife.flashsale;

import java.time.LocalDateTime;

public record FlashSaleOrderView(String id, Long campaignId, String userId, String status, Long amountMinor,
                                LocalDateTime createdAt, LocalDateTime updatedAt, boolean inventoryManaged) {
    static FlashSaleOrderView of(FlashSaleOrder order, boolean managed) {
        return new FlashSaleOrderView(order.id(),order.campaignId(),order.userId(),order.status(),order.amountMinor(),
                order.createdAt(),order.updatedAt(),managed);
    }
}
