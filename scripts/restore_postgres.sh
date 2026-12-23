#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$SCRIPT_DIR/lib_env.sh"

require_cmd pg_restore

DATABASE_DSN="${DATABASE_DSN:-$(read_env_var DATABASE_DSN)}"
DUMP_FILE="${1:-}"
MODE="${2:-}"

if [[ -z "$DATABASE_DSN" ]]; then
  echo "DATABASE_DSN is missing. Set it in the environment or $ENV_FILE." >&2
  exit 1
fi

if [[ -z "$DUMP_FILE" || ! -f "$DUMP_FILE" ]]; then
  echo "Usage: $0 /path/to/selling_bot_YYYYMMDDTHHMMSSZ.dump [--clean]" >&2
  exit 1
fi

ARGS=(--verbose --no-owner --no-acl --dbname "$DATABASE_DSN")
if [[ "$MODE" == "--clean" ]]; then
  ARGS=(--clean --if-exists "${ARGS[@]}")
fi

pg_restore "${ARGS[@]}" "$DUMP_FILE"

echo "PostgreSQL restore completed from: $DUMP_FILE"

