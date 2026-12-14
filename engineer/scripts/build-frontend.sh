#!/usr/bin/env bash
# Build the frontend into app/frontend/dist.
#
#   bash scripts/build-frontend.sh                 # pnpm install (network) + build
#   bash scripts/build-frontend.sh --offline       # pnpm install --offline from the store
#   bash scripts/build-frontend.sh --no-install    # node_modules already populated
#
# The archive already ships a built app/frontend/dist (index.html + hashed chunks), so this
# script is only needed to rebuild or to change the source. The build is reproducible from
# the committed pnpm-lock.yaml: the same lockfile must produce the same dependency graph.

set -euo pipefail
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_common.sh"

FRONTEND="$ROOT/app/frontend"
OFFLINE=0
INSTALL=1

while [ $# -gt 0 ]; do
  case "$1" in
    --offline) OFFLINE=1; shift ;;
    --no-install) INSTALL=0; shift ;;
    -h|--help) sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown argument: $1" ;;
  esac
done

command -v node >/dev/null 2>&1 || die "node is not installed (20+ required); the bridge itself does not need it"
NODE_MAJOR="$(node -p 'process.versions.node.split(".")[0]')"
[ "$NODE_MAJOR" -ge 20 ] || die "node $NODE_MAJOR is too old; 20+ required"

PNPM=""
if command -v pnpm >/dev/null 2>&1; then
  PNPM="pnpm"
elif command -v corepack >/dev/null 2>&1 && corepack pnpm --version >/dev/null 2>&1; then
  PNPM="corepack pnpm"
fi

if [ ! -d "$FRONTEND/node_modules" ]; then
  [ "$INSTALL" = 1 ] || die "app/frontend/node_modules is absent; drop --no-install or populate it first"
  [ -n "$PNPM" ] || die "pnpm is not available; enable it with 'corepack enable pnpm'"
  note "installing frontend dependencies (pnpm-lock.yaml is authoritative)"
  if [ "$OFFLINE" = 1 ]; then
    ( cd "$FRONTEND" && $PNPM install --offline --frozen-lockfile ) || {
      note ""
      note "The offline pnpm store does not hold this lockfile's packages."
      note "Either run this step once on a connected host and copy node_modules/,"
      note "or prime the store with: pnpm fetch (then retry with --offline)."
      exit 3
    }
  else
    ( cd "$FRONTEND" && $PNPM install --frozen-lockfile ) || exit 3
  fi
fi

note "building app/frontend/dist"
if [ -n "$PNPM" ]; then
  ( cd "$FRONTEND" && $PNPM run build )
else
  ( cd "$FRONTEND" && node ./node_modules/typescript/bin/tsc -b && node ./node_modules/vite/bin/vite.js build )
fi

[ -f "$FRONTEND/dist/index.html" ] || die "build finished but app/frontend/dist/index.html is missing"
FILES="$(find "$FRONTEND/dist" -type f | wc -l | tr -d ' ')"
SIZE="$(du -sh "$FRONTEND/dist" 2>/dev/null | cut -f1)"
note "built: app/frontend/dist ($FILES files, ${SIZE:-unknown})"
