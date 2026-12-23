-- Per-user reseller package pricing and soft reseller removal.
-- Variants/packages are existing product rows, so product_id is the package key.

ALTER TABLE reseller_users
  ADD COLUMN IF NOT EXISTS removed_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS reseller_custom_prices (
  id BIGSERIAL PRIMARY KEY,
  reseller_user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  product_id BIGINT NOT NULL REFERENCES products(id) ON DELETE CASCADE,
  custom_price NUMERIC(14,2) NOT NULL CHECK (custom_price >= 0),
  is_active BOOLEAN NOT NULL DEFAULT true,
  expires_at TIMESTAMPTZ,
  admin_note TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS reseller_custom_prices_user_product_uidx
  ON reseller_custom_prices (reseller_user_id, product_id);

CREATE INDEX IF NOT EXISTS idx_reseller_custom_prices_lookup
  ON reseller_custom_prices (reseller_user_id, product_id, is_active);

CREATE INDEX IF NOT EXISTS idx_reseller_custom_prices_expiry
  ON reseller_custom_prices (expires_at)
  WHERE is_active AND expires_at IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_reseller_custom_prices_admin
  ON reseller_custom_prices (created_at DESC, id DESC);

DROP TRIGGER IF EXISTS reseller_custom_prices_set_updated_at ON reseller_custom_prices;
CREATE TRIGGER reseller_custom_prices_set_updated_at
BEFORE UPDATE ON reseller_custom_prices
FOR EACH ROW EXECUTE FUNCTION set_updated_at();
