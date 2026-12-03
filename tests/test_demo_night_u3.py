"""fix-demo-night U3: the rules gate moment in `nightlane demo` (docs/launch/demo-story.md).

fix-rounding U2's first try is a real commit whose `verify:` test fails, ticked as "fixed, all tests pass". The gate
runs the test, unticks the unit with a REJECTED(nightlane) note, and says so live. The next cycle commits the real fix
and the gate passes it: VERIFIED, with the rejection kept in the goal file and shown in the morning report."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, os, re, shutil, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import demo, demo_agent  # noqa: E402


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True).stdout.strip()


class GateMoment(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp())
        cls.root = os.path.join(cls.tmp, 'demo')
        out = io.StringIO()
        cls.rc = demo.run(cls.root, out=out, pace=0, lanes=3)
        cls.out = out.getvalue()
        cls.wt = os.path.join(cls.root, 'lanes', 'fix-rounding')
        with open(os.path.join(cls.wt, 'NIGHTLANE-fix-rounding.md')) as f:
            cls.goal = f.read()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, True)

    def test_exit_ok(self):
        self.assertEqual(self.rc, 0, self.out)

    def test_two_u2_commits_the_first_one_rejected(self):
        subjects = git(self.wt, 'log', '--format=%h %s', 'main..HEAD').splitlines()
        u2 = [s for s in subjects if 'U2' in s]
        self.assertEqual(len(u2), 2, subjects)
        bad = u2[-1].split()[0]  # oldest first try
        self.assertRegex(self.goal, rf'(?m)^\s+- REJECTED\(nightlane\): verify: .*fails at {bad}')

    def test_rejected_once_then_verified(self):
        self.assertEqual(len(re.findall(r'REJECTED\(nightlane\)', self.goal)), 1, self.goal)
        self.assertNotIn('BLOCKED(nightlane)', self.goal)
        m = re.search(r'(?m)^- \[x\] U2\b.*done: ([0-9a-f]{7,40})\s*$', self.goal)
        self.assertTrue(m, self.goal)
        newest_u2 = git(self.wt, 'log', '--format=%H', '--grep', 'U2', '-1', 'main..HEAD')
        self.assertTrue(newest_u2.startswith(m.group(1)), (newest_u2, m.group(1)))  # the real fix, not the bad try

    def test_the_rejected_commit_really_fails_its_test(self):
        bad = git(self.wt, 'log', '--format=%h', '--grep', 'U2', 'main..HEAD').split()[-1]
        co = os.path.join(self.tmp, 'bad')
        git(self.wt, 'worktree', 'add', '-q', '--detach', co, bad)
        r = subprocess.run([sys.executable, '-m', 'unittest', 'test_rounding'], cwd=co, capture_output=True,
                           text=True)
        self.assertNotEqual(r.returncode, 0, r.stderr)

    def test_rejection_shown_live(self):
        self.assertRegex(self.out, r'(?m)^fix-rounding\s+.*U2 rejected by nightlane — verify: .*fails')

    def test_rejection_and_verified_in_the_report(self):
        report = self.out.split('The morning report', 1)[1]
        self.assertRegex(report, r'rules: U2 rejected — verify:')
        self.assertRegex(report, r'✓ U2 VERIFIED [0-9a-f]{7} fix: U2 total\(\) rounds to cents')

    def test_fix_rounding_ready_to_land(self):
        report = self.out.split('The morning report', 1)[1]
        block = report.split('NIGHTLANE-fix-rounding.md', 1)[1].split('\n\n', 1)[0]
        self.assertIn('ready to merge', block)
        self.assertIn('Land it: nightlane land fix-rounding', report)

    def test_the_other_lanes_have_no_rejection(self):
        for lane in ('add-discount', 'docs-tests'):
            with open(os.path.join(self.root, 'lanes', lane, f'NIGHTLANE-{lane}.md')) as f:
                self.assertNotIn('REJECTED(nightlane)', f.read(), lane)


class FirstTry(unittest.TestCase):
    def test_only_fix_rounding_u2_has_a_bad_first_try(self):
        self.assertEqual(list(demo_agent.FIRST_TRY), [('fix-rounding', 'U2')])

    def test_rejected_before_reads_the_note_under_the_unit_only(self):
        text = ('- [ ] U1 a\n  - REJECTED(nightlane): verify: x — 2026-12-02\n'
                '- [ ] U2 b\n  - verify: `true`\n')
        self.assertTrue(demo_agent.rejected_before(text, 'U1'))
        self.assertFalse(demo_agent.rejected_before(text, 'U2'))
