-- Fast Profile -> Transaction History lookups.
-- Idempotent and safe for existing production data.

CREATE INDEX IF NOT EXISTS topups_user_created_final_idx
  ON topups (user_id, created_at DESC);

CREATE INDEX IF NOT EXISTS orders_user_created_final_idx
  ON orders (user_id, created_at DESC);

CREATE INDEX IF NOT EXISTS transactions_user_created_final_idx
  ON transactions (user_id, created_at DESC);

CREATE INDEX IF NOT EXISTS coupon_redemptions_user_created_final_idx
  ON coupon_redemptions (user_id, created_at DESC);

CREATE INDEX IF NOT EXISTS spin_logs_user_created_final_idx
  ON spin_logs (user_id, created_at DESC);

DO $$
BEGIN
  IF to_regclass('public.balance_transactions') IS NOT NULL
     AND EXISTS (
       SELECT 1
       FROM information_schema.columns
       WHERE table_schema = 'public'
         AND table_name = 'balance_transactions'
         AND column_name = 'user_id'
     )
     AND EXISTS (
       SELECT 1
       FROM information_schema.columns
       WHERE table_schema = 'public'
         AND table_name = 'balance_transactions'
         AND column_name = 'created_at'
     ) THEN
    EXECUTE 'CREATE INDEX IF NOT EXISTS balance_transactions_user_created_final_idx ON balance_transactions (user_id, created_at DESC)';
  END IF;
END $$;
