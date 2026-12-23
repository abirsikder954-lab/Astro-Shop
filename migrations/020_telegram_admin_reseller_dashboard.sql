-- Telegram admin and reseller dashboard additions.
-- Additive only: no existing table or row is removed or rewritten.

CREATE TABLE IF NOT EXISTS reseller_users (
  id BIGSERIAL PRIMARY KEY,
  user_id BIGINT NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
  is_active BOOLEAN NOT NULL DEFAULT true,
  note TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS reseller_prices (
  id BIGSERIAL PRIMARY KEY,
  product_id BIGINT NOT NULL UNIQUE REFERENCES products(id) ON DELETE CASCADE,
  reseller_price NUMERIC(14,2) NOT NULL CHECK (reseller_price >= 0),
  is_active BOOLEAN NOT NULL DEFAULT true,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE orders
  ADD COLUMN IF NOT EXISTS order_source TEXT NOT NULL DEFAULT 'normal',
  ADD COLUMN IF NOT EXISTS reseller_user_id BIGINT REFERENCES users(id) ON DELETE SET NULL;

INSERT INTO settings (key, value)
VALUES ('reseller.enabled', 'false'::jsonb)
ON CONFLICT (key) DO NOTHING;

CREATE INDEX IF NOT EXISTS reseller_users_user_active_idx
  ON reseller_users (user_id, is_active);

CREATE INDEX IF NOT EXISTS reseller_prices_product_active_idx
  ON reseller_prices (product_id, is_active);

CREATE INDEX IF NOT EXISTS orders_order_source_created_idx
  ON orders (order_source, created_at DESC);

CREATE INDEX IF NOT EXISTS orders_user_status_final_idx
  ON orders (user_id, status);

CREATE INDEX IF NOT EXISTS orders_status_created_final_idx
  ON orders (status, created_at DESC);

CREATE INDEX IF NOT EXISTS stock_items_product_status_final_idx
  ON stock_items (product_id, status);

CREATE INDEX IF NOT EXISTS transactions_user_created_final_idx
  ON transactions (user_id, created_at DESC);

DROP TRIGGER IF EXISTS reseller_users_set_updated_at ON reseller_users;
CREATE TRIGGER reseller_users_set_updated_at
BEFORE UPDATE ON reseller_users
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

DROP TRIGGER IF EXISTS reseller_prices_set_updated_at ON reseller_prices;
CREATE TRIGGER reseller_prices_set_updated_at
BEFORE UPDATE ON reseller_prices
FOR EACH ROW EXECUTE FUNCTION set_updated_at();
