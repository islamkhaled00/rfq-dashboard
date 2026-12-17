"""Build the RC.1 engineer package: a self-contained, sanitized, installable candidate.

Two independent halves exist and this package is only one of them: the engineer-hosted
application (the Python bridge in ``ai_bridge/`` plus the built frontend) and the
owner-controlled Cloudflare Worker + D1 gateway (``owner-gateway/``). The engineer never
receives ``OWNER_TOKEN``, ``SIGNING_KEY`` or any owner credential; only the service
credential the bridge itself uses is handed over separately by the owner.

The registry and the OpenAPI surface are generated from ``ai_bridge/server.py`` (never
hand-copied), so a packaged tool list can never claim a tool the bridge does not register.
The SQLite schema is dumped from a live application instance for the same reason.

    python tools/build-engineer-package.py [--out dist] [--version v19-rc1]
    python tools/build-engineer-package.py --self-test-scan

The build fails (non-zero exit) on:

* a registry/source mismatch,
* any payload that trips a high-severity secret rule (owner tokens, signing keys, cloud
  provider keys, JWTs, private-key blocks, long random hex assigned to a secret name),
* a forbidden path (``.dev.vars``, ``wrangler.toml``, databases, archives, private data).

Every archive carries ``manifest.json``, ``SHA256SUMS-engineer.txt`` and ``VERSION.json``
with the source commit SHA, per-file sizes and per-file hashes.

Decision 4 (RC.1): the archive ships a **real built frontend** at ``app/frontend/dist``. The
build refuses to produce an archive when that tree is absent, has no ``index.html``, is too
small to be a real build, or references an asset that is not inside it — a truncated copy
must fail loudly at packaging time, not at install time. The runner is
``node tools/verify-built-dist.mjs``, which serves the packaged tree and crawls its asset
graph offline.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENGINEER = ROOT / 'engineer'
RELEASE = 'RC.1'
VERSION = 'v19'
PACKAGE_NAME = 'RFQ-Desk-Engineer-RC1'

# --------------------------------------------------------------------------------------
# Forbidden material
# --------------------------------------------------------------------------------------
# Exact basenames that must never enter an engineer archive, whatever the source tree holds.
FORBIDDEN_BASENAMES = {
    '.dev.vars', '.env', '.env.local', '.env.production', 'wrangler.toml', 'wrangler.jsonc',
    'owner-access.html', 'python-path.txt', 'id_rsa', 'id_ed25519', 'secrets.json',
    'credentials.json', 'service-account.json', 'pnpm-debug.log', 'npm-debug.log',
    'SHA256SUMS-release.txt',
}
FORBIDDEN_SUFFIXES = {
    '.db', '.sqlite', '.sqlite3', '.zip', '.7z', '.rar', '.tar', '.gz', '.pem', '.key',
    '.p12', '.pfx', '.jks', '.keystore', '.pyc', '.log', '.docx', '.xlsx', '.pdf',
}
FORBIDDEN_DIR_PARTS = {'__pycache__', '.git', 'node_modules', '.wrangler', '.venv', 'venv',
                       '.pytest_cache', 'qa', 'private', '.hermes'}

# Legacy substring tripwire, kept because it caught real mistakes before the rule engine.
# These are *values*, not names: a file called owner-access.html is refused by the path
# deny-list, while source code that mentions the filename is not a leak.
FORBIDDEN_SUBSTRINGS = (
    'OWNER_TOKEN=own_', 'BEGIN RSA PRIVATE KEY', 'BEGIN OPENSSH PRIVATE KEY',
    'BEGIN EC PRIVATE KEY', 'x-service-key: 6', 'Bearer eyJ',
)

# --------------------------------------------------------------------------------------
# Secret scanning
# --------------------------------------------------------------------------------------
# A value that is obviously a placeholder is not a secret. This is the only reason a
# template may contain `SECRET=<something>` at all.
PLACEHOLDER = re.compile(
    r'(?i)^(?:'
    r'<[^>]{0,120}>'                      # <path>, <owner-issued-service-credential>
    r'|\$\{?[A-Za-z_][A-Za-z0-9_]*\}?'    # ${VAR}, $VAR
    r'|replace[-_ ]with.*|replace[-_ ]me|replace[_-].*|change[-_ ]?me|change[-_].*'
    r'|example.*|sample.*|placeholder.*|dummy.*|fake.*|mock.*|test[-_]only.*'
    r'|your[-_ ].*|todo.*|tbd|n/?a|none|null|empty|unset|not[-_]set'
    r'|x{4,}|\*{3,}|-{3,}|\.{3,}'
    r')$'
)


@dataclass(frozen=True)
class Rule:
    """One secret rule: a regex plus where it applies and how bad it is."""

    name: str
    pattern: re.Pattern
    severity: str = 'high'          # 'high' fails the build, 'low' is recorded only
    text_only: bool = True          # skip files that are not utf-8 decodable
    skip_categories: tuple[str, ...] = ()


RULES = (
    # --- explicit environment assignments -------------------------------------------
    # Only for configuration-shaped text. In source code `foo={handler}` and
    # `storageKey=THEME` are assignments too, and neither is a credential.
    Rule('env_secret_value', re.compile(
        r'(?im)^[ \t]*(?:export[ \t]+|ENV[ \t]+|ARG[ \t]+)?'
        r'(?P<var>[A-Z][A-Z0-9_]*'
        r'(?:TOKEN|KEY|SECRET|PASSWORD|PASSWD|CREDENTIAL|CREDENTIALS|SALT|JWT)[A-Z0-9_]*)'
        r'[ \t]*[=:][ \t]*["\']?(?P<value>[A-Za-z0-9_+\-/.:@]{12,})'),
        skip_categories=('source', 'minified', 'lockfile', 'digests')),
    # --- provider credential shapes -------------------------------------------------
    Rule('openai_key', re.compile(r'\bsk-(?:proj-)?[A-Za-z0-9_-]{16,}')),
    Rule('anthropic_key', re.compile(r'\bsk-ant-[A-Za-z0-9_-]{16,}')),
    Rule('github_token', re.compile(
        r'\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}')),
    Rule('aws_access_key', re.compile(r'\b(?:AKIA|ASIA)[0-9A-Z]{16}\b')),
    Rule('slack_token', re.compile(r'\bxox[abopsr]-[A-Za-z0-9-]{10,}')),
    Rule('stripe_key', re.compile(r'\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{10,}')),
    Rule('jwt', re.compile(r'\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}')),
    Rule('private_key_block', re.compile(
        r'-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY-----')),
    Rule('bearer_literal', re.compile(
        r'(?i)authorization["\']?\s*[:=]\s*["\']?bearer\s+(?!<|\$|your|replace|example|xxx)'
        r'[A-Za-z0-9._~+/=-]{24,}')),
    # --- owner material that must never be handed over ------------------------------
    Rule('owner_token_literal', re.compile(r'\bown_[0-9a-f]{12,}\b')),
    Rule('signing_key_assignment', re.compile(
        r'(?im)^[ \t]*(?:export[ \t]+)?SIGNING_KEY[ \t]*=[ \t]*["\']?(?P<value>[^\s"\'#;]+)')),
    # --- long random material -------------------------------------------------------
    # 48+ hex characters is longer than a git object id and matches a raw key. Digest
    # files and lockfiles are excluded by category because a SHA-256 there is expected.
    Rule('long_hex_secret', re.compile(r'(?<![0-9a-f])[0-9a-f]{48,}(?![0-9a-f])'), severity='high',
         skip_categories=('digests', 'lockfile')),
    Rule('long_base64_blob', re.compile(r'(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{80,}={0,2}'),
         severity='low', skip_categories=('digests', 'lockfile', 'source', 'minified')),
)

DIGEST_FILENAMES = {'manifest.json', 'SHA256SUMS-engineer.txt', 'VERSION.json'}
MINIFIED_MARKER = re.compile(r'\n\s*(?:var|let|const|function|\(function)\s')
# A long hex string on a line that names it as a digest is a checksum, not a secret.
DIGEST_CONTEXT = re.compile(r'(?i)sha[-_]?(?:1|224|256|384|512)|integrity|digest|checksum|\bhash\b')


def category_of(path, text):
    """Coarse file category, used only to suppress expected false positives."""
    if path in DIGEST_FILENAMES or path.startswith('generated/') and path.endswith('.json'):
        return 'digests'
    if path.endswith(('.lock', 'pnpm-lock.yaml', 'package-lock.json')):
        return 'lockfile'
    if path.endswith(('.min.js', '.map')) or (text and MINIFIED_MARKER.search(text[:4000])):
        return 'minified'
    if path.endswith(('.py', '.ts', '.tsx', '.js', '.jsx', '.mjs', '.cjs')):
        return 'source'
    return 'text'


def mask(value):
    value = value.strip()
    if len(value) <= 8:
        return f'<{len(value)} chars>'
    return f'{value[:4]}…{value[-2:]} ({len(value)} chars)'


def scan_text(path, text):
    """All findings for one decoded file. Never returns secret material itself."""
    category = category_of(path, text)
    findings = []
    for rule in RULES:
        if category in rule.skip_categories:
            continue
        for match in rule.pattern.finditer(text):
            if rule.name == 'env_secret_value':
                var, value = match.group('var'), match.group('value')
                if PLACEHOLDER.match(value.strip()):
                    continue
                # A secret-shaped name with a short, wordy value is a code constant, not a key.
                if len(value) < 12:
                    continue
                findings.append({'rule': rule.name, 'severity': rule.severity, 'path': path,
                                 'line': text.count('\n', 0, match.start()) + 1,
                                 'value': f'{var}={mask(value)}'})
            elif rule.name == 'signing_key_assignment':
                value = match.group('value')
                if PLACEHOLDER.match(value.strip()) or len(value.strip()) < 12:
                    continue
                findings.append({'rule': rule.name, 'severity': rule.severity, 'path': path,
                                 'line': text.count('\n', 0, match.start()) + 1,
                                 'value': f'SIGNING_KEY={mask(value)}'})
            else:
                start = text.rfind('\n', 0, match.start()) + 1
                end = text.find('\n', match.end())
                line_text = text[start:end if end != -1 else len(text)]
                severity = rule.severity
                if rule.name == 'long_hex_secret' and DIGEST_CONTEXT.search(line_text):
                    severity = 'low'      # a checksum that names itself a checksum
                findings.append({'rule': rule.name, 'severity': severity, 'path': path,
                                 'line': text.count('\n', 0, match.start()) + 1,
                                 'value': mask(match.group(0))})
    return findings


def scan_payload(payload, forbidden_substrings=FORBIDDEN_SUBSTRINGS):
    """Secret findings plus the legacy substring tripwire for every packaged file.

    One exemption, and only one: a line that *declares* the marker set is a guard, not a
    credential. The bridge's own scrubber names the markers it strips
    (``ai_bridge/backup.py``: ``SECRET_MARKERS = (...)``), and the repository's production-safety
    test already exempts exactly those lines from the same scan. Every other line, in every
    packaged file, is still scanned byte for byte.
    """
    findings = []
    for path in sorted(payload):
        blob = payload[path]
        try:
            text = blob.decode('utf-8')
        except UnicodeDecodeError:
            continue    # binary assets carry no assignable secret
        lowered = text.lower()
        # Split on '\n' only, so the index matches the line number computed from the offset.
        lines = lowered.split('\n')
        for needle in forbidden_substrings:
            needle_low = needle.lower()
            start = lowered.find(needle_low)
            while start != -1:
                line_no = lowered.count('\n', 0, start) + 1
                if not lines[line_no - 1].lstrip().startswith('secret_markers'):
                    findings.append({'rule': 'forbidden_substring', 'severity': 'high',
                                     'path': path, 'line': line_no, 'value': needle})
                    break
                start = lowered.find(needle_low, start + len(needle_low))
        findings.extend(scan_text(path, text))
    return findings


def self_test_scan(quiet=False):
    """Prove the scanner catches real shapes and leaves placeholders alone."""
    positives = {
        'env/bridge.env': 'OWNER_TOKEN=own_9f2c41ab77e0d3c5\n',
        'env/bridge.env#2': 'SIGNING_KEY=6b1f0c9d2e4a7f35a8c0\n',
        'docs/a.md': 'key sk-proj-AbCdEf0123456789XyZaBcDe\n',
        'docs/b.md': 'token ghp_0123456789abcdefghijABCDEFGHIJ\n',
        'docs/c.md': 'aws AKIAIOSFODNN7EXAMPLE\n',
        'docs/d.md': '-----BEGIN OPENSSH PRIVATE KEY-----\n',
        'docs/e.md': 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVPmB92K27uhbUJU1p1r_wW1g\n',
        'docs/f.md': 'SERVICE_KEY=' + 'a3f5' * 14 + '\n',
        'docs/g.md': 'Authorization: Bearer 8f3ac1d9e0b7442c9a1f6d3c5e7b9a2d\n',
    }
    negatives = {
        'env/bridge.env.example': ('OWNER_GATEWAY_VERIFY_SECRET=<owner-issued-service-credential>\n'
                                   'PLATFORM_API_TOKEN=replace-with-the-credential-the-owner-issued\n'
                                   'SIGNING_KEY=replace-with-a-placeholder\n'
                                   'OWNER_TOKEN=\n'),
        'docs/ok.md': 'Set `OWNER_GATEWAY_VERIFY_SECRET` to the value the owner hands over.\n',
        'generated/manifest-line.txt': 'sha256 ' + 'ab' * 32 + '\n',
    }
    failures = []
    for path, text in positives.items():
        real = path.split('#')[0]
        found = scan_text(real, text)
        if not any(f['severity'] == 'high' for f in found):
            failures.append(f'missed: {real} -> {text.strip()[:40]}')
    for path, text in negatives.items():
        found = [f for f in scan_text(path, text) if f['severity'] == 'high']
        if found:
            failures.append(f'false positive: {path} -> {found[0]["rule"]}')
    # A digest file must not trip the long-hex rule.
    if [f for f in scan_text('manifest.json', '{"sha256": "' + 'ab' * 32 + '"}')
            if f['severity'] == 'high']:
        failures.append('false positive: manifest digest treated as a secret')
    result = {'passed': not failures, 'positives': len(positives), 'negatives': len(negatives),
              'failures': failures}
    if not quiet:
        print(json.dumps(result, indent=1))
    return result


# --------------------------------------------------------------------------------------
# Generated artifacts
# --------------------------------------------------------------------------------------
def tool_registry():
    """Tool name -> docstring, read with ast so the docs cannot drift from the code."""
    source = (ROOT / 'ai_bridge' / 'server.py').read_text(encoding='utf-8')
    tree = ast.parse(source)
    tools = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        decorated = False
        for decorator in node.decorator_list:
            target = decorator.func if isinstance(decorator, ast.Call) else decorator
            if isinstance(target, ast.Name) and target.id == 'tool':
                decorated = True
        if decorated:
            tools[node.name] = (ast.get_docstring(node) or '').strip()
    return tools


def bridge_metadata():
    sys.path.insert(0, str(ROOT))
    from ai_bridge.server import TOOLS, TOOL_SCOPES  # noqa: PLC0415 - deliberately late
    from ai_bridge.gateway import KINDS, SCOPES  # noqa: PLC0415
    from ai_bridge.platforms import CAPABILITIES  # noqa: PLC0415
    from ai_bridge.connectors import Connectors  # noqa: PLC0415
    return TOOLS, TOOL_SCOPES, SCOPES, KINDS, CAPABILITIES, Connectors.OPS


def openapi_document(tool_names, scopes, commit):
    paths = {
        '/mcp': {'post': {'summary': 'MCP streamable HTTP transport (bearer token, mcp.access scope)',
                          'security': [{'bearerAuth': []}], 'responses': {'200': {'description': 'MCP message'}}}},
        '/api/ai/status': {'get': {'summary': 'Bridge status (unauthenticated; loopback only)'}},
        '/api/ai/controls': {'get': {'summary': 'Owner control keys'}, 'post': {'summary': 'Set one control key'}},
        '/api/ai/clients': {'get': {'summary': 'List clients and scopes'}, 'post': {'summary': 'Create a client'}},
        '/api/ai/openapi': {'get': {'summary': 'This document plus x-mcp-tools and x-scopes'}},
        '/api/ai/audit': {'get': {'summary': 'Audit trail'}},
        '/api/ai/recovery': {'post': {'summary': 'Create a single-use recovery code'}},
        '/api/ai/emails': {'get': {'summary': 'Email states'}, 'post': {'summary': 'Create a draft'}},
        '/api/ai/dispatches': {'post': {'summary': 'Record a supplier dispatch'}},
    }
    return {
        'openapi': '3.1.0',
        'info': {'title': 'RFQ Desk owner bridge', 'version': VERSION,
                 'description': 'Owner bridge API surface and MCP tool registry. Control plane '
                                '(credentials, scopes, kill switch) lives in the owner gateway. '
                                f'Packaged from {commit}.'},
        'servers': [{'url': 'http://127.0.0.1:8791', 'description': 'local bridge (engineer-hosted)'}],
        'components': {'securitySchemes': {'bearerAuth': {'type': 'http', 'scheme': 'bearer'}}},
        'security': [{'bearerAuth': []}],
        'paths': paths,
        'x-mcp-tools': list(tool_names),
        'x-scopes': list(scopes),
    }


def registry_markdown(names, registry, tool_scopes):
    lines = ['# MCP tool registry (generated)', '',
             f'{len(names)} tools, each bound to exactly one scope. Generated from the source; do not edit.', '',
             '| Tool | Scope | Description |', '|---|---|---|']
    for name in names:
        description = ' '.join(registry[name].split())
        lines.append(f"| `{name}` | `{tool_scopes.get(name, '')}` | {description} |")
    return '\n'.join(lines) + '\n'


def bridge_schema(commit):
    """Dump the schema a real application instance creates, so db/schema.sql cannot drift.

    The bridge materialises its own tables at startup (CREATE TABLE IF NOT EXISTS). This
    snapshot exists for offline inspection and for `db/init-db.py --schema-only`, which
    needs no third-party imports.
    """
    from ai_bridge.server import create_app  # noqa: PLC0415 - deliberately late

    with tempfile.TemporaryDirectory(prefix='rfq-schema-') as tmp:
        create_app(Path(tmp), 8798, 'http://127.0.0.1:8788')
        source = Path(tmp) / 'rfq.sqlite3'
        db = sqlite3.connect(source)
        try:
            rows = db.execute(
                "select type, name, sql from sqlite_master "
                "where sql is not null and name not like 'sqlite_%' "
                "order by case type when 'table' then 0 else 1 end, name").fetchall()
        finally:
            # Windows keeps the file locked while a connection object is alive; close it
            # before the temporary directory is removed.
            db.close()
    tables = [row for row in rows if row[0] == 'table']
    indexes = [row for row in rows if row[0] == 'index']
    header = [
        '-- RFQ Desk bridge schema — generated, do not edit.',
        f'-- Source commit: {commit}',
        f'-- {len(tables)} tables, {len(indexes)} indexes, dumped from a live application instance.',
        '-- The bridge creates this schema itself on first start; this file is for offline',
        '-- initialisation (db/init-db.py --schema-only) and for inspection.',
        '-- This is NOT the owner gateway schema: owner-gateway/schema.sql and its migrations',
        '-- stay with the owner and are deliberately not part of this package.',
        '',
    ]
    body = []
    for statement in (row[2].strip() for row in tables):
        body.append(statement.rstrip(';') + ';')
        body.append('')
    for statement in (row[2].strip() for row in indexes):
        body.append(statement.rstrip(';') + ';')
    return '\n'.join(header + body).rstrip() + '\n', len(tables), len(indexes)


def dependency_inventory(requirements_text, frontend_root):
    pins = []
    for line in requirements_text.splitlines():
        line = line.split('#')[0].strip()
        if line:
            pins.append(line)
    package = json.loads((frontend_root / 'package.json').read_text(encoding='utf-8'))
    lock = frontend_root / 'pnpm-lock.yaml'
    integrity = lock.read_text(encoding='utf-8').count('integrity:') if lock.is_file() else 0
    return {
        'python': {
            'manifest': 'app/requirements.txt',
            'pins': pins,
            'install': 'python3 -m venv .venv && .venv/bin/pip install -r app/requirements.txt',
            'note': 'Versions are pinned deliberately: a missing writer or storage dependency '
                    'must fail loudly, never silently.',
        },
        'node': {
            'manifest': 'app/frontend/package.json',
            'lockfile': 'app/frontend/pnpm-lock.yaml',
            'package_manager': package.get('packageManager', ''),
            'dependencies': len(package.get('dependencies', {})),
            'dev_dependencies': len(package.get('devDependencies', {})),
            'locked_packages_with_integrity': integrity,
            'node_engine': '>=20 (this build was produced with node 24)',
            'install': 'cd app/frontend && pnpm install --frozen-lockfile',
        },
    }


# --------------------------------------------------------------------------------------
# Source collection
# --------------------------------------------------------------------------------------
BACKEND_SKIP = {'check_backend.py'}
FRONTEND_ROOT_FILES = (
    'index.html', 'package.json', 'pnpm-lock.yaml', 'pnpm-workspace.yaml', 'tsconfig.json',
    'tsconfig.app.json', 'tsconfig.node.json', 'vite.config.ts', 'components.json',
    'eslint.config.js', 'knip.config.ts', '.prettierrc', '.prettierignore',
    'vitest.rfq.config.ts',
)
EXTRA_FILES = {
    # Existing review artefacts that travel with the handoff.
    ROOT / 'docs' / 'security' / 'PRODUCTION_PROXY.md': 'docs/PRODUCTION_PROXY.md',
    ROOT / 'docs' / 'security' / 'SSRF_RESIDUAL_RISK.md': 'docs/SSRF_RESIDUAL_RISK.md',
    ROOT / 'SECURITY_TEST_REPORT.md': 'docs/SECURITY_TEST_REPORT.md',
    ROOT / 'PRODUCTION_READINESS_CHECKLIST.md': 'docs/PRODUCTION_READINESS_CHECKLIST.md',
}
EXTRA_DIRS = {
    ROOT / 'connector_sdk': 'connector_sdk',
}

# --------------------------------------------------------------------------------------
# Built frontend (decision 4)
# --------------------------------------------------------------------------------------
# ``vite build`` writes ROOT/dist; a packaged tree, once unpacked as the project, writes
# app/frontend/dist. Either location is accepted, the archive path is always the latter.
FRONTEND_DIST_PREFIX = 'app/frontend/dist'
FRONTEND_DIST_CANDIDATES = (ROOT / 'dist', ROOT / 'app' / 'frontend' / 'dist')
# A real build of this application is ~5.7 MB / 106 files. These floors are deliberately far
# below that: they exist to catch an empty or half-written tree, not to pin today's size.
MIN_DIST_BYTES = 250_000
MIN_DIST_JS_FILES = 8
MIN_ASSET_BYTES = 64


def frontend_dist_source():
    """The build output this archive ships, or a loud failure explaining how to make one."""
    for candidate in FRONTEND_DIST_CANDIDATES:
        if (candidate / 'index.html').is_file():
            return candidate
    searched = ', '.join(str(path) for path in FRONTEND_DIST_CANDIDATES)
    raise SystemExit(
        'refusing to build: no built frontend found (looked for index.html in '
        f'{searched}).\n'
        'The RC.1 package must ship a real dist/, not source only. Build it offline from the\n'
        'committed lockfile first:\n'
        '  cd app/frontend && ./node_modules/.bin/tsc -b && ./node_modules/.bin/vite build\n'
        '  node tools/verify-built-dist.mjs --browser        # proves the shell renders')


def frontend_dist_skip(relative):
    """True when a file inside the frontend tree is this builder's own output.

    `--out dist` is the documented invocation and `dist/` is also where vite writes, so a
    previous archive sits inside the frontend tree on every rebuild — whichever directory the
    new archive is written to. Its name is the one thing this builder itself creates, so it
    is excluded by pattern; any other archive still trips the deny-list.
    """
    # Any release archive is never frontend payload: RC.2 packages live beside the build output,
    # and a sibling package must never be swept into this one.
    return relative.upper().startswith('RFQ-') and relative.lower().endswith('.zip')


def _reject(path: str):
    """Return why a path must not be packaged, or None."""
    pure = path.split('/')
    if any(part in FORBIDDEN_DIR_PARTS for part in pure[:-1]):
        return f'forbidden directory in {path}'
    name = pure[-1]
    if name in FORBIDDEN_BASENAMES:
        return f'forbidden filename {name}'
    if any(name.lower().endswith(suffix) for suffix in FORBIDDEN_SUFFIXES):
        return f'forbidden extension in {path}'
    if name.startswith('.env') and name != '.env.example':
        return f'environment file {path} must never be packaged'
    return None


CACHE_DIR_PARTS = {'__pycache__', '.pytest_cache'}


def add_tree(files, source, prefix='', include=None):
    source = Path(source)
    if source.is_file():
        target = f'{prefix}/{source.name}'.strip('/') if prefix else source.name
        files[target] = source.read_bytes()
        return
    for path in sorted(source.rglob('*')):
        # Compiled caches are never shipped and never a leak; skipping them keeps the walker
        # from aborting on a __pycache__ that a local test run left behind.
        if CACHE_DIR_PARTS.intersection(path.parts):
            continue
        if path.is_dir():
            continue
        relative = path.relative_to(source).as_posix()
        if include and not include(relative):
            continue
        target = f'{prefix}/{relative}'.strip('/') if prefix else relative
        files[target] = path.read_bytes()


TEXT_SUFFIXES = ('.sh', '.py', '.md', '.json', '.txt', '.yaml', '.yml', '.ts', '.tsx', '.js',
                 '.jsx', '.mjs', '.cjs', '.css', '.html', '.conf', '.service', '.example', '.svg',
                 '.toml', '.sql', '.ini')


def normalise(name, blob):
    """Ship LF line endings for text, whatever this checkout uses.

    `core.autocrlf=true` writes CRLF into a Windows working tree; a shell script packaged with
    CRLF fails on Linux with "\\r: command not found". Binary assets are never touched.
    """
    if not name.endswith(TEXT_SUFFIXES) or b'\r\n' not in blob or b'\x00' in blob:
        return blob
    return blob.replace(b'\r\n', b'\n')


def collect():
    files = {}
    # 1. All hand-written engineer material: contracts, examples, mock connector, contract
    #    test, and the install/operate tree (INSTALL.md, scripts/, deploy/, env/, db/, docs/).
    #    Keeping it under engineer/ is what makes the archive layout verifiable in-repo.
    add_tree(files, ENGINEER)
    # 2. backend source (no tests, no QA runner)
    for path in sorted((ROOT / 'ai_bridge').glob('*.py')):
        if path.name.startswith('test_') or path.name in BACKEND_SKIP:
            continue
        files[f'app/backend/ai_bridge/{path.name}'] = path.read_bytes()
    files['app/backend/ai_bridge/README.md'] = (ROOT / 'ai_bridge' / 'README.md').read_bytes()
    files['app/backend/ai_bridge/requirements.txt'] = (ROOT / 'ai_bridge' / 'requirements.txt').read_bytes()
    # 3. dependency inventory manifests
    files['app/requirements.txt'] = (ROOT / 'requirements.txt').read_bytes()
    # 4. frontend source and the assets Vite copies verbatim
    add_tree(files, ROOT / 'src', 'app/frontend/src')
    add_tree(files, ROOT / 'public', 'app/frontend/public')
    for name in FRONTEND_ROOT_FILES:
        path = ROOT / name
        if path.is_file():
            files[f'app/frontend/{name}'] = path.read_bytes()
    # 4b. the real build output; failing here is the point (decision 4)
    add_tree(files, frontend_dist_source(), FRONTEND_DIST_PREFIX,
             include=lambda relative: not frontend_dist_skip(relative))
    # 5. deployment material this package owns
    for source, target in EXTRA_FILES.items():
        if source.is_file():
            files[target] = source.read_bytes()
    for source, prefix in EXTRA_DIRS.items():
        if source.is_dir():
            add_tree(files, source, prefix)

    for path in sorted(files):
        reason = _reject(path)
        if reason:
            raise SystemExit(f'refusing to package {path}: {reason}')
    return {path: normalise(path, blob) for path, blob in files.items()}


# --------------------------------------------------------------------------------------
# Build
# --------------------------------------------------------------------------------------
def frontend_dist_stats(payload):
    """Validate the packaged dist and summarise it, or refuse to ship it.

    Everything is checked against the *packaged* payload, not the working tree, so the
    archive can never contain an index.html whose scripts are absent: that is what a
    truncated or partially copied build looks like.
    """
    prefix = FRONTEND_DIST_PREFIX + '/'
    paths = [name for name in payload if name.startswith(prefix)]
    problems = []

    if not paths:
        problems.append(f'{FRONTEND_DIST_PREFIX}/ is absent from the payload')
    index_path = prefix + 'index.html'
    index = payload.get(index_path)
    html = ''
    if index is None:
        problems.append(f'{FRONTEND_DIST_PREFIX}/index.html is missing')
    else:
        html = index.decode('utf-8', 'replace')
        if len(index) < 500:
            problems.append(f'{FRONTEND_DIST_PREFIX}/index.html is only {len(index)} bytes')
        if 'id="root"' not in html:
            problems.append('index.html has no <div id="root"> mount point')

    references = []
    for pattern in (r'<script[^>]+src="([^"]+)"', r'<link[^>]+href="([^"]+)"'):
        for match in re.finditer(pattern, html):
            reference = match.group(1)
            if reference.startswith(('data:', 'http:', 'https:', '//')):
                continue
            if reference not in references:
                references.append(reference)
    entry = references[0].lstrip('/') if references else ''
    if not entry:
        problems.append('index.html references no entry script')
    for reference in references:
        target = prefix + reference.lstrip('/')
        blob = payload.get(target)
        if blob is None:
            problems.append(f'index.html references {reference}, which is not in the archive')
        elif len(blob) < MIN_ASSET_BYTES:
            problems.append(f'{reference} is only {len(blob)} bytes (truncated?)')

    javascript = [name for name in paths if name.endswith('.js')]
    stylesheets = [name for name in paths if name.endswith('.css')]
    total_bytes = sum(len(payload[name]) for name in paths)
    if len(javascript) < MIN_DIST_JS_FILES:
        problems.append(f'only {len(javascript)} javascript chunks (a real build emits '
                        f'at least {MIN_DIST_JS_FILES})')
    if total_bytes < MIN_DIST_BYTES:
        problems.append(f'the dist is only {total_bytes} bytes (a real build is far larger)')
    if entry and len(payload.get(prefix + entry, b'')) < 1000:
        problems.append(f'the entry script {entry} is implausibly small')

    if problems:
        detail = '\n'.join(f'  - {problem}' for problem in problems)
        raise SystemExit('frontend dist is missing or looks truncated, refusing to build:\n'
                         f'{detail}\n'
                         'Rebuild it with `cd app/frontend && ./node_modules/.bin/vite build`, '
                         'then rerun this builder.')

    return {
        'prebuilt': True,
        'root': FRONTEND_DIST_PREFIX,
        'entry': entry,
        'files': len(paths),
        'bytes': total_bytes,
        'javascript_files': len(javascript),
        'stylesheet_files': len(stylesheets),
        'index_references': len(references),
        'verified_by': 'tools/verify-built-dist.mjs (serves the tree and crawls the asset graph)',
    }


def git(*args):
    try:
        return subprocess.run(['git', *args], cwd=ROOT, capture_output=True, text=True,
                              check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ''


def source_metadata():
    """Provenance that only depends on committed content.

    Worktree dirtiness is deliberately *not* recorded: it changes every time a file is
    touched, which would make two builds of the same tree differ. Content is already
    identified by the per-file hashes in manifest.json, so a recipient can rebuild from the
    commit and compare SHA256SUMS-engineer.txt; the builder warns on stderr when the tree
    being packaged differs from HEAD.
    """
    return {
        'repository': 'rfq-desk',
        'worktree': ROOT.name,
        'branch': git('rev-parse', '--abbrev-ref', 'HEAD') or 'unknown',
        'commit': git('rev-parse', 'HEAD') or 'unknown',
        'commit_subject': git('log', '-1', '--format=%s'),
        'commit_date': git('log', '-1', '--format=%cI'),
    }


def zip_timestamp(source):
    try:
        moment = datetime.fromisoformat(source.get('commit_date', '')).astimezone(timezone.utc)
    except (TypeError, ValueError):
        moment = datetime.now(timezone.utc)
    return (moment.year, moment.month, moment.day, moment.hour, moment.minute, moment.second)


def build(out_dir, quiet=False, version=VERSION, deterministic=False):
    source = source_metadata()
    registry = tool_registry()
    tools, tool_scopes, scopes, kinds, capabilities, operations = bridge_metadata()
    missing = set(tools) - set(registry)
    if missing:
        raise SystemExit(f'registry/source mismatch, missing docstrings: {sorted(missing)}')
    extra = set(registry) - set(tools)
    if extra:
        raise SystemExit(f'decorated functions missing from TOOLS: {sorted(extra)}')
    names = list(tools)  # TOOLS order is the published registry order

    payload = collect()

    schema_text, table_count, index_count = bridge_schema(source['commit'])
    payload['db/schema.sql'] = schema_text.encode('utf-8')

    inventory = dependency_inventory(
        (ROOT / 'requirements.txt').read_text(encoding='utf-8'), ROOT)
    payload['generated/dependencies.json'] = (
        json.dumps(inventory, ensure_ascii=False, indent=2) + '\n').encode('utf-8')

    payload.update({
        name: text.encode('utf-8') for name, text in {
            'generated/tools.json': json.dumps([
                {'name': name, 'scope': tool_scopes.get(name, ''), 'description': registry[name]}
                for name in names], ensure_ascii=False, indent=2) + '\n',
            'generated/scopes.json': json.dumps({
                'scopes': list(scopes), 'kinds': list(kinds),
                'platform_capabilities': list(capabilities),
                'connector_operations': operations}, ensure_ascii=False, indent=2) + '\n',
            'generated/openapi.json': json.dumps(
                openapi_document(names, scopes, source['commit']), ensure_ascii=False, indent=2) + '\n',
            'generated/REGISTRY.md': registry_markdown(names, registry, tool_scopes),
        }.items()
    })

    frontend = frontend_dist_stats(payload)
    findings = scan_payload(payload)
    fatal = [f for f in findings if f['severity'] == 'high']
    if fatal:
        detail = '\n'.join(f"  {f['rule']} {f['path']}:{f['line']} {f['value']}" for f in fatal[:25])
        raise SystemExit(f'secret scan failed, refusing to build ({len(fatal)} finding(s)):\n{detail}')

    # A deterministic build pins the timestamp to the source commit date, so the same tree
    # produces the same archive bytes and the same SHA-256 on any host.
    immutable = deterministic or bool(os.environ.get('SOURCE_DATE_EPOCH'))
    built_at = (source.get('commit_date') or datetime.now(timezone.utc).isoformat()
                if immutable else datetime.now(timezone.utc).replace(microsecond=0).isoformat())
    checksums = {name: hashlib.sha256(blob).hexdigest() for name, blob in payload.items()}
    total_bytes = sum(len(blob) for blob in payload.values())

    version_doc = {
        'package': PACKAGE_NAME,
        'release': RELEASE,
        'version': version,
        'built_at': built_at,
        'source': {key: source[key] for key in ('branch', 'commit', 'commit_date')},
        'manifest': 'manifest.json',
        'checksums': 'SHA256SUMS-engineer.txt',
        'frontend': {'prebuilt': True, 'dist': frontend['root'], 'entry': frontend['entry'],
                     'files': frontend['files'], 'bytes': frontend['bytes']},
    }
    payload['VERSION.json'] = (json.dumps(version_doc, indent=2) + '\n').encode('utf-8')
    checksums['VERSION.json'] = hashlib.sha256(payload['VERSION.json']).hexdigest()

    manifest = {
        'package': PACKAGE_NAME,
        'release': RELEASE,
        'version': version,
        'built_at': built_at,
        'builder': 'tools/build-engineer-package.py',
        'source': source,
        'frontend': frontend,
        'totals': {
            'files_total': len(payload) + 2,    # + manifest.json + SHA256SUMS-engineer.txt
            'files_listed': len(payload),
            'bytes_listed': total_bytes,
            'frontend_files': frontend['files'],
            'frontend_bytes': frontend['bytes'],
            'bridge_tools': len(names),
            'bridge_scopes': len(scopes),
            'schema_tables': table_count,
            'schema_indexes': index_count,
            'filtered_findings': len([f for f in findings if f['severity'] == 'low']),
        },
        'secret_scan': {
            'passed': True,
            'rules': len(RULES),
            'files_scanned': len(payload),
            'findings': findings,
        },
        'files': [{'path': name, 'bytes': len(payload[name]), 'sha256': checksums[name]}
                  for name in sorted(payload)],
    }
    manifest_blob = (json.dumps(manifest, indent=2) + '\n').encode('utf-8')
    manifest['totals']['bytes_manifest'] = len(manifest_blob)
    payload['manifest.json'] = manifest_blob
    checksums['manifest.json'] = hashlib.sha256(payload['manifest.json']).hexdigest()

    payload['SHA256SUMS-engineer.txt'] = ''.join(
        f'{digest}  {name}\n' for name, digest in sorted(checksums.items())).encode('utf-8')

    required = (
        'INSTALL.md', 'manifest.json', 'VERSION.json', 'SHA256SUMS-engineer.txt',
        'app/backend/ai_bridge/server.py', 'app/backend/ai_bridge/__main__.py',
        'app/frontend/package.json', 'app/frontend/pnpm-lock.yaml', 'app/requirements.txt',
        'app/frontend/dist/index.html',
        'db/schema.sql', 'db/init-db.py', 'env/bridge.env.example',
        'scripts/install.sh', 'scripts/start-bridge.sh', 'scripts/health-check.py',
        'scripts/smoke-test.py', 'scripts/backup.py', 'scripts/restore.py',
        'scripts/build-frontend.sh', 'scripts/serve-ui.py', 'scripts/verify-package.py',
        'deploy/nginx/rfq-desk.conf', 'deploy/systemd/rfq-bridge.service',
        'generated/dependencies.json', 'generated/tools.json',
        'docs/OPERATIONS.md', 'docs/TROUBLESHOOTING.md', 'docs/BACKUP-RESTORE.md',
        'docs/INTEGRATION-BOUNDARY.md',
    )
    absent = [name for name in required if name not in payload]
    if absent:
        raise SystemExit(f'package is incomplete, missing: {absent}')

    if git('status', '--porcelain'):
        print('warning: the worktree has uncommitted changes; the archive is stamped with '
              'HEAD, so its per-file hashes are the provenance, not the commit alone',
              file=sys.stderr)

    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f'{PACKAGE_NAME}-{version}.zip'
    stamp = zip_timestamp(source)
    with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name in sorted(payload):
            info = zipfile.ZipInfo(name, date_time=stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            executable = name.endswith(('.sh', '.py')) and name.startswith(('scripts/', 'db/'))
            info.external_attr = ((0o755 if executable else 0o644) & 0xFFFF) << 16
            archive.writestr(info, payload[name])
    blob = target.read_bytes()
    result = {'path': str(target), 'files': len(payload), 'tools': len(names),
              'bytes': len(blob), 'sha256': hashlib.sha256(blob).hexdigest(),
              'source_commit': source['commit'], 'secret_findings': len(findings),
              'frontend_files': frontend['files'], 'frontend_bytes': frontend['bytes'],
              'frontend_entry': frontend['entry']}
    if not quiet:
        print(json.dumps(result, indent=1))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--out', default=str(ROOT / 'dist'))
    parser.add_argument('--version', default=VERSION, help='release suffix, e.g. v19-rc1')
    parser.add_argument('--deterministic', action='store_true',
                        help='pin the build timestamp to the source commit date so repeated '
                             'builds of the same tree are byte-identical')
    parser.add_argument('--self-test-scan', action='store_true',
                        help='prove the secret scanner catches real shapes, then exit')
    args = parser.parse_args()
    if args.self_test_scan:
        result = self_test_scan()
        return 0 if result['passed'] else 1
    build(Path(args.out), version=args.version, deterministic=args.deterministic)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
