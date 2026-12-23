-- Extra cleanup/performance indexes for high-concurrency ASTRO SHOP operation.

CREATE INDEX IF NOT EXISTS users_telegram_id_idx
  ON users (telegram_id);

CREATE INDEX IF NOT EXISTS products_is_active_idx
  ON products (is_active);

CREATE INDEX IF NOT EXISTS products_category_id_idx
  ON products (category_id);

CREATE INDEX IF NOT EXISTS stock_items_product_status_idx
  ON stock_items (product_id, status);

CREATE INDEX IF NOT EXISTS orders_user_status_created_cleanup_idx
  ON orders (user_id, status, created_at DESC);

CREATE INDEX IF NOT EXISTS topups_user_status_created_idx
  ON topups (user_id, status, created_at DESC);

CREATE INDEX IF NOT EXISTS payment_methods_active_sort_order_idx
  ON payment_methods (is_active, sort_order);

CREATE INDEX IF NOT EXISTS support_tickets_user_status_created_idx
  ON support_tickets (user_id, status, created_at DESC);

CREATE INDEX IF NOT EXISTS spin_logs_user_created_cleanup_idx
  ON spin_logs (user_id, created_at DESC);

CREATE INDEX IF NOT EXISTS transactions_user_type_created_idx
  ON transactions (user_id, type, created_at DESC);

CREATE INDEX IF NOT EXISTS referrals_referrer_created_idx
  ON referrals (referrer_id, created_at DESC);

CREATE INDEX IF NOT EXISTS coupons_active_expires_idx
  ON coupons (is_active, expires_at);
