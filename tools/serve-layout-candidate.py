"""Read-only disposable loopback server for an explicit built candidate."""
from pathlib import Path
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from urllib.parse import urlsplit
import argparse
parser=argparse.ArgumentParser()
parser.add_argument('--directory',required=True,type=Path)
parser.add_argument('--port',type=int,default=8793)
args=parser.parse_args()
root=args.directory.resolve()
assert (root/'index.html').is_file(),'Candidate index.html missing'
class Handler(SimpleHTTPRequestHandler):
    def __init__(self,*a,**kw):super().__init__(*a,directory=str(root),**kw)
    def end_headers(self):
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        super().end_headers()
    def list_directory(self,path):self.send_error(404);return None
    def do_GET(self):
        path=urlsplit(self.path).path
        if not Path(path).suffix and not (root/path.lstrip('/')).is_file():self.path='/index.html'
        return super().do_GET()
ThreadingHTTPServer(('127.0.0.1',args.port),Handler).serve_forever()
