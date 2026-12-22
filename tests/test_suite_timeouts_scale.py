"""suite-limit-follows-load U3: every long real-time wait in tests/ follows the machine's load.

A fixed `timeout=300` on a real subprocess raises TimeoutExpired on a machine 5× oversubscribed (21 Dec, load 70 on
14 cores), the same false failure the per-test limit gave. So a wait of 30 s or more goes through _fsutil.scaled(),
a subprocess `timeout=`, a positional `p.wait(60)` / `t.join(60)` / `fut.result(60)` and a polling deadline
(`end = time.time() + 30` read by a `while`) alike. This test reads
every tests/*.py to keep it that way: a new fixed one fails here with its file and line."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import ast  # noqa: E402
import unittest  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
LONG = 30  # seconds: a shorter wait is for a fake that should answer at once

# (file, text on the line) → why a fixed number is right there
HOLD = "a fake handler's hold cap the test releases: under load it only lengthens a hang, it never fails"
KEEP = {
    ('test_baseline_timeout.py', 'def run_with(self, results, timeout=1200)'): 'handed to a fake runner, no wait',
    ('test_herdr_events.py', 'timeout=30, stop=stop'): 'the stop ends it; the test checks it ends within 5 s',
    ('test_mcp.py', "run_verify=True, timeout=30"): 'an MCP tool argument; the verify command is `true`',
    ('test_inbox_server_health_probe.py', 'self.release.wait(30)'): HOLD,
    ('test_inbox_server_walkthrough.py', 'self.release.wait(30)'): HOLD,
    ('test_inbox_server_status_cache.py', 'self.release.wait(30)'): HOLD,
}

# methods whose first positional argument is a wait in seconds: Popen.wait, Event.wait, Thread.join, Future.result
POSITIONAL = ('wait', 'join', 'result')


def _clock_plus(v):
    """N when `v` is `<x>.time() + N` or `<x>.monotonic() + N` with a number N, else None."""
    if (isinstance(v, ast.BinOp) and isinstance(v.op, ast.Add) and isinstance(v.left, ast.Call)
            and isinstance(v.left.func, ast.Attribute) and v.left.func.attr in ('time', 'monotonic')
            and isinstance(v.right, ast.Constant) and isinstance(v.right.value, (int, float))):
        return v.right
    return None


def fixed_waits(src):
    """(line, seconds) of each `timeout=<number ≥ LONG>` (a call keyword, not a dict(...) record field, or a default),
    each `<x>.wait(<number ≥ LONG>)` / `.join(…)` / `.result(…)` (the wait given by position), and each polling deadline `end = time.time() + <number ≥ LONG>` whose name a `while` test reads."""
    hits = []
    tree = ast.parse(src)
    polled = {n.id for w in ast.walk(tree) if isinstance(w, ast.While) for n in ast.walk(w.test)
              if isinstance(n, ast.Name)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and not (isinstance(node.func, ast.Name) and node.func.id == 'dict'):
            vals = [k.value for k in node.keywords if k.arg == 'timeout']
            if isinstance(node.func, ast.Attribute) and node.func.attr in POSITIONAL and node.args:
                vals.append(node.args[0])
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            a = node.args
            pos = a.posonlyargs + a.args
            pairs = list(zip(pos[len(pos) - len(a.defaults):], a.defaults)) + list(zip(a.kwonlyargs, a.kw_defaults))
            vals = [d for arg, d in pairs if arg.arg == 'timeout' and d is not None]
        elif (isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
              and node.targets[0].id in polled and _clock_plus(node.value) is not None):
            vals = [_clock_plus(node.value)]
        else:
            continue
        for v in vals:
            if isinstance(v, ast.Constant) and isinstance(v.value, (int, float)) and v.value >= LONG:
                hits.append((v.lineno, v.value))
    return sorted(hits)


class Finder(unittest.TestCase):
    def test_it_finds_keywords_and_defaults_and_leaves_short_scaled_and_records(self):
        src = ('import subprocess\n'
               'def run(timeout=300):\n'
               '    subprocess.run(["x"], timeout=60)\n'
               '    subprocess.run(["x"], timeout=5)\n'
               '    subprocess.run(["x"], timeout=_fsutil.scaled(60))\n'
               '    rec = dict(status="running", timeout=2400)\n'
               'def later(*a, timeout=120.0):\n'
               '    end = time.time() + 30\n'
               '    while time.time() < end:\n'
               '        pass\n'
               '    stamp = time.time() + 3600\n'
               '    soon = time.monotonic() + _fsutil.scaled(60)\n'
               '    while time.monotonic() < soon:\n'
               '        pass\n'
               '    p.wait(60)\n'
               '    t.join(45.0)\n'
               '    fut.result(120)\n'
               '    t.join(5)\n'
               '    ev.wait(_fsutil.scaled(60))\n'
               '    ", ".join(names)\n')
        self.assertEqual(fixed_waits(src), [(2, 300), (3, 60), (7, 120.0), (8, 30), (15, 60), (16, 45.0), (17, 120)])


class EveryLongWaitScales(unittest.TestCase):
    def test_no_fixed_wait_of_30s_or_more_in_tests(self):
        bad, kept = [], set()
        for name in sorted(os.listdir(HERE)):
            if not name.endswith('.py'):
                continue
            path = os.path.join(HERE, name)
            with open(path, encoding='utf-8') as f:
                src = f.read()
            lines = src.splitlines()
            for line, secs in fixed_waits(src):
                why = [k for k in KEEP if k[0] == name and k[1] in lines[line - 1]]
                if why:
                    kept.update(why)
                else:
                    bad.append(f'{name}:{line}: a fixed {secs:g}s wait')
        self.assertEqual(bad, [], 'a long real-time wait must follow the load: use _fsutil.scaled(N)')
        self.assertEqual(sorted(set(KEEP) - kept), [], 'a KEEP entry no longer matches a line: drop it')


if __name__ == '__main__':
    unittest.main()
