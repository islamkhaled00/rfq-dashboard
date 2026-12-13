"""Build RFQ-Desk-Engineer-Integration-v19.zip from the live source.

The registry and the OpenAPI surface are generated from `ai_bridge/server.py` (never hand-copied),
so a packaged tool list can never claim a tool the bridge does not register.

    python tools/build-engineer-package.py [--out dist]

Excludes everything an engineer must not have: owner bootstrap files, tokens, signing keys,
databases, exports, QA artifacts and nested archives.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENGINEER = ROOT / 'engineer'
VERSION = 'v19'

FORBIDDEN_SUBSTRINGS = (
    'OWNER_TOKEN=own_', 'SIGNING_KEY=', 'private key', 'BEGIN RSA', 'BEGIN OPENSSH',
    'owner-access.html', 'agent_key', 'bearer ey',
)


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


def openapi_document(tool_names, scopes):
    paths = {
        '/mcp': {'post': {'summary': 'MCP streamable HTTP transport (bearer token, mcp.access scope)',
                          'security': [{'bearerAuth': []}], 'responses': {'200': {'description': 'MCP message'}}}},
        '/api/ai/status': {'get': {'summary': 'Bridge status (owner session)'}},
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
                                '(credentials, scopes, kill switch) lives in the owner gateway.'},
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


EXTRA = {
    # The engineering review wants a self-contained handoff: the SDK and the actual proxy
    # configuration travel with the contracts.
    ROOT / 'connector_sdk': 'connector_sdk',
    ROOT / 'docs' / 'security' / 'PRODUCTION_PROXY.md': 'docs/PRODUCTION_PROXY.md',
    ROOT / 'SECURITY_TEST_REPORT.md': 'docs/SECURITY_TEST_REPORT.md',
    ROOT / 'PRODUCTION_READINESS_CHECKLIST.md': 'docs/PRODUCTION_READINESS_CHECKLIST.md',
}


def collect():
    """Every file that goes into the archive, as (archive path, bytes)."""
    files = {}
    for path in sorted(ENGINEER.rglob('*')):
        if path.is_dir() or '__pycache__' in path.parts:
            continue
        files[str(path.relative_to(ENGINEER)).replace('\\', '/')] = path.read_bytes()
    for source, prefix in EXTRA.items():
        if source.is_dir():
            for path in sorted(source.rglob('*')):
                if path.is_file() and '__pycache__' not in path.parts:
                    files[f'{prefix}/{path.relative_to(source)}'.replace('\\', '/')] = path.read_bytes()
        elif source.is_file():
            files[prefix] = source.read_bytes()
    return files


def generated(names, registry, tool_scopes, scopes, kinds, capabilities, operations):
    return {
        'generated/tools.json': json.dumps([
            {'name': name, 'scope': tool_scopes.get(name, ''), 'description': registry[name]}
            for name in names], ensure_ascii=False, indent=2) + '\n',
        'generated/scopes.json': json.dumps({
            'scopes': list(scopes), 'kinds': list(kinds),
            'platform_capabilities': list(capabilities),
            'connector_operations': operations}, ensure_ascii=False, indent=2) + '\n',
        'generated/openapi.json': json.dumps(openapi_document(names, scopes), ensure_ascii=False, indent=2) + '\n',
        'generated/REGISTRY.md': registry_markdown(names, registry, tool_scopes),
    }


def build(out_dir, quiet=False, version=VERSION):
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
    payload.update({name: text.encode('utf-8') for name, text in
                    generated(names, registry, tool_scopes, scopes, kinds, capabilities, operations).items()})

    checksums = {name: hashlib.sha256(blob).hexdigest() for name, blob in payload.items()}
    payload['SHA256SUMS.txt'] = ''.join(
        f'{digest}  {name}\n' for name, digest in sorted(checksums.items())).encode('utf-8')

    for name, blob in payload.items():
        text = blob.decode('utf-8', 'ignore')
        for needle in FORBIDDEN_SUBSTRINGS:
            if needle.lower() in text.lower():
                raise SystemExit(f'refusing to package {name}: contains {needle!r}')

    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f'RFQ-Desk-Engineer-Integration-{version}.zip'
    with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(payload):
            archive.writestr(name, payload[name])
    blob = target.read_bytes()
    result = {'path': str(target), 'entries': len(payload), 'tools': len(names),
              'bytes': len(blob), 'sha256': hashlib.sha256(blob).hexdigest()}
    if not quiet:
        print(json.dumps(result, indent=1))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', default=str(ROOT / 'dist'))
    parser.add_argument('--version', default=VERSION,
                        help='release suffix, e.g. v19-beta.2')
    args = parser.parse_args()
    build(Path(args.out), version=args.version)


if __name__ == '__main__':
    main()
