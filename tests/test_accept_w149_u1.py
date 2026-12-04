"""fix-accept U1 (W149): `nightlane accept` on a unit nightlane's checks blocked (rejected twice) really clears it.

The owner's report: U5 got REJECTED(nightlane) x2 and BLOCKED(nightlane); `nightlane accept GOAL U5 --sha <sha>` said
VERIFIED, yet `nightlane status --all` kept saying "needs you: U5: blocked by nightlane's checks …"."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, os, shutil, subprocess, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout

from nightlane import dashboard_data, decide, goalfile, report, rules, settle  # noqa: E402
from nightlane import core  # noqa: E402

TODAY = '2026-12-03'
REJ = '  - REJECTED(nightlane): tests: 2 new failures (test_x.T.test_a) (at {sha}) — 2026-12-03\n'
GOAL = """# goal

Verify-all: `true`

## Units

- [x] U4 Fourth thing. done: {u4}
  - verify: `true`
- [ ] U5 The fifth thing, whose title is long enough that it wraps
  onto a second line, tests and all.
  - verify: `true`
""" + REJ + REJ + """  - BLOCKED(nightlane): rejected twice, see above
"""


def git(repo, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.com', GIT_COMMITTER_NAME='t',
               GIT_COMMITTER_EMAIL='t@example.com')
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True,
                          env=env).stdout.strip()


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def write(path, text):
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(self.repo)
        git(self.repo, 'init', '-q')
        git(self.repo, 'config', 'commit.gpgsign', 'false')
        git(self.repo, 'config', 'core.hooksPath', os.devnull)
        write(os.path.join(self.repo, 'a.txt'), 'a\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'feat: U4 fourth')
        self.u4 = git(self.repo, 'rev-parse', '--short=7', 'HEAD')
        write(os.path.join(self.repo, 'b.txt'), 'b\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'feat: U5 fifth')
        self.u5 = git(self.repo, 'rev-parse', '--short=7', 'HEAD')
        self.goal = os.path.join(self.repo, 'GOAL.md')
        write(self.goal, GOAL.format(u4=self.u4, sha=self.u5))

    def accept(self, uid='U5', sha=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = settle.accept(self.goal, uid, sha or self.u5, today=TODAY)
        return rc, out.getvalue(), err.getvalue()

    def unit(self, uid='U5'):
        return next(u for u in goalfile.parse_goal(self.goal)['units'] if u['id'] == uid)


class AcceptClearsBlocked(Base):
    def test_the_reported_shape_is_blocked_before(self):
        g = goalfile.parse_goal(self.goal)
        self.assertEqual([r['id'] for r in g['rules_blocked']], ['U5'])
        self.assertIn("U5: blocked by nightlane's checks", decide.waiting_end(self.goal) or '')

    def test_accept_replaces_blocked_with_accepted_and_keeps_rejections(self):
        rc, out, err = self.accept()
        self.assertEqual(rc, 0, err)
        text = read(self.goal)
        self.assertNotIn('BLOCKED(nightlane)', text)
        self.assertEqual(text.count('REJECTED(nightlane)'), 2)  # history stays
        self.assertIn(f'  - ACCEPTED(owner) {self.u5}: checked by the owner; the rejections above are settled '
                      f'— {TODAY}\n', text)
        self.assertTrue(text.endswith(f'— {TODAY}\n'))  # where the BLOCKED line was: the last line
        self.assertIn('ACCEPTED(owner)', out)
        g = goalfile.parse_goal(self.goal)
        self.assertEqual(g['rules_blocked'], [])
        self.assertEqual(g['open'], 0)
        self.assertIsNone(decide.waiting_end(self.goal))

    def test_done_goes_after_the_title_not_mid_sentence(self):
        self.accept()
        lines = read(self.goal).splitlines()
        i = lines.index('- [x] U5 The fifth thing, whose title is long enough that it wraps')
        self.assertEqual(lines[i + 1], f'  onto a second line, tests and all. done: {self.u5}')
        self.assertEqual(self.unit()['sha'], self.u5)

    def test_only_the_unit_changes(self):
        before = read(self.goal).split('- [ ] U5')[0]
        self.accept()
        self.assertTrue(read(self.goal).startswith(before))

    def test_accept_twice_writes_one_accepted_line(self):
        self.accept()
        once = read(self.goal)
        self.accept()
        self.assertEqual(read(self.goal), once)

    def test_rejected_once_not_blocked_gets_the_mark_too(self):
        write(self.goal, GOAL.format(u4=self.u4, sha=self.u5).replace(REJ.format(sha=self.u5), '', 1)
              .replace('  - BLOCKED(nightlane): rejected twice, see above\n', ''))
        self.accept()
        lines = read(self.goal).splitlines()
        self.assertTrue(lines[-2].startswith('  - REJECTED(nightlane)'))
        self.assertTrue(lines[-1].startswith(f'  - ACCEPTED(owner) {self.u5}'))

    def test_no_rejection_no_mark(self):
        rc, out, _ = self.accept('U4', self.u4)
        self.assertEqual(rc, 0)
        self.assertNotIn('ACCEPTED(owner)', read(self.goal))


class GateCountsAfterAccepted(Base):
    def test_a_later_rejection_starts_the_count_again(self):
        self.accept()
        acts = rules.apply(self.goal, [{'unit': 'U5', 'ok': False, 'checks': [(False, 'tests', 'broke')]}], TODAY)
        self.assertEqual([a['action'] for a in acts], ['rejected'])  # one after ACCEPTED: not blocked yet
        self.assertNotIn('BLOCKED(nightlane)', read(self.goal))
        self.assertEqual(self.unit()['rules_rejected'][-1].split(':')[0], 'tests')
        self.assertEqual(len(self.unit()['rules_rejected']), 1)


class TickedIsNeverNeedsYou(Base):
    def test_ticked_unit_with_an_old_blocked_line_is_not_blocked(self):
        write(self.goal, read(self.goal).replace('- [ ] U5', '- [x] U5').replace(
            'tests and all.', f'tests and all. done: {self.u5}'))
        g = goalfile.parse_goal(self.goal)
        self.assertEqual(g['rules_blocked'], [])
        self.assertIsNone(decide.waiting_end(self.goal))


class StatusReportBoard(Base):
    def state(self):
        reason = decide.waiting_end(self.goal)
        self.assertTrue(reason.startswith('needs you: U5'))
        return {'status': 'finished', 'goal': self.goal, 'finished_reason': reason, 'cycle': 7, 'max_cycles': 25}

    def test_before_accept_all_three_say_needs_you(self):
        st = self.state()
        self.assertIn('needs you: U5', core.status_line(st))
        self.assertIn('needs you: U5', dashboard_data.lane_reason(st))
        self.assertEqual(report.verdict(st, goalfile.parse_goal(self.goal))[0], 'rulesblocked')

    def test_after_accept_none_says_needs_you(self):
        st = self.state()
        self.accept()
        self.assertNotIn('needs you', core.status_line(st))
        self.assertIn(decide.SETTLED, core.status_line(st))
        self.assertEqual(dashboard_data.lane_reason(st), decide.SETTLED)
        self.assertEqual(report.verdict(st, goalfile.parse_goal(self.goal))[0], 'done')

    def test_other_reasons_are_kept(self):
        st = {'status': 'finished', 'goal': self.goal, 'finished_reason': 'stopped by command'}
        self.assertEqual(decide.current_reason(st), 'stopped by command')
        st = {'status': 'finished', 'goal': os.path.join(self.tmp, 'gone.md'), 'finished_reason': 'needs you: U1: x'}
        self.assertEqual(decide.current_reason(st), 'needs you: U1: x')  # goal gone: the saved text


if __name__ == '__main__':
    unittest.main()
