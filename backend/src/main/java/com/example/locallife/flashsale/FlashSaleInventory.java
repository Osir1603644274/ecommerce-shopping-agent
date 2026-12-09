package com.example.locallife.flashsale;

import com.example.locallife.common.BusinessConflictException;
import com.example.locallife.inventory.remote.RemoteInventoryClient;
import com.example.locallife.inventory.remote.InventoryJournal;
import com.example.locallife.inventory.remote.StockCommand;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.stereotype.Component;
import java.time.LocalDateTime;
import java.time.ZoneOffset;
import java.util.List;

/** The durable flash_sale_request is this saga's intent, not customer_order's TRY journal. */
@Component
class FlashSaleInventory {
    private final ObjectProvider<RemoteInventoryClient> clients;
    private final ObjectProvider<InventoryJournal> journals;
    FlashSaleInventory(ObjectProvider<RemoteInventoryClient> clients, ObjectProvider<InventoryJournal> journals) {
        this.clients = clients;
        this.journals = journals;
    }

    void reserve(FlashSaleRequestStore.InventoryRequest request, FlashSaleCampaign campaign) {
        if (request == null) {
            if (clients.getIfAvailable() != null) throw new BusinessConflictException("秒杀缺少持久受理记录");
            return; // Legacy single-process fixtures only.
        }
        if (!request.managed()) return;
        if (request.expiresAt() == null || !request.expiresAt().isAfter(LocalDateTime.now(ZoneOffset.UTC)))
            throw new BusinessConflictException("秒杀请求已过期，正在释放预占");
        apply(request, "RESERVE", List.of(new StockCommand.Item(campaign.itemType(), campaign.itemId(), 1)));
    }

    void release(FlashSaleRequestStore.InventoryRequest request) { apply(request, "RELEASE", List.of()); }
    void enqueueConfirm(String orderId) {
        // Preserve the original key when recovering an older PAYING order after a lost reply.
        journals.getObject().enqueue(new StockCommand("flash-confirm:" + orderId, orderId, "CONFIRM", List.of(), null));
    }

    private void apply(FlashSaleRequestStore.InventoryRequest request, String kind, List<StockCommand.Item> items) {
        if (request == null || !request.managed()) return;
        var client = clients.getIfAvailable();
        if (client == null) throw new IllegalStateException("独立库存服务未配置，不能回退为本地扣库存");
        var command = new StockCommand("flash-" + kind.toLowerCase(java.util.Locale.ROOT) + ":" + request.id(),
                request.id(), kind, items, "RESERVE".equals(kind) ? request.expiresAt() : null);
        // apply() queries the original durable receipt if the POST reply is lost.
        var receipt = client.apply(command);
        if (!"APPLIED".equals(receipt.path("status").asText()))
            throw new BusinessConflictException("秒杀库存操作被拒绝：" + receipt.path("reason").asText());
    }
}
