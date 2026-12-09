CREATE TABLE IF NOT EXISTS payment_channel_refund (
    refund_id VARCHAR(36) PRIMARY KEY,
    late_payment BOOLEAN NOT NULL,
    next_check_at TIMESTAMP(3) NULL,
    INDEX ix_payment_channel_refund_due (next_check_at,refund_id)
);
