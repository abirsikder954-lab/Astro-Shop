#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$SCRIPT_DIR/lib_env.sh"

DUMP_FILE="${1:-}"
REDIS_SERVICE="${REDIS_SERVICE:-redis-server}"
REDIS_DATA_DIR="${REDIS_DATA_DIR:-/var/lib/redis}"
REDIS_DUMP_FILE="${REDIS_DUMP_FILE:-dump.rdb}"
REDIS_USER="${REDIS_USER:-redis}"
REDIS_GROUP="${REDIS_GROUP:-redis}"

if [[ "$EUID" -ne 0 ]]; then
  echo "Run this restore script as root because it stops Redis and writes to $REDIS_DATA_DIR." >&2
  exit 1
fi

if [[ -z "$DUMP_FILE" || ! -f "$DUMP_FILE" ]]; then
  echo "Usage: sudo $0 /path/to/redis_YYYYMMDDTHHMMSSZ.rdb" >&2
  exit 1
fi

STAMP="$(timestamp_utc)"
TARGET="$REDIS_DATA_DIR/$REDIS_DUMP_FILE"

systemctl stop "$REDIS_SERVICE"

if [[ -f "$TARGET" ]]; then
  cp "$TARGET" "${TARGET}.${STAMP}.before-restore"
fi

install -o "$REDIS_USER" -g "$REDIS_GROUP" -m 660 "$DUMP_FILE" "$TARGET"

systemctl start "$REDIS_SERVICE"
systemctl status "$REDIS_SERVICE" --no-pager

echo "Redis restore completed from: $DUMP_FILE"

