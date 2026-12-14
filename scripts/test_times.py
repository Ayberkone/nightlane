#!/usr/bin/env python3
"""Run the test suite like Verify-all and report where the time goes.

    python3 scripts/test_times.py [--top 50] [--json out.json] [pattern ...]

Runs `unittest discover -s tests -p 'test_*.py'` (or only the given module
names) with a result class that timestamps every test. Each test is charged
the wall time since the previous test ended, so class and module fixtures
(setUpClass, setUpModule) count towards the first test that needs them.
Prints a markdown table per module and the slowest tests, then exits with the
suite's own result (0 = all passed).
"""

import argparse
import json
import os
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS = os.path.join(ROOT, "tests")


class TimingResult(unittest.TextTestResult):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.times = []  # (test id, seconds charged, seconds inside the test)
        self._last_end = time.monotonic()
        self._start = None

    def startTest(self, test):
        self._start = time.monotonic()
        super().startTest(test)

    def stopTest(self, test):
        super().stopTest(test)
        end = time.monotonic()
        inside = end - (self._start or end)
        self.times.append((test.id(), end - self._last_end, inside))
        self._last_end = end


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--top", type=int, default=50)
    ap.add_argument("--json", help="also write the raw times here")
    ap.add_argument("modules", nargs="*", help="test module names (default: discover all)")
    args = ap.parse_args(argv)

    # like `python3 -m unittest discover -s tests`: repo root and tests/ importable
    sys.path[:0] = [TESTS, ROOT]
    os.chdir(ROOT)
    loader = unittest.TestLoader()
    if args.modules:
        suite = loader.loadTestsFromNames(args.modules)
    else:
        suite = loader.discover(TESTS, pattern="test_*.py")
    runner = unittest.TextTestRunner(resultclass=TimingResult, verbosity=1, stream=sys.stderr)
    t0 = time.monotonic()
    result = runner.run(suite)
    total = time.monotonic() - t0

    per_module = {}
    for tid, charged, _inside in result.times:
        mod = tid.split(".", 1)[0]
        n, s = per_module.get(mod, (0, 0.0))
        per_module[mod] = (n + 1, s + charged)

    out = sys.stdout
    out.write("\nTotal: %.0f s, %d tests\n\n" % (total, result.testsRun))
    out.write("| module | tests | seconds | s/test |\n|---|---:|---:|---:|\n")
    for mod, (n, s) in sorted(per_module.items(), key=lambda kv: -kv[1][1])[: args.top]:
        out.write("| %s | %d | %.1f | %.2f |\n" % (mod, n, s, s / n))
    out.write("\n| slowest tests | seconds |\n|---|---:|\n")
    for tid, charged, _inside in sorted(result.times, key=lambda t: -t[1])[: args.top]:
        out.write("| %s | %.1f |\n" % (tid, charged))
    if args.json:
        with open(args.json, "w") as fh:
            json.dump({"total": total, "tests": result.testsRun, "times": result.times}, fh)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
