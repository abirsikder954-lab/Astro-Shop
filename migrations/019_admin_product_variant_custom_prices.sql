-- Admin product management additions.
-- Existing product rows remain valid; variants continue to be product rows grouped by name.

ALTER TABLE products
  ADD COLUMN IF NOT EXISTS variant_name TEXT,
  ADD COLUMN IF NOT EXISTS old_price NUMERIC(14,2),
  ADD COLUMN IF NOT EXISTS sort_order INT NOT NULL DEFAULT 100;

CREATE TABLE IF NOT EXISTS custom_prices (
  id BIGSERIAL PRIMARY KEY,
  user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  product_id BIGINT NOT NULL REFERENCES products(id) ON DELETE CASCADE,
  price NUMERIC(14,2) NOT NULL CHECK (price >= 0),
  expires_at TIMESTAMPTZ,
  admin_note TEXT,
  is_active BOOLEAN NOT NULL DEFAULT true,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS custom_prices_user_product_unique_idx
  ON custom_prices (user_id, product_id);

CREATE INDEX IF NOT EXISTS custom_prices_user_product_active_idx
  ON custom_prices (user_id, product_id, is_active);

CREATE INDEX IF NOT EXISTS custom_prices_product_active_expiry_idx
  ON custom_prices (product_id, is_active, expires_at);

CREATE INDEX IF NOT EXISTS products_name_sort_active_idx
  ON products (lower(name), sort_order, is_active, duration_days, id);

CREATE INDEX IF NOT EXISTS stock_items_product_status_id_admin_idx
  ON stock_items (product_id, status, id DESC);

CREATE INDEX IF NOT EXISTS stock_items_payload_search_admin_idx
  ON stock_items USING gin (payload gin_trgm_ops);

DROP TRIGGER IF EXISTS custom_prices_set_updated_at ON custom_prices;
CREATE TRIGGER custom_prices_set_updated_at
BEFORE UPDATE ON custom_prices
FOR EACH ROW EXECUTE FUNCTION set_updated_at();
