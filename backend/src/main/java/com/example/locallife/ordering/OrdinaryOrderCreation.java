package com.example.locallife.ordering;

import org.apache.seata.spring.annotation.GlobalTransactional;
import org.springframework.stereotype.Service;
import org.springframework.transaction.support.TransactionSynchronizationManager;

/** The global interceptor surrounds a DIFFERENT bean's local transaction. */
@Service
public class OrdinaryOrderCreation {
    @org.springframework.beans.factory.annotation.Value("${seata.enabled:false}") private boolean xaEnabled;
    private final OrderService single;
    private final CartOrderService cart;
    public OrdinaryOrderCreation(OrderService single,CartOrderService cart){this.single=single;this.cart=cart;}
    private void requireOuterBoundary(){
        if(xaEnabled && TransactionSynchronizationManager.isActualTransactionActive())
            throw new IllegalStateException("ordinary_global_boundary_must_precede_local_transaction");
    }
    @GlobalTransactional(name="ordinary-order-create",timeoutMills=20000,rollbackFor=Exception.class)
    public OrderResponse create(CreateOrderRequest request,String user,String key){
        requireOuterBoundary();return single.create(request,user,key);
    }
    @GlobalTransactional(name="ordinary-cart-create",timeoutMills=20000,rollbackFor=Exception.class)
    public OrderResponse createCart(CreateCartOrderRequest request,String user,String key){
        requireOuterBoundary();return cart.create(request,user,key);
    }
}
