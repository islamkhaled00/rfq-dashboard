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
# One manifest declares everything the bridge needs at runtime. Whatever the mode, the install
# only succeeds when every declared dependency is actually importable afterwards: a wheelhouse
# that is missing one must stop here, naming it, instead of letting the bridge die later with an
# exit code nobody can attribute.
REQUIREMENTS="$ROOT/app/requirements.txt"
[ -f "$REQUIREMENTS" ] || die "dependency manifest is missing: $REQUIREMENTS (is this the extracted package root?)"

if [ "$SKIP_DEPS" = 1 ]; then
  note "dependencies : not installed (--skip-deps); verifying the interpreter satisfies the manifest"
else
  PIP_ARGS=(--disable-pip-version-check)
  if [ "$OFFLINE" = 1 ]; then
    [ -n "$WHEELHOUSE" ] || die "--offline needs --wheelhouse DIR with the pinned wheels"
    [ -d "$WHEELHOUSE" ] || die "wheelhouse not found: $WHEELHOUSE"
    PIP_ARGS+=(--no-index --find-links "$WHEELHOUSE")
    note "dependencies : offline install from $WHEELHOUSE"
  else
    note "dependencies : pip install -r app/requirements.txt (network access required)"
  fi
  if ! "$PYTHON" -m pip install "${PIP_ARGS[@]}" -r "$REQUIREMENTS"; then
    note ""
    note "error: pip could not satisfy the dependency manifest $REQUIREMENTS"
    if [ "$OFFLINE" = 1 ]; then
      note "       the wheelhouse $WHEELHOUSE does not carry every pinned wheel; on a connected"
      note "       host, rebuild it from the same manifest and copy it over:"
      note "         python -m pip download -r app/requirements.txt -d <wheelhouse>"
    else
      note "       the index did not satisfy it: check network access, the mirror, or whether"
      note "       every pinned version in app/requirements.txt is still published"
    fi
    exit 3
  fi
fi

"$PYTHON" - "$ROOT" "$REQUIREMENTS" <<'PY' || exit 4
import importlib.metadata as metadata
import sys

root, manifest_path = sys.argv[1], sys.argv[2]

# The two checks below are the ones D2 was measured against. Everything else in this block
# exists so a missing wheel can never be discovered by the bridge at request time.
declared, section = [], 'runtime'
with open(manifest_path, encoding='utf-8') as handle:
    for raw in handle:
        line = raw.strip()
        if not line:
            continue
        if line.startswith('#'):
            if 'tests only' in line.lower():
                section = 'tests'
            continue
        text = line.split('#', 1)[0].strip()
        if not text:
            continue
        if '==' in text:
            name, want = (part.strip() for part in text.split('==', 1))
        else:
            name, want = text, ''
        declared.append((name, want, section))

missing, absent_tests, drift = [], [], []
for name, want, group in declared:
    try:
        actual = metadata.version(name)
    except metadata.PackageNotFoundError:
        (absent_tests if group == 'tests' else missing).append(name if not want else f'{name}=={want}')
        continue
    if want and actual != want:
        drift.append(f'{name} {actual} != pinned {want}')

zone_error = ''
try:
    from zoneinfo import ZoneInfo
    ZoneInfo('Africa/Cairo')
except Exception as failure:                      # noqa: BLE001 - any failure is fatal here
    zone_error = f'{type(failure).__name__}: {failure}'

bridge_error = ''
sys.path.insert(0, root.rstrip('/\\') + '/app/backend')
try:
    import ai_bridge.backup                      # noqa: F401 - the module that needs the zone
except Exception as failure:                      # noqa: BLE001 - report, never re-raise
    bridge_error = f'{type(failure).__name__}: {failure}'

if missing or zone_error or bridge_error:
    print('', file=sys.stderr)
    if missing:
        print('error: declared dependencies are missing from this interpreter: ' +
              ', '.join(missing), file=sys.stderr)
    if drift:
        print('error: installed versions do not match the pinned manifest: ' +
              '; '.join(drift), file=sys.stderr)
    if zone_error:
        print('error: the Africa/Cairo zone does not resolve (' + zone_error + ')', file=sys.stderr)
        print('       the backup foundation refuses to load without it, and the bridge will not '
              'start.', file=sys.stderr)
    if bridge_error:
        print('error: the bridge package does not import: ' + bridge_error, file=sys.stderr)
    print('', file=sys.stderr)
    print('       the manifest is app/requirements.txt; every entry in it must be installed.',
          file=sys.stderr)
    print('       on a connected host, build a complete wheelhouse from the same manifest:',
          file=sys.stderr)
    print('         python -m pip download -r app/requirements.txt -d <wheelhouse>', file=sys.stderr)
    print('       then re-run: bash scripts/install.sh --offline --wheelhouse <wheelhouse> '
          '--data-dir <dir>', file=sys.stderr)
    print('       (a wheelhouse missing tzdata is the known cause: Windows ships no IANA tz '
          'database.)', file=sys.stderr)
    raise SystemExit(1)

if drift:
    print('warning: version drift against the pinned manifest: ' + '; '.join(drift),
          file=sys.stderr)
for name in absent_tests:
    print(f'note: test-only dependency {name} is absent; the bridge runs, the acceptance tests '
          'that use it do not.', file=sys.stderr)

print('dependencies : ' + str(len(declared)) + ' declared, all present; '
      'Africa/Cairo resolves and the bridge package imports')
PY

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
