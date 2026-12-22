"""When the agent wrote no `Verify-all:` line but nightlane's own per-unit checks ran Verify-all, the report's
`tests:` line says so instead of `tests: not run since start` (read as "nothing was tested")."""
import json, os, shutil, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (clean NIGHTLANE_* env)
from nightlane import report  # noqa: E402

BASE = {'status': 'done', 'exit': 0, 'failed': [], 'tail': [], 'duration': 3.0, 'sha': 'abc',
        'cmd': 'python3 -m unittest'}


class TestsLine(unittest.TestCase):
    def render(self, rules_lines, progress='Evidence: unit tests OK\n', lang='en'):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        goal, prog = os.path.join(d, 'G.md'), os.path.join(d, 'G-PROGRESS.md')
        with open(goal, 'w') as f:
            f.write('# G\n\nVerify-all: `python3 -m unittest`\n\n## Units\n\n- [x] U1 a\n- [x] U2 b\n')
        with open(prog, 'w') as f:
            f.write(progress)
        with open(os.path.join(d, 'L1.events.jsonl'), 'w') as f:
            for i, line in enumerate(rules_lines):
                f.write(json.dumps({'ts': 100 + i, 'kind': 'rules', 'cycle': 1, 'detail': line}) + '\n')
        st = {'goal': goal, 'progress': prog, 'status': 'finished', 'cycle': 2, 'baseline': BASE}
        r = report.lane_report('L1', st, d)
        return report.render([r], lang=lang, width=200)

    def test_rules_ran_verify_all(self):
        out = self.render(['U1 passed — commit ok, tests ok, verify-all ok',
                           'U2 passed — commit ok, tests ok, verify-all ok'])
        self.assertNotIn('not run since start', out)
        self.assertIn('tests: no new failures (nightlane ran Verify-all after 2 units)', out)

    def test_one_unit_singular(self):
        out = self.render(['U1 passed — commit ok, verify-all ok'])
        self.assertIn('nightlane ran Verify-all after 1 unit)', out)

    def test_rules_verify_all_failed(self):
        out = self.render(['U1 passed — commit ok, verify-all ok',
                           'U2 rejected — verify-all: Verify-all has a new failure: t.x | commit ok, verify-all failed'])
        self.assertNotIn('not run since start', out)
        self.assertIn("tests: nightlane's Verify-all check still fails on 1 of 2 units (see the unit rows)", out)

    def test_no_rules_still_not_run(self):
        self.assertIn('tests: not run since start', self.render([]))

    def test_agents_line_wins(self):
        out = self.render(['U1 passed — verify-all ok'], progress='Evidence: Verify-all: passed\n')
        self.assertIn('tests: no new failures', out)
        self.assertNotIn('nightlane ran', out)

    def test_turkish(self):
        out = self.render(['U1 passed — verify-all ok'], lang='tr')
        self.assertNotIn('çalıştırılmadı', out)
        self.assertIn('testler:', out)


if __name__ == '__main__':
    unittest.main()
