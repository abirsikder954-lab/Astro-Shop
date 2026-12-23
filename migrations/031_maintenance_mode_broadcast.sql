-- Shared maintenance mode and safe broadcast metadata.
-- Idempotent and production-safe: no data deletion, no table resets.

INSERT INTO settings (key, value, description)
VALUES ('maintenance_mode', 'false'::jsonb, 'When true, normal users are temporarily blocked from store actions.')
ON CONFLICT (key) DO NOTHING;

ALTER TABLE broadcast_logs ADD COLUMN IF NOT EXISTS source_chat_id BIGINT;
ALTER TABLE broadcast_logs ADD COLUMN IF NOT EXISTS source_message_id BIGINT;
ALTER TABLE broadcast_logs ADD COLUMN IF NOT EXISTS idempotency_key TEXT;
ALTER TABLE broadcast_logs ADD COLUMN IF NOT EXISTS blocked INT NOT NULL DEFAULT 0;
ALTER TABLE broadcast_logs ADD COLUMN IF NOT EXISTS started_at TIMESTAMPTZ;
ALTER TABLE broadcast_logs ADD COLUMN IF NOT EXISTS completed_at TIMESTAMPTZ;

CREATE UNIQUE INDEX IF NOT EXISTS broadcast_logs_idempotency_key_idx
  ON broadcast_logs (idempotency_key)
  WHERE idempotency_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS broadcast_logs_running_idx
  ON broadcast_logs (status, created_at DESC);

CREATE TABLE IF NOT EXISTS broadcast_deliveries (
  id BIGSERIAL PRIMARY KEY,
  broadcast_id BIGINT NOT NULL REFERENCES broadcast_logs(id) ON DELETE CASCADE,
  user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  telegram_id BIGINT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'delivered', 'failed', 'blocked')),
  error TEXT,
  delivered_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS broadcast_deliveries_broadcast_user_idx
  ON broadcast_deliveries (broadcast_id, user_id);

CREATE INDEX IF NOT EXISTS broadcast_deliveries_status_idx
  ON broadcast_deliveries (broadcast_id, status);
