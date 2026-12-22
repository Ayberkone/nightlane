"""A lane that says DONE with units open because it could not push (no --allow-push) finishes
as 'blocked: needs --allow-push', not 'model reported DONE' — and the status, report and hand-off say so."""
import json, os, subprocess, sys, tempfile, time, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _r, _rj, _w  # noqa: E402

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
HOOK = os.path.join(ROOT, 'nightlane', 'core.py')
sys.path.insert(0, ROOT)


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True).stdout.strip()


class DoneWithoutPush(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.home = tempfile.mkdtemp()
        self.repo = os.path.realpath(tempfile.mkdtemp())
        git(self.repo, 'init', '-q')
        git(self.repo, 'config', 'user.email', 't@example.invalid'); git(self.repo, 'config', 'user.name', 'T')
        git(self.repo, 'config', 'commit.gpgsign', 'false')
        _w(os.path.join(self.repo, 'f.txt'), 'x\n'); git(self.repo, 'add', 'f.txt'); git(self.repo, 'commit', '-q', '-m', 'first')
        self.env = dict(os.environ, HOME=self.home, NIGHTLANE_STATE_DIR=self.tmp, CMUX_SURFACE_ID='SURF-U1',
                        NIGHTLANE_DRY_SPAWN='1', NIGHTLANE_NO_NOTIFY='1')
        for k in ('NIGHTLANE_RUN', 'CLAUDE_CODE_RETRY_WATCHDOG'):
            self.env.pop(k, None)
        self.goal = os.path.join(self.repo, 'NIGHTLANE-x.md')
        _w(self.goal, '# goal\n- [x] U1 a\n- [ ] U2 b\n- [ ] U3 c\n')
        self.progress = self.goal[:-3] + '-PROGRESS.md'

    def start(self, *extra):
        r = self.run_('start', self.goal, *extra)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def run_(self, *args, stdin=''):
        return subprocess.run([sys.executable, HOOK, *args], input=stdin, capture_output=True, text=True,
                              env=self.env, cwd=self.repo)

    def state(self):
        return _rj(os.path.join(self.tmp, 'SURF-U1.json'))

    def push(self):
        r = self.run_('hook-bash', stdin=json.dumps({'tool_name': 'Bash', 'tool_input': {'command': 'git push origin HEAD'}}))
        self.assertIn('deny', r.stdout)

    def done(self, note='Result: U1 done.'):
        _w(self.progress, f'### entry\n{note}\n**Next:** U2\n', 'a')
        time.sleep(0.01)
        r = self.run_('hook-stop', stdin=json.dumps({'last_assistant_message': f'reply {time.time_ns()}\nNIGHTLANE: DONE',
                                                     'cwd': self.repo, 'session_id': f'sess-{time.time_ns()}'}))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return self.state()

    def test_blocked_push_then_done_with_open_units_is_blocked(self):
        self.start()
        self.push()
        st = self.done()
        self.assertEqual(st['status'], 'finished')
        self.assertEqual(st['finished_reason'], 'blocked: needs --allow-push')

    def test_progress_saying_push_was_denied_counts_too(self):
        self.start()
        st = self.done('Result: the rest needs a push, and git push was denied (no --allow-push).')
        self.assertEqual(st['finished_reason'], 'blocked: needs --allow-push')

    def test_done_with_open_units_and_no_push_talk_is_not_done(self):
        # a lane is never called done with work open: it goes on (it ends on its limits or no progress, never DONE)
        self.start()
        st = self.done()
        self.assertEqual(st['status'], 'running')
        self.assertNotIn('finished_reason', st)
        self.assertIn('DONE refused — U2, U3 still open', _r(os.path.join(self.tmp, 'SURF-U1.log')))

    def test_allow_push_lane_is_never_blocked_for_push(self):
        self.start('--allow-push')
        st = self.done('Result: git push was denied by the remote.')
        self.assertEqual(st['status'], 'running')  # open units: not done, and not "blocked: needs --allow-push"
        self.assertNotEqual(st.get('finished_reason'), 'blocked: needs --allow-push')

    def test_all_units_ticked_is_not_blocked(self):
        self.start()
        self.push()
        _w(self.goal, '# goal\n- [x] U1 a\n- [x] U2 b\n- [x] U3 c\n')
        st = self.done()
        self.assertNotEqual(st.get('finished_reason'), 'blocked: needs --allow-push')

    def test_report_and_handoff_say_it(self):
        from nightlane import core, report
        st = {'status': 'finished', 'finished_reason': core.PUSH_BLOCKED, 'goal': self.goal}
        g = {'open': 2, 'actionable': 2, 'blocked': 0, 'owner_questions': [], 'total': 3, 'units': []}
        v, args = report.verdict(st, g)
        self.assertEqual((v, args), ('blocked', {'why': 'needs --allow-push'}))
        self.assertIn(v, report.NEEDS_YOU)
        from nightlane import handoff
        self.assertIn('(blocked: needs --allow-push)', handoff.heading(dict(st, finished_at='2026-12-03T12:00:00')))

    def test_unit_helper(self):
        from nightlane import core
        self.assertTrue(core.PUSH_NEED_RE.search('git push was denied'))
        self.assertTrue(core.PUSH_NEED_RE.search('needs a push to origin'))
        self.assertTrue(core.PUSH_NEED_RE.search('restart with --allow-push'))
        self.assertFalse(core.PUSH_NEED_RE.search('pushed the button on the dashboard layout'))


if __name__ == '__main__':
    unittest.main()
