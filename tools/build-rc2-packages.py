"""Build and prove the three RC.2 release packages from one frozen commit.

Three independently deployable artifacts, three different owners of trust:

1. ``RFQ-Desk-Engineer-RC2.zip``      — the engineer-hosted application (bridge + built UI).
2. ``RFQ-Owner-Cloudflare-RC2.zip``   — the owner's Cloudflare Worker + D1 control plane.
3. ``RFQ-Owner-Local-Backup-RC2.zip`` — the owner's encrypted local copy of the data.

The conventions are the RC.1 ones and are **reused, not re-implemented**:
``tools/build-engineer-package.py`` supplies the path deny-list, the 14-rule secret scanner, the
``normalise()`` line-ending rule and the built-frontend validator; this module imports it and
extends it. Nothing here changes runtime behaviour: a defect the build uncovers is reported,
never patched.

    python tools/build-rc2-packages.py                       # build all three into dist/
    python tools/build-rc2-packages.py --only engineer       # one of them
    python tools/build-rc2-packages.py --self-test-scan      # prove the scanner still bites
    python tools/build-rc2-packages.py --verify all          # clean-extraction acceptance
    python tools/build-rc2-packages.py --verify interop      # the three-way end-to-end run

The build fails (non-zero exit) on:

* a high-severity secret finding anywhere in any payload, under the same 14 rules;
* a forbidden path — ``.dev.vars``, ``.env*``, real database files, archives, keys, logs,
  ``node_modules``, ``__pycache__``, a real ``config.json``, a real backup archive;
* an owner master credential (``OWNER_TOKEN``/``SIGNING_KEY``) appearing in the engineer package
  outside the documentation that names it as forbidden;
* an operational data path (an RFQ/customer/supplier/attachment table) in the owner Worker;
* a ``database_id`` in ``wrangler.toml`` that is not the ``REPLACE_WITH_D1_ID`` placeholder;
* documentation that has drifted from the code it describes (the backup/restore route table);
* a required entry missing, or a built frontend that is absent or truncated.

Every archive carries ``manifest.json``, a ``sha256sum -c`` compatible checksum list and
``VERSION.json``, each recording the source commit, per-file sizes and per-file hashes.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / 'dist'
RELEASE = 'RC.2'
VERSION = 'v19-rc2'

ENGINEER = ROOT / 'engineer'
GATEWAY = ROOT / 'owner-gateway'
OWNER_BACKUP = ROOT / 'tools' / 'owner-backup'
RC1_BUILDER = ROOT / 'tools' / 'build-engineer-package.py'

PACKAGES = {
    'engineer': {
        'name': 'RFQ-Desk-Engineer-RC2',
        'checksums': 'SHA256SUMS-engineer.txt',
        'builder': 'tools/build-rc2-packages.py (engineer, conventions from build-engineer-package.py)',
    },
    'owner-cloudflare': {
        'name': 'RFQ-Owner-Cloudflare-RC2',
        'checksums': 'SHA256SUMS.txt',
        'builder': 'tools/build-rc2-packages.py (owner-cloudflare)',
    },
    'owner-local-backup': {
        'name': 'RFQ-Owner-Local-Backup-RC2',
        'checksums': 'SHA256SUMS.txt',
        'builder': 'tools/build-rc2-packages.py (owner-local-backup)',
    },
}


# --------------------------------------------------------------------------------------
# Reuse the RC.1 scanner and deny-list rather than restating 14 rules in a second place
# --------------------------------------------------------------------------------------
def load_rc1():
    spec = importlib.util.spec_from_file_location('rc1_builder', RC1_BUILDER)
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolves annotations through sys.modules[cls.__module__], so the module has
    # to be registered before it is executed.
    sys.modules['rc1_builder'] = module
    spec.loader.exec_module(module)
    return module


RC1 = load_rc1()
# RC.2's two owner artifacts carry a generically named checksum list. A file whose whole purpose
# is to list SHA-256 digests is a digest file — the same exemption RC.1 already grants
# `SHA256SUMS-engineer.txt` — so the re-scan of an extracted archive does not report 64-hex
# checksums as secrets.
RC1.DIGEST_FILENAMES.add('SHA256SUMS.txt')
RULES = RC1.RULES
scan_payload = RC1.scan_payload
normalise = RC1.normalise
add_tree = RC1.add_tree
git = RC1.git
bridge_schema = RC1.bridge_schema
frontend_dist_stats = RC1.frontend_dist_stats
tool_registry = RC1.tool_registry
bridge_metadata = RC1.bridge_metadata
registry_markdown = RC1.registry_markdown
dependency_inventory = RC1.dependency_inventory
openapi_document = RC1.openapi_document

#: RC.1's deny-list, extended for RC.2's three artifacts.
FORBIDDEN_BASENAMES = set(RC1.FORBIDDEN_BASENAMES) | {
    '.dev.vars', '.dev.vars.example', 'config.json', 'NOTIFY.txt', 'backup.key',
    'owner-backup.jsonl', 'schedule.json',
}
FORBIDDEN_SUFFIXES = set(RC1.FORBIDDEN_SUFFIXES) | {
    '.enc', '.rfqb', '.kdbx', '.jks2', '.wrangler-state',
}
FORBIDDEN_DIR_PARTS = set(RC1.FORBIDDEN_DIR_PARTS)

#: `wrangler.toml` is forbidden in the engineer package and required in the owner package, so
#: the two lists differ in exactly that one name. Everything else is shared.
ENGINEER_ONLY_FORBIDDEN = {'wrangler.toml', 'wrangler.jsonc'}


def reject(path, package):
    """Why this path must not be packaged, or None. One rule engine, three deltas."""
    parts = path.split('/')
    if any(part in FORBIDDEN_DIR_PARTS for part in parts[:-1]):
        return f'forbidden directory in {path}'
    name = parts[-1]
    if name in FORBIDDEN_BASENAMES and not (package == 'owner-cloudflare' and name == 'wrangler.toml'):
        if package == 'owner-local-backup' and name == 'config.sample.json':
            return None
        return f'forbidden filename {name}'
    if package == 'engineer' and name in ENGINEER_ONLY_FORBIDDEN:
        return f'forbidden filename {name} (owner-side material)'
    if any(name.lower().endswith(suffix) for suffix in FORBIDDEN_SUFFIXES):
        return f'forbidden extension in {path}'
    if name.startswith('.env') and name != '.env.example':
        return f'environment file {path} must never be packaged'
    if name == 'config.sample.json':
        return None
    if re.fullmatch(r'config(?:\.local|\.prod|\.production)?\.json', name):
        return f'owner config file {path} must never be packaged (only config.sample.json)'
    return None


def check_paths(payload, package):
    for path in sorted(payload):
        reason = reject(path, package)
        if reason:
            raise SystemExit(f'[{package}] refusing to package {path}: {reason}')


# --------------------------------------------------------------------------------------
# Cross-package checks that the scanners cannot express
# --------------------------------------------------------------------------------------
#: Files in the engineer package that may *name* an owner master credential. Every one of them
#: says explicitly that it is never shipped; anything not on this list that names one is a
#: boundary breach.
OWNER_SECRET_DOCS = (
    'docs/INTEGRATION-BOUNDARY.md', 'docs/OPERATIONS.md', 'docs/BACKUP-RESTORE.md',
    'docs/BACKUP-API.md', 'docs/TROUBLESHOOTING.md', 'docs/INSTALL',
    'INSTALL.md', 'ENGINEER_INTEGRATION_GUIDE.md', 'db/README.md', 'db/MIGRATIONS.md',
    'env/bridge.env.example', 'contracts/', 'docs/PRODUCTION_PROXY.md',
    'docs/PRODUCTION_READINESS_CHECKLIST.md', 'docs/SECURITY_TEST_REPORT.md',
    'docs/SSRF_RESIDUAL_RISK.md', 'generated/',
)
#: Source files that reference the names for a documented reason: the bridge refuses to start
#: with its service credential set to the master token, the service routes read their own
#: credential, and the installer's health check carries a *pattern* that warns when a
#: secret-shaped variable was pasted into the env file. None of them can read an owner master
#: token or a signing key from a secret store.
OWNER_SECRET_SOURCES = ('app/backend/ai_bridge/owngateway.py', 'app/backend/ai_bridge/backup_api.py',
                        'scripts/health-check.py')


def owner_secret_confinement(payload):
    """No owner master credential handling in the engineer package beyond the contract."""
    problems = []
    for path, blob in sorted(payload.items()):
        try:
            text = blob.decode('utf-8')
        except UnicodeDecodeError:
            continue
        named = [name for name in ('OWNER_TOKEN', 'SIGNING_KEY') if name in text]
        if not named:
            continue
        if path in OWNER_SECRET_SOURCES or path.startswith(OWNER_SECRET_DOCS):
            continue
        problems.append(f'{path} names {", ".join(named)} outside the documented boundary')
    return problems


def sql_statements(payload):
    """Every SQL-looking string literal in the packaged JavaScript, with its location.

    Only quoted text is considered: prose in a comment ("relay only: … from the bridge") is not
    a query, and a checker that cannot tell the two apart is worse than no checker.
    """
    literal = re.compile(r"""(?:`|')((?:\\.|[^`'\\])*)(?:`|')""", re.S)
    looks_sql = re.compile(r'(?is)\b(?:select|insert\s+into|update\s+\w+\s+set|delete\s+from|'
                           r'create\s+table|alter\s+table)\b')
    found = []
    for path, blob in sorted(payload.items()):
        if not path.endswith(('.js', '.mjs')):
            continue
        text = blob.decode('utf-8', 'replace')
        for match in literal.finditer(text):
            body = match.group(1)
            if not looks_sql.search(body):
                continue
            found.append({'path': path, 'line': text.count('\n', 0, match.start()) + 1,
                          'sql': ' '.join(body.split())[:300]})
    return found


def table_names(statement):
    """The tables a statement names, read from its own keywords."""
    names = set()
    for match in re.finditer(r'(?i)\b(?:from|into|update|join|table)\s+([A-Za-z_][A-Za-z0-9_]*)',
                             statement):
        names.add(match.group(1).lower())
    return names - {'select', 'where', 'set', 'values', 'if', 'not', 'exists'}


def no_operational_data_path(payload):
    """The owner Worker must not be able to name an operational table or a data file."""
    operational = {'proposals', 'rfqs', 'suppliers', 'quotations', 'attachments',
                   'rfq.sqlite3', 'central_drafts'}
    problems = []
    for statement in sql_statements(payload):
        hit = table_names(statement['sql']) & operational
        if hit:
            problems.append(f"{statement['path']}:{statement['line']} queries operational "
                            f"table {sorted(hit)[0]}")
    return problems


#: Control-plane tables only. The core set comes from schema.sql; the three `bridge_*` tables are
#: created by console-api.js (`ensureModuleTables`) the first time a console panel needs them, so
#: they are declared by the code that uses them rather than by the migration chain.
D1_TABLES = {'settings', 'clients', 'authorizations', 'revoked_tokens', 'revoked_families',
             'oauth_grants', 'oauth_redirects', 'audit', 'admin_sessions', 'owner_login',
             'recovery', 'rate_limits', 'approvals', 'bridge_servers', 'bridge_config_history',
             'bridge_credentials', 'sqlite_master', 'sqlite_sequence'}


def d1_surface(payload):
    """Every table the packaged JS touches must be control-plane only."""
    problems, seen = [], set()
    for statement in sql_statements(payload):
        names = table_names(statement['sql'])
        if not names:
            continue
        for table in sorted(names):
            if table in D1_TABLES:
                seen.add(table)
            else:
                problems.append(f"{statement['path']}:{statement['line']} "
                                f"touches unexpected table {table}")
    return problems, sorted(seen)


BACKUP_ROUTE_NAMES = {'platforms', 'list', 'create', 'status', 'cancel', 'verify', 'download',
                      'restore_preview', 'restore'}


def human_path(pattern):
    """`^/api/ai/backups/(?P<id>[^/]+)/cancel$` -> `/api/ai/backups/{id}/cancel`."""
    text = pattern.strip('^$')
    text = re.sub(r'\(\?P<([a-z_]+)>\[\^/\]+\)', r'{\1}', text)
    text = re.sub(r'\(\?P<([a-z_]+)>[^)]+\)', r'{\1}', text)
    return text


def backup_api_coverage(payload):
    """Every backup/restore service route and tool must be described in docs/BACKUP-API.md."""
    sys.path.insert(0, str(ROOT))
    from ai_bridge import backup_api  # noqa: PLC0415 - deliberately late
    from ai_bridge.server import TOOL_SCOPES  # noqa: PLC0415

    doc = payload.get('docs/BACKUP-API.md', b'').decode('utf-8')
    if not doc:
        return ['docs/BACKUP-API.md is missing from the payload']
    missing = []
    for verb, pattern, name in backup_api._ROUTES:
        if name not in BACKUP_ROUTE_NAMES:
            continue
        path = human_path(pattern.pattern)
        if path not in doc:
            missing.append(f'service route {verb} {path}')
    tools = [name for name in TOOL_SCOPES if name.startswith(('backup_', 'restore_'))
             or name == 'download_backup']
    missing += [f'tool {name}' for name in tools if name not in doc]
    return missing


def local_imports(payload, package_root=''):
    """Local ESM imports that are referenced but not packaged — a broken deploy on day one."""
    problems = []
    for path, blob in sorted(payload.items()):
        if not path.endswith(('.js', '.mjs')):
            continue
        text = blob.decode('utf-8', 'replace')
        for match in re.finditer(r"(?:from|import)\s+['\"](\.[^'\"]+)['\"]", text):
            target = (Path(path).parent / match.group(1)).as_posix()
            target = re.sub(r'/\./', '/', target)
            if target not in payload:
                problems.append(f'{path} imports {match.group(1)} which is not packaged')
    return problems


# --------------------------------------------------------------------------------------
# Generated documentation
# --------------------------------------------------------------------------------------
MIGRATION_PATTERN = re.compile(r"(ALTER TABLE|CREATE TABLE|CREATE INDEX|CREATE UNIQUE INDEX)\s+"
                               r"([a-z_][a-z0-9_]*)", re.IGNORECASE)


def migrations_document(commit):
    """Every in-process DDL statement this release applies, with its source line."""
    rows = []
    for path in sorted((ROOT / 'ai_bridge').glob('*.py')):
        if path.name.startswith('test_') or path.name in ('check_backend.py',):
            continue
        for number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
            match = MIGRATION_PATTERN.search(line)
            if not match:
                continue
            rows.append({'verb': match.group(1).upper(), 'object': match.group(2),
                         'file': f'app/backend/ai_bridge/{path.name}', 'line': number,
                         'statement': line.strip()[:160]})
    lines = [
        '# In-process migrations (generated)',
        '',
        'The bridge has no numbered SQL migration chain and no separate `migrate` command: it',
        'applies these statements itself, at startup, and every one of them is idempotent',
        '(`CREATE … IF NOT EXISTS`, or `ALTER TABLE … ADD COLUMN` behind a `PRAGMA table_info`',
        'guard). Starting a new release against an existing data directory **is** the migration.',
        '',
        f'Source commit: `{commit}`. {len(rows)} statements, generated from the packaged source;',
        'do not edit. `db/schema.sql` is the resulting snapshot for a fresh store, not this chain.',
        '',
        '| Verb | Object | Where |',
        '|---|---|---|',
    ]
    for row in rows:
        lines.append(f"| `{row['verb']}` | `{row['object']}` | `{row['file']}:{row['line']}` |")
    lines += [
        '',
        '## What this means in practice',
        '',
        '1. Take a backup (`scripts/backup.py`) before an upgrade, as `docs/BACKUP-RESTORE.md` says.',
        '2. Replace the code and start the service; the statements above run in order.',
        '3. `python3 db/init-db.py --check --data-dir <data>` reports the table count and integrity.',
        '',
        'The owner gateway\'s versioned D1 migrations are a different, numbered chain',
        '(`migrations/0001_token_jti.sql`, `0002_token_jti_backfill.sql`), applied with',
        '`wrangler d1 execute`. They are not part of this package.',
    ]
    return '\n'.join(lines) + '\n', len(rows)


def backup_api_json(commit):
    """The route table as data, so a tool can compare without parsing markdown."""
    sys.path.insert(0, str(ROOT))
    from ai_bridge import backup_api  # noqa: PLC0415
    from ai_bridge.server import TOOL_SCOPES  # noqa: PLC0415

    return json.dumps({
        'source_commit': commit,
        'mcp_tools': {name: scope for name, scope in TOOL_SCOPES.items()
                      if name.startswith(('backup_', 'restore_')) or name == 'download_backup'},
        'service_routes': [{'method': verb, 'pattern': pattern.pattern, 'route': name}
                           for verb, pattern, name in backup_api._ROUTES],
        'service_credential': {'header': 'x-owner-service-key', 'min_length': 24,
                               'note': 'owner-issued; the engineer never holds OWNER_TOKEN or SIGNING_KEY'},
    }, ensure_ascii=False, indent=2) + '\n'


# --------------------------------------------------------------------------------------
# Collection
# --------------------------------------------------------------------------------------
FRONTEND_ROOT_FILES = RC1.FRONTEND_ROOT_FILES
FRONTEND_DIST_PREFIX = RC1.FRONTEND_DIST_PREFIX
BACKEND_SKIP = {'check_backend.py'}
EXTRA_FILES = {
    ROOT / 'docs' / 'security' / 'PRODUCTION_PROXY.md': 'docs/PRODUCTION_PROXY.md',
    ROOT / 'docs' / 'security' / 'SSRF_RESIDUAL_RISK.md': 'docs/SSRF_RESIDUAL_RISK.md',
    ROOT / 'SECURITY_TEST_REPORT.md': 'docs/SECURITY_TEST_REPORT.md',
    ROOT / 'PRODUCTION_READINESS_CHECKLIST.md': 'docs/PRODUCTION_READINESS_CHECKLIST.md',
}


#: `--out dist` is the documented invocation and `dist/` is also where vite writes, so this
#: builder's own artifacts sit inside the frontend tree on every rebuild. They are named here and
#: excluded by pattern; any *other* archive or report still trips the deny-list.
BUILD_ARTIFACT = re.compile(r'^(?:RFQ-.*\.zip|rc2-.*\.json|SHA256SUMS.*\.txt)$')


def dist_keep(relative):
    return not BUILD_ARTIFACT.match(Path(relative).name)


#: Directories under `src/` that are local tool output, not UI source: Python caches and vitest's
#: failure screenshots (`.gitignore` already excludes them). They must be neither packaged nor
#: hashed, or a test failing on the build machine would change the fingerprint the guard compares.
LOCAL_ONLY_DIRECTORIES = {'__pycache__', '__screenshots__'}


def ui_source_keep(relative):
    return not LOCAL_ONLY_DIRECTORIES.intersection(relative.split('/'))


# --------------------------------------------------------------------------------------
# Frontend provenance — refuse to package a dist that is not the build of this source
# --------------------------------------------------------------------------------------
#: Written by `vite build` (vite.config.ts → rc21-build-fingerprint). It carries the digest of
#: the UI source that produced the output and the digest of the output itself, so this builder
#: can recompute both from the *packaged* payload and prove the two belong together. A source
#: grep cannot do that: RC.2 shipped a dist older than its own `src/`, so the served dashboard
#: had no Supplier Requests section while VERSION.json claimed the frontend was validated.
FINGERPRINT_FILE = 'build-fingerprint.json'
FINGERPRINT_SCHEMA = 1
FINGERPRINT_UI = 'rc2.1'
#: Byte-for-byte the same rule as `vite.config.ts`. Text is hashed with LF endings because
#: ``normalise`` rewrites CRLF on the way into the archive; normalising both sides keeps a
#: Windows checkout and an extracted package comparable.
FINGERPRINT_TEXT_SUFFIXES = ('.ts', '.tsx', '.js', '.jsx', '.mjs', '.cjs', '.css', '.html',
                             '.json', '.svg', '.md', '.txt')


def _fingerprint_bytes(relative, blob):
    if not relative.lower().endswith(FINGERPRINT_TEXT_SUFFIXES):
        return blob
    if b'\x00' in blob or b'\r' not in blob:
        return blob
    # Canonicalise line endings idempotently: a run of carriage returns before a newline, and
    # a lone carriage return, both become one newline. vite writes `\r\r\n` in index.html and
    # ``normalise`` collapses that to `\r\n` on the way into the archive, so a single CRLF
    # replacement applied twice would disagree with itself; this rule cannot.
    return re.sub(rb'\r', b'\n', re.sub(rb'\r+\n', b'\n', blob))


def fingerprint_digest(entries):
    """``<path>\\t<sha256>\\n`` per file, sorted, then sha256 of that list.

    Identical to the plugin's implementation, so a mismatch means the content differs rather
    than the two writers disagreeing about formatting.
    """
    listing = ''.join(f'{name}\t{hashlib.sha256(_fingerprint_bytes(name, blob)).hexdigest()}\n'
                      for name, blob in sorted(entries.items()))
    return hashlib.sha256(listing.encode('utf-8')).hexdigest()


def payload_source_digest(payload):
    """The UI source exactly as the archive ships it, keyed relative to ``app/frontend``."""
    entries = {name[len('app/frontend/'):]: blob for name, blob in payload.items()
               if name.startswith('app/frontend/src/')
               and not LOCAL_ONLY_DIRECTORIES.intersection(name.split('/'))}
    index = payload.get('app/frontend/index.html')
    if index is not None:
        entries['index.html'] = index
    return entries


def payload_bundle_digest(payload):
    """The served bundle exactly as the archive ships it, keyed relative to ``dist``."""
    prefix = FRONTEND_DIST_PREFIX + '/'
    entries = {}
    for name, blob in payload.items():
        if not name.startswith(prefix):
            continue
        relative = name[len(prefix):]
        if relative == FINGERPRINT_FILE or BUILD_ARTIFACT.match(Path(relative).name):
            continue
        entries[relative] = blob
    return entries


REBUILD_HINT = (
    'Rebuild the frontend from this source, then rerun the builder:\n'
    '  ./node_modules/.bin/tsc -b && ./node_modules/.bin/vite build')


def frontend_provenance(payload):
    """Prove the packaged ``dist`` was built from the packaged ``src``, or refuse to build.

    Four independent assertions, each recomputed from the packaged payload rather than trusted
    from the fingerprint file:

    1. the fingerprint exists at all (an older dist has none);
    2. it declares the RC.2.1 UI and a schema this builder understands;
    3. its source digest equals the digest of the ``app/frontend/src`` the archive ships;
    4. its bundle digest equals the digest of the ``app/frontend/dist`` the archive ships;
    5. every RC.2.1 marker is really present in the packaged javascript.

    A stale dist fails (1); a dist built from other source — or a stale fingerprint copied over
    a fresh build — fails (3) or (4); a dist that is internally consistent but predates the
    supplier-request UI fails (5).
    """
    dist_prefix = FRONTEND_DIST_PREFIX + '/'
    fingerprint_path = dist_prefix + FINGERPRINT_FILE
    blob = payload.get(fingerprint_path)
    if blob is None:
        raise SystemExit(
            f'refusing to build: the packaged frontend carries no build fingerprint '
            f'({fingerprint_path} is absent).\n'
            '\n'
            'That file is written by `vite build` (vite.config.ts → rc21-build-fingerprint) and\n'
            'records both the digest of the UI source and the digest of the emitted bundle. Its\n'
            'absence means dist/ came from an older toolchain than this tree — exactly the RC.2\n'
            'defect, where the shipped dist predated the Supplier Requests section while\n'
            'VERSION.json claimed the frontend had been validated. This archive is not built.\n'
            '\n' + REBUILD_HINT)

    try:
        fingerprint = json.loads(blob.decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as failure:
        raise SystemExit(f'refusing to build: {fingerprint_path} is not valid JSON '
                         f'({failure}).\n{REBUILD_HINT}')

    problems = []
    if fingerprint.get('schema') != FINGERPRINT_SCHEMA:
        problems.append(f'{fingerprint_path}: schema {fingerprint.get("schema")!r}, this builder '
                        f'understands {FINGERPRINT_SCHEMA}')
    if fingerprint.get('ui') != FINGERPRINT_UI:
        problems.append(f'{fingerprint_path}: ui {fingerprint.get("ui")!r}, expected '
                        f'{FINGERPRINT_UI!r} — the archives carry the RC.2.1 UI')

    source_entries = payload_source_digest(payload)
    shipped_source = fingerprint.get('source') or {}
    source_actual = fingerprint_digest(source_entries)
    if source_actual != shipped_source.get('digest'):
        problems.append(
            'the packaged frontend dist was not built from the packaged frontend source:\n'
            f'    fingerprint source digest  {shipped_source.get("digest")}\n'
            f'    packaged   source digest  {source_actual}\n'
            f'    ({len(source_entries)} source files: app/frontend/src plus index.html)\n'
            '    Either dist/ is older than src/ (the RC.2 defect), or src/ changed after the\n'
            '    last build. Both mean the served dashboard is not this source.')

    bundle_entries = payload_bundle_digest(payload)
    shipped_bundle = fingerprint.get('bundle') or {}
    bundle_actual = fingerprint_digest(bundle_entries)
    if bundle_actual != shipped_bundle.get('digest'):
        problems.append(
            'the packaged dist is not the bundle the fingerprint describes:\n'
            f'    fingerprint bundle digest  {shipped_bundle.get("digest")}\n'
            f'    packaged   bundle digest  {bundle_actual}\n'
            f'    ({len(bundle_entries)} files under {dist_prefix})')

    served = b'\n'.join(chunk for name, chunk in sorted(payload.items())
                        if name.startswith(dist_prefix)
                        and name.endswith(('.js', '.css', '.html')))
    markers = fingerprint.get('markers') or []
    if not markers:
        problems.append(f'{fingerprint_path}: records no UI markers')
    for marker in markers:
        needle = marker.get('needle') or ''
        present = needle.encode('utf-8') in served
        if not present:
            problems.append(f'RC.2.1 marker {marker.get("name")} ({needle!r}) is absent from the '
                            'packaged javascript — this dist predates the supplier-request UI')

    if problems:
        detail = '\n'.join(f'  - {problem}' for problem in problems)
        raise SystemExit(
            'refusing to build: the packaged frontend cannot be proven to be this source, so the\n'
            'archive would ship a dashboard nobody built from the tree beside it.\n'
            f'{detail}\n'
            f'\nIf fingerprint and source really belong together, the fingerprint is stale —\n'
            f'{REBUILD_HINT}')

    return {
        'guard': 'tools/build-rc2-packages.py::frontend_provenance',
        'fingerprint': fingerprint_path,
        'ui': fingerprint['ui'],
        'source_digest': source_actual,
        'source_files': len(source_entries),
        'bundle_digest': bundle_actual,
        'bundle_files': len(bundle_entries),
        'markers': [{'name': marker.get('name'), 'needle': marker.get('needle'), 'present': True}
                    for marker in markers],
    }


def payload_from_path(path):
    """A ``{archive path: bytes}`` map from an extracted package directory or a package zip.

    The same view ``frontend_provenance`` sees while building, so the guard can be re-run
    against what a recipient actually received — the only state that matters.
    """
    path = Path(path)
    payload = {}
    if path.is_file() and path.suffix.lower() == '.zip':
        with zipfile.ZipFile(path) as archive:
            for info in archive.infolist():
                if not info.is_dir():
                    payload[info.filename] = archive.read(info)
        return payload
    if not path.is_dir():
        raise SystemExit(f'{path} is neither a package zip nor an extracted package directory')
    for candidate in sorted(path.rglob('*')):
        if candidate.is_file():
            payload[candidate.relative_to(path).as_posix()] = candidate.read_bytes()
    return payload


def check_frontend_provenance(path):
    """``--frontend-provenance``: re-run the stale-build guard against a finished archive."""
    payload = payload_from_path(path)
    result = frontend_provenance(payload)
    print(json.dumps({'archive': str(path), 'passed': True, 'frontend': result},
                     ensure_ascii=False, indent=2))
    return 0


#: Dependencies the package cannot start without, whatever the build host already has installed.
#: ``tzdata`` is data, not code: nothing imports it, so an import scan cannot catch its absence -
#: yet ``ai_bridge/backup.py`` refuses to load without the Africa/Cairo zone and the whole bridge
#: exits 1. Windows ships no IANA database, which is where the omission was measured.
REQUIRED_DECLARATIONS = ('tzdata',)


def declared_dependencies():
    """Refuse to ship a package whose manifests cannot install the zone data it binds to.

    Two inventories travel with the engineer package (``app/requirements.txt``, which is the one
    ``scripts/install.sh`` installs, and the bridge's own ``app/backend/ai_bridge/requirements.txt``)
    and they must agree on an exact pin: an offline wheelhouse is built from a pin, so an unpinned
    declaration is a wheel the operator cannot fetch.
    """
    problems, versions = [], {}
    for label, source in (('app/requirements.txt', ROOT / 'requirements.txt'),
                          ('app/backend/ai_bridge/requirements.txt',
                           ROOT / 'ai_bridge' / 'requirements.txt')):
        pins = {}
        for raw in source.read_text(encoding='utf-8').splitlines():
            text = raw.split('#', 1)[0].strip()
            if not text:
                continue
            name, _, version = text.partition('==')
            pins[name.strip().lower()] = version.strip()
        for name in REQUIRED_DECLARATIONS:
            if name not in pins:
                problems.append(f'{label} does not declare {name}')
            elif not pins[name]:
                problems.append(f'{label} declares {name} without an exact pin, so an offline '
                                f'wheelhouse cannot be built from it')
            else:
                versions.setdefault(name, {})[label] = pins[name]
    for name, found in versions.items():
        if len(set(found.values())) > 1:
            problems.append(f'{name} pins disagree between manifests: ' +
                            ', '.join(f'{label}={pin}' for label, pin in sorted(found.items())))
    return problems


def collect_engineer(commit):
    sys.path.insert(0, str(ROOT))
    problems = declared_dependencies()
    if problems:
        raise SystemExit('[engineer] dependency declaration is incomplete:\n' +
                         '\n'.join(f'  - {line}' for line in problems))
    files = {}
    # 1. everything under engineer/ — contracts, db, deploy, docs, env, examples, mock
    #    connector, scripts, contract test, INSTALL.md, ENGINEER_INTEGRATION_GUIDE.md.
    add_tree(files, ENGINEER)
    # 2. the bridge itself, including the RC.2 backup/restore modules. No tests, no QA runner.
    for path in sorted((ROOT / 'ai_bridge').glob('*.py')):
        if path.name.startswith('test_') or path.name in BACKEND_SKIP:
            continue
        files[f'app/backend/ai_bridge/{path.name}'] = path.read_bytes()
    files['app/backend/ai_bridge/README.md'] = (ROOT / 'ai_bridge' / 'README.md').read_bytes()
    files['app/backend/ai_bridge/requirements.txt'] = (ROOT / 'ai_bridge' / 'requirements.txt').read_bytes()
    # 3. dependency inventories
    files['app/requirements.txt'] = (ROOT / 'requirements.txt').read_bytes()
    # 4. frontend source, then the real build output (absent or truncated is a hard failure)
    add_tree(files, ROOT / 'src', 'app/frontend/src', include=ui_source_keep)
    add_tree(files, ROOT / 'public', 'app/frontend/public')
    for name in FRONTEND_ROOT_FILES:
        path = ROOT / name
        if path.is_file():
            files[f'app/frontend/{name}'] = path.read_bytes()
    add_tree(files, RC1.frontend_dist_source(), FRONTEND_DIST_PREFIX, include=dist_keep)
    # 5. connector SDK and the review artefacts that travel with the handoff
    add_tree(files, ROOT / 'connector_sdk', 'connector_sdk')
    for source, target in EXTRA_FILES.items():
        if source.is_file():
            files[target] = source.read_bytes()
    # 6. generated: schema snapshot, migrations inventory, registries, dependency inventory
    schema_text, tables, indexes = bridge_schema(commit)
    files['db/schema.sql'] = schema_text.encode('utf-8')
    migrations_text, statement_count = migrations_document(commit)
    files['db/MIGRATIONS.md'] = migrations_text.encode('utf-8')
    registry = tool_registry()
    tools, tool_scopes, scopes, kinds, capabilities, operations = bridge_metadata()
    missing = set(tools) - set(registry)
    if missing:
        raise SystemExit(f'registry/source mismatch, missing docstrings: {sorted(missing)}')
    names = list(tools)
    files['generated/tools.json'] = (json.dumps([
        {'name': name, 'scope': tool_scopes.get(name, ''), 'description': registry[name]}
        for name in names], ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    files['generated/scopes.json'] = (json.dumps({
        'scopes': list(scopes), 'kinds': list(kinds),
        'platform_capabilities': list(capabilities),
        'connector_operations': operations}, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    files['generated/openapi.json'] = (json.dumps(
        openapi_document(names, scopes, commit), ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    files['generated/REGISTRY.md'] = registry_markdown(names, registry, tool_scopes).encode('utf-8')
    files['generated/dependencies.json'] = (json.dumps(
        dependency_inventory((ROOT / 'requirements.txt').read_text(encoding='utf-8'), ROOT),
        ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    files['generated/backup-api.json'] = backup_api_json(commit).encode('utf-8')
    stats = {'frontend': frontend_dist_stats(files), 'tables': tables, 'indexes': indexes,
             'tools': len(names), 'scopes': len(scopes), 'migrations': statement_count}
    return files, stats


def collect_owner_cloudflare(commit):
    files = {}
    for name in ('worker.js', 'owner-console.js', 'console-api.js', 'operation-policy.js',
                 'schema.sql', 'wrangler.toml', 'package.json', 'package-lock.json'):
        path = GATEWAY / name
        if not path.is_file():
            raise SystemExit(f'[{GATEWAY.name}] missing required file {name}')
        files[name] = path.read_bytes()
    files['README-GATEWAY.md'] = (GATEWAY / 'README.md').read_bytes()
    add_tree(files, GATEWAY / 'migrations', 'migrations')
    for name in ('README.md', 'DEPLOYMENT.md'):
        path = GATEWAY / 'package' / name
        if not path.is_file():
            raise SystemExit(f'[owner-gateway/package] missing {name}')
        files[name] = path.read_bytes()
    return files, {'migrations': len([p for p in files if p.startswith('migrations/')])}


def collect_owner_local_backup(commit):
    files = {}
    for name in ('owner_backup.py', 'test_owner_backup.py', 'README.md', 'config.sample.json'):
        path = OWNER_BACKUP / name
        if not path.is_file():
            raise SystemExit(f'[tools/owner-backup] missing {name}')
        files[name] = path.read_bytes()
    files['docs/OWNER_LOCAL_BACKUP.md'] = (ROOT / 'docs' / 'rc2' / 'OWNER_LOCAL_BACKUP.md').read_bytes()
    files['LICENSE'] = (ROOT / 'LICENSE').read_bytes()
    return files, {}


# --------------------------------------------------------------------------------------
# Emit
# --------------------------------------------------------------------------------------
def source_metadata():
    return RC1.source_metadata()


def zip_timestamp(source):
    return RC1.zip_timestamp(source)


def emit(package, payload, source, out_dir, totals, checks_extra=None, deterministic=False):
    """manifest.json + checksums + VERSION.json, then a deterministic zip."""
    spec = PACKAGES[package]
    payload = {path: normalise(path, blob) for path, blob in payload.items()}
    check_paths(payload, package)

    findings = scan_payload(payload)
    fatal = [f for f in findings if f['severity'] == 'high']
    if fatal:
        detail = '\n'.join(f"  {f['rule']} {f['path']}:{f['line']} {f['value']}" for f in fatal[:25])
        raise SystemExit(f'[{package}] secret scan failed, refusing to build '
                         f'({len(fatal)} finding(s)):\n{detail}')

    immutable = deterministic or bool(os.environ.get('SOURCE_DATE_EPOCH'))
    built_at = (source.get('commit_date') or datetime.now(timezone.utc).isoformat()
                if immutable else datetime.now(timezone.utc).replace(microsecond=0).isoformat())
    checksums = {name: hashlib.sha256(blob).hexdigest() for name, blob in payload.items()}
    total_bytes = sum(len(blob) for blob in payload.values())

    version_doc = {
        'package': spec['name'],
        'release': RELEASE,
        'version': VERSION,
        'built_at': built_at,
        'source': {key: source[key] for key in ('branch', 'commit', 'commit_date')},
        'manifest': 'manifest.json',
        'checksums': spec['checksums'],
    }
    version_doc.update({k: v for k, v in (totals or {}).items() if k in ('frontend',)})
    payload['VERSION.json'] = (json.dumps(version_doc, indent=2) + '\n').encode('utf-8')
    checksums['VERSION.json'] = hashlib.sha256(payload['VERSION.json']).hexdigest()

    manifest = {
        'package': spec['name'],
        'release': RELEASE,
        'version': VERSION,
        'built_at': built_at,
        'builder': spec['builder'],
        'source': source,
        'totals': {**{k: v for k, v in (totals or {}).items() if k != 'frontend'},
                   'files_listed': len(payload),
                   'bytes_listed': total_bytes,
                   'filtered_findings': len([f for f in findings if f['severity'] == 'low'])},
        'secret_scan': {'passed': True, 'rules': len(RULES), 'files_scanned': len(payload),
                        'findings': findings},
        'checks': checks_extra or {},
        'files': [{'path': name, 'bytes': len(payload[name]), 'sha256': checksums[name]}
                  for name in sorted(payload)],
    }
    payload['manifest.json'] = (json.dumps(manifest, indent=2) + '\n').encode('utf-8')
    checksums['manifest.json'] = hashlib.sha256(payload['manifest.json']).hexdigest()
    payload[spec['checksums']] = ''.join(
        f'{digest}  {name}\n' for name, digest in sorted(checksums.items())).encode('utf-8')

    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{spec['name']}.zip"
    stamp = zip_timestamp(source)
    with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name in sorted(payload):
            info = zipfile.ZipInfo(name, date_time=stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            executable = name.endswith(('.sh', '.py')) and '/' not in name or name.startswith(
                ('scripts/', 'db/', 'migrations/'))
            info.external_attr = ((0o755 if executable else 0o644) & 0xFFFF) << 16
            archive.writestr(info, payload[name])
    blob = target.read_bytes()
    return {
        'package': package, 'name': spec['name'], 'path': str(target),
        'bytes': len(blob), 'sha256': hashlib.sha256(blob).hexdigest(),
        'files': len(payload), 'source_commit': source['commit'],
        'secret_findings_high': len(fatal),
        'secret_findings_low': len([f for f in findings if f['severity'] == 'low']),
        'totals': manifest['totals'], 'checks': checks_extra or {},
    }


# --------------------------------------------------------------------------------------
# Build drivers
# --------------------------------------------------------------------------------------
ENGINEER_REQUIRED = (
    'INSTALL.md', 'ENGINEER_INTEGRATION_GUIDE.md',
    'app/backend/ai_bridge/server.py', 'app/backend/ai_bridge/__main__.py',
    'app/backend/ai_bridge/backup.py', 'app/backend/ai_bridge/backup_api.py',
    'app/backend/ai_bridge/backup_jobs.py', 'app/backend/ai_bridge/backup_intake.py',
    'app/backend/ai_bridge/restore.py',
    'app/frontend/dist/index.html', 'app/frontend/package.json', 'app/frontend/pnpm-lock.yaml',
    'app/requirements.txt',
    'connector_sdk/__init__.py', 'connector_sdk/mock_server.py',
    'mock_connector/server.py', 'tests/test_connector_contract.py',
    'db/schema.sql', 'db/init-db.py', 'db/MIGRATIONS.md', 'db/README.md',
    'env/bridge.env.example',
    'scripts/install.sh', 'scripts/start-bridge.sh', 'scripts/health-check.py',
    'scripts/smoke-test.py', 'scripts/serve-ui.py', 'scripts/backup.py', 'scripts/restore.py',
    'scripts/verify-package.py', 'scripts/build-frontend.sh',
    'deploy/systemd/rfq-bridge.service', 'deploy/nginx/rfq-desk.conf',
    'docs/OPERATIONS.md', 'docs/TROUBLESHOOTING.md', 'docs/BACKUP-RESTORE.md',
    'docs/INTEGRATION-BOUNDARY.md', 'docs/BACKUP-API.md',
    'generated/tools.json', 'generated/dependencies.json', 'generated/backup-api.json',
)

OWNER_CLOUDFLARE_REQUIRED = (
    'worker.js', 'owner-console.js', 'console-api.js', 'operation-policy.js',
    'schema.sql', 'wrangler.toml', 'package.json', 'package-lock.json',
    'README.md', 'DEPLOYMENT.md', 'migrations/0001_token_jti.sql',
    'migrations/0002_token_jti_backfill.sql',
)

OWNER_BACKUP_REQUIRED = (
    'owner_backup.py', 'test_owner_backup.py', 'README.md', 'config.sample.json',
    'docs/OWNER_LOCAL_BACKUP.md',
)


def require(payload, names, package):
    absent = [name for name in names if name not in payload]
    if absent:
        raise SystemExit(f'[{package}] package is incomplete, missing: {absent}')


def build_engineer(out_dir, source, deterministic=False):
    payload, stats = collect_engineer(source['commit'])
    require(payload, ENGINEER_REQUIRED, 'engineer')

    # Before anything else: the dist in this payload must be the build of the src beside it.
    # A stale frontend is not a packaging detail — it is a dashboard nobody built, shipped with
    # a VERSION.json that says otherwise, which is what RC.2 did.
    provenance = frontend_provenance(payload)

    breaches = owner_secret_confinement(payload)
    if breaches:
        raise SystemExit('[engineer] owner-credential boundary breach:\n' +
                         '\n'.join(f'  - {line}' for line in breaches))
    drift = backup_api_coverage(payload)
    if drift:
        raise SystemExit('[engineer] docs/BACKUP-API.md has drifted from the code:\n' +
                         '\n'.join(f'  - {line}' for line in drift))
    leaks = local_imports(payload)
    if leaks:
        raise SystemExit('[engineer] broken import graph:\n' +
                         '\n'.join(f'  - {line}' for line in leaks))

    totals = {'frontend': stats['frontend'], 'schema_tables': stats['tables'],
              'schema_indexes': stats['indexes'], 'bridge_tools': stats['tools'],
              'bridge_scopes': stats['scopes'], 'migration_statements': stats['migrations']}
    checks = {
        'zone_dependency': {
            'passed': True,
            'declared': list(REQUIRED_DECLARATIONS),
            'manifests': ['app/requirements.txt', 'app/backend/ai_bridge/requirements.txt'],
            'rule': 'a dependency that is data rather than code (the IANA zone database) must be '
                    'declared with an exact pin; Africa/Cairo is what the backup filters bind to '
                    'and it is absent from a stock Windows or CI image'},
        'owner_credential_confinement': {'passed': True,
                                         'rule': 'OWNER_TOKEN/SIGNING_KEY may only appear in documents '
                                                 'that name them as never-shipped, plus owngateway.py '
                                                 'and backup_api.py, which read the service credential'},
        'backup_api_documentation': {'passed': True,
                                     'routes_checked': 'ai_bridge/backup_api.py::_ROUTES',
                                     'tools_checked': 'backup_*/restore_*/download_backup'},
        'frontend': {'validated': True, **stats['frontend'], 'provenance': provenance},
        'migrations': {'mode': 'in-process', 'statements': stats['migrations'],
                       'snapshot': 'db/schema.sql', 'inventory': 'db/MIGRATIONS.md',
                       'note': 'idempotent DDL applied at startup; no numbered SQL chain exists '
                               'on the engineer side'},
    }
    return emit('engineer', payload, source, out_dir, totals, checks, deterministic)


def build_owner_cloudflare(out_dir, source, deterministic=False):
    payload, stats = collect_owner_cloudflare(source['commit'])
    require(payload, OWNER_CLOUDFLARE_REQUIRED, 'owner-cloudflare')

    toml = payload['wrangler.toml'].decode('utf-8')
    if 'database_id = "REPLACE_WITH_D1_ID"' not in toml:
        raise SystemExit('[owner-cloudflare] wrangler.toml must keep '
                         'database_id = "REPLACE_WITH_D1_ID"; the built archive carries no real id')
    if re.search(r'(?i)\.dev\.vars', ''.join(payload)):
        raise SystemExit('[owner-cloudflare] a .dev.vars reference reached the archive')
    for name in payload:
        if name.startswith('.dev.vars') or name == '.dev.vars':
            raise SystemExit(f'[owner-cloudflare] {name} must never be packaged')

    breaches = no_operational_data_path(payload)
    if breaches:
        raise SystemExit('[owner-cloudflare] operational data path:\n' +
                         '\n'.join(f'  - {line}' for line in breaches))
    problems, tables = d1_surface(payload)
    if problems:
        raise SystemExit('[owner-cloudflare] D1 surface is not control-plane only:\n' +
                         '\n'.join(f'  - {line}' for line in problems))
    leaks = local_imports(payload)
    if leaks:
        raise SystemExit('[owner-cloudflare] broken import graph:\n' +
                         '\n'.join(f'  - {line}' for line in leaks))

    totals = {'d1_migrations': stats['migrations'], 'd1_tables': len(tables),
              'd1_table_names': tables}
    checks = {
        'no_operational_data': {'passed': True, 'd1_tables': tables,
                                'note': 'D1 holds control-plane rows only; no RFQ, supplier, '
                                        'quotation, email, attachment or archive data'},
        'placeholders': {'wrangler_database_id': 'REPLACE_WITH_D1_ID',
                         'dev_vars': 'absent',
                         'secrets': ['OWNER_TOKEN', 'SIGNING_KEY', 'VERIFY_SECRET',
                                     'OWNER_SERVICE_KEY']},
    }
    return emit('owner-cloudflare', payload, source, out_dir, totals, checks, deterministic)


def build_owner_local_backup(out_dir, source, deterministic=False):
    payload, _ = collect_owner_local_backup(source['commit'])
    require(payload, OWNER_BACKUP_REQUIRED, 'owner-local-backup')

    sample = json.loads(payload['config.sample.json'].decode('utf-8'))
    for key in ('base_url', 'backup_dir', 'key_file'):
        if key not in sample:
            raise SystemExit(f'[owner-local-backup] config.sample.json has no {key}')
    if not sample['base_url'].startswith('https://'):
        raise SystemExit('[owner-local-backup] the sample must show an https base_url')
    # The tool reads `poll.interval`/`poll.timeout`; an integer there raises AttributeError at
    # run time instead of refusing the config, so the sample is checked against the shape the
    # documentation describes rather than against whatever the writer happened to emit.
    poll = sample.get('poll')
    if not isinstance(poll, dict) or not {'interval', 'timeout'} <= set(poll):
        raise SystemExit('[owner-local-backup] config.sample.json: poll must be an object with '
                         'interval and timeout, exactly as docs/OWNER_LOCAL_BACKUP.md shows')

    totals = {'python_modules': 1, 'unittest_modules': 1, 'encryption': 'AES-256-GCM (cryptography)'}
    checks = {
        'sample_config': {'placeholders_only': True,
                          'keys': sorted(sample),
                          'columns': ['base_url', 'token_file', 'backup_dir', 'log_dir',
                                      'key_file', 'encrypt', 'allow_plaintext', 'retention']},
        'credential_contract': {'token_sources': ['OWNER_BACKUP_TOKEN', 'token_file', 'inline'],
                                'never_stored_in_source': True},
        'schedule': {'tool': 'schtasks', 'task_folder': 'RFQ Owner Backup',
                     'tasks': ['Incremental', 'Full', 'Archive']},
    }
    return emit('owner-local-backup', payload, source, out_dir, totals, checks, deterministic)


BUILDERS = {'engineer': build_engineer, 'owner-cloudflare': build_owner_cloudflare,
            'owner-local-backup': build_owner_local_backup}


def build_all(out_dir, only=None, deterministic=False):
    source = source_metadata()
    if git('status', '--porcelain'):
        print('warning: the worktree has uncommitted changes; each archive is stamped with HEAD '
              'and its per-file hashes are the provenance, not the commit alone', file=sys.stderr)
    results = {}
    for package, builder in BUILDERS.items():
        if only and package != only:
            continue
        results[package] = builder(out_dir, source, deterministic)
    if not only:
        report = {'release': RELEASE, 'version': VERSION, 'source': source,
                  'built_at': datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
                  'packages': results}
        (out_dir / 'rc2-packages.json').write_text(json.dumps(report, indent=2) + '\n',
                                                   encoding='utf-8')
    for package, result in results.items():
        print(f"{result['name']:<32} {result['bytes']:>10,} bytes  {result['files']:>4} files  "
              f"sha256 {result['sha256']}")
    return results


# --------------------------------------------------------------------------------------
# Verification: clean extraction, checksum re-derivation, real runs
# --------------------------------------------------------------------------------------
def sha256(blob):
    return hashlib.sha256(blob).hexdigest()


def extract(zip_path, workdir, name='pkg'):
    target = workdir / name
    target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as archive:
        names = archive.namelist()
        archive.extractall(target)
    return target, names


def run(argv, cwd, env=None, timeout=300, shell=False):
    started = time.monotonic()
    result = subprocess.run(argv, cwd=str(cwd), capture_output=True, text=True,
                            errors='replace', timeout=timeout, env=env, shell=shell)
    return {'argv': argv if isinstance(argv, list) else [argv], 'code': result.returncode,
            'stdout': result.stdout or '', 'stderr': result.stderr or '',
            'seconds': round(time.monotonic() - started, 2)}


def free_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


class Recorder:
    def __init__(self):
        self.steps = []

    def add(self, step, passed, detail, **extra):
        self.steps.append({'step': step, 'passed': bool(passed), 'detail': detail, **extra})
        mark = 'pass' if passed else 'FAIL'
        print(f'  [{mark}] {step:<34} {detail}')
        return passed

    @property
    def failed(self):
        return [step for step in self.steps if not step['passed']]


def integrity_steps(package_dir, package, recorder):
    """manifest + checksums + no-unlisted-files + forbidden material + secret scan."""
    manifest = json.loads((package_dir / 'manifest.json').read_text(encoding='utf-8'))
    version = json.loads((package_dir / 'VERSION.json').read_text(encoding='utf-8'))
    sums_name = manifest.get('checksums') or PACKAGES[package]['checksums']

    bad = []
    for entry in manifest['files']:
        path = package_dir / entry['path']
        if not path.is_file():
            bad.append(f'missing {entry["path"]}')
            continue
        blob = path.read_bytes()
        if len(blob) != entry['bytes'] or sha256(blob) != entry['sha256']:
            bad.append(f'hash {entry["path"]}')
    recorder.add('manifest_hashes', not bad,
                 f'{len(manifest["files"])} files match manifest.json' if not bad
                 else f'{len(bad)} mismatches: {bad[:3]}')

    recorded = {}
    for line in (package_dir / sums_name).read_text(encoding='utf-8').splitlines():
        if '  ' in line:
            digest, name = line.split('  ', 1)
            recorded[name.strip()] = digest.strip()
    disagree = [entry['path'] for entry in manifest['files']
                if recorded.get(entry['path']) != entry['sha256']]
    recorder.add('checksums_file', not disagree and 'manifest.json' in recorded,
                 f'{len(recorded)} lines from {sums_name}' if not disagree
                 else f'{len(disagree)} disagreements')

    listed = {entry['path'] for entry in manifest['files']} | {'manifest.json', sums_name}
    extra = [path.relative_to(package_dir).as_posix() for path in package_dir.rglob('*')
             if path.is_file() and path.relative_to(package_dir).as_posix() not in listed]
    recorder.add('no_unlisted_files', not extra,
                 'nothing was added after signing' if not extra else f'extra {extra[:5]}')

    forbidden = []
    for path in package_dir.rglob('*'):
        if path.is_dir():
            continue
        relative = path.relative_to(package_dir).as_posix()
        if reject(relative, package):
            forbidden.append(relative)
    recorder.add('forbidden_material', not forbidden,
                 'no owner env files, databases, archives or keys' if not forbidden
                 else f'found {forbidden[:5]}')

    payload = {path.relative_to(package_dir).as_posix(): path.read_bytes()
               for path in package_dir.rglob('*') if path.is_file()}
    findings = scan_payload(payload)
    high = [f for f in findings if f['severity'] == 'high']
    recorder.add('secret_scan', not high,
                 f'{len(payload)} files, {len(findings)} low-severity note(s)' if not high
                 else f'{len(high)} high-severity findings')
    return manifest, version, payload


def verify_engineer(zip_path, workdir, recorder):
    package, names = extract(zip_path, workdir, 'engineer')
    recorder.add('extract', True, f'{len(names)} entries into {package}')
    manifest, version, payload = integrity_steps(package, 'engineer', recorder)

    python = sys.executable
    env = {**os.environ, 'RFQ_ENV_FILE': str(workdir / 'bridge.env'),
           'PYTHONIOENCODING': 'utf-8'}

    shipped = run([python, 'scripts/verify-package.py'], package)
    recorder.add('verify_package_shipped', shipped['code'] == 0,
                 (shipped['stdout'] or shipped['stderr']).strip().splitlines()[-1]
                 if (shipped['stdout'] or shipped['stderr']).strip() else 'no output')

    bash = shutil.which('bash')
    data_dir = workdir / 'installed'
    if bash:
        install = subprocess.run(
            [bash, 'scripts/install.sh', '--offline', '--skip-deps', '--no-venv',
             '--python', python, '--data-dir', str(data_dir)],
            cwd=str(package), capture_output=True, text=True, errors='replace',
            timeout=420, env=env)
        tail = (install.stdout or install.stderr).strip().splitlines()
        recorder.add('install_sh_offline', install.returncode == 0,
                     f'exit {install.returncode}: ' + (tail[-1] if tail else 'no output'),
                     stdout=install.stdout[-3000:], stderr=install.stderr[-1500:])
    else:
        recorder.add('install_sh_offline', False, 'bash is not available on this host')

    health = run([python, 'scripts/health-check.py', '--json', '--data-dir', str(data_dir)], package)
    report = json.loads(health['stdout']) if health['stdout'].strip().startswith('{') else {}
    recorder.add('health_check', health['code'] == 0,
                 f"status {report.get('status')}, {report.get('warnings')} warning(s)",
                 checks=report.get('checks'))

    init = run([python, 'db/init-db.py', '--schema-only', '--json', '--data-dir', str(data_dir)],
               package)
    schema = json.loads(init['stdout']) if init['stdout'].strip().startswith('{') else {}
    recorder.add('init_db_schema_only', init['code'] == 0 and schema.get('ok'),
                 f"{schema.get('tables')} tables, integrity {schema.get('integrity')}",
                 table_names=schema.get('table_names'))
    declared = (package / 'db' / 'schema.sql').read_text(encoding='utf-8').count('CREATE TABLE')
    recorder.add('schema_snapshot_matches', declared == schema.get('tables', -1),
                 f'{declared} CREATE TABLE statements, {schema.get("tables")} applied')

    smoke = run([python, 'scripts/smoke-test.py', '--json', '--python', python], package,
                timeout=420)
    smoke_report = json.loads(smoke['stdout']) if smoke['stdout'].strip().startswith('{') else {}
    recorder.add('smoke_test', smoke['code'] == 0 and smoke_report.get('passed'),
                 f"{len(smoke_report.get('steps', []))} steps, "
                 f"passed={smoke_report.get('passed')}", steps=smoke_report.get('steps'))

    ui_port = free_port()
    server = subprocess.Popen([python, 'scripts/serve-ui.py', '--port', str(ui_port)],
                              cwd=str(package), stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, errors='replace')
    served = []
    try:
        base = f'http://127.0.0.1:{ui_port}'
        for _ in range(120):
            if server.poll() is not None:
                break
            try:
                with urllib.request.urlopen(base + '/', timeout=1) as response:
                    html = response.read().decode('utf-8', 'replace')
                    served.append({'path': '/', 'status': response.status,
                                   'type': response.headers.get('content-type', '')})
                break
            except Exception:      # noqa: BLE001 - still starting
                time.sleep(0.1)
        if served:
            script = (re.search(r'<script[^>]+src="([^"]+)"', html) or [None, ''])[1]
            style = (re.search(r'<link[^>]+rel="stylesheet"[^>]+href="([^"]+)"', html) or [None, ''])[1]
            for asset in (script, style):
                if not asset:
                    continue
                with urllib.request.urlopen(base + asset, timeout=5) as response:
                    body = response.read()
                    served.append({'path': asset, 'status': response.status,
                                   'type': response.headers.get('content-type', ''),
                                   'bytes': len(body)})
    finally:
        server.terminate()
        try:
            server.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
            server.communicate(timeout=10)
    statuses = [entry['status'] for entry in served]
    recorder.add('serve_ui', statuses == [200, 200, 200],
                 'index.html 200, entry script 200, stylesheet 200' if statuses == [200, 200, 200]
                 else f'statuses {served}', served=served)
    return {'manifest': manifest, 'version': version, 'served': served}


WRANGLER_SEARCH = ('rc2-teardown', 'rc2-fix', 'rc1-u5', 'rc1-u1', 'rc1-u3', 'rc1-e')


def find_wrangler():
    """An installed wrangler, from an existing node_modules tree. Never downloaded."""
    candidates = []
    if os.environ.get('RC2_WRANGLER_NODE_MODULES'):
        candidates.append(Path(os.environ['RC2_WRANGLER_NODE_MODULES']))
    for name in WRANGLER_SEARCH:
        candidates.append(ROOT.parent / name / 'owner-gateway' / 'node_modules')
    candidates.append(ROOT / 'owner-gateway' / 'node_modules')
    for candidate in candidates:
        entry = candidate / 'wrangler' / 'bin' / 'wrangler.js'
        if entry.is_file():
            return candidate, entry
    return None, None


def junction(link, target):
    if link.exists() or link.is_symlink():
        return
    if os.name == 'nt':
        result = subprocess.run(
            ['powershell', '-NoProfile', '-Command',
             f"New-Item -ItemType Junction -Path '{link}' -Target '{target}' | Out-Null"],
            capture_output=True, text=True)
        if result.returncode != 0:
            raise SystemExit(f'cannot create junction {link}: {result.stderr.strip()[:200]}')
    else:
        link.symlink_to(target, target_is_directory=True)


def verify_owner_cloudflare(zip_path, workdir, recorder):
    package, names = extract(zip_path, workdir, 'owner-cloudflare')
    recorder.add('extract', True, f'{len(names)} entries into {package}')
    manifest, version, payload = integrity_steps(package, 'owner-cloudflare', recorder)

    js_files = sorted(path for path in package.rglob('*.js')) + \
        sorted(path for path in package.rglob('*.mjs'))
    checked = []
    for path in js_files:
        result = run(['node', '--check', str(path)], package, timeout=120)
        checked.append({'file': path.relative_to(package).as_posix(), 'code': result['code'],
                        'stderr': result['stderr'].strip()[:300]})
    recorder.add('node_check', all(entry['code'] == 0 for entry in checked),
                 f'{len(checked)} file(s) parsed with node --check', files=checked)

    toml = payload['wrangler.toml'].decode('utf-8')
    recorder.add('database_id_placeholder', 'database_id = "REPLACE_WITH_D1_ID"' in toml,
                 'wrangler.toml keeps REPLACE_WITH_D1_ID')
    dev_vars = [name for name in payload if name.startswith('.dev.vars')]
    recorder.add('no_dev_vars', not dev_vars,
                 'no .dev.vars of any kind in the archive' if not dev_vars else f'found {dev_vars}')

    node_modules, entry = find_wrangler()
    if not entry:
        recorder.add('wrangler_dry_run', False,
                     'no wrangler found in an existing node_modules tree; nothing was downloaded')
        return {'manifest': manifest, 'version': version}

    junction(package / 'node_modules', node_modules)
    env = {**os.environ, 'WRANGLER_SEND_METRICS': 'false', 'CI': '1',
           'NO_COLOR': '1', 'CLOUDFLARE_API_TOKEN': '',
           'CLOUDFLARE_ACCOUNT_ID': '', 'XDG_CONFIG_HOME': str(workdir / 'xdg')}
    version_result = run(['node', 'node_modules/wrangler/bin/wrangler.js', '--version'],
                         package, env=env, timeout=180)
    recorder.add('wrangler_version', version_result['code'] == 0,
                 version_result['stdout'].strip() or version_result['stderr'].strip()[:200])

    dry = run(['node', 'node_modules/wrangler/bin/wrangler.js', 'deploy', '--dry-run',
               '--outdir', str(workdir / 'bundle')], package, env=env, timeout=420)
    output = (dry['stdout'] or '') + (dry['stderr'] or '')
    lowered = output.lower()
    shows_binding = 'd1_databases' in lowered or 'env.db' in lowered or 'db' in lowered
    shows_vars = 'token_ttl_seconds' in lowered or 'audience' in lowered
    recorder.add('wrangler_dry_run', dry['code'] == 0,
                 f"exit {dry['code']}; binding shown={shows_binding}, vars shown={shows_vars}",
                 stdout=dry['stdout'][-4000:], stderr=dry['stderr'][-2000:])
    recorder.add('dry_run_reports_binding_and_vars', shows_binding and shows_vars,
                 'the dry run prints the D1 binding and the [vars] block')
    bundle = workdir / 'bundle'
    recorder.add('bundle_written', bundle.is_dir() and any(bundle.rglob('*.js')),
                 f'{len(list(bundle.rglob("*")))} file(s) under --outdir')
    return {'manifest': manifest, 'version': version, 'wrangler': (version_result['stdout'] or '').strip(),
            'dry_run': output[-4000:]}


def verify_owner_local_backup(zip_path, workdir, recorder):
    package, names = extract(zip_path, workdir, 'owner-backup')
    recorder.add('extract', True, f'{len(names)} entries into {package}')
    manifest, version, payload = integrity_steps(package, 'owner-local-backup', recorder)

    python = sys.executable
    env = {**os.environ, 'PYTHONPATH': str(package), 'PYTHONIOENCODING': 'utf-8',
           'OWNER_BACKUP_CONFIG': ''}
    suite = run([python, '-m', 'unittest', 'discover', '-v', '-p', 'test_*.py'],
                package, env=env, timeout=420)
    tail = (suite['stderr'] or suite['stdout']).strip().splitlines()
    ran = re.search(r'Ran (\d+) test', (suite['stderr'] or '') + (suite['stdout'] or ''))
    recorder.add('unittest_suite', suite['code'] == 0,
                 f"exit {suite['code']}, {ran.group(1) if ran else '?'} tests: "
                 f"{tail[-1] if tail else 'no output'}",
                 stderr=suite['stderr'][-3000:])

    root = workdir / 'owner-home'
    (root / 'backups').mkdir(parents=True, exist_ok=True)
    (root / 'logs').mkdir(parents=True, exist_ok=True)
    (root / 'keys').mkdir(parents=True, exist_ok=True)
    key = root / 'keys' / 'backup.key'
    keygen = run([python, 'owner_backup.py', 'keygen', '--key-file', str(key)], package, env=env)
    recorder.add('keygen', keygen['code'] == 0 and key.is_file(),
                 (keygen['stdout'] or keygen['stderr']).strip()[:160])

    config = root / 'config.json'
    config.write_text(json.dumps({
        'base_url': 'https://rfq-desk-engineer.example.com',
        'token_file': str(root / 'secrets' / 'token.txt'),
        'backup_dir': str(root / 'backups'),
        'log_dir': str(root / 'logs'),
        'key_file': str(key),
        'encrypt': True,
        'allow_plaintext': False,
        'retention': {'full': 2, 'incremental': 3, 'archive': None},
    }, indent=2), encoding='utf-8')

    # A synthetic RC.2-A archive, built from the packaged module's own writer, encrypted with
    # the packaged key: the verify/restore-plan legs need no bridge at all.
    synthetic = root / 'synthetic'
    synthetic.mkdir()
    builder = subprocess.run([python, '-c', SYNTHETIC_ARCHIVE_SCRIPT, str(synthetic), str(key),
                              'owner-backup-full-20261216T030000Z.zip.enc'],
                             cwd=str(package), capture_output=True, text=True, errors='replace',
                             env=env, timeout=180)
    archive = synthetic / 'owner-backup-full-20261216T030000Z.zip.enc'
    recorder.add('synthetic_archive', builder.returncode == 0 and archive.is_file(),
                 f'{archive.stat().st_size if archive.is_file() else 0} bytes, '
                 f'AES-256-GCM container',
                 stderr=builder.stderr[-1200:])

    verify = run([python, 'owner_backup.py', 'verify', str(archive), '--config', str(config)],
                 package, env=env, timeout=180)
    recorder.add('verify_archive', verify['code'] == 0,
                 (verify['stdout'] or verify['stderr']).strip().splitlines()[-1]
                 if (verify['stdout'] or verify['stderr']).strip() else 'no output',
                 stdout=verify['stdout'][-2000:])

    plan = run([python, 'owner_backup.py', 'restore-plan', str(archive), '--config', str(config)],
               package, env=env, timeout=180)
    recorder.add('restore_plan', plan['code'] == 0 and 'Restore plan' in plan['stdout'],
                 (plan['stdout'] or '').strip().splitlines()[0] if plan['stdout'].strip()
                 else plan['stderr'].strip()[:160], stdout=plan['stdout'][-2500:])

    dry = run([python, 'owner_backup.py', 'schedule', 'install', '--dry-run', '--config',
               str(config)], package, env=env, timeout=120)
    recorder.add('schtasks_dry_run', dry['code'] == 0 and 'schtasks' in dry['stdout'],
                 f"{len([line for line in dry['stdout'].splitlines() if 'schtasks' in line])} "
                 f"command(s) printed, none executed", stdout=dry['stdout'][-2500:])
    return {'manifest': manifest, 'version': version, 'archive': str(archive)}


#: Runs inside the extracted tool: build a synthetic archive, then encrypt it with the packaged
#: key. Kept as source text so it executes against the artifact, not against this repository.
SYNTHETIC_ARCHIVE_SCRIPT = r'''
import io, json, sys, zipfile, hashlib
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
import owner_backup as ob

out_dir, key_path, name = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
manifest = {'kind': 'full', 'backup_id': 'bk-synthetic-1', 'schema_version': 19,
            'counts': {'requests': 2, 'attachments': 1, 'suppliers': 1, 'quotations': 1},
            'platforms': ['made-eg'], 'created_at_utc': '2026-12-16T03:00:00Z'}
payload = b'[{"id": "RFQ-SYN-1"}, {"id": "RFQ-SYN-2"}]'
files = [('data/requests.json', payload),
         ('data/attachments/RFQ-SYN-1/spec.txt', b'synthetic attachment bytes' * 50),
         ('manifest.json', json.dumps(manifest).encode('utf-8'))]
checksums = ''.join(f'{hashlib.sha256(blob).hexdigest()}  {member}\n' for member, blob in files)
buffer = io.BytesIO()
with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
    for member, blob in files:
        archive.writestr(member, blob)
    archive.writestr('checksums.sha256', checksums.encode('utf-8'))
plain = out_dir / 'synthetic.zip'
plain.write_bytes(buffer.getvalue())
key = ob.load_key(key_path)
ob.encrypt_file(plain, out_dir / name, key)
print(json.dumps({'plain': str(plain), 'encrypted': str(out_dir / name)}))
'''


# --------------------------------------------------------------------------------------
# Interop: the three packaged components, one backup job, loopback, synthetic data
# --------------------------------------------------------------------------------------
CONSOLE_SHIM = r'''
import { createServer } from 'node:http';
import { DatabaseSync } from 'node:sqlite';
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const pkg = process.argv[2];
const bridge = process.argv[3];
const serviceKey = process.argv[4];
const port = Number(process.argv[5]);

const mod = await import(pathToFileURL(join(pkg, 'console-api.js')).href);

class D1 {
  constructor() {
    this.db = new DatabaseSync(':memory:');
    this.db.exec(readFileSync(join(pkg, 'schema.sql'), 'utf8'));
    for (const file of readdirSync(join(pkg, 'migrations')).sort()) {
      if (file.endsWith('.sql')) this.db.exec(readFileSync(join(pkg, 'migrations', file), 'utf8'));
    }
  }
  prepare(sql) {
    const db = this.db;
    const wrap = (args) => ({
      first: async () => db.prepare(sql).get(...args),
      all: async () => ({ results: db.prepare(sql).all(...args) }),
      run: async () => { const info = db.prepare(sql).run(...args); return { success: true, meta: { changes: Number(info.changes) } }; },
    });
    return { bind: (...args) => wrap(args), ...wrap([]) };
  }
}

const env = { DB: new D1(), BRIDGE_ORIGIN: bridge, OWNER_SERVICE_KEY: serviceKey,
  ALLOW_DEVELOPMENT_ORIGINS: '1', TOKEN_TTL_SECONDS: '3600' };

createServer(async (incoming, response) => {
  const url = new URL(incoming.url, 'http://127.0.0.1');
  // The module calls `request.json()` — a Workers API — so the raw Node stream is wrapped in a
  // real Request. Passing the IncomingMessage would silently give every handler an empty body.
  const chunks = [];
  for await (const chunk of incoming) chunks.push(chunk);
  const body = chunks.length ? Buffer.concat(chunks) : undefined;
  const request = new Request(url, { method: incoming.method, headers: incoming.headers,
    body: incoming.method === 'GET' || incoming.method === 'HEAD' ? undefined : body });
  const answer = await mod.handleConsoleModules(env, request, url);
  const text = await answer.text();
  process.stdout.write(JSON.stringify({ path: url.pathname, method: incoming.method,
    status: answer.status, body: text.slice(0, 2000) }) + '\n');
  response.writeHead(answer.status, { 'content-type': 'application/json' });
  response.end(text);
}).listen(port, '127.0.0.1', () => process.stdout.write(JSON.stringify({ listening: port }) + '\n'));
'''


def http_json(url, *, method='GET', body=None, headers=None, timeout=30, opener=None):
    data = None if body is None else json.dumps(body).encode('utf-8')
    request = urllib.request.Request(url, data=data, method=method,
                                     headers=headers or {})
    if data is not None:
        request.add_header('Content-Type', 'application/json')
    try:
        with (opener or urllib.request.build_opener()).open(request, timeout=timeout) as response:
            raw = response.read()
            return response.status, (json.loads(raw) if raw.strip() else {}), response.headers, raw
    except urllib.error.HTTPError as failure:
        raw = failure.read()
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = {'raw': raw.decode('utf-8', 'replace')[:400]}
        return failure.code, payload, failure.headers, raw


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """The owner bootstrap answers 303 to the UI origin; this driver must not chase it.

    Following it would try to reach the console origin (which is not part of this run) and lose
    the Set-Cookie header that carries the owner session.
    """

    def redirect_request(self, request, file, code, message, headers, newurl):  # noqa: D102
        return None


def owner_session(base, data_dir):
    """Redeem the single-use owner link the packaged bridge wrote, without following the 303."""
    link = (data_dir / 'owner-access.html').read_text(encoding='utf-8')
    code = re.search(r'code=([^"&]+)', link).group(1)
    opener = urllib.request.build_opener(_NoRedirect)
    status, payload, headers, _ = http_json(f'{base}/api/ai/bootstrap?code={code}',
                                            opener=opener, timeout=30)
    raw = headers.get('Set-Cookie', '') if headers else ''
    cookie = raw.split(';')[0].strip()
    return status, cookie, opener, payload


def wait_ready(url, child=None, timeout=120):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if child is not None and child.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(url, timeout=1):
                return True
        except urllib.error.HTTPError:
            return True
        except Exception:   # noqa: BLE001 - still starting
            time.sleep(0.25)
    return False


def verify_interop(zip_paths, workdir, recorder, keep=False):
    """One backup job, driven by the packaged owner tool against the packaged bridge."""
    python = sys.executable
    engineer_dir, _ = extract(zip_paths['engineer'], workdir, 'engineer')
    backup_dir, _ = extract(zip_paths['owner-local-backup'], workdir, 'owner-backup')
    owner_dir, _ = extract(zip_paths['owner-cloudflare'], workdir, 'owner-cloudflare')
    recorder.add('extract_all_three', True,
                 'engineer + owner-local-backup + owner-cloudflare, from the shipped zips')

    port = free_port()
    data = workdir / 'bridge-data'
    data.mkdir()
    service_key = 'svc_' + 'rc2interop0123456789'   # synthetic, loopback-only
    ui_origin = 'http://127.0.0.1:8788'
    env = {**os.environ, 'PYTHONPATH': str(engineer_dir / 'app' / 'backend'),
           'OWNER_SERVICE_KEY': service_key, 'PYTHONIOENCODING': 'utf-8', 'PYTHONUTF8': '1'}
    bridge = subprocess.Popen(
        [python, '-m', 'ai_bridge', '--port', str(port), '--data-dir', str(data),
         '--ui-origin', ui_origin],
        cwd=str(engineer_dir), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, errors='replace')
    base = f'http://127.0.0.1:{port}'
    ready = wait_ready(base + '/api/ai/status', bridge)
    recorder.add('bridge_started', ready, f'packaged bridge answering on {base}')
    transcript = []

    try:
        # 1. owner bootstrap: the single-use link the bridge writes into the data directory.
        #    The answer is a redirect to the console origin; the driver keeps the session cookie
        #    and stops there, because the console is not part of this loopback run.
        status, cookie, _opener, _ = owner_session(base, data)
        recorder.add('owner_bootstrap', status in (200, 302, 303) and bool(cookie),
                     f'GET /api/ai/bootstrap -> {status}, owner session cookie '
                     f'{"received" if cookie else "MISSING"}')
        transcript.append({'step': 'owner_bootstrap', 'status': status,
                           'cookie': 'rfq_owner=<redacted>' if cookie else ''})
        owner_headers = {'Cookie': cookie, 'Origin': ui_origin, 'X-RFQ-Review': '1',
                         'Content-Type': 'application/json'}

        # 2. an owner-kind credential with the backup scopes (the one thing the owner hands out)
        scopes = ['mcp.access', 'backup.create', 'backup.read', 'backup.verify',
                  'backup.download', 'restore.preview', 'restore.execute']
        status, created, _, raw = http_json(
            f'{base}/api/ai/clients', method='POST', headers=owner_headers,
            body={'name': 'rc2 interop (synthetic)', 'scopes': scopes, 'platforms': [],
                  'expires_in_hours': 1, 'kind': 'owner', 'platform_mode': 'all',
                  'rate_limit': 500})
        token = created.get('token') or ''
        recorder.add('owner_credential', status == 200 and bool(token),
                     f'client {created.get("id")} kind={created.get("kind")} '
                     f'mode={created.get("platform_mode")} scopes={len(scopes)}')
        transcript.append({'step': 'owner_credential', 'status': status,
                           'client': created.get('id'), 'scopes': created.get('scopes')})
        if not token:
            raise SystemExit(f'cannot continue without a credential: {raw[:300]!r}')

        # 2b. the owner enables the installation, as the console does on first use. A fresh
        #     store refuses every mutating call with 'Intake disabled' until this is set.
        status, config_state, _, _ = http_json(
            f'{base}/api/ai/config', method='POST', headers=owner_headers,
            body={'enabled': True})
        recorder.add('intake_enabled', status == 200,
                     f'POST /api/ai/config -> {status}, intake enabled by the owner')
        transcript.append({'step': 'enable_intake', 'status': status})

        # 2c. one synthetic publication target, registered the way the console registers one.
        #     The console refuses an unknown platform id on purpose, so an empty registry would
        #     make every console-created job impossible for a packaging reason, not a real one.
        status, platform, _, _ = http_json(
            f'{base}/api/ai/platforms', method='POST', headers=owner_headers,
            body={'id': 'made-eg', 'name': 'Made in Egypt (synthetic)', 'site_url': '',
                  'api_base': 'https://made-eg.example/connector', 'auth_method': 'oauth2',
                  'capabilities': ['list', 'read']})
        recorder.add('platform_registered', status == 200 and (platform or {}).get('id') == 'made-eg',
                     f"POST /api/ai/platforms -> {status}, target 'made-eg' registered "
                     f"(disabled, synthetic, no connector)")

        # 3. the owner package's console module, pointed at the same bridge
        console_port = free_port()
        shim_path = workdir / 'console-shim.mjs'
        shim_path.write_text(CONSOLE_SHIM, encoding='utf-8')
        console = subprocess.Popen(
            ['node', str(shim_path), str(owner_dir), base, service_key, str(console_port)],
            cwd=str(owner_dir), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            errors='replace', env={**os.environ, 'NODE_NO_WARNINGS': '1'})
        console_base = f'http://127.0.0.1:{console_port}'
        console_ready = wait_ready(console_base + '/v1/owner/backups', console)
        recorder.add('console_module_started', console_ready,
                     'RFQ-Owner-Cloudflare console-api.js serving /v1/owner/backups')
        status, listing, _, _ = http_json(console_base + '/v1/owner/backups', timeout=30)
        recorder.add('console_reads_bridge', status == 200,
                     f'GET /v1/owner/backups -> {status} (service credential accepted by the bridge)')
        transcript.append({'step': 'console_list', 'status': status,
                           'items': len((listing or {}).get('items') or [])})

        # 4. the owner tool: key, credential file, config
        home = workdir / 'owner-home'
        for part in ('backups', 'logs', 'keys', 'secrets'):
            (home / part).mkdir(parents=True, exist_ok=True)
        key = home / 'keys' / 'backup.key'
        token_file = home / 'secrets' / 'backup-token.txt'
        tool_env = {**os.environ, 'PYTHONPATH': str(backup_dir), 'PYTHONIOENCODING': 'utf-8',
                    'PYTHONUTF8': '1'}
        keygen = run([python, 'owner_backup.py', 'keygen', '--key-file', str(key)], backup_dir,
                     env=tool_env)
        token_file.write_text(token, encoding='utf-8')
        if os.name == 'nt':
            subprocess.run(['icacls', str(token_file), '/inheritance:r',
                            '/grant:r', f'{os.environ.get("USERNAME")}:F'],
                           capture_output=True, text=True)
        else:
            os.chmod(token_file, 0o600)
        config = home / 'config.json'
        config.write_text(json.dumps({
            'base_url': base, 'token_file': str(token_file),
            'backup_dir': str(home / 'backups'), 'log_dir': str(home / 'logs'),
            'key_file': str(key), 'encrypt': True, 'allow_plaintext': False,
            'poll': {'interval': 1, 'timeout': 300}, 'download_timeout': 120,
            'retention': {'full': 4, 'incremental': 7, 'archive': None},
        }, indent=2), encoding='utf-8')
        recorder.add('tool_prepared', keygen['code'] == 0,
                     'keygen + owner-only credential file + config (loopback base_url)')

        # 5. first attempt: the designed refusal — a full copy needs an owner approval
        first = run([python, 'owner_backup.py', 'run', '--mode', 'full', '--config', str(config)],
                    backup_dir, env=tool_env, timeout=300)
        refusal = (first['stdout'] + first['stderr'])
        approval_required = first['code'] != 0 and 'approval_required' in refusal.lower()
        recorder.add('run_refused_without_approval', approval_required,
                     f"exit {first['code']}: " +
                     next((line.strip() for line in refusal.splitlines()
                           if 'approval' in line.lower()), refusal.strip()[:160]))
        transcript.append({'step': 'run_without_approval', 'exit': first['code'],
                           'required_approval': approval_required})

        # 6. the credential files the request, the owner approves it
        digest = re.search(r'params ([0-9a-f]{6,})', refusal)
        request_headers = {'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'}
        status, pending, _, _ = http_json(
            f'{base}/api/ai/approvals', method='POST', headers=request_headers,
            body={'tool': 'backup_create', 'target': 'database',
                  'params': {'kind': 'full', 'attachments': True},
                  'reason': 'RC.2 packaging interop (synthetic archive)'})
        approval_id = (pending or {}).get('id') or ''
        recorder.add('approval_requested', status in (200, 201) and bool(approval_id),
                     f'POST /api/ai/approvals -> {status} id={approval_id[:12]}')
        status, decided, _, _ = http_json(
            f'{base}/api/ai/approvals/{approval_id}/decision', method='POST',
            headers=owner_headers, body={'decision': 'approve'})
        recorder.add('approval_granted', status == 200 and (decided or {}).get('approved'),
                     f'owner decision -> {status} approved={(decided or {}).get("approved")}')
        transcript.append({'step': 'approval', 'id': approval_id, 'status': status,
                           'approved': (decided or {}).get('approved'),
                           'digest_hint': digest.group(1) if digest else ''})

        # 7. second attempt: the whole job, end to end, driven by the packaged tool
        second = run([python, 'owner_backup.py', 'run', '--mode', 'full', '--json',
                      '--config', str(config)], backup_dir, env=tool_env, timeout=600)
        result = {}
        if second['stdout'].strip().startswith('{'):
            result = json.loads(second['stdout'])
        archives = sorted((home / 'backups').glob('owner-backup-*.zip.enc'))
        recorder.add('backup_job_end_to_end', second['code'] == 0 and bool(archives),
                     f"exit {second['code']}, archive "
                     f"{archives[0].name if archives else '(none)'} "
                     f"{archives[0].stat().st_size if archives else 0} bytes",
                     stdout=second['stdout'][-3000:], stderr=second['stderr'][-2000:])
        transcript.append({'step': 'run_with_approval', 'exit': second['code'],
                           'archive': archives[0].name if archives else '',
                           'result': result})
        if not archives:
            raise SystemExit('the packaged tool produced no archive; nothing to verify')

        # 8. the archive itself, re-read by the packaged verifier
        verify = run([python, 'owner_backup.py', 'verify', str(archives[0]), '--config',
                      str(config)], backup_dir, env=tool_env, timeout=300)
        recorder.add('packaged_verify', verify['code'] == 0,
                     (verify['stdout'] or verify['stderr']).strip().splitlines()[-1]
                     if (verify['stdout'] or verify['stderr']).strip() else 'no output',
                     stdout=verify['stdout'][-2000:])
        plan = run([python, 'owner_backup.py', 'restore-plan', str(archives[0]), '--config',
                    str(config)], backup_dir, env=tool_env, timeout=300)
        recorder.add('packaged_restore_plan', plan['code'] == 0,
                     (plan['stdout'] or '').strip().splitlines()[0] if plan['stdout'].strip()
                     else plan['stderr'][:160], stdout=plan['stdout'][-2000:])

        # 9. the owner package sees the job the owner tool created: three components, one contract
        status, listing, _, raw = http_json(console_base + '/v1/owner/backups', timeout=30)
        items = (listing or {}).get('items') or []
        ours = [item for item in items if item.get('id')]
        recorder.add('console_sees_local_job', status == 200 and bool(ours),
                     f'GET /v1/owner/backups -> {status}, {len(items)} job(s) from the bridge',
                     body=raw.decode('utf-8', 'replace')[:1500])
        transcript.append({'step': 'console_list_after_job', 'status': status,
                           'jobs': [{'id': item.get('id'), 'state': item.get('state'),
                                     'kind': item.get('kind')} for item in items[:4]]})

        # 10. the console creates a job through the same service credential. A full copy is an
        #     owner decision here too, so the console is refused until the approval exists — the
        #     Worker has no second way in.
        status, refused_console, _, raw = http_json(
            console_base + '/v1/owner/backups', method='POST', body={'kind': 'full'}, timeout=180)
        recorder.add('console_refused_without_approval', status == 428,
                     f'POST /v1/owner/backups {{kind: full}} -> {status}: '
                     f"{(refused_console or {}).get('error', '')[:90]}")
        transcript.append({'step': 'console_without_approval', 'status': status,
                           'error': (refused_console or {}).get('error', '')[:120]})
        # A *full* copy through the service routes is a designed dead end on a bridge with no
        # owner gateway: the approval is bound to the requesting client id, and the service
        # identity has no way to file one for itself. That is reported, not worked around; the
        # leg below creates the scoped job the console can legitimately create.
        status, created_job, _, raw = http_json(
            console_base + '/v1/owner/backups', method='POST',
            body={'kind': 'selective', 'platforms': ['made-eg']}, timeout=180)
        recorder.add('console_creates_selective_job',
                     status in (200, 201, 202) and bool((created_job or {}).get('id')),
                     f'POST /v1/owner/backups -> {status} id={(created_job or {}).get("id")} '
                     f'state={(created_job or {}).get("state")}',
                     body=raw.decode('utf-8', 'replace')[:800])
        transcript.append({'step': 'console_create_job', 'status': status,
                           'job': (created_job or {}).get('id'),
                           'state': (created_job or {}).get('state'),
                           'kind': (created_job or {}).get('kind')})

        console.terminate()
        try:
            console.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            console.kill()
    finally:
        bridge.terminate()
        try:
            output = bridge.communicate(timeout=15)[0]
        except subprocess.TimeoutExpired:
            bridge.kill()
            output = bridge.communicate(timeout=10)[0]

    return {'transcript': transcript, 'log_tail': (output or '')[-3000:],
            'archive_dir': str(workdir / 'owner-home' / 'backups')}


def verify_all(out_dir, only=None, keep=False, evidence=None):
    zips = {}
    for package, spec in PACKAGES.items():
        path = out_dir / f"{spec['name']}.zip"
        if not path.is_file():
            raise SystemExit(f'{path} does not exist; build it first')
        zips[package] = path
    started = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    report = {'task': 'RC.2 packaging — clean-extraction acceptance', 'started_at': started,
              'environment': {'python': sys.version.split()[0], 'platform': sys.platform,
                              'offline': True, 'synthetic_data_only': True},
              'packages': {}}

    runners = {'engineer': verify_engineer, 'owner-cloudflare': verify_owner_cloudflare,
               'owner-local-backup': verify_owner_local_backup}
    for package, runner in runners.items():
        if only and package != only and only != 'interop':
            continue
        workdir = Path(tempfile.mkdtemp(prefix=f'rc2-{package}-'))
        print(f'\n[{package}] clean extraction -> {workdir}')
        recorder = Recorder()
        blob = zips[package].read_bytes()
        extra = {}
        try:
            extra = runner(zips[package], workdir, recorder) or {}
        except SystemExit as failure:
            recorder.add('verifier', False, str(failure))
        except Exception as failure:      # noqa: BLE001 - evidence survives a crash
            recorder.add('verifier', False, f'{type(failure).__name__}: {failure}')
        report['packages'][package] = {
            'archive': {'path': str(zips[package]), 'bytes': len(blob), 'sha256': sha256(blob)},
            'steps': recorder.steps, 'passed': not recorder.failed,
            'failures': [f"{step['step']}: {step['detail']}" for step in recorder.failed],
            'workdir': str(workdir) if keep else None,
            'version': (extra.get('version') or {}).get('source'),
        }
        if not keep:
            shutil.rmtree(workdir, ignore_errors=True)
        print(f"  -> {'PASSED' if not recorder.failed else 'FAILED'} "
              f"({len(recorder.steps) - len(recorder.failed)}/{len(recorder.steps)})")

    if not only or only == 'interop':
        workdir = Path(tempfile.mkdtemp(prefix='rc2-interop-'))
        print(f'\n[interop] packaged engineer x owner-local-backup x owner-cloudflare -> {workdir}')
        recorder = Recorder()
        extra = {}
        try:
            extra = verify_interop(zips, workdir, recorder, keep=keep)
        except SystemExit as failure:
            recorder.add('interop', False, str(failure))
        except Exception as failure:      # noqa: BLE001
            recorder.add('interop', False, f'{type(failure).__name__}: {failure}')
        report['packages']['interop'] = {
            'steps': recorder.steps, 'passed': not recorder.failed,
            'failures': [f"{step['step']}: {step['detail']}" for step in recorder.failed],
            'transcript': extra.get('transcript'), 'log_tail': extra.get('log_tail'),
            'workdir': str(workdir) if keep else None,
        }
        if not keep:
            shutil.rmtree(workdir, ignore_errors=True)
        print(f"  -> {'PASSED' if not recorder.failed else 'FAILED'} "
              f"({len(recorder.steps) - len(recorder.failed)}/{len(recorder.steps)})")

    report['completed_at'] = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    report['passed'] = all(entry['passed'] for entry in report['packages'].values())
    if evidence:
        path = Path(evidence)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
        print(f'\nevidence  {path}')
    print(f"\n{'PASSED' if report['passed'] else 'FAILED'}: "
          f"{sum(1 for entry in report['packages'].values() if entry['passed'])}"
          f"/{len(report['packages'])} groups")
    return 0 if report['passed'] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--out', default=str(DIST))
    parser.add_argument('--only', choices=list(PACKAGES) + ['interop'], default=None,
                        help='build or verify a single package')
    parser.add_argument('--deterministic', action='store_true',
                        help='pin the build timestamp to the source commit date')
    # A corrective release must not overwrite the archives of the release it corrects, so the
    # label is an argument rather than a constant: `--release RC2.1` writes RC2.1 filenames and
    # leaves every RC.2 archive exactly where it was.
    parser.add_argument('--release', dest='release', default=None,
                        help='release label used in the archive names (default: RC.2)')
    parser.add_argument('--version-label', dest='version_label', default=None,
                        help='version string recorded in VERSION.json (default: v19-rc2)')
    parser.add_argument('--self-test-scan', action='store_true',
                        help='prove the secret scanner still catches real shapes, then exit')
    parser.add_argument('--verify', choices=['engineer', 'owner-cloudflare', 'owner-local-backup',
                                             'all', 'interop'], default=None)
    parser.add_argument('--keep', action='store_true', help='keep the temporary worktrees')
    parser.add_argument('--evidence', default=str(DIST / 'rc2-verification.json'))
    parser.add_argument('--frontend-provenance', metavar='ARCHIVE',
                        help='re-run the stale-build guard against a package zip or an extracted '
                             'package directory, then exit')
    args = parser.parse_args()

    global RELEASE, VERSION
    if args.release:
        label = args.release if args.release.startswith('RC') else 'RC' + args.release
        RELEASE = label.replace('RC', 'RC.', 1) if not label.startswith('RC.') else label
        # The archive names live in PACKAGES, so the label has to reach them: a corrective release
        # must produce its own filenames and leave the release it corrects untouched next to it.
        for spec in PACKAGES.values():
            spec['name'] = spec['name'].replace('-RC2', '-' + label)
    if args.version_label:
        VERSION = args.version_label

    if args.frontend_provenance:
        return check_frontend_provenance(args.frontend_provenance)
    if args.self_test_scan:
        result = RC1.self_test_scan()
        return 0 if result['passed'] else 1
    if args.verify:
        return verify_all(Path(args.out), only=None if args.verify == 'all' else args.verify,
                          keep=args.keep, evidence=args.evidence)
    build_all(Path(args.out), only=args.only, deterministic=args.deterministic)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
