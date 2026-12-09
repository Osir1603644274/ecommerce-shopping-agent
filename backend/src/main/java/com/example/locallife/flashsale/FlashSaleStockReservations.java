package com.example.locallife.flashsale;

import com.example.locallife.inventory.remote.StockCommand;
import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.LocalDateTime;
import java.time.ZoneOffset;
import java.util.List;

@Service
class FlashSaleStockReservations {
    private final JdbcTemplate jdbc;
    private final ObjectMapper json;

    FlashSaleStockReservations(JdbcTemplate jdbc, ObjectMapper json) {
        this.jdbc = jdbc;
        this.json = json;
    }

    // Called while the accepted request is locked. Retries publish the frozen payload.
    void prepare(FlashSaleRequestStore.InventoryRequest request, FlashSaleCampaign campaign) {
        var command = new StockCommand("flash-reserve:" + request.id(), request.id(), "RESERVE",
                List.of(new StockCommand.Item(campaign.itemType(), campaign.itemId(), 1)), request.expiresAt());
        try {
            jdbc.update("""
                    UPDATE flash_sale_request SET inventory_reserve_state='READY', inventory_reserve_hash=?,
                        inventory_reserve_command=?, inventory_reserve_next_send_at=?
                    WHERE id=? AND status='PENDING' AND inventory_reserve_state='NEW'
                    """, command.hash(), json.writeValueAsString(command), LocalDateTime.now(ZoneOffset.UTC), request.id());
        } catch (JsonProcessingException invalid) {
            throw new IllegalStateException("Cannot encode stock reservation", invalid);
        }
    }

    List<PendingCommand> due() {
        var now = LocalDateTime.now(ZoneOffset.UTC);
        return jdbc.query("""
                SELECT id, inventory_reserve_command FROM flash_sale_request
                WHERE status='PENDING' AND inventory_reserve_state IN ('READY','SENT')
                    AND inventory_reserve_next_send_at<=? AND inventory_expires_at>?
                ORDER BY inventory_reserve_next_send_at, created_at LIMIT 100
                """, (rs, n) -> new PendingCommand(rs.getString(1), rs.getString(2)),now,now);
    }

    boolean hasInflight() {
        return !jdbc.queryForList("""
                SELECT id FROM flash_sale_request WHERE status='PENDING'
                AND inventory_reserve_state IN ('NEW','READY','SENT','APPLIED') LIMIT 1
                """, String.class).isEmpty();
    }

    void published(String orderId) {
        // A receipt can overtake the local send acknowledgement. Never overwrite it.
        jdbc.update("""
                UPDATE flash_sale_request SET inventory_reserve_state='SENT', inventory_reserve_next_send_at=?
                WHERE id=? AND status='PENDING' AND inventory_reserve_state IN ('READY','SENT')
                """, LocalDateTime.now(ZoneOffset.UTC).plusMinutes(5), orderId);
    }

    @Transactional
    public Accepted recordReceipt(String key, Receipt receipt) {
        if (receipt == null || key == null || !key.equals(receipt.orderId())
                || !("flash-reserve:" + key).equals(receipt.commandId())
                || !("APPLIED".equals(receipt.status()) || "REJECTED".equals(receipt.status()))) {
            throw new IllegalArgumentException("Invalid stock receipt identity or outcome");
        }
        var rows = jdbc.query("""
                SELECT campaign_id,user_id,amount_minor,status,inventory_reserve_hash,inventory_reserve_state
                FROM flash_sale_request WHERE id=? FOR UPDATE
                """, (rs,n) -> new ReceiptRow(new Accepted(key,rs.getLong(1),rs.getString(2),rs.getLong(3)),
                rs.getString(4),rs.getString(5),rs.getString(6)), key);
        if (rows.isEmpty() || rows.get(0).hash() == null || !rows.get(0).hash().equals(receipt.requestHash()))
            throw new IllegalArgumentException("Stock receipt does not match the accepted command");
        var row = rows.get(0);
        if ("APPLIED".equals(row.state()) || "REJECTED".equals(row.state())) {
            if (!row.state().equals(receipt.status()))
                throw new IllegalArgumentException("Conflicting terminal stock receipt");
        } else if ("READY".equals(row.state()) || "SENT".equals(row.state())) {
            jdbc.update("UPDATE flash_sale_request SET inventory_reserve_state=?,inventory_reserve_next_send_at=NULL WHERE id=?",
                    receipt.status(), key);
        } else {
            throw new IllegalArgumentException("No stock reservation command was prepared");
        }
        if (!"PENDING".equals(row.status())) return null;
        if ("REJECTED".equals(receipt.status())) {
            jdbc.update("UPDATE flash_sale_request SET status='COMPENSATING',last_error=? WHERE id=?",
                    "Stock reservation rejected", key);
            return null;
        }
        return row.accepted();
    }

    record PendingCommand(String orderId, String body) { }
    @JsonIgnoreProperties(ignoreUnknown = true)
    record Receipt(String commandId, String orderId, String requestHash, String status) { }
    record Accepted(String orderId, long campaignId, String userId, long amountMinor) { }
    private record ReceiptRow(Accepted accepted, String status, String hash, String state) { }
}
