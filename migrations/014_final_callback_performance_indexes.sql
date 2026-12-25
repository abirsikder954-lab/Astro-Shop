-- Final callback-performance indexes for hot marketplace paths.
-- Idempotent and safe for existing VPS data.

CREATE INDEX IF NOT EXISTS stock_items_product_status_id_idx
  ON stock_items (product_id, status, id);

CREATE INDEX IF NOT EXISTS products_active_id_idx
  ON products (is_active, id);

CREATE INDEX IF NOT EXISTS products_category_active_id_idx
  ON products (category_id, is_active, id);

CREATE INDEX IF NOT EXISTS orders_user_status_created_id_idx
  ON orders (user_id, status, created_at DESC, id);

CREATE INDEX IF NOT EXISTS topups_user_status_created_id_idx
  ON topups (user_id, status, created_at DESC, id);

CREATE INDEX IF NOT EXISTS payment_methods_active_sort_id_idx
  ON payment_methods (is_active, sort_order, id);

CREATE INDEX IF NOT EXISTS support_tickets_user_status_created_id_idx
  ON support_tickets (user_id, status, created_at DESC, id);

CREATE INDEX IF NOT EXISTS spin_logs_user_created_id_idx
  ON spin_logs (user_id, created_at DESC, id);

DO $$
BEGIN
  IF to_regclass('product_variants') IS NOT NULL THEN
    EXECUTE 'CREATE INDEX IF NOT EXISTS product_variants_product_active_id_idx ON product_variants (product_id, is_active, id)';
  END IF;

  IF to_regclass('tickets') IS NOT NULL THEN
    EXECUTE 'CREATE INDEX IF NOT EXISTS tickets_user_status_created_id_idx ON tickets (user_id, status, created_at DESC, id)';
  END IF;
END $$;
