-- Ultra performance index audit for hot Telegram callback paths.
-- Safe to rerun. Conditional blocks support deployments that add product_variants later.

CREATE INDEX IF NOT EXISTS users_telegram_id_ultra_idx
  ON users (telegram_id);

CREATE INDEX IF NOT EXISTS orders_user_status_ultra_idx
  ON orders (user_id, status);

CREATE INDEX IF NOT EXISTS topups_user_status_ultra_idx
  ON topups (user_id, status);

CREATE INDEX IF NOT EXISTS products_category_active_ultra_idx
  ON products (category_id, is_active);

CREATE INDEX IF NOT EXISTS stock_items_product_status_ultra_idx
  ON stock_items (product_id, status);

CREATE INDEX IF NOT EXISTS support_tickets_user_status_ultra_idx
  ON support_tickets (user_id, status);

CREATE INDEX IF NOT EXISTS spin_logs_user_created_ultra_idx
  ON spin_logs (user_id, created_at DESC);

CREATE INDEX IF NOT EXISTS payment_methods_active_sort_ultra_idx
  ON payment_methods (is_active, sort_order);

DO $$
BEGIN
  IF to_regclass('product_variants') IS NOT NULL THEN
    EXECUTE 'CREATE INDEX IF NOT EXISTS product_variants_product_active_ultra_idx ON product_variants (product_id, is_active)';
  END IF;

  IF EXISTS (
    SELECT 1
    FROM information_schema.columns
    WHERE table_schema = 'public'
      AND table_name = 'stock_items'
      AND column_name = 'variant_id'
  ) THEN
    EXECUTE 'CREATE INDEX IF NOT EXISTS stock_items_variant_status_ultra_idx ON stock_items (variant_id, status)';
  END IF;

  IF to_regclass('tickets') IS NOT NULL THEN
    EXECUTE 'CREATE INDEX IF NOT EXISTS tickets_user_status_ultra_idx ON tickets (user_id, status)';
  END IF;
END $$;
