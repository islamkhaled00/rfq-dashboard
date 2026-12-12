#!/usr/bin/env bash
# Full acceptance gate. Every step is real: no step is skipped when a prerequisite is missing,
# it is reported as a failure so nobody can mistake "not run" for "passed".
set -u
cd "$(dirname "$0")/.." || exit 1

LOG_DIR="${TMPDIR:-/tmp}/rfq-acceptance"
mkdir -p "$LOG_DIR"
PASS=0
FAIL=0
declare -a FAILED_STEPS=()

step() {
  local name="$1"
  shift
  local log="$LOG_DIR/$(echo "$name" | tr ' /' '__').log"
  printf '\n=== %s\n' "$name"
  if "$@" >"$log" 2>&1; then
    PASS=$((PASS + 1))
    printf '  PASS  %s\n' "$name"
  else
    FAIL=$((FAIL + 1))
    FAILED_STEPS+=("$name")
    printf '  FAIL  %s (tail of %s)\n' "$name" "$log"
    tail -12 "$log" | sed 's/^/        /'
  fi
}

contract_vs_mock() {
  # Never test against a server this script did not start.
  if python - <<'PY' >/dev/null 2>&1
import urllib.request
urllib.request.urlopen('http://127.0.0.1:8899/health', timeout=1)
PY
  then
    echo 'port 8899 is already serving something; refusing to test against it'
    return 1
  fi
  python engineer/mock_connector/server.py --port 8899 >"$LOG_DIR/mock.log" 2>&1 &
  local pid=$!
  for _ in $(seq 1 30); do
    if python - <<'PY' >/dev/null 2>&1
import urllib.request
urllib.request.urlopen('http://127.0.0.1:8899/health', timeout=2).read(1)
PY
    then break; fi
    sleep 1
  done
  MOCK_BASE=http://127.0.0.1:8899 python engineer/tests/test_connector_contract.py
  local code=$?
  kill "$pid" 2>/dev/null
  wait "$pid" 2>/dev/null
  return $code
}

step "backend unittest" python -m unittest discover -s ai_bridge -p "test_*.py" -t .
step "frontend vitest" ./node_modules/.bin/vitest run --config vitest.rfq.config.ts
step "typescript build check" ./node_modules/.bin/tsc -b
step "production bundle" ./node_modules/.bin/vite build
step "engineer package build" python tools/build-engineer-package.py
step "connector contract vs mock" contract_vs_mock
step "cloudflare worker runtime (workerd + D1)" bash owner-gateway/run-runtime-checks.sh
# Real backend-to-Worker decisions: this step does NOT stub verification. RFQ_REQUIRE_WORKER
# makes a missing wrangler a failure instead of a skip, so "not run" cannot read as "passed".
step "owner gateway integration (backend to workerd + D1)" env RFQ_REQUIRE_WORKER=1 "$PY" -m unittest ai_bridge.test_owner_gateway
step "admin browser checks (7 screens)" bash tools/run-admin-checks.sh

printf '\n================ ACCEPTANCE SUMMARY ================\n'
printf 'passed steps: %s   failed steps: %s\n' "$PASS" "$FAIL"
if [ "$FAIL" -ne 0 ]; then
  printf 'failed: %s\n' "${FAILED_STEPS[*]}"
  exit 1
fi
printf 'all acceptance steps passed\n'
