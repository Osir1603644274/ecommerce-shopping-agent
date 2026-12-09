package com.example.locallife.flashsale;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.TransactionDefinition;
import org.springframework.transaction.support.TransactionTemplate;

import java.util.stream.Collectors;

@Component
@ConditionalOnProperty(
        prefix = "local-life.flash-sale",
        name = "enabled",
        havingValue = "true"
)
class FlashSaleCampaignReconciler {
    private static final Logger log = LoggerFactory.getLogger(FlashSaleCampaignReconciler.class);
    private final FlashSaleMapper mapper;
    private final FlashSaleRedisGateway gateway;
    private final TransactionTemplate transaction;

    FlashSaleCampaignReconciler(
            FlashSaleMapper mapper,
            FlashSaleRedisGateway gateway,
            PlatformTransactionManager manager
    ) {
        this.mapper = mapper;
        this.gateway = gateway;
        this.transaction = new TransactionTemplate(manager);
        this.transaction.setIsolationLevel(TransactionDefinition.ISOLATION_READ_COMMITTED);
    }

    @Scheduled(fixedDelayString = "${local-life.flash-sale.reconcile-delay:PT30S}")
    public void reconcile() {
        for (FlashSaleCampaign campaign : mapper.findActiveCampaigns()) {
            try {
                transaction.executeWithoutResult(status -> reconcileCampaign(campaign.id()));
            } catch (RuntimeException exception) {
                log.warn("秒杀活动 Redis 状态恢复失败: campaignId={}", campaign.id(), exception);
            }
        }
    }

    private void reconcileCampaign(long id) {
        var campaign = mapper.lockCampaign(id);
        if (campaign == null || !"ACTIVE".equals(campaign.status())) return;
        int available = Math.max(0, campaign.availableStock() - mapper.pendingReservations(id));
        if (gateway.quotaMatches(id, available)) return;
        var reservations = mapper.reservations(id).stream().collect(
                Collectors.toMap(FlashSaleMapper.Reservation::userId, FlashSaleMapper.Reservation::id));
        var restored = new FlashSaleCampaign(id, campaign.itemType(), campaign.itemId(),
                campaign.title(), campaign.salePriceMinor(), campaign.totalStock(), available,
                campaign.startsAt(), campaign.endsAt(), campaign.status(), campaign.version(),
                campaign.createdAt(), campaign.updatedAt());
        gateway.rebuild(restored, mapper.findReservedBuyerIds(id), reservations);
    }
}
