#!/usr/bin/env bash
# Shared helpers for the RFQ Desk engineer package. POSIX bash, no dependencies.
#
# Sourced, never executed: it resolves the package root, picks a Python interpreter and
# loads the environment file without ever echoing a secret value.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# git-bash / MSYS / Cygwin: the Python interpreter is a native binary, so hand it a native
# path (E:/x, /c/x) instead of the shell's /e/x form. Harmless on plain Linux (no cygpath).
if command -v cygpath >/dev/null 2>&1; then
  ROOT="$(cygpath -m "$ROOT")"
fi
ENV_FILE="${RFQ_ENV_FILE:-$ROOT/env/bridge.env}"

die() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}

note() {
  printf '%s\n' "$*"
}

find_python() {
  if [ -n "${RFQ_PYTHON:-}" ]; then
    PYTHON="$RFQ_PYTHON"
  elif [ -x "$ROOT/.venv/bin/python" ]; then
    PYTHON="$ROOT/.venv/bin/python"
  elif [ -x "$ROOT/.venv/Scripts/python.exe" ]; then
    PYTHON="$ROOT/.venv/Scripts/python.exe"
  elif command -v python3 >/dev/null 2>&1; then
    PYTHON="$(command -v python3)"
  elif command -v python >/dev/null 2>&1; then
    PYTHON="$(command -v python)"
  else
    die "no Python interpreter found; set RFQ_PYTHON=/path/to/python (3.11+)"
  fi
  [ -x "$PYTHON" ] || die "RFQ_PYTHON is not executable: $PYTHON"
  export PYTHON
}

# Load the env file if it exists. Lines are KEY=VALUE, already shell-safe by contract.
load_env() {
  if [ -f "$ENV_FILE" ]; then
    set -a
    # shellcheck disable=SC1090
    . "$ENV_FILE"
    set +a
  fi
}

port_is_free() {
  "$PYTHON" - "$1" <<'PY'
import socket, sys
port = int(sys.argv[1])
with socket.socket() as sock:
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(('127.0.0.1', port))
    except OSError:
        raise SystemExit(1)
PY
}

# Absolute path of a directory, creating it if needed (portable enough for bash on Linux,
# git-bash and WSL).
require_data_dir() {
  local candidate="${1:-${RFQ_DATA_DIR:-}}"
  [ -n "$candidate" ] || die "no data directory: pass --data-dir PATH or set RFQ_DATA_DIR in $ENV_FILE"
  case "$candidate" in
    /*) ;;
    [A-Za-z]:[\\/]*) ;;
    *) candidate="$PWD/$candidate" ;;
  esac
  mkdir -p "$candidate" || die "cannot create data directory: $candidate"
  if command -v cygpath >/dev/null 2>&1; then
    candidate="$(cygpath -m "$candidate")"
  fi
  printf '%s\n' "$candidate"
}
