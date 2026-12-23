#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$SCRIPT_DIR/lib_env.sh"

require_cmd redis-cli
require_cmd sha256sum

REDIS_DSN="${REDIS_DSN:-$(read_env_var REDIS_DSN redis://127.0.0.1:6379/0)}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/telegram-selling-bot/redis}"
KEEP_DAYS="${KEEP_DAYS:-7}"

install -d -m 750 "$BACKUP_DIR"

STAMP="$(timestamp_utc)"
OUT="$BACKUP_DIR/redis_${STAMP}.rdb"
TMP="${OUT}.tmp"

redis-cli -u "$REDIS_DSN" --rdb "$TMP"
mv "$TMP" "$OUT"
sha256sum "$OUT" > "${OUT}.sha256"

find "$BACKUP_DIR" -type f -name 'redis_*.rdb' -mtime +"$KEEP_DAYS" -delete
find "$BACKUP_DIR" -type f -name 'redis_*.rdb.sha256' -mtime +"$KEEP_DAYS" -delete

echo "Redis backup created: $OUT"
echo "Checksum: ${OUT}.sha256"

