CREATE TABLE IF NOT EXISTS payment_delivery (
    id VARCHAR(36) PRIMARY KEY, kind VARCHAR(24) NOT NULL, order_id VARCHAR(64) NOT NULL,
    payment_id VARCHAR(64) NOT NULL, user_id VARCHAR(64) NOT NULL,
    amount_minor BIGINT NOT NULL, currency VARCHAR(8) NOT NULL, outcome VARCHAR(24),
    next_send_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, sends INT NOT NULL DEFAULT 0,
    UNIQUE (payment_id,kind), INDEX ix_payment_delivery_due (outcome,next_send_at)
);
CREATE TABLE IF NOT EXISTS trade_payment_receipt (
    event_id VARCHAR(36) PRIMARY KEY, order_id VARCHAR(64) NOT NULL, outcome VARCHAR(24) NOT NULL
);
CREATE TABLE IF NOT EXISTS trade_refund_intent (
    order_id VARCHAR(64) PRIMARY KEY, user_id VARCHAR(64) NOT NULL, reason VARCHAR(255) NOT NULL,
    delivered BOOLEAN NOT NULL DEFAULT FALSE, INDEX ix_trade_refund_delivered (delivered)
);
