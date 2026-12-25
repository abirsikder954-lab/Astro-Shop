-- Additive only. Safe to rerun. No existing rows are deleted.
CREATE TABLE IF NOT EXISTS supplier_products (
    product_id BIGINT PRIMARY KEY,
    code TEXT,
    name TEXT NOT NULL,
    category TEXT,
    description TEXT,
    is_listed BOOLEAN NOT NULL DEFAULT true,
    synced_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS supplier_plans (
    plan_id BIGINT PRIMARY KEY,
    supplier_product_id BIGINT NOT NULL REFERENCES supplier_products(product_id),
    variant_id TEXT,
    duration TEXT,
    price NUMERIC(14,2),
    currency TEXT,
    stock INT,
    maintenance BOOLEAN NOT NULL DEFAULT false,
    is_listed BOOLEAN NOT NULL DEFAULT true,
    synced_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE products ADD COLUMN IF NOT EXISTS ranger_product_id BIGINT;

ALTER TABLE orders
    ADD COLUMN IF NOT EXISTS ranger_plan_id BIGINT,
    ADD COLUMN IF NOT EXISTS ranger_product_id BIGINT;

-- Unresolved orders created before this upgrade: remember which plan they used.
UPDATE orders o SET ranger_plan_id = p.ranger_plan_id
FROM products p
WHERE p.id = o.product_id AND o.ranger_idempotency_key IS NOT NULL
  AND o.ranger_plan_id IS NULL AND o.status = 'pending';

-- One supplier plan per active local package. Skipped if old data already has duplicates
-- (the admin page shows them so you can fix them, then rerun migrations).
DO $$
BEGIN
  IF NOT EXISTS (
      SELECT 1 FROM products WHERE ranger_plan_id IS NOT NULL AND is_active
      GROUP BY ranger_plan_id HAVING COUNT(*) > 1
  ) THEN
    CREATE UNIQUE INDEX IF NOT EXISTS uq_products_active_ranger_plan
        ON products (ranger_plan_id) WHERE ranger_plan_id IS NOT NULL AND is_active;
  END IF;
END $$;

-- Availability shown to customers for supplier-linked packages (max 50 per order).
-- Supplier stock NULL means "not reported". Unknown plan (catalog not loaded) keeps the old value 50.
CREATE OR REPLACE FUNCTION ranger_available(p_plan BIGINT) RETURNS INT
LANGUAGE sql STABLE AS $$
  SELECT COALESCE((
      SELECT CASE WHEN maintenance OR NOT is_listed THEN 0
                  ELSE LEAST(GREATEST(COALESCE(stock, 50), 0), 50) END
      FROM supplier_plans WHERE plan_id = p_plan
  ), 50)
$$;
