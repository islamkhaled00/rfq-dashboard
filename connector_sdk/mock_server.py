"""MOCK connector for contract tests only. Every response is marked X-RFQ-Mock and uses fake ids."""
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

HEADERS = {'X-RFQ-Mock': 'true', 'Cache-Control': 'no-store'}


def response(payload, status=200):
    return JSONResponse({'mock': True, 'payload': payload}, status_code=status, headers=HEADERS)


async def list_rfqs(request):
    return response({'items': [{'id': 'MOCK-1', 'title': {'ar': 'طلب وهمي', 'en': 'Mock request'}}], 'next_cursor': None})


async def publish(request):
    return response({'platform_id': 'mock', 'rfq_id': 'MOCK-1', 'published': False,
                     'url': None, 'remote_id': None, 'error': 'mock connector never publishes'}, status=202)


async def unpublish(request):
    return response({'published': False, 'note': 'mock'})

app = Starlette(routes=[
    Route('/rfqs', list_rfqs, methods=['GET']),
    Route('/publish', publish, methods=['POST']),
    Route('/unpublish', unpublish, methods=['POST']),
])
