"""Run a unittest selection with the handle probe installed.

    python qa/rc2/handle/run_with_probe.py ai_bridge.test_restore_rc2 ai_bridge.test_backup_jobs

The probe is installed before unittest loads the modules and prints, at every
``TemporaryDirectory.cleanup``, what (if anything) this process still has open under that
directory: the connection, the thread, the stack that opened it, and any cursor that outlived
its connection together with the frame that created it.
"""
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

import handle_probe  # noqa: E402  (the probe has to be installed before the test modules)

handle_probe.install()

program = unittest.main(module=None, argv=['run_with_probe'] + sys.argv[1:], exit=False)
sys.exit(0 if program.result.wasSuccessful() else 1)
