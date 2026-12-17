"""s61: `nightlane answer <id>` on a lane that has already landed only records the answer.

A landed lane (its branch squashed into the base, its worktree removed) has nothing to run in: resuming it starts a
cycle with no worktree and writes a spurious failing hand-off. The answer is recorded, nothing is resumed, and the
reply names the landed sha and points to a new lane. A lane whose worktree is gone but that is not recorded as landed
is not resumed either, and the reply says why. A finished lane whose worktree is still there keeps today's behaviour.
The dashboard's answer form and the CLI give the same reply.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib, datetime as dt, io, os, shutil, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from _fsutil import _r, _w  # noqa: E402

from nightlane import ask, backends, dashboard_serve  # noqa: E402
from nightlane import core as ap  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

AT = dt.datetime(2026, 12, 2, 11, 30)
LATER = dt.datetime(2026, 12, 2, 12, 5)
SHA = '4f2c9e1a7b3d5e6f8091a2b3c4d5e6f708192a3b'
GOAL = '# demo\n\n## Units\n\n- [x] U1 first done: abc1234\n- [x] U2 second done: def5678\n'
PROGRESS = '# progress\n\n### cycle 2 — U2\n**Next:** done\n'
ENV = {'NIGHTLANE_DRY_SPAWN': '1', 'NIGHTLANE_LANG': 'en'}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.state)
        for p in (mock.patch.object(ap, 'STATE_DIR', self.state), mock.patch.dict(os.environ, ENV),
                  mock.patch.object(ap, 'keep_awake', lambda st: None)):
            p.start()
            self.addCleanup(p.stop)
        for k in ('NIGHTLANE_LANE', 'NIGHTLANE_SPAWN', 'NIGHTLANE_CRASH_AT'):
            os.environ.pop(k, None)
        self.wt = os.path.join(self.tmp, 'worktrees', 'demo')
        os.makedirs(self.wt)
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-demo.md')
        _w(self.goal, GOAL)
        self.progress = os.path.join(self.tmp, 'NIGHTLANE-demo-PROGRESS.md')
        _w(self.progress, PROGRESS)
        # the agent still answers in its tab: before the fix this alone was enough to resume the lane
        self.fake = FakeBackend(ready={'LANE-A': 'idle'}, agents={'LANE-A': 'agent'}, tabs={'LANE-A'})
        backends.use(self.fake)
        self.addCleanup(backends.use, None)
        self.lane(status='running', cycle_started=100.0)
        self.qid = ask.ask('Keep the old flag name?', ['yes', 'no'], 1, lane='LANE-A', at=AT)

    def lane(self, **kw):
        st = dict(ap.load('LANE-A') or {}, **{'status': 'running', 'goal': self.goal, 'progress': self.progress,
                                              'cycle': 2, 'max_cycles': 9, 'max_agents': 3, 'backend': 'fake',
                                              'deadline': '2026-12-02T19:00:00', 'branch': 'nightlane/demo',
                                              'repo': self.wt, 'worktree': self.wt})
        st.update(kw)
        ap.save(st, 'LANE-A')
        return st

    def finished(self, **kw):
        self.lane(status='finished', finished_reason='all units ticked', finished_at='2026-12-02T11:40:00',
                  summary_at=1.0, **kw)

    def landed(self):
        self.finished(landed={'into': 'wave6', 'sha': SHA, 'at': '2026-12-02T11:50:00', 'repo': self.tmp})
        shutil.rmtree(self.wt)

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = ask.answer_cli(argv, at=LATER)
        return rc, out.getvalue(), err.getvalue()

    def q(self):
        return next(q for q in ap.load('LANE-A')['questions'] if q['id'] == self.qid)

    def assert_not_resumed(self, spawn):
        spawn.assert_not_called()
        st = ap.load('LANE-A')
        self.assertEqual(st['status'], 'finished')
        self.assertNotIn('reopened', st)
        self.assertEqual(self.fake.sent(), [])  # nothing typed into the tab (no /clear, no resume prompt)


class LandedLane(Base):
    def test_answer_on_a_landed_lane_only_records_it(self):
        self.landed()
        with mock.patch.object(ap, 'spawn_next_cycle') as spawn:
            s, q, how = ask.answer(self.qid, '1', at=LATER)
        self.assertEqual((s, how), ('LANE-A', 'recorded'))
        self.assert_not_resumed(spawn)
        self.assertEqual(self.q()['answer'], 'yes')
        self.assertTrue(self.q()['answered'])
        self.assertEqual(_r(self.progress), PROGRESS)  # no hand-off and no answer line in the landed lane's files

    def test_the_cli_names_the_landed_sha_and_points_to_a_new_lane(self):
        self.landed()
        with mock.patch.object(ap, 'spawn_next_cycle') as spawn:
            rc, out, err = self.run_cli([self.qid, 'no'])
        self.assertEqual(rc, 0, err)
        self.assert_not_resumed(spawn)
        self.assertIn('already landed', out)
        self.assertIn(SHA[:7], out)
        self.assertIn('nothing resumed', out)
        self.assertIn('new lane', out)

    def test_a_held_landed_lane_is_not_resumed_either(self):
        self.landed()
        self.lane(status='blocked')
        with mock.patch.object(ap, 'spawn_next_cycle') as spawn:
            s, q, how = ask.answer(self.qid, '2', at=LATER)
        self.assertEqual(how, 'recorded')
        spawn.assert_not_called()
        self.assertEqual(ap.load('LANE-A')['status'], 'blocked')


class FinishedNotLanded(Base):
    def test_a_finished_lane_with_its_worktree_is_still_resumed(self):
        self.finished()
        with mock.patch.object(ap, 'spawn_next_cycle') as spawn:
            s, q, how = ask.answer(self.qid, '1', at=LATER)
        self.assertEqual(how, 'resumed')
        spawn.assert_called_once()
        self.assertEqual(ap.load('LANE-A')['status'], 'running')
        self.assertIn(f'Owner answered {self.qid}', _r(self.progress))


class WorktreeGone(Base):
    def test_a_lane_whose_worktree_is_gone_is_not_resumed_and_says_why(self):
        self.finished()
        shutil.rmtree(self.wt)
        with mock.patch.object(ap, 'spawn_next_cycle') as spawn:
            rc, out, err = self.run_cli([self.qid, '1'])
        self.assertEqual(rc, 0, err)
        self.assert_not_resumed(spawn)
        self.assertEqual(self.q()['answer'], 'yes')
        self.assertIn('worktree', out)
        self.assertIn(self.wt, out)
        self.assertIn('nothing resumed', out)


class ResumeRefuses(Base):
    """Every other revive path (supervisor wake, crash recovery, a typed `nightlane resume`) runs core's `resume`."""
    def resume(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {'NIGHTLANE_LANE': 'LANE-A'}), contextlib.redirect_stdout(out), \
                mock.patch.object(ap, 'spawn_next_cycle') as spawn:
            rc = ap.cli(['resume'])
        return rc, out.getvalue(), spawn

    def test_resume_refuses_a_landed_blocked_lane(self):
        self.landed()
        self.lane(status='blocked')
        rc, out, spawn = self.resume()
        self.assertEqual(rc, 1)
        spawn.assert_not_called()
        self.assertEqual(ap.load('LANE-A')['status'], 'blocked')
        self.assertIn('already landed', out)
        self.assertIn(SHA[:7], out)

    def test_resume_refuses_a_stalled_lane_whose_worktree_is_gone(self):
        self.lane(status='stalled')
        shutil.rmtree(self.wt)
        rc, out, spawn = self.resume()
        self.assertEqual(rc, 1)
        spawn.assert_not_called()
        self.assertEqual(ap.load('LANE-A')['status'], 'stalled')
        self.assertIn(self.wt, out)

    def test_resume_still_runs_a_stalled_lane_with_its_worktree(self):
        self.lane(status='stalled')
        rc, out, spawn = self.resume()
        self.assertEqual(rc, 0, out)
        spawn.assert_called_once()
        self.assertEqual(ap.load('LANE-A')['status'], 'running')


class DashboardAgrees(Base):
    def test_the_dashboard_form_and_the_cli_give_the_same_reply(self):
        self.landed()
        with mock.patch.object(ap, 'spawn_next_cycle') as spawn:
            code, reply = dashboard_serve.write('/answer', {'id': self.qid, 'text': '1'}, at=LATER)
        self.assertEqual(code, 200, reply)
        self.assert_not_resumed(spawn)
        self.assertEqual(reply['how'], 'recorded')
        self.assertIn(SHA[:7], reply['message'])
        # the same answer through the CLI on a second, identical question
        qid2 = ask.ask('Keep the old flag name?', ['yes', 'no'], 1, lane='LANE-A', at=AT)
        rc, out, err = self.run_cli([qid2, '1'])
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.strip().replace(qid2, 'Q'), reply['message'].replace(self.qid, 'Q'))


if __name__ == '__main__':
    unittest.main()
