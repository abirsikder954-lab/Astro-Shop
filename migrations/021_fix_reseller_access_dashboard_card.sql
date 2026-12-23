-- Reseller access semantics and dashboard query indexes.
-- Additive only: no existing row is deleted or rewritten.

ALTER TABLE reseller_users
  ADD COLUMN IF NOT EXISTS is_banned BOOLEAN NOT NULL DEFAULT false,
  ADD COLUMN IF NOT EXISTS banned_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS ban_reason TEXT;

CREATE INDEX IF NOT EXISTS idx_reseller_users_access
  ON reseller_users (user_id, is_active, is_banned);

-- Product rows are the existing package/variant records, so product_id is the
-- complete reseller price lookup key and no separate variant_id is required.
CREATE INDEX IF NOT EXISTS idx_reseller_prices_lookup
  ON reseller_prices (product_id, is_active);

CREATE INDEX IF NOT EXISTS idx_reseller_prices_active_product
  ON reseller_prices (is_active, product_id);

CREATE INDEX IF NOT EXISTS idx_orders_reseller_user_source
  ON orders (user_id, order_source, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_orders_reseller_success_stats
  ON orders (user_id, order_source, status, created_at DESC)
  WHERE deleted_at IS NULL;
