-- Additive indexes for grouped product navigation and callback hot paths.
-- Existing data and earlier migrations are left unchanged.

CREATE INDEX IF NOT EXISTS idx_products_active_sort
  ON products (is_active, sort_order, id);

CREATE INDEX IF NOT EXISTS idx_products_name_active
  ON products (lower(btrim(name)), is_active, sort_order, id);

