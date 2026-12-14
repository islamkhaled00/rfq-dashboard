#!/usr/bin/env python3
"""Serve the built UI on loopback. Standard library only.

    python3 scripts/serve-ui.py --port 8788
    python3 scripts/serve-ui.py --dist /srv/rfq-desk/app/frontend/dist

Same behaviour as the bridge expects: `127.0.0.1` only, no directory listings, no caching,
SPA fallback to index.html. In production nginx serves `dist/` and proxies `/api/ai/` to the
bridge instead (see deploy/nginx/rfq-desk.conf).
"""
from __future__ import annotations

import argparse
import sys
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--port', type=int, default=8788)
    parser.add_argument('--dist', default=str(ROOT / 'app' / 'frontend' / 'dist'))
    args = parser.parse_args()

    dist = Path(args.dist).resolve()
    if not (dist / 'index.html').is_file():
        print(f'error: no built UI at {dist}\n'
              f'       run: bash scripts/build-frontend.sh\n'
              f'       (the package ships the frontend source, not a prebuilt dist/ — see INSTALL.md)',
              file=sys.stderr)
        return 2

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *positional, **keywords):
            super().__init__(*positional, directory=str(dist), **keywords)

        def end_headers(self):
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            super().end_headers()

        def list_directory(self, path):
            self.send_error(404)
            return None

        def do_GET(self):
            target = self.path.split('?', 1)[0]
            if not Path(target).suffix and not (dist / target.lstrip('/')).is_file():
                self.path = '/index.html'
            return super().do_GET()

    print(f'RFQ Desk UI: http://127.0.0.1:{args.port}/rfq  (loopback only)', flush=True)
    ThreadingHTTPServer(('127.0.0.1', args.port), Handler).serve_forever()


if __name__ == '__main__':
    raise SystemExit(main())
