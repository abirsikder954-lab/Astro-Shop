-- Marketplace-grade payment currency conversion for ASTRO SHOP.
-- Product/order/topup values remain USD internally. Payment methods define how USD is converted for manual payment.

ALTER TABLE payment_methods
  ADD COLUMN IF NOT EXISTS currency TEXT NOT NULL DEFAULT 'USD',
  ADD COLUMN IF NOT EXISTS exchange_rate NUMERIC(18,8) NOT NULL DEFAULT 1 CHECK (exchange_rate > 0),
  ADD COLUMN IF NOT EXISTS rate_note TEXT NOT NULL DEFAULT '';

ALTER TABLE topups
  ADD COLUMN IF NOT EXISTS payment_currency TEXT NOT NULL DEFAULT 'USD',
  ADD COLUMN IF NOT EXISTS payment_amount NUMERIC(18,2) NOT NULL DEFAULT 0 CHECK (payment_amount >= 0),
  ADD COLUMN IF NOT EXISTS exchange_rate_snapshot NUMERIC(18,8) NOT NULL DEFAULT 1 CHECK (exchange_rate_snapshot > 0),
  ADD COLUMN IF NOT EXISTS payment_address_snapshot TEXT;

UPDATE payment_methods
SET currency = CASE
      WHEN lower(name) LIKE '%bkash%' THEN 'BDT'
      WHEN lower(name) LIKE '%nagad%' THEN 'BDT'
      WHEN lower(name) LIKE '%rocket%' THEN 'BDT'
      WHEN lower(name) LIKE '%paytm%' THEN 'INR'
      WHEN lower(name) LIKE '%upi%' THEN 'INR'
      WHEN lower(name) LIKE '%usdt%' THEN 'USDT'
      WHEN lower(name) LIKE '%binance%' THEN 'USDT'
      ELSE currency
    END,
    exchange_rate = CASE
      WHEN lower(name) LIKE '%bkash%' AND exchange_rate = 1 THEN 125.00000000
      WHEN lower(name) LIKE '%nagad%' AND exchange_rate = 1 THEN 125.00000000
      WHEN lower(name) LIKE '%rocket%' AND exchange_rate = 1 THEN 125.00000000
      WHEN lower(name) LIKE '%paytm%' AND exchange_rate = 1 THEN 83.00000000
      WHEN lower(name) LIKE '%upi%' AND exchange_rate = 1 THEN 83.00000000
      ELSE exchange_rate
    END,
    rate_note = CASE
      WHEN rate_note = '' THEN '1 USD equals exchange_rate in this payment currency. Update from admin panel as needed.'
      ELSE rate_note
    END,
    updated_at = now();

UPDATE topups t
SET payment_currency = COALESCE(NULLIF(t.payment_currency, ''), pm.currency, 'USD'),
    exchange_rate_snapshot = CASE
      WHEN t.exchange_rate_snapshot = 1 THEN COALESCE(pm.exchange_rate, 1)
      ELSE t.exchange_rate_snapshot
    END,
    payment_amount = CASE
      WHEN t.payment_amount = 0 THEN ROUND((t.amount * COALESCE(pm.exchange_rate, 1))::numeric, 2)
      ELSE t.payment_amount
    END,
    payment_address_snapshot = COALESCE(t.payment_address_snapshot, pm.address)
FROM payment_methods pm
WHERE pm.id = t.payment_method_id;

CREATE INDEX IF NOT EXISTS payment_methods_active_currency_sort_idx
  ON payment_methods (is_active, currency, sort_order, name);

CREATE INDEX IF NOT EXISTS topups_payment_currency_status_idx
  ON topups (payment_currency, status, created_at DESC);
