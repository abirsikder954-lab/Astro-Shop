-- Fast duplicate Transaction ID lookup for Add Balance and Direct Purchase.
-- Safe to rerun; does not alter existing payment data.

CREATE INDEX IF NOT EXISTS topups_method_txid_normalized_lookup_idx
  ON topups (lower(trim(method)), transaction_id);
