-- Website admin user-list indexes. Additive and safe for existing balances/users.

CREATE INDEX IF NOT EXISTS idx_users_balance_positive
  ON users (balance DESC, id DESC)
  WHERE balance > 0;

CREATE INDEX IF NOT EXISTS idx_users_first_name_trgm
  ON users USING GIN (first_name gin_trgm_ops);

CREATE INDEX IF NOT EXISTS idx_users_last_name_trgm
  ON users USING GIN (last_name gin_trgm_ops);
