ALTER TABLE payment_record
    MODIFY order_id VARCHAR(36) NULL,
    ADD flash_order_id VARCHAR(36) NULL,
    ADD UNIQUE KEY uk_payment_record_flash (flash_order_id),
    ADD CONSTRAINT fk_payment_record_flash FOREIGN KEY (flash_order_id) REFERENCES flash_sale_order(id),
    ADD CONSTRAINT ck_payment_record_one_order CHECK ((order_id IS NULL) <> (flash_order_id IS NULL));

ALTER TABLE refund_record
    MODIFY order_id VARCHAR(36) NULL,
    ADD flash_order_id VARCHAR(36) NULL,
    ADD UNIQUE KEY uk_refund_record_flash (flash_order_id),
    ADD CONSTRAINT fk_refund_record_flash FOREIGN KEY (flash_order_id) REFERENCES flash_sale_order(id),
    ADD CONSTRAINT ck_refund_record_one_order CHECK ((order_id IS NULL) <> (flash_order_id IS NULL));
