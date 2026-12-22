"""One `scripts/release_check.sh --quick` run per README, shared by every test module that needs it.

A --quick run walks a stranger's whole first ten minutes (demo, init + verify, doctor, dry run): ~15 s idle, 40+ s
under load. test_release_check_script and test_readme_on_pypi asked for the same real-README run, and the README
variants ran one after another. quick_runs() runs the missing ones at the same time (each run has its own mktemp
folder, temp HOME and state dir) and keeps each result for the rest of the process."""
import os
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor

import _fsutil  # tests/ is on sys.path in every module that imports this one

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPT = os.path.join(ROOT, 'scripts', 'release_check.sh')

_cache = {}
_lock = threading.Lock()


def _run(readme_text, timeout):
    env = dict(os.environ, TMPDIR=tempfile.gettempdir())
    env.pop('RELEASE_CHECK_README', None)
    cmd = ['bash', SCRIPT, '--quick', '--python', sys.executable]
    if readme_text is None:
        return subprocess.run(cmd, cwd=ROOT, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=timeout)
    with tempfile.TemporaryDirectory() as d:
        md = os.path.join(d, 'README.md')
        with open(md, 'w', encoding='utf-8') as f:
            f.write(readme_text)
        env['RELEASE_CHECK_README'] = md
        return subprocess.run(cmd, cwd=ROOT, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=timeout)


def quick_runs(readmes, timeout=None):
    """readmes: README texts (None = the repo's real README.md) → {text: CompletedProcess}, missing ones in parallel.
    The default wait is 300 s × the machine's load factor (_fsutil.scaled)."""
    timeout = _fsutil.scaled(300) if timeout is None else timeout
    with _lock:
        todo = [r for r in dict.fromkeys(readmes) if r not in _cache]
        if todo:
            with ThreadPoolExecutor(max_workers=len(todo)) as pool:
                for r, p in zip(todo, pool.map(lambda r: _run(r, timeout), todo)):
                    _cache[r] = p
        return {r: _cache[r] for r in readmes}


def quick_run(readme=None, timeout=None):
    return quick_runs([readme], timeout)[readme]
