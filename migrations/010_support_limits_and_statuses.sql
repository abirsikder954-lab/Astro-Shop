-- Support ticket transaction links, direct payment status safety, and fast pending-limit indexes.

ALTER TABLE support_tickets
  ADD COLUMN IF NOT EXISTS order_id BIGINT REFERENCES orders(id) ON DELETE SET NULL,
  ADD COLUMN IF NOT EXISTS topup_id BIGINT REFERENCES topups(id) ON DELETE SET NULL;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'orders_status_check') THEN
    ALTER TABLE orders DROP CONSTRAINT orders_status_check;
  END IF;
  ALTER TABLE orders
    ADD CONSTRAINT orders_status_check
    CHECK (status IN ('pending', 'unpaid', 'pending_payment', 'awaiting_payment', 'waiting_review', 'approved', 'completed', 'refunded', 'cancelled', 'rejected', 'failed', 'abandoned'));
EXCEPTION WHEN duplicate_object THEN
  NULL;
END $$;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'topups_status_check') THEN
    ALTER TABLE topups DROP CONSTRAINT topups_status_check;
  END IF;
  ALTER TABLE topups
    ADD CONSTRAINT topups_status_check
    CHECK (status IN ('pending', 'pending_payment', 'waiting_review', 'awaiting_payment', 'approved', 'completed', 'rejected', 'cancelled', 'failed', 'abandoned'));
EXCEPTION WHEN duplicate_object THEN
  NULL;
END $$;

CREATE INDEX IF NOT EXISTS support_tickets_order_id_idx
  ON support_tickets (order_id)
  WHERE order_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS support_tickets_topup_id_idx
  ON support_tickets (topup_id)
  WHERE topup_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS topups_user_status_purpose_idx
  ON topups (user_id, status, purpose, created_at DESC);

CREATE INDEX IF NOT EXISTS orders_user_direct_pending_idx
  ON orders (user_id, status, payment_source, created_at DESC);
