-- Automatic Telegram Stars Add Balance support. Additive and production-safe.

ALTER TABLE topups
  ADD COLUMN IF NOT EXISTS stars_amount INTEGER,
  ADD COLUMN IF NOT EXISTS stars_currency TEXT,
  ADD COLUMN IF NOT EXISTS stars_rate NUMERIC(14,4),
  ADD COLUMN IF NOT EXISTS stars_rounding_mode TEXT,
  ADD COLUMN IF NOT EXISTS stars_invoice_payload TEXT,
  ADD COLUMN IF NOT EXISTS telegram_payment_charge_id TEXT,
  ADD COLUMN IF NOT EXISTS provider_payment_charge_id TEXT,
  ADD COLUMN IF NOT EXISTS stars_paid_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS stars_refunded_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS stars_instruction_message_id BIGINT,
  ADD COLUMN IF NOT EXISTS stars_cancel_message_id BIGINT,
  ADD COLUMN IF NOT EXISTS stars_invoice_message_id BIGINT;

CREATE UNIQUE INDEX IF NOT EXISTS idx_topups_stars_invoice_payload
  ON topups (stars_invoice_payload)
  WHERE stars_invoice_payload IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS idx_topups_telegram_payment_charge_id
  ON topups (telegram_payment_charge_id)
  WHERE telegram_payment_charge_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_topups_stars_pending_user_created
  ON topups (user_id, created_at DESC)
  WHERE purpose = 'balance'
    AND method = 'Telegram Stars Pay'
    AND status = 'awaiting_payment'
    AND telegram_payment_charge_id IS NULL;

CREATE INDEX IF NOT EXISTS idx_topups_stars_expiry
  ON topups (created_at, id)
  WHERE purpose = 'balance'
    AND method = 'Telegram Stars Pay'
    AND status = 'awaiting_payment'
    AND telegram_payment_charge_id IS NULL;
