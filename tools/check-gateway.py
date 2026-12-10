"""Real MCP gateway acceptance: scoped calls, revocation, kill switch, audit trail."""
import asyncio, html, json, http.cookiejar, re, socket, subprocess, sys, tempfile, time, urllib.request, shutil, os
from pathlib import Path
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import httpx2

R = Path(__file__).resolve().parents[1]
BASE, UI = 'http://127.0.0.1:8798', 'http://127.0.0.1:8797'


def main():
    scratch = Path(tempfile.mkdtemp(prefix='gateway-', dir=R.parent))
    private = scratch / 'private'
    jar = http.cookiejar.CookieJar()
    owner = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    proc = None
    log = None
    hidden = []
    report = {'ok': False, 'checks': []}

    def call(path, body=None):
        payload = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            BASE + '/api/ai' + path,
            data=payload,
            headers={'Origin': UI, 'Content-Type': 'application/json', 'X-RFQ-Review': '1'},
        )
        with owner.open(req, timeout=20) as response:
            return json.loads(response.read())

    async def call_once(token, tool, arguments):
        async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + token}, timeout=30) as client:
            async with streamable_http_client(BASE + '/mcp', http_client=client) as streams:
                async with ClientSession(streams[0], streams[1]) as session:
                    await session.initialize()
                    names = {item.name for item in (await session.list_tools()).tools}
                    result = await session.call_tool(tool, arguments)
                    return names, result

    try:
        with socket.socket() as probe:
            probe.settimeout(.3)
            if probe.connect_ex(('127.0.0.1', 8798)) == 0:
                raise RuntimeError('Port8798 already owned')
        log = open(scratch / 'server.log', 'w', encoding='utf8')
        proc = subprocess.Popen(
            [sys.executable, '-m', 'ai_bridge', '--port', '8798', '--data-dir', str(private), '--ui-origin', UI],
            cwd=R, stdout=log, stderr=log,
        )
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                call('/status')
                break
            except OSError:
                if proc.poll() is not None:
                    raise RuntimeError('Owned service exited')
                time.sleep(.1)
        link = html.unescape(re.search(r'href="([^"]+)"', (private / 'owner-access.html').read_text(encoding='utf8'))[1])
        hidden.append(link)
        owner.open(link, timeout=10).close()
        call('/config', {'enabled': True})

        reader = call('/clients', {'name': 'chatgpt-reader', 'scopes': ['mcp.access', 'rfq.read', 'dashboard.read'], 'platforms': ['made-eg'], 'expires_in_hours': 2})
        report['checks'].append({'name': 'Owner can mint a scoped client', 'ok': bool(reader['token']) and 'rfq.approve' not in reader['scopes']})

        names, ok = asyncio.run(call_once(reader['token'], 'get_dashboard', {}))
        assert 'get_dashboard' in names, 'dashboard tool missing'
        _, denied = asyncio.run(call_once(reader['token'], 'rfq_update_draft', {'record': {'id': 'X'}, 'revision': 0}))
        print('DENIED', getattr(denied, 'is_error', None), str(getattr(denied, 'content', ''))[:200])
        report['checks'].append({'name': 'Read tool allowed for read scope', 'ok': not getattr(ok, 'is_error', False)})
        report['checks'].append({'name': 'Write tool rejected without rfq.update scope', 'ok': bool(getattr(denied, 'is_error', False))})

        call('/controls', {'key': 'kill_switch', 'value': True})

        async def blocked():
            try:
                await call_once(reader['token'], 'get_dashboard', {})
                return False
            except Exception:
                return True
        report['checks'].append({'name': 'Kill switch blocks the MCP surface', 'ok': asyncio.run(blocked())})
        call('/controls', {'key': 'kill_switch', 'value': False})

        call('/clients/' + reader['id'] + '/revoke', {})
        report['checks'].append({'name': 'Revoked credential is rejected', 'ok': asyncio.run(blocked())})

        logs = call('/audit')['items']
        print('AUDIT_ROWS', len(logs), [row['tool'] + ':' + str(row['ok']) for row in logs[:6]])
        audited = any(row['tool'] == 'get_dashboard' for row in logs) and any(row['ok'] is False for row in logs)
        report['checks'].append({'name': 'Audit records allowed and denied calls', 'ok': audited})

        spec = call('/openapi')
        print('SPEC', spec.get('openapi'), 'scopes', len(spec.get('x-scopes', [])), 'tools', len(spec.get('x-mcp-tools', [])))
        report['checks'].append({'name': 'OpenAPI document lists scopes and tools', 'ok': spec['openapi'] == '3.1.0' and 'rfq.publish' in spec['x-scopes'] and 'get_dashboard' in spec['x-mcp-tools']})

        report['ok'] = all(check['ok'] for check in report['checks'])
    except Exception as error:
        report['error'] = str(error).replace(hidden[0], '<redacted>') if hidden else str(error)
        print(report['error'])
    finally:
        if proc and proc.poll() is None:
            proc.terminate(); proc.wait(timeout=10)
        if log:
            log.close()
        for _ in range(10):
            try:
                shutil.rmtree(scratch); report['private_test_state_removed'] = True; break
            except PermissionError:
                time.sleep(.2)
        (R / 'qa/gateway-checks.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
    for check in report['checks']:
        print(('PASS ' if check['ok'] else 'FAIL ') + check['name'])
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
