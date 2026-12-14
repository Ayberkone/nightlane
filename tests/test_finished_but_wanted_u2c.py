"""U2c (finished-but-wanted): a lane the owner revives after its deadline, with units open, gets a fresh window.

Real cases (5, 16, 17, 19): a lane's deadline ran out while it could not work; the owner typed "continue" in its tab
(pause, then unpause re-runs the cycle) or pasted the marker, the lane ran ONE cycle and finished "deadline reached"
with units open. Fake state and goal, no agent, no tab, no sleep."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import datetime as dt, io, json, os, shutil, sys, tempfile, unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, ROOT)
from nightlane import core  # noqa: E402

GOAL_OPEN = "# g\n\n## Units\n\n- [x] U1 One. done: abc1234\n- [ ] U2 Two.\n  - verify: true\n"
GOAL_DONE = "# g\n\n## Units\n\n- [x] U1 One. done: abc1234\n- [x] U2 Two. done: abc1235\n"


class Base(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.state, True)
        for obj, name, val in ((core, 'STATE_DIR', self.state),):
            p = mock.patch.object(obj, name, val)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ, {'CMUX_SURFACE_ID': 'LANE', 'NIGHTLANE_STATE_DIR': self.state})
        p.start()
        self.addCleanup(p.stop)
        for name in ('notify', 'spawn_next_cycle', 'keep_awake', 'event'):
            p = mock.patch.object(core, name)
            p.start()
            self.addCleanup(p.stop)
        self.spawn = core.spawn_next_cycle
        self.now = dt.datetime.now().replace(microsecond=0)

    def put(self, goal_text, past=True, **kv):
        goal = os.path.join(self.state, 'NIGHTLANE-a.md')
        with open(goal, 'w') as fh:
            fh.write(goal_text)
        start = self.now - dt.timedelta(hours=10)
        dl = start + dt.timedelta(hours=6) if past else self.now + dt.timedelta(hours=1)
        st = {'status': 'running', 'goal': goal, 'progress': goal + '.p', 'cycle': 5, 'max_cycles': 25,
              'deadline': dl.isoformat(timespec='seconds'), 'started': start.isoformat(timespec='seconds'),
              'surface': 'LANE', 'backend': 'cmux'}
        st.update(kv)
        core.save(st, 'LANE')
        return st

    def deadline(self):
        return dt.datetime.fromisoformat(core.load('LANE')['deadline'])

    def lane_log(self):
        p = os.path.join(self.state, 'LANE.log')
        if not os.path.exists(p):
            return ''
        with open(p) as fh:
            return fh.read()

    def cli(self, *argv):
        with mock.patch.object(sys, 'stdout', io.StringIO()):
            return core.cli(list(argv))

    def prompt(self, text):
        with mock.patch.object(sys, 'stdin', io.StringIO(json.dumps({'prompt': text}))), \
                mock.patch.object(sys, 'stdout', io.StringIO()):
            core.cli(['hook-prompt'])


class RevivePastDeadline(Base):
    def test_unpause_after_the_owners_chat_gives_a_fresh_window(self):
        self.put(GOAL_OPEN, status='paused', owner_took=1, paused_from='running')
        self.cli('unpause')
        self.assertAlmostEqual((self.deadline() - self.now).total_seconds(), 6 * 3600, delta=60)
        self.assertEqual(core.load('LANE')['status'], 'running')
        self.assertTrue(self.spawn.called)
        self.assertRegex(self.lane_log(), r'deadline moved to \d\d:\d\d \(revived by unpause after the deadline '
                                          r'\d\d:\d\d with 1 units open: a fresh 360 min window\)')

    def test_unpause_with_a_continue_end_runs_the_next_cycle_not_finishes(self):
        self.put(GOAL_OPEN, status='paused', paused_end='CONTINUE', paused_from='running')
        with mock.patch.object(core, 'finish') as fin:
            self.cli('unpause')
        fin.assert_not_called()
        self.assertEqual(core.load('LANE')['cycle'], 6)
        self.assertIsNone(core.budget_left(core.load('LANE')))

    def test_resume_command_past_the_deadline_gives_a_fresh_window(self):
        self.put(GOAL_OPEN, status='stalled')
        self.cli('resume')
        self.assertGreater(self.deadline(), self.now + dt.timedelta(hours=5))
        self.assertIn('revived by command', self.lane_log())

    def test_pasted_continue_marker_gives_a_fresh_window(self):
        self.put(GOAL_OPEN)
        self.prompt('NIGHTLANE: CONTINUE')
        self.assertGreater(self.deadline(), self.now + dt.timedelta(hours=5))
        self.assertIn('revived by a typed CONTINUE', self.lane_log())


class NoFreshWindow(Base):
    def test_every_unit_done_keeps_the_passed_deadline(self):
        st = self.put(GOAL_DONE, status='paused', owner_took=1, paused_from='running')
        self.cli('unpause')
        self.assertEqual(core.load('LANE')['deadline'], st['deadline'])
        self.assertNotIn('deadline moved', self.lane_log())

    def test_before_the_deadline_nothing_moves(self):
        st = self.put(GOAL_OPEN, past=False, status='paused', owner_took=1, paused_from='running')
        self.cli('unpause')
        self.assertEqual(core.load('LANE')['deadline'], st['deadline'])

    def test_an_ordinary_owner_message_is_not_a_revive(self):
        st = self.put(GOAL_OPEN)
        self.prompt('what are you doing?')
        self.assertEqual(core.load('LANE')['deadline'], st['deadline'])


if __name__ == '__main__':
    unittest.main()
