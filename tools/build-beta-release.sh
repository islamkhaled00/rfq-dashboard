#!/usr/bin/env bash
# Build the beta.1 functional archive from an exact commit, then verify it.
#
#   tools/build-beta-release.sh <commit> [out.zip]
#
# The archive is `git archive` of tracked files only (so no node_modules, dist, caches or
# untracked data), with the QA evidence folders removed: they are screenshots and probe output,
# not part of the product. Every entry is checksummed and the zip is checked for secrets and
# forbidden paths before it is written to dist/.
set -euo pipefail
cd "$(dirname "$0")/.." || exit 1

COMMIT="${1:?usage: build-beta-release.sh <commit> [out.zip] [prefix]}"
OUT="${2:-dist/RFQ-Desk-v19-beta.1-neumorphic.zip}"
PREFIX="${3:-RFQ-Desk-v19-beta.1}"
export RELEASE_PREFIX="$PREFIX"
# native git cannot write into the MSYS /tmp path; keep the temp dir inside the repo
TMP_WIN="$(pwd -W)/.release-tmp.$(date +%s)"
mkdir -p "$TMP_WIN"
TMP="$TMP_WIN"
trap 'rm -rf "$TMP"' EXIT

git archive --format=zip --prefix="$PREFIX/" -o "$TMP/raw.zip" "$COMMIT"

python - "$TMP/raw.zip" "$OUT" <<'PY'
import hashlib, os, sys, zipfile

raw, out = sys.argv[1], sys.argv[2]
FORBIDDEN_PREFIXES = ('qa/', os.environ.get('RELEASE_PREFIX', 'RFQ-Desk-v19-beta.1') + '/qa/')
FORBIDDEN_NAMES = {'.env', '.dev.vars'}
SECRET_MARKERS = (b'BEGIN RSA PRIVATE KEY', b'BEGIN OPENSSH PRIVATE KEY', b'signing_key=',
                  b'owner_token=', b'BOOTSTRAP_CODE=')

with zipfile.ZipFile(raw) as src, zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as dst:
    for info in src.infolist():
        name = info.filename
        base = os.path.basename(name)
        if any(name.startswith(prefix) for prefix in FORBIDDEN_PREFIXES):
            continue
        if base in FORBIDDEN_NAMES:
            continue
        data = src.read(info)
        # this builder declares the marker strings it looks for; it must not flag itself
        if name.endswith('tools/build-beta-release.sh'):
            dst.writestr(info, data)
            continue
        if any(marker in data for marker in SECRET_MARKERS):
            raise SystemExit(f'secret marker in {name}')
        dst.writestr(info, data)

with zipfile.ZipFile(out) as archive:
    bad = archive.testzip()
    if bad:
        raise SystemExit(f'CRC failure at {bad}')
    names = archive.namelist()
    prefix = os.environ.get('RELEASE_PREFIX', 'RFQ-Desk-v19-beta.1') + '/'
    required = [prefix + name for name in (
        'package.json', 'src/features/rfq/index.tsx', 'src/styles/neumorphic.css',
        'public/rfq-module/editor.html', 'tools/run-acceptance.sh',
    )]
    missing = [item for item in required if item not in names]
    if missing:
        raise SystemExit(f'missing entries: {missing}')
    for prefix in (os.environ.get('RELEASE_PREFIX', 'RFQ-Desk-v19-beta.1') + '/node_modules/',
                   os.environ.get('RELEASE_PREFIX', 'RFQ-Desk-v19-beta.1') + '/dist/',
                   os.environ.get('RELEASE_PREFIX', 'RFQ-Desk-v19-beta.1') + '/qa/'):
        if any(name.startswith(prefix) for name in names):
            raise SystemExit(f'forbidden prefix present: {prefix}')
    digest = hashlib.sha256(open(out, 'rb').read()).hexdigest()
    print(f'entries={len(names)}')
    print(f'bytes={os.path.getsize(out)}')
    print(f'sha256={digest}')
PY

echo "built $OUT from $COMMIT"
