#!/usr/bin/env bash
# Run the IndexedDB -> server attachment migration check in a real browser.
#
# vite on 8788 serves the module and the real /src modules; the bridge on 8798 is the
# authoritative store. The owner bootstrap code is single-use, so the bridge is started here
# (fresh data dir) and the script reads the link it writes.
set -u
cd "$(dirname "$0")/.." || exit 1

DATA="${RFQ_TEST_DATA:-E:/ux/ui/rfq-idb-test-data}"
BRIDGE="http://127.0.0.1:8798"
UI="http://127.0.0.1:8788"
PY="${PY:-python}"
export RFQ_BRIDGE="$BRIDGE" RFQ_UI="$UI" RFQ_TEST_DATA="$DATA"

LOG_DIR="${TMPDIR:-/tmp}/rfq-idb-check"
mkdir -p "$LOG_DIR"

wait_http() {
  for _ in $(seq 1 90); do
    if "$PY" - "$1" <<'PY' >/dev/null 2>&1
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

stop_pid() {
  [ -n "${1:-}" ] || return 0
  kill "$1" 2>/dev/null
  wait "$1" 2>/dev/null
}

# Development needs the two-port bridge address; production builds leave it unset.
if [ ! -f .env.development ]; then
  printf 'VITE_BRIDGE_URL=%s\n' "$BRIDGE" > .env.development
fi

rm -rf "$DATA"
mkdir -p "$DATA"

./node_modules/.bin/vite --port 8788 --strictPort --host 127.0.0.1 >"$LOG_DIR/vite.log" 2>&1 &
VITE_PID=$!
"$PY" -m ai_bridge --port 8798 --ui-origin "$UI" --data-dir "$DATA" >"$LOG_DIR/bridge.log" 2>&1 &
BRIDGE_PID=$!
trap 'stop_pid "$VITE_PID"; stop_pid "$BRIDGE_PID"' EXIT

wait_http "$UI/" && wait_http "$BRIDGE/api/ai/status" || {
  echo "servers did not start; see $LOG_DIR"
  exit 1
}

# One synthetic RFQ for the migration to bind to (the UI's own draft route needs an owner
# session, which the browser check obtains separately).
"$PY" - "$DATA" <<'PY'
import sys
from pathlib import Path
from ai_bridge.store import Store
from ai_bridge.central import Central

record = {
    'id': 'BROWSER-1',
    'title': {'ar': 'طلب متجر', 'en': 'Store request'},
    'company': {'ar': 'شركة', 'en': 'Company'},
    'sector': {'ar': 'قطاع', 'en': 'Sector'},
    'description': {'ar': 'وصف', 'en': 'Description'},
    'location': {'ar': 'مصر', 'en': 'Egypt'},
    'platform': 'supply', 'status': 'draft', 'expiry': '2027-12-31',
    'reference': 'REF-B1',
    'reporting': {'platformId': 'made-eg', 'reference': 'P-B1'},
    'offers': [], 'activity': [],
}
Central(Store(Path(sys.argv[1]))).save(record, 0, 'owner')
print('seeded BROWSER-1')
PY

mkdir -p qa/beta2-evidence
node tools/check-attachments-idb.mjs
status=$?
echo "artifact: qa/beta2-evidence/idb-migration.png"
exit $status
