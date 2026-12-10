"""Seed a tiny synthetic board through real MCP/owner APIs, then run the v17 feature suite."""
import asyncio, html, json, http.cookiejar, re, socket, subprocess, sys, tempfile, time, urllib.request, shutil, os
from pathlib import Path
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import httpx2

R = Path(__file__).resolve().parents[1]
BASE, UI = 'http://127.0.0.1:8798', 'http://127.0.0.1:8797'


def main():
    scratch = Path(tempfile.mkdtemp(prefix='v17-', dir=R.parent))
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

    try:
        with socket.socket() as probe:
            probe.settimeout(.3)
            if probe.connect_ex(('127.0.0.1', 8798)) == 0:
                raise RuntimeError('Port8798 already owned; existing service untouched')
        log = open(scratch / 'server.log', 'w', encoding='utf8')
        proc = subprocess.Popen(
            [sys.executable, '-m', 'ai_bridge', '--port', '8798', '--data-dir', str(private), '--ui-origin', UI],
            cwd=R,
            stdout=log,
            stderr=log,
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
        hidden.append(link.split('code=')[1])
        owner.open(link, timeout=10).close()
        hidden.extend(cookie.value for cookie in jar)
        token = call('/agent-key', {})['token']
        hidden.append(token)
        call('/config', {'enabled': True})

        async def seed():
            async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + token}, timeout=30) as client:
                async with streamable_http_client(BASE + '/mcp', http_client=client) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        await session.initialize()
                        for rid in ['V17-1', 'V17-2', 'V17-10']:
                            record = {
                                'id': rid,
                                'title': {'ar': f'طلب {rid}', 'en': f'Request {rid}'},
                                'company': {'ar': 'مورد تجريبي', 'en': 'Synthetic supplier'},
                                'sector': {'ar': 'الصناعة', 'en': 'Industrial'},
                                'description': {'ar': 'وصف', 'en': 'Description'},
                                'location': {'ar': 'القاهرة', 'en': 'Cairo'},
                                'platform': 'supply',
                                'status': 'draft',
                                'expiry': '2099-01-01',
                                'offers': [],
                                'activity': [],
                                'html': '<p>مواصفات</p>',
                                'reporting': {'platformId': 'made-eg', 'reference': rid, 'publishedAt': '2026-12-01'},
                            }
                            result = await session.call_tool('rfq_update_draft', {'record': record, 'revision': 0})
                            assert not getattr(result, 'is_error', False), rid
        asyncio.run(seed())
        items = call('/central/requests')['items']
        assert len(items) == 3
        approved = call('/central/review', {'items': [{'id': 'V17-2', 'revision': 1}], 'targets': ['made-eg', 'made-sa'], 'decision': 'approve'})
        assert approved['items'][0]['status'] == 'approved'
        dispatched = call('/central/dispatch', {'id': 'V17-2', 'revision': 1})
        assert all(not d['published'] for d in dispatched['delivery'])
        report['checks'].append({'name': 'Three drafts seeded, one approved, dispatch blocked as expected', 'ok': True})

        state = scratch / 'browser-state.json'
        state.write_text(
            json.dumps({'cookies': [{'name': c.name, 'value': c.value, 'domain': '127.0.0.1', 'path': c.path, 'httpOnly': True, 'secure': False, 'sameSite': 'Strict'} for c in jar]}),
            encoding='utf8',
        )
        run = subprocess.run(
            ['node', 'tools/check-v17.mjs'],
            cwd=R,
            env={**os.environ, 'RFQ_CENTRAL_STATE': str(state)},
            capture_output=True,
            text=True,
            encoding='utf8',
            errors='replace',
            timeout=300,
        )
        print(run.stdout)
        report['browser_exit_code'] = run.returncode
        if run.returncode:
            raise RuntimeError(run.stderr[-1500:])
        report['ok'] = True
    except Exception as error:
        report['error'] = str(error).replace(token if 'token' in dir() else '', '<redacted>')
        print(report['error'])
    finally:
        if proc and proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)
        if log:
            log.close()
        for _ in range(10):
            try:
                shutil.rmtree(scratch)
                report['private_test_state_removed'] = True
                break
            except PermissionError:
                time.sleep(.2)
        (R / 'qa/v17-integration.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
