"""Loopback-only preview of built files; no API, credentials, or live mail."""
from http.server import ThreadingHTTPServer,SimpleHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlsplit
ROOT=Path(__file__).resolve().parents[1]/'dist'
class Handler(SimpleHTTPRequestHandler):
    def __init__(self,*args,**kwargs): super().__init__(*args,directory=str(ROOT),**kwargs)
    def end_headers(self):
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        super().end_headers()
    def list_directory(self,path): self.send_error(404); return None
    def do_GET(self):
        path=urlsplit(self.path).path
        if not Path(path).suffix and not (ROOT/path.lstrip('/')).is_file(): self.path='/index.html'
        return super().do_GET()
if __name__=='__main__':
    print('RFQ prototype: http://127.0.0.1:8788/rfq',flush=True)
    ThreadingHTTPServer(('127.0.0.1',8788),Handler).serve_forever()
