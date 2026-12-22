"""tests/_release_check runs `release_check.sh --quick` once per README for the whole suite (suite-speed U4).

Two modules used to start the same ~15 s real-README run, and the README variants ran one after another. Checked here
with a fake script that logs each call: never the real walkthrough."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402  (first: clean NIGHTLANE_* env, sandboxed HOME)
import _release_check  # noqa: E402
import shutil
import tempfile
import unittest
from unittest import mock

FAKE = '''#!/bin/sh
echo "${RELEASE_CHECK_README:-real}" >>"$(dirname "$0")/calls"
if [ -n "${RELEASE_CHECK_README:-}" ]; then cat "$RELEASE_CHECK_README"; else echo real-readme; fi
'''


class SharedRuns(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        script = os.path.join(self.d, 'release_check.sh')
        _fsutil._w(script, FAKE)
        for p in (mock.patch.object(_release_check, 'SCRIPT', script), mock.patch.object(_release_check, '_cache', {})):
            p.start()
            self.addCleanup(p.stop)

    def calls(self):
        with open(os.path.join(self.d, 'calls'), encoding='utf-8') as f:
            return f.read().splitlines()

    def test_the_real_readme_run_is_started_once_for_every_caller(self):
        a = _release_check.quick_run()
        b = _release_check.quick_runs([None])[None]
        self.assertIs(a, b)
        self.assertEqual(a.stdout, 'real-readme\n')
        self.assertEqual(self.calls(), ['real'])

    def test_each_readme_variant_runs_once_with_its_own_text(self):
        got = _release_check.quick_runs([None, '# one\n', '# two\n', '# one\n'])
        self.assertEqual(got['# one\n'].stdout, '# one\n')
        self.assertEqual(got['# two\n'].stdout, '# two\n')
        self.assertEqual(got[None].stdout, 'real-readme\n')
        calls = self.calls()
        self.assertEqual(len(calls), 3, calls)
        self.assertEqual(calls.count('real'), 1, calls)
        _release_check.quick_run('# two\n')
        self.assertEqual(len(self.calls()), 3)  # cached: no new run

    def test_a_readme_from_outside_never_leaks_into_the_real_run(self):
        with mock.patch.dict(os.environ, RELEASE_CHECK_README='/somewhere/README.md'):
            p = _release_check.quick_run()
        self.assertEqual(p.stdout, 'real-readme\n')


if __name__ == '__main__':
    unittest.main()
