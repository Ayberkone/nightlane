"""nightlane — run coding agents unattended through bounded cycles and keep only the progress git can prove.

The modules stay importable as plain files too (the hook commands run `python3 …/core.py`), so the package has no
import-time side effects here.
"""
__version__ = '3.2.1.dev0'

import sys as _sys

# W61: `python -m nightlane` puts the current folder first on sys.path, so a lane whose checkout IS nightlane ran its
# own unmerged code as the runner (and its `supervisor ensure` replaced the real supervisor). `-P` (3.11+) leaves the
# current folder out; PYTHONPATH still works. Only this process: the lane's own commands keep their sys.path.
SAFE_PATH = ['-P'] if _sys.version_info >= (3, 11) else []
