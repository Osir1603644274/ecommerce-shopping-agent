package com.example.locallife.flashsale;

import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;
import java.util.List;
import java.time.LocalDateTime;
import java.time.ZoneOffset;

/** SQL for the lifecycle. Transaction boundaries and remote effects belong to the service. */
@Repository
class FlashSaleLifecycleStore {
    private final JdbcTemplate jdbc;

    FlashSaleLifecycleStore(JdbcTemplate jdbc) { this.jdbc = jdbc; }

    void setStatus(String id, String status) {
        jdbc.update("UPDATE flash_sale_order SET status=?,updated_at=CURRENT_TIMESTAMP WHERE id=?", status, id);
    }

    void restoreQuota(long campaignId, String requestId) {
        jdbc.update("UPDATE flash_sale_campaign SET available_stock=available_stock+1,version=version+1 WHERE id=? AND available_stock<total_stock", campaignId);
        jdbc.update("UPDATE flash_sale_request SET redis_refresh_needed=TRUE WHERE id=?", requestId);
    }

    Long lockPendingRefresh(String id) {
        var rows = jdbc.queryForList("SELECT campaign_id FROM flash_sale_request WHERE id=? AND redis_refresh_needed=TRUE FOR UPDATE", id);
        return rows.isEmpty() ? null : ((Number) rows.get(0).get("campaign_id")).longValue();
    }

    void completeRefresh(String id) {
        jdbc.update("UPDATE flash_sale_request SET redis_refresh_needed=FALSE WHERE id=?", id);
    }

    List<String> recoverableOrders() {
        return jdbc.query("""
                SELECT o.id FROM flash_sale_order o JOIN flash_sale_request r ON r.id=o.id
                WHERE r.inventory_managed=TRUE AND (o.status IN ('PAYING','CANCELLING')
                   OR (o.status='PENDING_PAYMENT' AND r.inventory_expires_at<=?)
                   OR r.redis_refresh_needed=TRUE)
                ORDER BY o.updated_at,o.id LIMIT 100
                """, (rs, n) -> rs.getString(1), LocalDateTime.now(ZoneOffset.UTC));
    }
}
