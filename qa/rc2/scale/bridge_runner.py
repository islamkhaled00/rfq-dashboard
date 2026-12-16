"""Start one bridge process for the RC.2 scale simulation.

This is a *process* entry point, not a library: the simulation measures the bridge's own peak
memory, so the bridge cannot share an interpreter with the harness. It also installs the
side-effect instrumentation (:mod:`instrument`) before ``ai_bridge`` is imported, which is what
makes "zero email sends, zero publish calls" a measurement taken inside the process that would
have made them.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]


def main(argv):
    parser = argparse.ArgumentParser(description='Run one instrumented RFQ bridge.')
    parser.add_argument('--data-dir', required=True)
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--ui-origin', required=True)
    parser.add_argument('--label', default='bridge')
    options = parser.parse_args(argv)

    sys.path.insert(0, str(HERE))
    sys.path.insert(0, str(ROOT))
    import instrument
    instrument.install(options.label)

    import uvicorn
    from ai_bridge.server import create_app

    app = create_app(Path(options.data_dir), options.port, options.ui_origin)
    config = uvicorn.Config(app, host='127.0.0.1', port=options.port, access_log=False,
                            log_level='warning')
    server = uvicorn.Server(config)
    server.run()
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
