CREATE INDEX IF NOT EXISTS product_reviews_visible_product_rating_idx
  ON product_reviews (product_id)
  INCLUDE (rating)
  WHERE is_visible;
