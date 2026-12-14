#!/usr/bin/env bash
# Install the RFQ Desk engineer package: interpreter, dependencies, data directory, env file.
#
#   bash scripts/install.sh --data-dir /srv/rfq-data
#   bash scripts/install.sh --offline --wheelhouse /media/wheels --data-dir /srv/rfq-data
#   RFQ_PYTHON=/opt/rfq/bin/python bash scripts/install.sh --skip-deps
#
# Never installs into the system interpreter, never enables intake, never creates a client,
# never contacts a network unless you ask pip to resolve packages.

set -euo pipefail
# shellcheck source=_common.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_common.sh"

DATA_DIR_ARG=""
USE_VENV=1
SKIP_DEPS=0
OFFLINE=0
WHEELHOUSE=""

usage() {
  sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'
  cat <<'EOF'

Flags:
  --data-dir PATH   data directory outside this tree (default: ../rfq-data)
  --no-venv         use the interpreter on PATH / RFQ_PYTHON as-is
  --skip-deps       do not install; require the interpreter to already satisfy requirements
  --offline         pip must not touch the network (use with --wheelhouse)
  --wheelhouse DIR  directory of pre-downloaded wheels for --offline
  --python PATH     interpreter to base the venv on, or to use with --no-venv
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --data-dir) DATA_DIR_ARG="${2:-}"; shift 2 ;;
    --data-dir=*) DATA_DIR_ARG="${1#*=}"; shift ;;
    --no-venv) USE_VENV=0; shift ;;
    --skip-deps) SKIP_DEPS=1; shift ;;
    --offline) OFFLINE=1; shift ;;
    --wheelhouse) WHEELHOUSE="${2:-}"; shift 2 ;;
    --wheelhouse=*) WHEELHOUSE="${1#*=}"; shift ;;
    --python) RFQ_PYTHON="${2:-}"; export RFQ_PYTHON; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown argument: $1 (try --help)" ;;
  esac
done

find_python
note "package root : $ROOT"
note "python       : $PYTHON ($("$PYTHON" -c 'import sys;print(sys.version.split()[0])'))"

"$PYTHON" - <<'PY' || exit 2
import sys
if sys.version_info < (3, 11):
    raise SystemExit('error: Python 3.11+ is required')
PY

# --- 1. virtual environment ---------------------------------------------------------
if [ "$USE_VENV" = 1 ] && [ "$SKIP_DEPS" = 0 ]; then
  if [ ! -x "$ROOT/.venv/bin/python" ] && [ ! -x "$ROOT/.venv/Scripts/python.exe" ]; then
    note "creating virtual environment: .venv"
    "$PYTHON" -m venv "$ROOT/.venv" || die "python -m venv failed; install python3-venv or use --no-venv"
  fi
  find_python
fi

# --- 2. dependencies ----------------------------------------------------------------
if [ "$SKIP_DEPS" = 1 ]; then
  note "dependencies : not installed (--skip-deps); verifying imports"
  "$PYTHON" - <<'PY' || exit 3
import importlib.util
missing = [name for name in ('mcp', 'starlette', 'uvicorn', 'pydantic') if importlib.util.find_spec(name) is None]
if missing:
    raise SystemExit('error: missing modules: ' + ', '.join(missing) +
                     '\n       run without --skip-deps, or point RFQ_PYTHON at a prepared interpreter')
print('dependencies : present')
PY
else
  PIP_ARGS=""
  if [ "$OFFLINE" = 1 ]; then
    [ -n "$WHEELHOUSE" ] || die "--offline needs --wheelhouse DIR with the pinned wheels"
    [ -d "$WHEELHOUSE" ] || die "wheelhouse not found: $WHEELHOUSE"
    PIP_ARGS="--no-index --find-links $WHEELHOUSE"
    note "dependencies : offline install from $WHEELHOUSE"
  else
    note "dependencies : pip install -r app/requirements.txt (network access required)"
  fi
  # shellcheck disable=SC2086
  "$PYTHON" -m pip install --disable-pip-version-check $PIP_ARGS -r "$ROOT/app/requirements.txt" || exit 3
fi

# --- 3. environment file ------------------------------------------------------------
[ -f "$ENV_FILE" ] || {
  cp "$ROOT/env/bridge.env.example" "$ENV_FILE"
  chmod 600 "$ENV_FILE" 2>/dev/null || true
  note "environment  : wrote $ENV_FILE (mode 600) from the template"
}
[ -f "$ENV_FILE" ] || die "cannot create $ENV_FILE"

# --- 4. data directory --------------------------------------------------------------
DATA_DIR="$(require_data_dir "${DATA_DIR_ARG:-../rfq-data}")"
case "$DATA_DIR" in
  "$ROOT"|"$ROOT"/*) die "data directory must be outside the package tree: $DATA_DIR" ;;
esac
note "data dir     : $DATA_DIR"

if ! grep -q '^RFQ_DATA_DIR=' "$ENV_FILE" 2>/dev/null || ! grep -q "^RFQ_DATA_DIR=\"$DATA_DIR\"$" "$ENV_FILE"; then
  {
    printf '\n# Written by install.sh\n'
    printf 'RFQ_DATA_DIR="%s"\n' "$DATA_DIR"
  } >> "$ENV_FILE"
fi

# Record the interpreter that actually has the dependencies when no .venv was created,
# otherwise every later script would have to be told again.
if [ "$USE_VENV" = 0 ] || [ "$SKIP_DEPS" = 1 ]; then
  case "$PYTHON" in
    "$ROOT/.venv/"*) ;;
    *)
      if ! grep -q "^RFQ_PYTHON=\"$PYTHON\"$" "$ENV_FILE" 2>/dev/null; then
        printf 'RFQ_PYTHON="%s"\n' "$PYTHON" >> "$ENV_FILE"
      fi
      ;;
  esac
fi

# --- 5. verify ----------------------------------------------------------------------
note "verifying install"
"$PYTHON" "$ROOT/scripts/health-check.py" --data-dir "$DATA_DIR"

cat <<EOF

Next steps
  1. build the UI (needs node 20+ and pnpm):  bash scripts/build-frontend.sh
  2. start the bridge:                        bash scripts/start-bridge.sh
  3. run the contract smoke test:             $PYTHON scripts/smoke-test.py
  4. open the single-use owner link written to:
       $DATA_DIR/owner-access.html
     (valid 15 minutes, consumed on first use, never share the code)
  5. read docs/OPERATIONS.md before exposing anything beyond loopback
EOF
