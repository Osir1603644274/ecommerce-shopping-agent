package com.example.locallife.flashsale;

import com.example.locallife.common.BusinessConflictException;
import com.example.locallife.common.ResourceNotFoundException;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
class FlashSaleOrderPersistenceService {
    private final FlashSaleMapper mapper;
    private final FlashSaleRequestStore requests;
    private final FlashSaleInventory inventory;
    private final FlashSaleRedisGateway redis;
    private final FlashSaleStockReservations stockReservations;

    FlashSaleOrderPersistenceService(FlashSaleMapper mapper, FlashSaleRequestStore requests,
                                     FlashSaleInventory inventory, FlashSaleRedisGateway redis,
                                     FlashSaleStockReservations stockReservations) {
        this.mapper = mapper;
        this.requests = requests;
        this.inventory = inventory;
        this.redis = redis;
        this.stockReservations = stockReservations;
    }

    @Transactional
    FlashSaleOrder persist(
            String orderId,
            Long campaignId,
            String userId,
            Long amountMinor,
            String streamMessageId
    ) {
        // The same lock is held by terminal-failure handling, so a late delivery
        // cannot commit an order after its reservation was released.
        FlashSaleCampaign campaign = mapper.lockCampaign(campaignId);
        if (campaign == null) throw new ResourceNotFoundException("秒杀活动不存在");
        if (!campaign.salePriceMinor().equals(amountMinor))
            throw new BusinessConflictException("秒杀消息金额与活动价格不一致");
        requests.assertNotDead(orderId);
        var request = requests.inventoryRequest(orderId);
        if (request != null && (request.campaignId() != campaignId || !request.userId().equals(userId)
                || request.amountMinor() != amountMinor))
            throw new BusinessConflictException("秒杀消息与持久受理记录不一致");
        FlashSaleOrder existing = mapper.findOrder(orderId);
        if (existing != null) {
            if (!existing.campaignId().equals(campaignId) || !existing.userId().equals(userId))
                throw new BusinessConflictException("秒杀消息订单身份冲突");
            requests.complete(orderId, existing.id());
            return existing;
        }
        existing = mapper.findOrderByCampaignAndUser(campaignId, userId);
        if (existing != null) {
            requests.complete(orderId, existing.id());
            return existing;
        }
        if (request != null && request.reserveState() != null) {
            if (!request.expiresAt().isAfter(java.time.LocalDateTime.now(java.time.ZoneOffset.UTC))) {
                requests.dead(orderId, "Stock reservation expired");
                return null;
            }
            if ("NEW".equals(request.reserveState())) stockReservations.prepare(request, campaign);
            // The accepted request is the stock command outbox. Both MQ and SQL recovery
            // must wait for a verified APPLIED receipt before spending the campaign quota.
            if (!"APPLIED".equals(request.reserveState())) return null;
        }
        if (mapper.decrementDatabaseStock(campaignId) != 1) {
            throw new BusinessConflictException("秒杀活动名额不足或活动已关闭");
        }
        // This remote transaction cannot be rolled back by the local transaction.
        // On crash/rollback the durable request retries the SAME reservation command.
        if (request == null || request.reserveState() == null) inventory.reserve(request, campaign);
        FlashSaleOrder order = new FlashSaleOrder(
                orderId,
                campaignId,
                userId,
                "PENDING_PAYMENT",
                amountMinor,
                streamMessageId,
                null,
                null
        );
        mapper.insertOrder(order);
        requests.complete(orderId, orderId);
        return mapper.findOrder(orderId);
    }

    @Transactional
    public boolean deadLetterOrder(String messageId, String payload, int attempts, Throwable failure,
                                   String orderId, Long campaignId, String userId) {
        mapper.lockCampaign(campaignId);
        var existing = mapper.findOrderByCampaignAndUser(campaignId, userId);
        if (existing != null) {
            requests.complete(orderId, existing.id());
            return false;
        }
        var request = requests.inventoryRequest(orderId);
        // A redelivered order command may reach its DLQ after its original copy
        // committed READY. The stock outbox and receipt handler now own that request.
        if (request != null && request.reserveState() != null && !"NEW".equals(request.reserveState())
                && messageId.startsWith("rocketmq:") && "PENDING".equals(request.status())) return false;
        deadLetter(messageId, payload, attempts, failure);
        requests.dead(orderId, failure.getClass().getSimpleName());
        return true;
    }

    @Transactional
    public void compensationCompleted(String orderId) { requests.compensated(orderId); }

    @Transactional
    public void compensate(String orderId, Long campaignId, String userId) {
        mapper.lockCampaign(campaignId);
        var request = requests.inventoryRequest(orderId);
        if (request == null || !"COMPENSATING".equals(request.status())) return;
        if (request.campaignId() != campaignId || !request.userId().equals(userId))
            throw new BusinessConflictException("秒杀补偿身份不一致");
        if (mapper.findOrderByCampaignAndUser(campaignId, userId) != null)
            throw new BusinessConflictException("已落单不能按失败请求补偿");
        // Release is terminal even if a timed-out RESERVE arrives afterwards.
        if (!"REJECTED".equals(request.reserveState()) && !"NEW".equals(request.reserveState())) inventory.release(request);
        redis.compensate(campaignId, userId, orderId);
        requests.compensated(orderId);
    }

    @Transactional
    void deadLetter(
            String streamMessageId,
            String payloadJson,
            int attempts,
            Throwable failure
    ) {
        String error = failure.getMessage() == null
                ? failure.getClass().getSimpleName()
                : failure.getMessage();
        if (error.length() > 1000) {
            error = error.substring(0, 1000);
        }
        mapper.insertDeadLetter(
                java.util.UUID.nameUUIDFromBytes(
                        streamMessageId.getBytes(java.nio.charset.StandardCharsets.UTF_8)
                ).toString(),
                payloadJson,
                attempts,
                error
        );
    }
}
