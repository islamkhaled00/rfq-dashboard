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

TOOLS = ['rfq_list_requests', 'rfq_get_request', 'rfq_submit_request', 'rfq_update_request','rfq_list_drafts','rfq_get_draft','rfq_update_draft']
COOKIE = 'rfq_owner'


def create_app(data_dir, port=8791, ui_origin='http://127.0.0.1:8788'):
    origin = urlsplit(ui_origin)
    if origin.scheme != 'http' or origin.hostname != '127.0.0.1' or origin.path or origin.query or origin.fragment or origin.username or not origin.port:
        raise ValueError('ui-origin must be an exact http://127.0.0.1:PORT origin')
    store = Store(data_dir)
    central = Central(store)
    endpoint = f'http://127.0.0.1:{port}/mcp'
    private_file = store.bootstrap(endpoint, ui_origin)
    server = MCPServer('rfq-ai-bridge', instructions='Use rfq_list_drafts/rfq_get_draft/rfq_update_draft for the central dashboard. All draft edits revoke owner approval. The four *_request tools retain the separate legacy proposal API for compatibility only. Source labels are caller-declared. No publishing, approval or deletion capability.', log_level='CRITICAL')

    @server.tool()
    def rfq_list_requests() -> dict:
        """List this local integration's proposals, not browser records."""
        return {'items': store.list()}

    @server.tool()
    def rfq_get_request(id: str) -> dict:
        """Read one proposal from this integration."""
        return store.get(id)

    @server.tool()
    def rfq_submit_request(data: Submission) -> dict:
        """Submit plain bilingual text for human review; external_id is idempotent."""
        return store.submit(data.model_dump())

    @server.tool()
    def rfq_update_request(id: str, revision: int, data: Submission) -> dict:
        """Optimistically update a pending proposal only. Cannot change decisions."""
        return store.update(id, revision, data.model_dump(), 'agent')

    @server.tool()
    def rfq_list_drafts() -> dict:
        """List central draft snapshots; no approval or distribution capability."""
        return {'items':central.list()}

    @server.tool()
    def rfq_get_draft(id: str) -> dict:
        """Read a versioned central draft."""
        return central.get(id)

    @server.tool()
    def rfq_update_draft(record: dict, revision: int) -> dict:
        """Create/update pending central draft; every edit revokes approval."""
        return central.save(record,revision,'agent')

    def config():
        return dict(enabled=store.setting('enabled') == 'true', endpoint=endpoint,
                    agent_key_configured=bool(store.setting('agent_hash')), tools=TOOLS,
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
                return JSONResponse(dict(service='rfq-ai-bridge', enabled=store.setting('enabled') == 'true', authenticated=owner(request), endpoint=endpoint, publish_connected=False, central_api_version=16, ui_origin=ui_origin))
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
            if headers.get('host') != f'127.0.0.1:{port}':
                error = (403, 'Invalid Host')
            elif headers.get('origin') is not None and headers['origin'] != ui_origin:
                error = (403, 'Invalid Origin')
            elif scope['path'].startswith('/mcp') and scope['method'] != 'OPTIONS':
                auth = headers.get('authorization', '')
                if not auth.startswith('Bearer ') or not store.agent_valid(auth[7:]):
                    error = (401, 'Agent key required')
                elif store.setting('enabled') != 'true':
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
            await sdk_app(scope, incoming, protected_send)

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
