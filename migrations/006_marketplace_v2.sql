-- ASTRO SHOP BOT V2 marketplace, support tickets, lucky spin, and direct payment orders.

ALTER TABLE orders
  ADD COLUMN IF NOT EXISTS quantity INT NOT NULL DEFAULT 1 CHECK (quantity > 0),
  ADD COLUMN IF NOT EXISTS payment_source TEXT NOT NULL DEFAULT 'balance',
  ADD COLUMN IF NOT EXISTS payment_method TEXT,
  ADD COLUMN IF NOT EXISTS rejected_reason TEXT,
  ADD COLUMN IF NOT EXISTS rejected_at TIMESTAMPTZ;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'orders_status_check') THEN
    ALTER TABLE orders DROP CONSTRAINT orders_status_check;
  END IF;
  ALTER TABLE orders
    ADD CONSTRAINT orders_status_check
    CHECK (status IN ('pending', 'unpaid', 'pending_payment', 'awaiting_payment', 'waiting_review', 'approved', 'completed', 'refunded', 'cancelled', 'rejected', 'failed', 'abandoned'));
EXCEPTION WHEN duplicate_object THEN
  NULL;
END $$;

ALTER TABLE topups
  ADD COLUMN IF NOT EXISTS purpose TEXT NOT NULL DEFAULT 'balance',
  ADD COLUMN IF NOT EXISTS order_id BIGINT REFERENCES orders(id) ON DELETE SET NULL;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'topups_purpose_check') THEN
    ALTER TABLE topups DROP CONSTRAINT topups_purpose_check;
  END IF;
  ALTER TABLE topups
    ADD CONSTRAINT topups_purpose_check
    CHECK (purpose IN ('balance', 'order'));
EXCEPTION WHEN duplicate_object THEN
  NULL;
END $$;

CREATE TABLE IF NOT EXISTS support_tickets (
  id BIGSERIAL PRIMARY KEY,
  user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  subject TEXT NOT NULL,
  category TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'answered', 'closed')),
  last_message_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  closed_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS support_ticket_messages (
  id BIGSERIAL PRIMARY KEY,
  ticket_id BIGINT NOT NULL REFERENCES support_tickets(id) ON DELETE CASCADE,
  sender_type TEXT NOT NULL CHECK (sender_type IN ('user', 'admin')),
  sender_id BIGINT,
  message TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS spin_rewards (
  id BIGSERIAL PRIMARY KEY,
  name TEXT NOT NULL,
  reward_type TEXT NOT NULL CHECK (reward_type IN ('balance', 'coupon', 'discount', 'free_product', 'none')),
  reward_value TEXT NOT NULL DEFAULT '0',
  probability NUMERIC(8,4) NOT NULL DEFAULT 0 CHECK (probability >= 0),
  daily_limit INT NOT NULL DEFAULT 0 CHECK (daily_limit >= 0),
  cooldown_seconds INT NOT NULL DEFAULT 86400 CHECK (cooldown_seconds >= 0),
  is_active BOOLEAN NOT NULL DEFAULT true,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS spin_logs (
  id BIGSERIAL PRIMARY KEY,
  user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  reward_id BIGINT REFERENCES spin_rewards(id) ON DELETE SET NULL,
  reward_name TEXT NOT NULL,
  reward_type TEXT NOT NULL,
  reward_value TEXT NOT NULL DEFAULT '0',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS orders_user_status_created_idx
  ON orders (user_id, status, created_at DESC);

CREATE INDEX IF NOT EXISTS orders_payment_source_idx
  ON orders (payment_source, status, created_at DESC);

CREATE INDEX IF NOT EXISTS topups_order_id_idx
  ON topups (order_id)
  WHERE order_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS support_tickets_user_status_idx
  ON support_tickets (user_id, status, last_message_at DESC);

CREATE INDEX IF NOT EXISTS support_tickets_status_idx
  ON support_tickets (status, last_message_at DESC);

CREATE INDEX IF NOT EXISTS support_ticket_messages_ticket_idx
  ON support_ticket_messages (ticket_id, created_at);

CREATE INDEX IF NOT EXISTS spin_rewards_active_idx
  ON spin_rewards (is_active, probability DESC);

DELETE FROM spin_rewards existing
USING spin_rewards keeper
WHERE lower(existing.name) = lower(keeper.name)
  AND existing.id > keeper.id;

CREATE UNIQUE INDEX IF NOT EXISTS spin_rewards_lower_name_unique_idx
  ON spin_rewards (lower(name));

CREATE INDEX IF NOT EXISTS spin_logs_user_created_idx
  ON spin_logs (user_id, created_at DESC);

CREATE INDEX IF NOT EXISTS spin_logs_reward_created_idx
  ON spin_logs (reward_id, created_at DESC);

DROP TRIGGER IF EXISTS support_tickets_set_updated_at ON support_tickets;
CREATE TRIGGER support_tickets_set_updated_at
BEFORE UPDATE ON support_tickets
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

DROP TRIGGER IF EXISTS spin_rewards_set_updated_at ON spin_rewards;
CREATE TRIGGER spin_rewards_set_updated_at
BEFORE UPDATE ON spin_rewards
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

INSERT INTO spin_rewards (name, reward_type, reward_value, probability, daily_limit, cooldown_seconds, is_active)
VALUES
  ('Try Again', 'none', '0', 45.0000, 0, 86400, true),
  ('Balance Bonus 5', 'balance', '5.00', 35.0000, 200, 86400, true),
  ('Discount Coupon 10%', 'discount', '10', 15.0000, 100, 86400, true),
  ('Free Product Review', 'free_product', 'manual_review', 5.0000, 20, 86400, true)
ON CONFLICT ((lower(name))) DO UPDATE
SET reward_type = EXCLUDED.reward_type,
    reward_value = EXCLUDED.reward_value,
    probability = EXCLUDED.probability,
    daily_limit = EXCLUDED.daily_limit,
    cooldown_seconds = EXCLUDED.cooldown_seconds,
    is_active = EXCLUDED.is_active,
    updated_at = now();

UPDATE settings
SET value = to_jsonb($$ℹ️ About ASTRO SHOP

🚀 ASTRO SHOP is a premium digital product delivery platform.

⚡ Instant Delivery
Receive your purchased product automatically after successful order.

🔐 Secure Payment
All manual payment and Add Balance requests are verified by our admin team.

🕘 24/7 Support
Our support team is available anytime to help you.

🎁 Rewards & Coupons
Enjoy referral rewards, redeem codes, and special offers.

📦 Order History
Track all your previous orders directly from your account.$$::text),
    updated_at = now()
WHERE key = 'store.about_text'
  AND value::text ILIKE '%deposit%';

UPDATE settings
SET value = to_jsonb($$🎧 Support Center

Need help with your order or Add Balance request?

👨‍💻 Support Manager: @YOUR_SUPPORT_USERNAME

Please include:
🆔 Telegram ID
🛒 Order ID
💳 Payment ID
🧾 Transaction ID

📌 This helps us solve your issue faster.$$::text),
    updated_at = now()
WHERE key = 'store.support_text'
  AND value::text ILIKE '%deposit%';

UPDATE settings
SET value = to_jsonb($$Referral rewards are paid after the referred user completes a qualifying Add Balance request or order. Fake, duplicate, or abusive referrals may be rejected.$$::text),
    updated_at = now()
WHERE key = 'referral.rules'
  AND value::text ILIKE '%deposit%';
