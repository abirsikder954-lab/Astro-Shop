-- Soft-delete support for safe admin payment/order cleanup.
-- Nullable columns only; safe to rerun and safe for existing data.

ALTER TABLE topups
  ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS deleted_by_admin_id BIGINT,
  ADD COLUMN IF NOT EXISTS cleanup_reason TEXT;

ALTER TABLE orders
  ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS deleted_by_admin_id BIGINT,
  ADD COLUMN IF NOT EXISTS cleanup_reason TEXT;

CREATE INDEX IF NOT EXISTS topups_cleanup_filter_idx
  ON topups (deleted_at, status, purpose, created_at DESC);

CREATE INDEX IF NOT EXISTS orders_cleanup_filter_idx
  ON orders (deleted_at, status, created_at DESC);
