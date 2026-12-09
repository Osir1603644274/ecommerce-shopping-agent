-- A NULL state preserves the transport of requests accepted before this migration.
ALTER TABLE flash_sale_request
    ADD COLUMN inventory_reserve_state VARCHAR(16) NULL,
    ADD COLUMN inventory_reserve_hash CHAR(64) NULL,
    ADD COLUMN inventory_reserve_command TEXT NULL,
    ADD COLUMN inventory_reserve_next_send_at TIMESTAMP NULL;
CREATE INDEX idx_flash_reserve_dispatch
    ON flash_sale_request(status, inventory_reserve_state, inventory_reserve_next_send_at);
