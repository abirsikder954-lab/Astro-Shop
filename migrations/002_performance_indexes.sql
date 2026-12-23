-- Additional production indexes for 2,000-5,000 active Telegram users.
-- These are safe to re-run and complement the base schema indexes.

CREATE INDEX IF NOT EXISTS users_created_at_idx
  ON users (created_at DESC);

CREATE INDEX IF NOT EXISTS users_active_seen_idx
  ON users (is_banned, last_seen_at DESC)
  WHERE is_banned = false;

CREATE INDEX IF NOT EXISTS users_lower_username_idx
  ON users (lower(username))
  WHERE username IS NOT NULL;

CREATE INDEX IF NOT EXISTS products_active_price_idx
  ON products (is_active, price, id)
  WHERE is_active = true;

CREATE INDEX IF NOT EXISTS products_category_active_price_idx
  ON products (category_id, is_active, price, id);

CREATE INDEX IF NOT EXISTS stock_product_status_id_idx
  ON stock_items (product_id, status, id);

CREATE INDEX IF NOT EXISTS stock_sold_at_idx
  ON stock_items (sold_at DESC)
  WHERE status = 'sold';

CREATE INDEX IF NOT EXISTS orders_created_at_idx
  ON orders (created_at DESC);

CREATE INDEX IF NOT EXISTS orders_user_status_created_idx
  ON orders (user_id, status, created_at DESC);

CREATE INDEX IF NOT EXISTS orders_product_created_idx
  ON orders (product_id, created_at DESC);

CREATE INDEX IF NOT EXISTS orders_completed_revenue_idx
  ON orders (created_at DESC, total_amount)
  WHERE status = 'completed';

CREATE INDEX IF NOT EXISTS transactions_type_created_idx
  ON transactions (type, created_at DESC);

CREATE INDEX IF NOT EXISTS transactions_reference_idx
  ON transactions (reference_type, reference_id)
  WHERE reference_type IS NOT NULL AND reference_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS topups_user_created_idx
  ON topups (user_id, created_at DESC);

CREATE INDEX IF NOT EXISTS topups_method_status_created_idx
  ON topups (method, status, created_at DESC);

CREATE INDEX IF NOT EXISTS topups_processed_at_idx
  ON topups (processed_at DESC)
  WHERE processed_at IS NOT NULL;

CREATE INDEX IF NOT EXISTS coupons_upper_code_idx
  ON coupons (upper(code));

CREATE INDEX IF NOT EXISTS coupons_active_expiry_idx
  ON coupons (is_active, expires_at)
  WHERE is_active = true;

CREATE INDEX IF NOT EXISTS coupon_redemptions_user_coupon_idx
  ON coupon_redemptions (user_id, coupon_id, created_at DESC);

CREATE INDEX IF NOT EXISTS coupon_redemptions_coupon_created_idx
  ON coupon_redemptions (coupon_id, created_at DESC);

CREATE INDEX IF NOT EXISTS referrals_referred_status_idx
  ON referrals (referred_id, status);

CREATE INDEX IF NOT EXISTS referrals_created_at_idx
  ON referrals (created_at DESC);

CREATE INDEX IF NOT EXISTS product_reviews_user_created_idx
  ON product_reviews (user_id, created_at DESC);

CREATE INDEX IF NOT EXISTS product_reviews_rating_idx
  ON product_reviews (product_id, rating)
  WHERE is_visible = true;

CREATE INDEX IF NOT EXISTS broadcast_logs_created_at_idx
  ON broadcast_logs (created_at DESC);

CREATE INDEX IF NOT EXISTS admin_logs_target_idx
  ON admin_logs (target_type, target_id, created_at DESC)
  WHERE target_type IS NOT NULL AND target_id IS NOT NULL;

