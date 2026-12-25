CREATE TABLE IF NOT EXISTS custom_emojis (
    emoji TEXT PRIMARY KEY,
    custom_emoji_id TEXT NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT true,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
