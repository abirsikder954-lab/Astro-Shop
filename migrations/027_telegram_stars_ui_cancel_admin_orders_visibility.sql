-- Telegram Stars helper-message cleanup and unpaid-order lookup support. Additive only.

ALTER TABLE orders
  ADD COLUMN IF NOT EXISTS stars_instruction_message_id BIGINT,
  ADD COLUMN IF NOT EXISTS stars_cancel_message_id BIGINT,
  ADD COLUMN IF NOT EXISTS stars_invoice_message_id BIGINT;

CREATE INDEX IF NOT EXISTS idx_orders_stars_unpaid_user_created
  ON orders (user_id, created_at DESC)
  WHERE payment_source = 'telegram_stars'
    AND status = 'awaiting_payment'
    AND telegram_payment_charge_id IS NULL;

CREATE INDEX IF NOT EXISTS idx_topups_order_payment_evidence
  ON topups (order_id, status)
  WHERE order_id IS NOT NULL
    AND purpose = 'order'
    AND deleted_at IS NULL
    AND transaction_id <> '';
