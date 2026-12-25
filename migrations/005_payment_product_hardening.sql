-- Payment and product hardening for the professional ASTRO SHOP flow.

ALTER TABLE products
  ADD COLUMN IF NOT EXISTS image_url TEXT;

ALTER TABLE payment_methods
  ADD COLUMN IF NOT EXISTS note TEXT NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS maximum_amount NUMERIC(14,2) NOT NULL DEFAULT 0 CHECK (maximum_amount >= 0);

ALTER TABLE topups
  ADD COLUMN IF NOT EXISTS user_note TEXT;

CREATE INDEX IF NOT EXISTS products_active_stock_idx
  ON products (is_active, category_id, created_at DESC);

CREATE INDEX IF NOT EXISTS products_image_url_idx
  ON products (image_url)
  WHERE image_url IS NOT NULL;

CREATE INDEX IF NOT EXISTS payment_methods_active_name_idx
  ON payment_methods (is_active, lower(name));

CREATE INDEX IF NOT EXISTS topups_status_created_idx
  ON topups (status, created_at DESC);

INSERT INTO payment_methods (name, emoji, address, instruction_text, note, minimum_amount, maximum_amount, is_active, sort_order)
VALUES
  ('Binance Pay', '🟠', 'Enter Binance Pay ID from admin panel', 'Send the exact amount using Binance Pay. After payment, submit your Transaction ID and screenshot.', 'Manual Binance Pay deposits are verified by admin review.', 50.00, 0.00, true, 10),
  ('USDT TRC20', '🟢', 'Enter USDT TRC20 wallet from admin panel', 'Send USDT using TRC20 network only. Wrong-network payments may be rejected.', 'Use TRC20 network only.', 50.00, 0.00, true, 20),
  ('USDT BEP20', '🟡', 'Enter USDT BEP20 wallet from admin panel', 'Send USDT using BEP20 network only. Wrong-network payments may be rejected.', 'Use BEP20 network only.', 50.00, 0.00, true, 30),
  ('bKash', '🩷', 'Enter bKash number from admin panel', 'Send Money to the bKash number above. After payment, submit your Transaction ID and screenshot.', 'Use Send Money unless admin instructions say otherwise.', 50.00, 0.00, true, 40),
  ('Nagad', '🟠', 'Enter Nagad number from admin panel', 'Send Money to the Nagad number above. After payment, submit your Transaction ID and screenshot.', 'Use Send Money unless admin instructions say otherwise.', 50.00, 0.00, true, 50),
  ('Rocket', '🔵', 'Enter Rocket number from admin panel', 'Send Money to the Rocket number above. After payment, submit your Transaction ID and screenshot.', 'Use Send Money unless admin instructions say otherwise.', 50.00, 0.00, true, 60)
ON CONFLICT ((lower(name))) DO UPDATE
SET name = EXCLUDED.name,
    emoji = EXCLUDED.emoji,
    note = COALESCE(NULLIF(payment_methods.note, ''), EXCLUDED.note),
    maximum_amount = GREATEST(payment_methods.maximum_amount, EXCLUDED.maximum_amount),
    sort_order = EXCLUDED.sort_order,
    updated_at = now();
