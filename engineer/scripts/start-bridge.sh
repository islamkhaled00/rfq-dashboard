#!/usr/bin/env bash
# Start the loopback bridge with the package environment applied.
#
#   bash scripts/start-bridge.sh
#   bash scripts/start-bridge.sh --port 8798 --ui-origin http://127.0.0.1:8788 --data-dir /srv/rfq-data
#   bash scripts/start-bridge.sh --check     # validate configuration, start nothing
#
# The bridge binds 127.0.0.1 only and validates the Host header. Nothing here opens a tunnel.

set -euo pipefail
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_common.sh"

PORT=""
UI_ORIGIN_ARG=""
DATA_DIR_ARG=""
CHECK_ONLY=0

while [ $# -gt 0 ]; do
  case "$1" in
    --port) PORT="${2:-}"; shift 2 ;;
    --port=*) PORT="${1#*=}"; shift ;;
    --ui-origin) UI_ORIGIN_ARG="${2:-}"; shift 2 ;;
    --ui-origin=*) UI_ORIGIN_ARG="${1#*=}"; shift ;;
    --data-dir) DATA_DIR_ARG="${2:-}"; shift 2 ;;
    --data-dir=*) DATA_DIR_ARG="${1#*=}"; shift ;;
    --check) CHECK_ONLY=1; shift ;;
    -h|--help) sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown argument: $1" ;;
  esac
done

load_env
find_python

PORT="${PORT:-${BRIDGE_PORT:-8798}}"
UI_ORIGIN_ARG="${UI_ORIGIN_ARG:-${UI_ORIGIN:-http://127.0.0.1:8788}}"
DATA_DIR="$(require_data_dir "${DATA_DIR_ARG:-}")"

case "$DATA_DIR" in
  "$ROOT"|"$ROOT"/*) die "data directory must be outside the package tree: $DATA_DIR" ;;
esac

port_is_free "$PORT" || die "port $PORT is already in use; stop the other process or pass --port"

note "bridge       : 127.0.0.1:$PORT"
note "ui origin    : $UI_ORIGIN_ARG"
note "data dir     : $DATA_DIR"
note "python       : $PYTHON"

if [ "$CHECK_ONLY" = 1 ]; then
  "$PYTHON" "$ROOT/scripts/health-check.py" --data-dir "$DATA_DIR"
  exit 0
fi

mkdir -p "$DATA_DIR"
cd "$ROOT/app/backend"
exec "$PYTHON" -m ai_bridge --port "$PORT" --data-dir "$DATA_DIR" --ui-origin "$UI_ORIGIN_ARG"
