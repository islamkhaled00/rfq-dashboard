"""python -m ai_bridge --help"""
import argparse
import logging
import os
import site
import sys
from pathlib import Path

# pywin32 ships DLLs and win32/lib outside the default import path; without this
# the MCP server import can fail depending on how the process is launched.
try:
    for base in site.getsitepackages():
        lib = Path(base) / 'win32' / 'lib'
        if lib.is_dir() and str(lib) not in sys.path:
            sys.path.append(str(lib))
        dll = Path(base) / 'pywin32_system32'
        if dll.is_dir() and hasattr(os, 'add_dll_directory'):
            try:
                os.add_dll_directory(str(dll))
            except OSError:
                pass
except Exception:
    pass

import uvicorn
from .server import create_app


def main():
    parser = argparse.ArgumentParser(description='Loopback-only RFQ MCP human-review service')
    parser.add_argument('--port', type=int, default=8798)
    parser.add_argument('--data-dir', type=Path, default=Path(__file__).resolve().parents[1].parent / 'private-v16')
    parser.add_argument('--ui-origin', default='http://127.0.0.1:8797')
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('Invalid port')
    # Bootstrap URLs and request bodies must never enter access/query logs.
    logging.getLogger('uvicorn.access').disabled = True
    logging.getLogger('mcp').setLevel(logging.CRITICAL)
    app = create_app(args.data_dir, args.port, args.ui_origin)
    print('RFQ bridge: loopback only; publishing disconnected. Private owner file: ' + str(args.data_dir.resolve() / 'owner-access.html'))
    uvicorn.run(app, host='127.0.0.1', port=args.port, access_log=False, log_level='critical', proxy_headers=False)


if __name__ == '__main__':
    main()
