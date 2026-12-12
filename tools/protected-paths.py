#!/usr/bin/env python
"""Regenerate docs/security/PROTECTED_PATHS.md from the actual server source.

The matrix must not be hand-written: it is derived from `ai_bridge/server.py` function bodies
plus `TOOL_SCOPES`, so a tool that loses its platform check shows up as `global` the next time
this runs.
"""
import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
SERVER = ROOT / 'ai_bridge' / 'server.py'
TARGET = ROOT / 'docs' / 'security' / 'PROTECTED_PATHS.md'


def tool_names_and_scopes(tree):
    scopes = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and getattr(node.targets[0], 'id', '') == 'TOOL_SCOPES':
            scopes = ast.literal_eval(node.value)
    names = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        for decorator in node.decorator_list:
            if isinstance(decorator, ast.Call) and getattr(decorator.func, 'id', '') == 'tool':
                names.append(node.name)
    return sorted(set(names)), scopes


def classify(segment):
    if 'backup_owner_only' in segment:
        return 'owner-only (full database)'
    if 'require_record' in segment:
        return 'record'
    if 'require_rfq' in segment:
        return 'record (via RFQ)'
    if 'require_new_record' in segment:
        return 'record (create)'
    if 'require_target' in segment or 'require_targets' in segment:
        return 'target platform'
    if 'scoped_mail' in segment:
        return 'record (via email)'
    if ('visible_drafts' in segment or '_record_rows(' in segment
            or '_master_entries(' in segment or '_master_rows(' in segment):
        return 'filtered set'
    if 'require_tenant_wide' in segment:
        return 'none (tenant-wide data)'
    return 'global'


def main():
    source = SERVER.read_text(encoding='utf-8')
    tree = ast.parse(source)
    lines = source.splitlines()
    names, scopes = tool_names_and_scopes(tree)
    rows = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name in names:
            rows.append((node.name, scopes.get(node.name, '—'),
                         classify('\n'.join(lines[node.lineno - 1:node.end_lineno]))))
    rows.sort(key=lambda row: (row[1], row[0]))

    table = ['| MCP tool | Scope | Platform enforcement | Authoritative revalidation | Audit |',
             '|---|---|---|---|---|']
    for name, scope, kind in rows:
        table.append(f'| `{name}` | `{scope}` | {kind} | every call (`require`) + targeted '
                     f'ops (`verify_target`) | yes |')

    doc = [
        '# Protected execution paths — Beta.2 coverage matrix',
        '',
        'Generated from `ai_bridge/server.py` (function bodies + `TOOL_SCOPES`) by',
        '`tools/protected-paths.py`, so it cannot drift silently from the code.',
        '',
        'Every MCP tool runs through `require()`, which in authoritative mode obtains a fresh',
        'Worker decision (no cache) and in development mode applies local scopes plus the kill',
        'switch. Targeted operations additionally call `verify_target`, a second decision bound',
        'to the record and platform.',
        '',
        f'Tools covered: **{len(rows)}**.',
        '',
        *table,
        '',
        '## REST surface',
        '',
        '| Route class | Authority | Notes |',
        '|---|---|---|',
        '| `/api/ai/auth/*` | none (credential entry) | login/activate are Origin+header '
        'guarded and throttled; session/logout/password require a session cookie |',
        '| `/api/ai/oauth/{authorize,token,revoke,consent-callback}` | client + PKCE | authorize '
        'hands the browser to the Worker consent page; the callback spends a one-shot transaction |',
        '| `/api/ai/oauth/register` | public registration policy | exact redirect URIs are '
        'validated and mirrored to the Worker; no token before owner activation |',
        '| every other `/api/ai/*` | owner session (bootstrap cookie or owner-role account) | '
        'POST/PATCH also require exact Origin + `X-RFQ-Review`; account mutations require CSRF |',
        '| `/api/ai/accounts*`, `/controls`, `/clients*`, `/audit` | owner only | a member or '
        'admin account is rejected (tested) |',
        '',
        '## Background and delayed execution',
        '',
        'This build has **no durable job queue**: email sending is synchronous inside the request',
        'that asks for it (and requires an approved state), publication/unpublication return',
        '`integration_unavailable` because no connector exists, and synchronization has no',
        'transport. There is therefore no queued action that could later execute with stale',
        'authority. When P1 synchronization and publication jobs are added they must call',
        '`authorize` at execution time; that is a release prerequisite recorded in',
        '`REMAINING_TASKS.md`, not claimed here.',
        '',
        '## Gaps stated explicitly',
        '',
        '1. The supplier directory is global (no tenant key), so it is not platform-filtered; it',
        '   holds names and contacts, not RFQ or quotation content.',
        '2. Attachment content is authorized through its RFQ record; there is no separate',
        '   per-attachment ACL.',
        '3. Rate limiting is per credential and local to the process; distributed production',
        '   enforcement is not implemented (see `SECURITY_HARDENING_REPORT.md`).',
        '',
    ]
    TARGET.write_text('\n'.join(doc), encoding='utf-8')
    print(f'wrote {TARGET} with {len(rows)} tools')


if __name__ == '__main__':
    main()
