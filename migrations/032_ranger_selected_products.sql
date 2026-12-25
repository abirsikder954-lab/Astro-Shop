ALTER TABLE products
    ADD COLUMN IF NOT EXISTS ranger_plan_id BIGINT;

ALTER TABLE orders
    ADD COLUMN IF NOT EXISTS ranger_idempotency_key TEXT,
    ADD COLUMN IF NOT EXISTS ranger_order_id TEXT,
    ADD COLUMN IF NOT EXISTS ranger_status TEXT,
    ADD COLUMN IF NOT EXISTS ranger_allocated_quantity INT,
    ADD COLUMN IF NOT EXISTS ranger_total_cost NUMERIC(14,2),
    ADD COLUMN IF NOT EXISTS ranger_quoted_cost NUMERIC(14,2);

CREATE UNIQUE INDEX IF NOT EXISTS uq_orders_ranger_idempotency_key
    ON orders (ranger_idempotency_key)
    WHERE ranger_idempotency_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_orders_ranger_pending
    ON orders (ranger_status, created_at)
    WHERE ranger_status IN ('pending', 'uncertain', 'partial');
