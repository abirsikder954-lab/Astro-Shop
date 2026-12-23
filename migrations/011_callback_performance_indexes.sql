-- Callback-performance indexes for high-concurrency bot traffic.
-- Idempotent and safe to run multiple times.

CREATE INDEX IF NOT EXISTS users_telegram_id_fast_idx
  ON users (telegram_id);

CREATE INDEX IF NOT EXISTS users_not_banned_seen_idx
  ON users (last_seen_at DESC)
  WHERE is_banned = false;

CREATE INDEX IF NOT EXISTS categories_active_sort_idx
  ON categories (is_active, sort_order, name);

CREATE INDEX IF NOT EXISTS products_active_created_idx
  ON products (is_active, created_at DESC, id);

CREATE INDEX IF NOT EXISTS products_active_category_created_idx
  ON products (category_id, is_active, created_at DESC, id);

CREATE INDEX IF NOT EXISTS products_active_name_duration_idx
  ON products (lower(name), is_active, duration_days, price, id);

CREATE INDEX IF NOT EXISTS stock_items_available_delivery_idx
  ON stock_items (product_id, id)
  WHERE status = 'available';

CREATE INDEX IF NOT EXISTS stock_items_product_status_created_idx
  ON stock_items (product_id, status, created_at DESC);

CREATE INDEX IF NOT EXISTS orders_user_status_created_fast_idx
  ON orders (user_id, status, created_at DESC);

CREATE INDEX IF NOT EXISTS orders_user_direct_limit_idx
  ON orders (user_id, payment_source, status, created_at DESC);

CREATE INDEX IF NOT EXISTS orders_product_status_created_idx
  ON orders (product_id, status, created_at DESC);

CREATE INDEX IF NOT EXISTS topups_user_status_purpose_created_fast_idx
  ON topups (user_id, status, purpose, created_at DESC);

CREATE INDEX IF NOT EXISTS topups_user_transaction_idx
  ON topups (user_id, transaction_id);

CREATE INDEX IF NOT EXISTS topups_order_id_idx
  ON topups (order_id)
  WHERE order_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS payment_methods_active_sort_fast_idx
  ON payment_methods (is_active, sort_order, name, id);

CREATE INDEX IF NOT EXISTS support_tickets_user_status_created_fast_idx
  ON support_tickets (user_id, status, created_at DESC);

CREATE INDEX IF NOT EXISTS support_ticket_messages_ticket_created_fast_idx
  ON support_ticket_messages (ticket_id, created_at DESC);

CREATE INDEX IF NOT EXISTS spin_logs_user_created_fast_idx
  ON spin_logs (user_id, created_at DESC);

CREATE INDEX IF NOT EXISTS spin_logs_reward_created_fast_idx
  ON spin_logs (reward_id, created_at DESC)
  WHERE reward_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS settings_key_fast_idx
  ON settings (key);
