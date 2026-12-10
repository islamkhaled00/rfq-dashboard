"""Official SDK v2 MCP transport and separately authenticated human-review API."""
from __future__ import annotations
import json
from pathlib import Path
from http.cookies import SimpleCookie
from urllib.parse import urlsplit
from mcp.server import MCPServer
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse
from starlette.routing import Route
from .store import BridgeError, LIMIT, Store, Submission
from .central import Central
from .gateway import Gateway, SCOPES, KINDS
from .platforms import Platforms
import contextvars

TOOLS = [
    'get_dashboard', 'list_rfqs', 'get_rfq', 'search_rfqs', 'get_audit_logs',
    'get_published_links', 'get_platform_status',
    'rfq_list_requests', 'rfq_get_request', 'rfq_submit_request', 'rfq_update_request',
    'rfq_list_drafts', 'rfq_get_draft', 'rfq_update_draft',
]
TOOL_SCOPES = {
    'get_dashboard': 'dashboard.read', 'list_rfqs': 'rfq.read', 'get_rfq': 'rfq.read',
    'search_rfqs': 'rfq.read', 'get_audit_logs': 'audit.read',
    'get_published_links': 'dashboard.read', 'get_platform_status': 'platforms.read',
    'rfq_list_requests': 'rfq.read', 'rfq_get_request': 'rfq.read',
    'rfq_submit_request': 'rfq.create', 'rfq_update_request': 'rfq.update',
    'rfq_list_drafts': 'rfq.read', 'rfq_get_draft': 'rfq.read', 'rfq_update_draft': 'rfq.update',
}
COOKIE = 'rfq_owner'


