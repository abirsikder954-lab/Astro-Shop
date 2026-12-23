-- Early Add Balance references and support-ticket lookup performance.

ALTER TABLE topups
  ADD COLUMN IF NOT EXISTS reference_code TEXT;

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

CREATE UNIQUE INDEX IF NOT EXISTS topups_reference_code_unique_idx
  ON topups (reference_code)
  WHERE reference_code IS NOT NULL;

CREATE INDEX IF NOT EXISTS topups_user_reference_code_idx
  ON topups (user_id, reference_code)
  WHERE reference_code IS NOT NULL;

CREATE INDEX IF NOT EXISTS topups_user_support_valid_idx
  ON topups (user_id, status, purpose, created_at DESC)
  WHERE status IN ('approved', 'completed');

CREATE INDEX IF NOT EXISTS orders_user_support_completed_idx
  ON orders (user_id, status, created_at DESC)
  WHERE status = 'completed';
