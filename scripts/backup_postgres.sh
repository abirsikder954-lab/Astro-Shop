#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$SCRIPT_DIR/lib_env.sh"

require_cmd pg_dump
require_cmd sha256sum

DATABASE_DSN="${DATABASE_DSN:-$(read_env_var DATABASE_DSN)}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/telegram-selling-bot/postgres}"
KEEP_DAYS="${KEEP_DAYS:-14}"

if [[ -z "$DATABASE_DSN" ]]; then
  echo "DATABASE_DSN is missing. Set it in the environment or $ENV_FILE." >&2
  exit 1
fi

install -d -m 750 "$BACKUP_DIR"

STAMP="$(timestamp_utc)"
OUT="$BACKUP_DIR/selling_bot_${STAMP}.dump"
TMP="${OUT}.tmp"

pg_dump \
  --dbname="$DATABASE_DSN" \
  --format=custom \
  --compress=9 \
  --no-owner \
  --no-acl \
  --file="$TMP"

mv "$TMP" "$OUT"
sha256sum "$OUT" > "${OUT}.sha256"

find "$BACKUP_DIR" -type f -name 'selling_bot_*.dump' -mtime +"$KEEP_DAYS" -delete
find "$BACKUP_DIR" -type f -name 'selling_bot_*.dump.sha256' -mtime +"$KEEP_DAYS" -delete

echo "PostgreSQL backup created: $OUT"
echo "Checksum: ${OUT}.sha256"

