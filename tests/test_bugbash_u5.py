"""bug-bash U5: the report's `tests:` line, built on the per-unit Verify-all checks, counts distinct units (a retried
unit is one unit), and when a unit's last check passed it says so instead of "failed after 1 of 3 units".
Repro before the fix: `nightlane demo --fast --no-open` → fix-rounding (2 units, U2 retried) said "failed after 1 of 3"."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, shutil, tempfile, unittest

from nightlane import report

BASE = {'status': 'done', 'exit': 0, 'failed': [], 'tail': [], 'duration': 3.0, 'sha': 'abc',
        'cmd': 'python3 -m unittest'}
OK1 = 'U1 passed — commit ok, verify ok, verify-all ok'
BAD2 = "U2 rejected — verify: U2's verify command fails (exit 1) | commit ok, verify failed, verify-all failed"
OK2 = 'U2 passed — commit ok, verify ok, verify-all ok'


def render(rules_lines, lang='en'):
    d = tempfile.mkdtemp()
    try:
        goal, prog = os.path.join(d, 'G.md'), os.path.join(d, 'G-PROGRESS.md')
        with open(goal, 'w') as f:
            f.write('# G\n\nVerify-all: `python3 -m unittest`\n\n## Units\n\n- [x] U1 a\n- [x] U2 b\n')
        with open(prog, 'w') as f:
            f.write('Evidence: unit tests OK\n')
        with open(os.path.join(d, 'L1.events.jsonl'), 'w') as f:
            for i, line in enumerate(rules_lines):
                f.write(json.dumps({'ts': 100 + i, 'kind': 'rules', 'cycle': i + 1, 'detail': line}) + '\n')
        st = {'goal': goal, 'progress': prog, 'status': 'finished', 'cycle': 3, 'baseline': BASE}
        return report.render([report.lane_report('L1', st, d)], lang=lang, width=200)
    finally:
        shutil.rmtree(d, True)


class CountUnits(unittest.TestCase):
    def test_retry_that_passed_says_then_passed(self):
        out = render([OK1, BAD2, OK2])
        self.assertIn("tests: nightlane's Verify-all check failed on 1 of 2 units, then passed (see the unit rows)", out)
        self.assertNotIn('of 3 units', out)
        self.assertNotIn('failed after', out)

    def test_still_failing_unit(self):
        out = render([OK1, OK2, BAD2])
        self.assertIn("tests: nightlane's Verify-all check still fails on 1 of 2 units", out)

    def test_retries_all_pass_count_units_once(self):
        out = render([OK1, OK1, OK2])
        self.assertIn('nightlane ran Verify-all after 2 units)', out)

    def test_turkish_recovered(self):
        out = render([OK1, BAD2, OK2], lang='tr')
        self.assertIn('2 işin 1 tanesinde başarısız oldu, sonra geçti', out)

    def test_helper_none_without_verify_all(self):
        self.assertIsNone(report.verify_all_tests(['U1 passed — commit ok']))
        self.assertIsNone(report.verify_all_tests([]))


if __name__ == '__main__':
    unittest.main()
