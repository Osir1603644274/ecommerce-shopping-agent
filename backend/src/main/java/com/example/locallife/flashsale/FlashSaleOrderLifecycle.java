package com.example.locallife.flashsale;

import com.example.locallife.common.BusinessConflictException;
import com.example.locallife.common.ResourceNotFoundException;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import java.time.LocalDateTime;
import java.time.ZoneOffset;
import java.util.Set;
import com.example.locallife.payment.FlashPayments;
import org.springframework.transaction.annotation.Transactional;

/** Commit paid orders with their stock commands; recover unfinished cancellations and legacy orders. */
@Service
public class FlashSaleOrderLifecycle {
    private static final Logger log = LoggerFactory.getLogger(FlashSaleOrderLifecycle.class);
    private final FlashSaleLifecycleStore store;
    private final FlashSaleMapper mapper;
    private final FlashSaleRequestStore requests;
    private final FlashSaleInventory inventory;
    private final FlashSaleRedisGateway redis;
    private final TransactionTemplate tx;
    private final boolean enabled;

    FlashSaleOrderLifecycle(FlashSaleLifecycleStore store, FlashSaleMapper mapper, FlashSaleRequestStore requests,
                           FlashSaleInventory inventory, FlashSaleRedisGateway redis, PlatformTransactionManager manager,
                           @Value("${local-life.flash-sale.enabled:false}") boolean enabled) {
        this.store=store; this.mapper=mapper; this.requests=requests; this.inventory=inventory; this.redis=redis;
        this.tx=new TransactionTemplate(manager); this.enabled=enabled;
    }

    public FlashSaleOrder cancel(String id, String user) {
        if (!enabled) throw new BusinessConflictException("秒杀能力未启用");
        beginCancel(id, user, false);
        return finishForUser(id,user);
    }

    FlashSaleOrder finishForUser(String id,String user) {
        try { finish(id); }
        catch (RuntimeException unresolved) {
            // The durable transitional state is returned to the UI; never pretend it is paid/cancelled.
            log.warn("Flash-sale transition pending: {}", id, unresolved);
        }
        return owned(id,user);
    }

    FlashSaleOrder owned(String id,String user) {
        var order=mapper.findOrder(id);
        if (order==null || !order.userId().equals(user))
            throw new ResourceNotFoundException("抢购订单不存在");
        return order;
    }

    FlashPayments.Quote quote(FlashSaleOrder order) {
        var request=requests.inventoryRequest(order.id());
        if (!enabled || request==null || !request.managed() || !"PENDING_PAYMENT".equals(order.status()))
            throw new BusinessConflictException("抢购订单当前不可支付");
        return new FlashPayments.Quote(order.id(),order.userId(),order.amountMinor(),request.expiresAt());
    }

    /** Caller commits this decision with the payment receipt. Recovery completes the stock command. */
    @Transactional
    public String acceptPayment(String id,String user,long amount,String currency) {
        var order=lock(id,user);
        if (order.amountMinor()!=amount || !"CNY".equals(currency))
            throw new IllegalStateException("Flash payment and order totals disagree");
        return switch (order.status()) {
            case "CANCELLED","CANCELLING" -> "LATE_REFUND";
            case "PAID" -> "APPLIED";
            case "PENDING_PAYMENT","PAYING" -> {
                var request=requests.inventoryRequest(id);
                if(request==null || !request.managed() || request.expiresAt()==null)
                    throw new IllegalStateException("Missing flash reservation");
                // The payment and cancellation paths decide under the same order lock.
                recordPaid(id);
                yield "APPLIED";
            }
            default -> throw new IllegalStateException("Unexpected flash order state");
        };
    }

    private void recordPaid(String id) {
        store.setStatus(id, "PAID");
        inventory.enqueueConfirm(id);
    }

    private FlashSaleOrder lock(String id, String user) {
        var order=mapper.findOrder(id);
        if (order==null || (user!=null && !user.equals(order.userId())))
            throw new ResourceNotFoundException("抢购订单不存在");
        mapper.lockCampaign(order.campaignId()); // Same lock order as persistence and terminal compensation.
        return mapper.lockOrder(id);
    }

    private void beginCancel(String id, String user, boolean expiry) {
        tx.executeWithoutResult(status -> {
            var order=lock(id,user);
            var request=requests.inventoryRequest(id);
            // Historical legacy orders have no remote reservation: keep them read-only.
            if (request==null || !request.managed()) throw new BusinessConflictException("历史抢购订单未接入独立库存，仅供查看");
            if (Set.of("CANCELLING","CANCELLED").contains(order.status())) return;
            if (!"PENDING_PAYMENT".equals(order.status())) throw new BusinessConflictException("抢购订单状态不允许此操作");
            boolean expired=request.expiresAt()==null || !request.expiresAt().isAfter(LocalDateTime.now(ZoneOffset.UTC));
            if (expiry && !expired) return;
            store.setStatus(id,"CANCELLING");
        });
    }

    void finish(String id) {
        tx.executeWithoutResult(status -> {
            var order=lock(id,null);
            var request=requests.inventoryRequest(id);
            if ("PAYING".equals(order.status())) {
                recordPaid(id);
            } else if ("CANCELLING".equals(order.status())) {
                inventory.release(request);
                store.setStatus(id,"CANCELLED");
                store.restoreQuota(order.campaignId(),id);
            }
        });
        refreshQuota(id);
    }

    private void refreshQuota(String id) {
        tx.executeWithoutResult(status -> {
            var campaignId=store.lockPendingRefresh(id);
            if (campaignId==null) return;
            // Rebuild from durable quota and accepted requests, rather than an unsafe dual increment.
            redis.invalidate(campaignId);
            store.completeRefresh(id);
        });
    }

    @Scheduled(fixedDelayString="${local-life.flash-sale.lifecycle-delay:PT5S}")
    public void recover() {
        if (!enabled) return;
        try {
            var ids=store.recoverableOrders();
            for (var id:ids) try {
                if ("PENDING_PAYMENT".equals(mapper.findOrder(id).status())) beginCancel(id,null,true);
                finish(id);
            } catch (RuntimeException failure) { log.warn("Flash-sale lifecycle retry pending: {}",id,failure); }
        } catch (RuntimeException failure) { log.warn("Flash-sale lifecycle scan unavailable",failure); }
    }
}
