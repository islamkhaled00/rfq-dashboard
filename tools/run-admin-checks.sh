#!/usr/bin/env bash
# Run every admin-screen browser check against a live bridge and a live vite server.
# The owner bootstrap code in owner-access.html is single-use, so the bridge is restarted
# before each script; the UI server stays up for the whole run.
#
#   tools/run-admin-checks.sh                 # all scripts
#   RFQ_TEST_DATA=/tmp/x tools/run-admin-checks.sh
set -u
cd "$(dirname "$0")/.." || exit 1

DATA="${RFQ_TEST_DATA:-E:/ux/ui/rfq-admin-test-data}"
BRIDGE="http://127.0.0.1:8798"
UI="http://127.0.0.1:8788"
PY="${PY:-python}"
export RFQ_BRIDGE="$BRIDGE" RFQ_UI="$UI" RFQ_TEST_DATA="$DATA"

LOG_DIR="${TMPDIR:-/tmp}/rfq-admin-checks"
mkdir -p "$LOG_DIR"

stop_pid() {
  [ -n "${1:-}" ] || return 0
  kill "$1" 2>/dev/null
  wait "$1" 2>/dev/null
}

# Native curl mangles MSYS paths and /dev/null, so readiness is probed with python instead.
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

./node_modules/.bin/vite --port 8788 --strictPort --host 127.0.0.1 >"$LOG_DIR/vite.log" 2>&1 &
VITE_PID=$!
trap 'stop_pid "$VITE_PID"' EXIT

if ! wait_http "$UI/"; then
  echo "vite did not start; see $LOG_DIR/vite.log"
  exit 1
fi

total_pass=0
total_fail=0
status=0

for script in tools/check-admin-*.mjs; do
  "$PY" -m ai_bridge --port 8798 --ui-origin "$UI" --data-dir "$DATA" >"$LOG_DIR/bridge.log" 2>&1 &
  BRIDGE_PID=$!
  if ! wait_http "$BRIDGE/api/ai/status"; then
    echo "=== $script: bridge did not start; see $LOG_DIR/bridge.log"
    stop_pid "$BRIDGE_PID"
    status=1
    continue
  fi

  out=$(node "$script" 2>&1)
  code=$?
  pass=$(printf '%s\n' "$out" | grep -c '^PASS')
  fail=$(printf '%s\n' "$out" | grep -c '^FAIL')
  total_pass=$((total_pass + pass))
  total_fail=$((total_fail + fail))
  printf '=== %s: pass=%s fail=%s exit=%s\n' "$script" "$pass" "$fail" "$code"
  printf '%s\n' "$out" | grep -E '^FAIL' | sed 's/^/    /'
  [ "$code" -eq 0 ] || status=1
  [ "$fail" -eq 0 ] || status=1
  stop_pid "$BRIDGE_PID"
  sleep 1
done

printf '=== TOTAL pass=%s fail=%s\n' "$total_pass" "$total_fail"
exit "$status"
