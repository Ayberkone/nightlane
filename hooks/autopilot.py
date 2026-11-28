#!/usr/bin/env python3
"""Back-compat shim (v3 U4): the code moved to the `autopilot` package (autopilot/core.py).
Old hook commands and scripts that run this file keep working; new setups call `autopilot <command>`."""
import os
import runpy
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC = os.path.join(_ROOT, 'autopilot', 'core.py')
if __name__ == '__main__':
    sys.argv[0] = _SRC
    runpy.run_path(_SRC, run_name='__main__')
# Importing this file as `autopilot` would shadow the package of the same name, so it only runs as a script;
# code that imported it should `from autopilot import core` instead.
