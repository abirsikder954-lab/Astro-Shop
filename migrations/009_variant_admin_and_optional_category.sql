-- Variant admin compatibility migration.
-- Variants/plans are stored as product rows with the same name and different duration/price.
ALTER TABLE products ALTER COLUMN category_id DROP NOT NULL;
ALTER TABLE products ADD COLUMN IF NOT EXISTS duration_days INT NOT NULL DEFAULT 30 CHECK (duration_days > 0);

CREATE INDEX IF NOT EXISTS products_name_duration_active_idx
  ON products (lower(name), duration_days, is_active);

CREATE INDEX IF NOT EXISTS products_category_active_duration_idx
  ON products (category_id, is_active, duration_days);
