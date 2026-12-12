"""One-off: create the synthetic RFQ used by the browser acceptance run."""
import asyncio
import json
from pathlib import Path

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

setup = json.loads(Path(r'E:/dvp made in egypt/rfq-browser-beta2-data/setup.json').read_text())
token = setup['client']['token']
record = {
    'id': 'BROWSER-1',
    'title': {'ar': 'طلب متصفح', 'en': 'Browser request'},
    'company': {'ar': 'شركة', 'en': 'Company'},
    'sector': {'ar': 'قطاع', 'en': 'Sector'},
    'description': {'ar': 'وصف', 'en': 'Description'},
    'location': {'ar': 'مصر', 'en': 'Egypt'},
    'platform': 'supply', 'status': 'draft', 'expiry': '2027-12-31',
    'reference': 'REF-B1',
    'reporting': {'platformId': 'made-eg', 'reference': 'P-B1'},
    'offers': [], 'activity': [],
}


async def main():
    async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + token}, timeout=60) as http:
        async with streamable_http_client('http://127.0.0.1:8798/mcp', http_client=http) as streams:
            async with ClientSession(streams[0], streams[1]) as session:
                await session.initialize()
                result = await session.call_tool('create_rfq', {'record': record})
                print('error:', result.is_error)
                print('body:', (result.content[0].text[:300] if result.content else ''))


asyncio.run(main())
