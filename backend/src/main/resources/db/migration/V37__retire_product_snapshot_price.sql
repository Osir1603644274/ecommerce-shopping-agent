-- Run only after all callers use product.price_minor. Back up first on existing installations.
DROP TABLE product_local_offer;
ALTER TABLE product DROP INDEX idx_product_price;
ALTER TABLE product DROP COLUMN snapshot_price_minor, DROP COLUMN price_status;
