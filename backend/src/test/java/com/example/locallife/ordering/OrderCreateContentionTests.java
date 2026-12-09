package com.example.locallife.ordering;

import org.junit.jupiter.api.Test;
import org.springframework.dao.DeadlockLoserDataAccessException;
import com.example.locallife.inventory.InventoryService;
import com.example.locallife.marketing.CouponService;
import com.example.locallife.integration.OutboxService;
import com.example.locallife.fulfillment.FulfillmentLifecycle;
import static org.mockito.Mockito.*;
import static org.assertj.core.api.Assertions.*;

class OrderCreateContentionTests {
    @Test void retrySignalIsRaisedBeforeAnyRemoteInventoryEffect() {
        var mapper=mock(OrderMapper.class);var catalog=mock(CommerceCatalogPort.class);
        var inventory=mock(InventoryService.class);var coupon=mock(CouponService.class);
        when(catalog.requireItem("PRODUCT",7L)).thenReturn(new CommerceItemSnapshot("PRODUCT",7L,"test",100,"CNY",1,"{}"));
        when(mapper.insertOrder(any())).thenThrow(new DeadlockLoserDataAccessException("deadlock",null));
        var service=new OrderService(mapper,catalog,inventory,coupon,mock(OutboxService.class),mock(FulfillmentLifecycle.class),mock(OrderExpirySchedule.class));
        assertThatThrownBy(()->service.create(new CreateOrderRequest("PRODUCT",7L,1,null),"test-user","test-idempotency-key"))
            .isInstanceOf(OrderCreateContentionException.class);
        verifyNoInteractions(inventory);
    }
}
