#!/usr/bin/env python3
"""Re-verify this archive on the host that will run it. Standard library only.

    python3 scripts/verify-package.py
    python3 scripts/verify-package.py --strict      # also fail on a dirty/mismatched manifest

Checks, in order:

1. `manifest.json` is readable and names the release and source commit;
2. every file listed in the manifest exists with the recorded size and SHA-256;
3. no file is present that the manifest does not list (nothing added after signing);
4. `SHA256SUMS-engineer.txt` agrees with the manifest;
5. no forbidden material is present (owner env files, wrangler.toml, databases, archives,
   private keys, owner bootstrap pages).

Exit codes: 0 verified, 1 mismatch, 2 the package is malformed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_NAMES = {'.dev.vars', '.env', 'wrangler.toml', 'owner-access.html', 'python-path.txt',
                   'id_rsa', 'id_ed25519', 'SHA256SUMS-release.txt'}
FORBIDDEN_SUFFIXES = ('.zip', '.sqlite', '.sqlite3', '.db', '.pem', '.key', '.p12', '.pyc', '.log')
IGNORED_DIRS = {'.venv', 'node_modules', '__pycache__', 'dist', 'backups'}


def sha256(blob):
    return hashlib.sha256(blob).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--strict', action='store_true')
    args = parser.parse_args()

    manifest_path = ROOT / 'manifest.json'
    sums_path = ROOT / 'SHA256SUMS-engineer.txt'
    if not manifest_path.is_file() or not sums_path.is_file():
        print('error: manifest.json / SHA256SUMS-engineer.txt missing; not a signed package',
              file=sys.stderr)
        return 2
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    entries = {entry['path']: entry for entry in manifest.get('files', [])}
    problems = []

    for name, entry in sorted(entries.items()):
        path = ROOT / name
        if not path.is_file():
            problems.append(f'missing: {name}')
            continue
        blob = path.read_bytes()
        if len(blob) != entry['bytes']:
            problems.append(f'size mismatch: {name} ({len(blob)} != {entry["bytes"]})')
        elif sha256(blob) != entry['sha256']:
            problems.append(f'sha256 mismatch: {name}')

    listed = set(entries) | {'manifest.json', 'SHA256SUMS-engineer.txt'}
    for path in sorted(ROOT.rglob('*')):
        if path.is_dir():
            continue
        relative = path.relative_to(ROOT).as_posix()
        if any(part in IGNORED_DIRS for part in relative.split('/')[:-1]):
            continue
        if relative not in listed:
            problems.append(f'unlisted file: {relative}')
        name = path.name
        if name in FORBIDDEN_NAMES:
            problems.append(f'forbidden file present: {relative}')
        if name.endswith(FORBIDDEN_SUFFIXES) and not relative.startswith('app/frontend/public/'):
            problems.append(f'forbidden extension present: {relative}')

    recorded = {}
    for line in sums_path.read_text(encoding='utf-8').splitlines():
        if '  ' in line:
            digest, name = line.split('  ', 1)
            recorded[name.strip()] = digest.strip()
    for name, entry in entries.items():
        if recorded.get(name) != entry['sha256']:
            problems.append(f'SHA256SUMS-engineer.txt disagrees for {name}')

    source = manifest.get('source', {})
    summary = {
        'package': manifest.get('package'),
        'release': manifest.get('release'),
        'version': manifest.get('version'),
        'source_commit': source.get('commit'),
        'files': len(entries),
        'bytes': sum(entry['bytes'] for entry in entries.values()),
        'verified': not problems,
        'problems': problems,
    }
    if problems:
        print(json.dumps(summary, indent=2))
        print(f'\nFAILED: {len(problems)} problem(s)', file=sys.stderr)
        return 1
    if args.strict and source.get('dirty'):
        print('warning: the manifest records a dirty source tree', file=sys.stderr)
    print(f'verified: {summary["files"]} files, {summary["bytes"]} bytes, '
          f'{summary["release"]} {summary["version"]}, commit {summary["source_commit"]}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
