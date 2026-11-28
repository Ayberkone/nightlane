#!/usr/bin/env python3
"""Back-compat shim (v3 U4): the code moved to the `nightlane` package (nightlane/core.py).
Old hook commands and scripts that run this file keep working; new setups call `nightlane <command>`."""
import os
import runpy
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC = os.path.join(_ROOT, 'nightlane', 'core.py')
if __name__ == '__main__':
    sys.argv[0] = _SRC
    runpy.run_path(_SRC, run_name='__main__')
# Importing this file as `nightlane` would shadow the package of the same name, so it only runs as a script;
# code that imported it should `from nightlane import core` instead.
