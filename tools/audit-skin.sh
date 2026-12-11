#!/usr/bin/env bash
# Start vite + a fresh bridge, print the computed skin values for the running app, tear down.
set -u
cd "$(dirname "$0")/.." || exit 1
DATA="${RFQ_TEST_DATA:-E:/ux/ui/rfq-admin-test-data}"
export RFQ_TEST_DATA="$DATA" RFQ_UI="http://127.0.0.1:8788"
LOG="${TMPDIR:-/tmp}/rfq-skin.log"

ready() {
  for _ in $(seq 1 90); do
    if python - "$1" <<'PY' >/dev/null 2>&1
import sys, urllib.request
urllib.request.urlopen(sys.argv[1], timeout=3).read(1)
PY
    then
      return 0
    fi
    sleep 1
  done
  return 1
}

./node_modules/.bin/vite --port 8788 --strictPort --host 127.0.0.1 >"$LOG" 2>&1 &
VITE=$!
python -m ai_bridge --port 8798 --ui-origin http://127.0.0.1:8788 --data-dir "$DATA" >>"$LOG" 2>&1 &
BRIDGE_PID=$!
cleanup() { kill "$VITE" "$BRIDGE_PID" 2>/dev/null; wait "$VITE" "$BRIDGE_PID" 2>/dev/null; }
trap cleanup EXIT

ready "http://127.0.0.1:8788/" || { echo "vite did not start; see $LOG"; exit 1; }
ready "http://127.0.0.1:8798/api/ai/status" || { echo "bridge did not start; see $LOG"; exit 1; }
node tools/audit-skin.mjs
