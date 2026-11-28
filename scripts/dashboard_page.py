#!/usr/bin/env python3
"""Back-compat shim (v3 U4): the code moved to the `autopilot` package (autopilot/dashboard_page.py).
Old hook commands and scripts that run this file keep working; new setups call `autopilot <command>`."""
import os
import runpy
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC = os.path.join(_ROOT, 'autopilot', 'dashboard_page.py')
if __name__ == '__main__':
    sys.argv[0] = _SRC
    runpy.run_path(_SRC, run_name='__main__')
else:  # imported by name (old sys.path setups): hand out the real module, so patches and state are shared
    import importlib
    sys.path.insert(0, _ROOT)
    sys.modules[__name__] = importlib.import_module('autopilot.dashboard_page')
