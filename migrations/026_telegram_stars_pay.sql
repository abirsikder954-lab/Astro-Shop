-- Telegram Stars automatic product payments. Additive only.

ALTER TABLE orders
  ADD COLUMN IF NOT EXISTS stars_amount INTEGER,
  ADD COLUMN IF NOT EXISTS stars_currency TEXT,
  ADD COLUMN IF NOT EXISTS stars_rate NUMERIC(14,4),
  ADD COLUMN IF NOT EXISTS stars_rounding_mode TEXT,
  ADD COLUMN IF NOT EXISTS stars_invoice_payload TEXT,
  ADD COLUMN IF NOT EXISTS telegram_payment_charge_id TEXT,
  ADD COLUMN IF NOT EXISTS provider_payment_charge_id TEXT,
  ADD COLUMN IF NOT EXISTS stars_reserved_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS stars_paid_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS stars_refunded_at TIMESTAMPTZ;

CREATE UNIQUE INDEX IF NOT EXISTS idx_orders_stars_invoice_payload
  ON orders (stars_invoice_payload)
  WHERE stars_invoice_payload IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS idx_orders_telegram_payment_charge_id
  ON orders (telegram_payment_charge_id)
  WHERE telegram_payment_charge_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_orders_stars_pending_user
  ON orders (user_id, status, created_at DESC)
  WHERE payment_source = 'telegram_stars';

CREATE INDEX IF NOT EXISTS idx_orders_stars_reservation_expiry
  ON orders (stars_reserved_at, product_id)
  WHERE payment_source = 'telegram_stars'
    AND status = 'awaiting_payment'
    AND stars_reserved_at IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_orders_stars_unopened_expiry
  ON orders (created_at, product_id)
  WHERE payment_source = 'telegram_stars'
    AND status = 'awaiting_payment'
    AND stars_reserved_at IS NULL;

INSERT INTO settings (key, value, description)
VALUES
  ('telegram_stars.enabled', 'false'::jsonb, 'Enable Telegram Stars automatic product payments'),
  ('telegram_stars.per_usd', '200'::jsonb, 'Telegram Stars charged per USD'),
  ('telegram_stars.rounding_mode', '"ceil"'::jsonb, 'Stars conversion rounding: ceil, round, or floor'),
  ('telegram_stars.min_amount', '1'::jsonb, 'Minimum Stars charged per invoice'),
  ('telegram_stars.instruction_text', '"Tap the invoice button below and complete the payment using Telegram Stars. After successful payment, your order will be delivered automatically."'::jsonb, 'Telegram Stars checkout instruction')
ON CONFLICT (key) DO NOTHING;
