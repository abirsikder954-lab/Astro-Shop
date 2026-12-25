CREATE TABLE IF NOT EXISTS payment_methods (
  id BIGSERIAL PRIMARY KEY,
  name TEXT NOT NULL,
  emoji TEXT NOT NULL DEFAULT '💳',
  address TEXT NOT NULL,
  instruction_text TEXT NOT NULL DEFAULT '',
  minimum_amount NUMERIC(14,2) NOT NULL DEFAULT 0 CHECK (minimum_amount >= 0),
  is_active BOOLEAN NOT NULL DEFAULT true,
  sort_order INT NOT NULL DEFAULT 100,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE products
  ADD COLUMN IF NOT EXISTS duration_days INT NOT NULL DEFAULT 30 CHECK (duration_days > 0);

ALTER TABLE topups
  ADD COLUMN IF NOT EXISTS payment_method_id BIGINT REFERENCES payment_methods(id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS payment_methods_active_sort_idx
  ON payment_methods (is_active, sort_order, name);

DELETE FROM payment_methods pm
USING payment_methods keep
WHERE lower(pm.name) = lower(keep.name)
  AND pm.id > keep.id;

CREATE UNIQUE INDEX IF NOT EXISTS payment_methods_lower_name_unique_idx
  ON payment_methods (lower(name));

CREATE INDEX IF NOT EXISTS topups_payment_method_id_idx
  ON topups (payment_method_id, created_at DESC)
  WHERE payment_method_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS products_duration_days_idx
  ON products (duration_days);

DROP TRIGGER IF EXISTS payment_methods_set_updated_at ON payment_methods;
CREATE TRIGGER payment_methods_set_updated_at
BEFORE UPDATE ON payment_methods
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

INSERT INTO payment_methods (name, emoji, address, instruction_text, minimum_amount, is_active, sort_order)
VALUES
  ('Binance Pay', '💳', 'Enter Binance Pay ID from admin panel', 'Send the exact amount using Binance Pay. After payment, submit your Transaction ID.', 50.00, true, 10),
  ('USDT TRC20', '💳', 'Enter USDT TRC20 wallet from admin panel', 'Send USDT using TRC20 network only. After payment, submit your Transaction ID.', 50.00, true, 20),
  ('USDT BEP20', '💳', 'Enter USDT BEP20 wallet from admin panel', 'Send USDT using BEP20 network only. After payment, submit your Transaction ID.', 50.00, true, 30),
  ('bKash', '💳', 'Enter bKash number from admin panel', 'Send Money to the bKash number above. After payment, submit your Transaction ID.', 50.00, true, 40),
  ('Nagad', '💳', 'Enter Nagad number from admin panel', 'Send Money to the Nagad number above. After payment, submit your Transaction ID.', 50.00, true, 50),
  ('Rocket', '💳', 'Enter Rocket number from admin panel', 'Send Money to the Rocket number above. After payment, submit your Transaction ID.', 50.00, true, 60),
  ('Custom', '💳', 'Enter custom payment details from admin panel', 'Follow the custom payment instructions. After payment, submit your Transaction ID.', 50.00, false, 70)
ON CONFLICT DO NOTHING;
