-- Idempotent stock-out notification state for each concrete product/package row.
-- Variants are products in this schema, so product_id is also the variant key.

CREATE TABLE IF NOT EXISTS stock_out_notifications (
  id BIGSERIAL PRIMARY KEY,
  product_id BIGINT NOT NULL REFERENCES products(id) ON DELETE CASCADE,
  is_notified BOOLEAN NOT NULL DEFAULT true,
  notified_at TIMESTAMPTZ,
  reset_at TIMESTAMPTZ,
  last_order_id BIGINT,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS stock_out_notifications_product_uidx
  ON stock_out_notifications (product_id);

CREATE INDEX IF NOT EXISTS idx_stock_out_notifications_active
  ON stock_out_notifications (product_id, notified_at DESC)
  WHERE is_notified;

DROP TRIGGER IF EXISTS stock_out_notifications_set_updated_at ON stock_out_notifications;
CREATE TRIGGER stock_out_notifications_set_updated_at
BEFORE UPDATE ON stock_out_notifications
FOR EACH ROW EXECUTE FUNCTION set_updated_at();