def create_app(data_dir, port=8791, ui_origin='http://127.0.0.1:8788'):
    origin = urlsplit(ui_origin)
    if origin.scheme != 'http' or origin.hostname != '127.0.0.1' or origin.path or origin.query or origin.fragment or origin.username or not origin.port:
        raise ValueError('ui-origin must be an exact http://127.0.0.1:PORT origin')
    store = Store(data_dir)
    central = Central(store)
    gateway = Gateway(store)
    platforms = Platforms(store)
    CURRENT = contextvars.ContextVar('rfq_client', default=None)

    def require(name, control=None):
        client = CURRENT.get() or {'id': 'legacy', 'scopes': list(SCOPES), 'platforms': []}
        scope = TOOL_SCOPES.get(name, '')
        try:
            gateway.ensure_enabled(control)
            if 'mcp.access' not in client['scopes']:
                raise BridgeError(403, 'mcp.access scope required')
            if scope and scope not in client['scopes']:
                raise BridgeError(403, f'Missing scope {scope}')
            gateway.rate_check(client['id'])
        except BridgeError as failure:
            gateway.audit(client['id'], name, scope, False, str(failure))
            raise
        gateway.audit(client['id'], name, scope, True, 'ok')
        return client
    endpoint = f'http://127.0.0.1:{port}/mcp'
    private_file = store.bootstrap(endpoint, ui_origin)
    server = MCPServer('rfq-ai-bridge', instructions='Use rfq_list_drafts/rfq_get_draft/rfq_update_draft for the central dashboard. All draft edits revoke owner approval. The four *_request tools retain the separate legacy proposal API for compatibility only. Source labels are caller-declared. No publishing, approval or deletion capability.', log_level='CRITICAL')

    @server.tool()
    def rfq_list_requests() -> dict:
        """List this local integration's proposals, not browser records."""
        require('rfq_list_requests')
        return {'items': store.list()}

    @server.tool()
    def rfq_get_request(id: str) -> dict:
        """Read one proposal from this integration."""
        require('rfq_get_request')
        return store.get(id)

    @server.tool()
    def rfq_submit_request(data: Submission) -> dict:
        """Submit plain bilingual text for human review; external_id is idempotent."""
        require('rfq_submit_request', 'enable_crm')
        return store.submit(data.model_dump())

    @server.tool()
    def rfq_update_request(id: str, revision: int, data: Submission) -> dict:
        """Optimistically update a pending proposal only. Cannot change decisions."""
        require('rfq_update_request', 'enable_edit')
        return store.update(id, revision, data.model_dump(), 'agent')

    @server.tool()
    def rfq_list_drafts() -> dict:
        """List central draft snapshots; no approval or distribution capability."""
        require('rfq_list_drafts')
        return {'items': central.list()}

    @server.tool()
    def rfq_get_draft(id: str) -> dict:
        """Read a versioned central draft."""
        require('rfq_get_draft')
        return central.get(id)

    @server.tool()
    def rfq_update_draft(record: dict, revision: int) -> dict:
        """Create/update pending central draft; every edit revokes approval."""
        require('rfq_update_draft', 'enable_edit')
        return central.save(record, revision, 'agent')

    # ---------- v18 gateway tools ----------
    @server.tool()
    def get_dashboard() -> dict:
        """Totals plus platform connection state."""
        require('get_dashboard')
        items = central.list()
        return {'total': len(items), 'pending': sum(1 for i in items if i['status'] == 'pending_review'), 'approved': sum(1 for i in items if i['status'] == 'approved'), 'publish_connected': False, 'controls': gateway.controls()}

    @server.tool()
    def list_rfqs(platform: str = 'all', status: str = 'all', limit: int = 50) -> dict:
        """List drafts with optional platform/status filters."""
        require('list_rfqs')
        limit = max(1, min(int(limit), 200))
        items = [i for i in central.list() if (platform == 'all' or i['record'].get('reporting', {}).get('platformId') == platform) and (status == 'all' or i['status'] == status)]
        return {'items': items[:limit], 'total': len(items)}

    @server.tool()
    def get_rfq(id: str) -> dict:
        """Read one draft."""
        require('get_rfq')
        return central.get(id)

    @server.tool()
    def search_rfqs(query: str) -> dict:
        """Search by id, reference or title."""
        require('search_rfqs')
        needle = (query or '').strip().lower()
        if not needle:
            return {'items': []}
        found = [i for i in central.list() if needle in ' '.join([i['id'], str(i['record'].get('reporting', {}).get('reference') or ''), i['record'].get('title', {}).get('ar', ''), i['record'].get('title', {}).get('en', '')]).lower()]
        return {'items': found[:50], 'total': len(found)}

    @server.tool()
    def get_audit_logs(limit: int = 50) -> dict:
        """Recent audited operations."""
        require('get_audit_logs')
        return {'items': gateway.audit_logs(limit)}

    @server.tool()
    def get_published_links() -> dict:
        """Only links a real connector returned; empty until one is configured."""
        require('get_published_links')
        links = [{'id': i['id'], 'platform': d['platformId'], 'url': d.get('url')} for i in central.list() for d in i.get('delivery', []) if d.get('published') and d.get('url')]
        return {'items': links, 'note': 'Empty means nothing was published; it is not an error.'}

    @server.tool()
    def get_platform_status() -> dict:
        """Connector state per platform; none are wired in this build."""
        require('get_platform_status')
        return {'connected': False, 'reason': 'no connector configured in this build'}

    def config():
        return dict(enabled=store.setting('enabled') == 'true', endpoint=endpoint,
                    agent_key_configured=bool(store.setting('agent_hash')), tools=TOOLS,
                    scopes=list(SCOPES), controls=gateway.controls(),
                    private_owner_file=str(private_file))

    def owner(request):
        return store.owner_valid(request.cookies.get(COOKIE, ''))

    async def body(request, keys):
        if request.headers.get('content-type', '').split(';')[0].strip().lower() != 'application/json':
            raise BridgeError(422, 'application/json required')
        try:
            data = await request.json()
        except (ValueError, UnicodeError):
            raise BridgeError(422, 'Invalid JSON') from None
        if not isinstance(data, dict) or set(data) != set(keys):
            raise BridgeError(422, 'Unknown or missing properties')
        return data

    async def api(request: Request):
        try:
            path = request.url.path
            if path == '/api/ai/status':
                return JSONResponse(dict(service='rfq-ai-bridge', enabled=store.setting('enabled') == 'true', authenticated=owner(request), endpoint=endpoint, publish_connected=False, central_api_version=19, ui_origin=ui_origin, kill_switch=gateway.controls()['kill_switch']))
            if path == '/api/ai/bootstrap':
                token = store.consume_bootstrap(request.query_params.get('code', ''))
                response = RedirectResponse(ui_origin + '/rfq?view=ai', status_code=303)
                response.set_cookie(COOKIE, token, httponly=True, samesite='strict', secure=False, max_age=43200, path='/api/ai')
                return response
            if request.method in ('POST', 'PATCH'):
                if request.headers.get('origin') != ui_origin or request.headers.get('x-rfq-review') != '1':
                    raise BridgeError(403, 'Owner Origin and review header required')
            if not owner(request):
                raise BridgeError(401, 'Owner session required')
            if path.startswith('/api/ai/central/'):
                if path.endswith('/requests'):return JSONResponse({'items':central.list()})
                if path.endswith('/events'):return JSONResponse({'items':central.events()})
                if '/history/' in path:return JSONResponse({'items':central.history(request.path_params['id'])})
                if path.endswith('/draft'):
                    data=await body(request,['record','revision']);return JSONResponse(central.save(data['record'],data['revision'],'owner'))
                if path.endswith('/review'):
                    data=await body(request,['items','targets','decision']);return JSONResponse({'items':central.review(data['items'],data['targets'],data['decision'])})
                if path.endswith('/dispatch'):
                    data=await body(request,['id','revision']);return JSONResponse(central.dispatch(data['id'],data['revision']))
                raise BridgeError(404,'Unknown central operation')
            if path == '/api/ai/platforms':
                if request.method == 'POST':
                    data = await body(request, ['id', 'name', 'api_base', 'auth_method', 'capabilities', 'site_url'])
                    return JSONResponse(platforms.add(data['id'], data['name'], data['api_base'], data['auth_method'], data['capabilities'], data['site_url']))
                return JSONResponse({'items': platforms.list()})
            if path.startswith('/api/ai/platforms/'):
                ident = request.path_params['id']
                if path.endswith('/enable'):
                    data = await body(request, ['enabled'])
                    return JSONResponse(platforms.set_enabled(ident, data['enabled']))
                if path.endswith('/test'):
                    await body(request, [])
                    return JSONResponse(platforms.test(ident))
                return JSONResponse(platforms.get(ident))
            if path == '/api/ai/recovery':
                if request.query_params.get('redeem'):
                    data = await body(request, ['code'])
                    return JSONResponse(gateway.redeem_recovery(data['code']))
                await body(request, [])
                return JSONResponse(gateway.create_recovery_code())
            if path == '/api/ai/usage':
                return JSONResponse({'items': gateway.usage(), 'kinds': list(KINDS)})
            if path == '/api/ai/clients':
                if request.method == 'POST':
                    data = await body(request, ['name', 'scopes', 'platforms', 'expires_in_hours', 'kind', 'rate_limit'])
                    return JSONResponse(gateway.create_client(data['name'], data['scopes'], data['platforms'], data['expires_in_hours'], data['kind'], data['rate_limit']))
                return JSONResponse({'items': gateway.clients(), 'scopes': list(SCOPES), 'kinds': list(KINDS)})
            if path == '/api/ai/clients':
                if request.method == 'POST':
                    data = await body(request, ['name', 'scopes', 'platforms', 'expires_in_hours'])
                    return JSONResponse(gateway.create_client(data['name'], data['scopes'], data['platforms'], data['expires_in_hours']))
                return JSONResponse({'items': gateway.clients(), 'scopes': list(SCOPES)})
            if path.startswith('/api/ai/clients/'):
                ident = request.path_params['id']
                if path.endswith('/rotate'):
                    await body(request, [])
                    return JSONResponse(gateway.rotate_client(ident))
                if path.endswith('/revoke'):
                    await body(request, [])
                    return JSONResponse(gateway.revoke_client(ident))
                if path.endswith('/enable'):
                    data = await body(request, ['enabled'])
                    return JSONResponse(gateway.set_client_enabled(ident, data['enabled']))
                raise BridgeError(404, 'Unknown client operation')
            if path == '/api/ai/controls':
                if request.method == 'POST':
                    data = await body(request, ['key', 'value'])
                    return JSONResponse(gateway.set_control(data['key'], data['value']))
                return JSONResponse({'controls': gateway.controls()})
            if path == '/api/ai/audit':
                return JSONResponse({'items': gateway.audit_logs(request.query_params.get('limit', 200))})
            if path == '/api/ai/openapi':
                return JSONResponse({'openapi': '3.1.0', 'info': {'title': 'RFQ Desk owner gateway', 'version': '18.0.0'},
                                     'servers': [{'url': endpoint.replace('/mcp', '')}],
                                     'paths': {route: {'summary': route} for route in ['/api/ai/status', '/api/ai/central/requests', '/api/ai/central/draft', '/api/ai/central/review', '/api/ai/central/dispatch', '/api/ai/clients', '/api/ai/controls', '/api/ai/audit']},
                                     'x-mcp-tools': TOOLS, 'x-scopes': list(SCOPES)})
            if path == '/api/ai/config':
                if request.method == 'POST':
                    data = await body(request, ['enabled'])
                    if type(data['enabled']) is not bool:
                        raise BridgeError(422, 'enabled must be boolean')
                    store.set_setting('enabled', 'true' if data['enabled'] else 'false')
                return JSONResponse(config())
            if path == '/api/ai/agent-key':
                await body(request, [])
                return JSONResponse(dict(token=store.rotate_key(), endpoint=endpoint))
            if path == '/api/ai/proposals':
                return JSONResponse({'items': store.list()})
            ident = request.path_params['id']
            if path.endswith('/review'):
                data = await body(request, ['revision', 'decision', 'reason'])
                return JSONResponse(store.review(ident, data['revision'], data['decision'], data['reason']))
            if request.method == 'PATCH':
                data = await body(request, ['revision', 'data'])
                return JSONResponse(store.update(ident, data['revision'], data['data'], 'owner'))
            return JSONResponse(store.get(ident))
        except BridgeError as exc:
            return JSONResponse({'error': str(exc)}, status_code=exc.status)

    sdk_app = server.streamable_http_app(stateless_http=True, json_response=True, max_request_body_size=LIMIT, host='127.0.0.1')
    sdk_app.routes.extend([
        Route('/api/ai/status', api, methods=['GET']),
        Route('/api/ai/central/requests',api,methods=['GET']),
        Route('/api/ai/central/events',api,methods=['GET']),
        Route('/api/ai/central/history/{id}',api,methods=['GET']),
        Route('/api/ai/central/draft',api,methods=['POST']),
        Route('/api/ai/central/review',api,methods=['POST']),
        Route('/api/ai/central/dispatch',api,methods=['POST']),
        Route('/api/ai/bootstrap', api, methods=['GET']),
        Route('/api/ai/config', api, methods=['GET', 'POST']),
        Route('/api/ai/agent-key', api, methods=['POST']),
        Route('/api/ai/clients', api, methods=['GET', 'POST']),
        Route('/api/ai/clients/{id}/enable', api, methods=['POST']),
        Route('/api/ai/platforms', api, methods=['GET', 'POST']),
        Route('/api/ai/platforms/{id}', api, methods=['GET']),
        Route('/api/ai/platforms/{id}/enable', api, methods=['POST']),
        Route('/api/ai/platforms/{id}/test', api, methods=['POST']),
        Route('/api/ai/recovery', api, methods=['POST']),
        Route('/api/ai/usage', api, methods=['GET']),
        Route('/api/ai/clients/{id}/rotate', api, methods=['POST']),
        Route('/api/ai/clients/{id}/revoke', api, methods=['POST']),
        Route('/api/ai/controls', api, methods=['GET', 'POST']),
        Route('/api/ai/audit', api, methods=['GET']),
        Route('/api/ai/openapi', api, methods=['GET']),
        Route('/api/ai/proposals', api, methods=['GET']),
        Route('/api/ai/proposals/{id}/review', api, methods=['POST']),
        Route('/api/ai/proposals/{id}', api, methods=['GET', 'PATCH']),
    ])

    class Guard:
        async def __call__(self, scope, receive, send):
            if scope['type'] != 'http':
                return await sdk_app(scope, receive, send)
            headers = {}
            for key, value in scope['headers']:
                name = key.decode('latin-1').lower()
                if name in headers and name in ('host', 'origin', 'authorization', 'content-length'):
                    return await JSONResponse({'error': 'Duplicate security header'}, status_code=403)(scope, receive, send)
                headers[name] = value.decode('latin-1')
            error = None
            client = None
            if headers.get('host') != f'127.0.0.1:{port}':
                error = (403, 'Invalid Host')
            elif headers.get('origin') is not None and headers['origin'] != ui_origin:
                error = (403, 'Invalid Origin')
            elif scope['path'].startswith('/mcp') and scope['method'] != 'OPTIONS':
                auth = headers.get('authorization', '')
                if not auth.startswith('Bearer '):
                    error = (401, 'Client credential required')
                else:
                    token = auth[7:]
                    try:
                        client = gateway.verify(token)
                        gateway.ensure_enabled()
                        gateway.rate_check(client['id'])
                    except BridgeError as failure:
                        if store.agent_valid(token):
                            client = {'id': 'legacy-agent', 'scopes': list(SCOPES), 'platforms': []}
                        else:
                            error = (failure.status, str(failure))
                            client = None
                    if client is not None and store.setting('enabled') != 'true':
                        error = (403, 'Intake disabled')
            if error:
                return await JSONResponse({'error': error[1]}, status_code=error[0])(scope, receive, send)
            chunks = []
            size = 0
            if scope['method'] in ('POST', 'PATCH', 'PUT'):
                try:
                    if int(headers.get('content-length', '0')) > LIMIT:
                        return await JSONResponse({'error': 'Body exceeds 256 KiB'}, status_code=413)(scope, receive, send)
                except ValueError:
                    return await JSONResponse({'error': 'Invalid content length'}, status_code=422)(scope, receive, send)
                while True:
                    message = await receive()
                    if message['type'] == 'http.disconnect':
                        return
                    chunk = message.get('body', b'')
                    size += len(chunk)
                    if size > LIMIT:
                        return await JSONResponse({'error': 'Body exceeds 256 KiB'}, status_code=413)(scope, receive, send)
                    chunks.append(chunk)
                    if not message.get('more_body', False):
                        break
                consumed = False
                async def buffered():
                    nonlocal consumed
                    if not consumed:
                        consumed = True
                        return {'type': 'http.request', 'body': b''.join(chunks), 'more_body': False}
                    return await receive()
                incoming = buffered
            else:
                incoming = receive
            async def protected_send(message):
                if message['type'] == 'http.response.start':
                    message['headers'] = list(message['headers']) + [(b'cache-control', b'no-store'), (b'referrer-policy', b'no-referrer'), (b'x-content-type-options', b'nosniff')]
                await send(message)
            marker = CURRENT.set(client)
            try:
                await sdk_app(scope, incoming, protected_send)
            finally:
                CURRENT.reset(marker)

    cors_app = CORSMiddleware(Guard(), allow_origins=[ui_origin], allow_credentials=True,
                             allow_methods=['GET', 'POST', 'PATCH', 'OPTIONS'],
                             allow_headers=['Content-Type', 'X-RFQ-Review'])

    class HostGuard:
        # CORS answers preflight itself, so Host checks must also wrap it.
        async def __call__(self, scope, receive, send):
            if scope['type'] == 'http':
                hosts = [v.decode('latin-1') for k, v in scope['headers'] if k.lower() == b'host']
                if hosts != [f'127.0.0.1:{port}']:
                    return await JSONResponse({'error': 'Invalid Host'}, status_code=403)(scope, receive, send)
            await cors_app(scope, receive, send)

    return HostGuard()
