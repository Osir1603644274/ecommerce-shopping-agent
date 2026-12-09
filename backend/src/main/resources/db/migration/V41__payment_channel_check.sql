CREATE TABLE IF NOT EXISTS payment_channel_check (
    payment_id VARCHAR(36) PRIMARY KEY,
    next_check_at TIMESTAMP(3) NULL,
    INDEX ix_payment_channel_check_due (next_check_at,payment_id)
);
