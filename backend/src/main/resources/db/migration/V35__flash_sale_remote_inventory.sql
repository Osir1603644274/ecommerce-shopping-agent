-- Campaign stock is a promotion quota; physical stock belongs to inventory-service.
-- Existing orders remain legacy: never invent reservations for historical sales.
ALTER TABLE flash_sale_request
    ADD COLUMN inventory_managed BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN inventory_expires_at TIMESTAMP NULL,
    ADD COLUMN redis_refresh_needed BOOLEAN NOT NULL DEFAULT FALSE;
CREATE INDEX idx_flash_order_state ON flash_sale_order(status, created_at);
