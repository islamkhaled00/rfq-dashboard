#!/usr/bin/env bash
# Real Cloudflare runtime check: local wrangler dev (workerd) + local D1, no mocks.
# Secrets are generated per run into .dev.vars (gitignored) and never committed.
set -u
cd "$(dirname "$0")" || exit 1

export OWNER_TOKEN="${OWNER_TOKEN:-own_$(python -c 'import secrets;print(secrets.token_urlsafe(24))')}"
export SIGNING_KEY="${SIGNING_KEY:-$(python -c 'import secrets;print(secrets.token_urlsafe(32))')}"
# Backend-to-Worker service credential: distinct from the Owner Master token by design.
export VERIFY_SECRET="${VERIFY_SECRET:-$(python -c 'import secrets;print(secrets.token_urlsafe(32))')}"
printf 'OWNER_TOKEN=%s\nSIGNING_KEY=%s\nVERIFY_SECRET=%s\n' "$OWNER_TOKEN" "$SIGNING_KEY" "$VERIFY_SECRET" > .dev.vars

PORT="${RFQ_WORKER_PORT:-8799}"
BASE="http://127.0.0.1:$PORT"
LOG="${TMPDIR:-/tmp}/rfq-worker-runtime.log"

rm -rf .wrangler/state
./node_modules/.bin/wrangler d1 execute rfq-owner-gateway --local --file schema.sql >"$LOG" 2>&1 || {
  echo "schema could not be applied locally; see $LOG"; exit 1; }

./node_modules/.bin/wrangler dev --port "$PORT" --ip 127.0.0.1 >>"$LOG" 2>&1 &
PID=$!
trap 'kill "$PID" 2>/dev/null; wait "$PID" 2>/dev/null' EXIT

ready=0
for _ in $(seq 1 90); do
  if python - "$BASE/health" <<'PY' >/dev/null 2>&1
import sys, urllib.request
urllib.request.urlopen(sys.argv[1], timeout=2).read(1)
PY
  then ready=1; break; fi
  sleep 1
done
if [ "$ready" != 1 ]; then
  echo "wrangler dev did not answer on $BASE; see $LOG"
  tail -20 "$LOG"
  exit 1
fi

RFQ_WORKER_BASE="$BASE" node --test worker.runtime.test.mjs
code=$?
[ "$code" -eq 0 ] && echo "runtime suite passed against $BASE (workerd + local D1)"
exit "$code"
