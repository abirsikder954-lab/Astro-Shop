-- Final production status hardening.
-- Widens order/topup status constraints without changing existing data.

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'orders_status_check') THEN
    ALTER TABLE orders DROP CONSTRAINT orders_status_check;
  END IF;

  ALTER TABLE orders
    ADD CONSTRAINT orders_status_check
    CHECK (
      status IN (
        'pending',
        'unpaid',
        'pending_payment',
        'awaiting_payment',
        'waiting_review',
        'approved',
        'completed',
        'refunded',
        'cancelled',
        'rejected',
        'failed',
        'abandoned'
      )
    );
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
    CHECK (
      status IN (
        'pending',
        'pending_payment',
        'waiting_review',
        'awaiting_payment',
        'approved',
        'completed',
        'rejected',
        'cancelled',
        'failed',
        'abandoned'
      )
    );
EXCEPTION WHEN duplicate_object THEN
  NULL;
END $$;
