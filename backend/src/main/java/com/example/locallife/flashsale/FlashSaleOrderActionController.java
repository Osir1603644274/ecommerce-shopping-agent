package com.example.locallife.flashsale;

import com.example.locallife.common.ApiResponse;
import com.example.locallife.payment.FlashPayments;
import com.example.locallife.payment.PaymentRecord;
import org.springframework.security.core.Authentication;
import org.springframework.web.bind.annotation.*;

@RestController
@RequestMapping("/api/flash-sales/orders")
public class FlashSaleOrderActionController {
    private final FlashSaleOrderLifecycle lifecycle;
    private final FlashPayments payments;
    FlashSaleOrderActionController(FlashSaleOrderLifecycle lifecycle,FlashPayments payments) {
        this.lifecycle=lifecycle;
        this.payments=payments;
    }

    @PostMapping("/{id}/payment")
    public ApiResponse<PaymentRecord> create(@PathVariable String id, Authentication authentication) {
        return ApiResponse.ok(payments.createFlash(lifecycle.quote(lifecycle.owned(id,authentication.getName()))));
    }

    @PostMapping("/{id}/cancel")
    public ApiResponse<FlashSaleOrder> cancel(@PathVariable String id, Authentication authentication) {
        return ApiResponse.ok(lifecycle.cancel(id,authentication.getName()));
    }
    @PostMapping("/{id}/simulate-pay")
    public ApiResponse<FlashSaleOrder> pay(@PathVariable String id, Authentication authentication) {
        String user=authentication.getName();
        var order=lifecycle.owned(id,user);
        if ("PAID".equals(order.status())) return ApiResponse.ok(order);
        if ("PAYING".equals(order.status())) return ApiResponse.ok(lifecycle.finishForUser(id,user));
        payments.payFlash(lifecycle.quote(order));
        return ApiResponse.ok(lifecycle.owned(id,user));
    }
}
