"""GitHub issue #2 item 3: `nightlane answer <id>` reaches the lane meant.

A bare id is looked up in the lane the caller is in (NIGHTLANE_LANE, else the lane whose worktree holds the current
folder): found there → answered there; not there → refused with that lane's open ids, never sent on to another lane
that happens to have the id (on 14-15 Dec an answer meant for lane B went into lane A, finished days before, whose
ask0 was an unrelated question). `<lane>:<id>` still reaches any lane. Outside every lane nothing changes: a unique bare
id is answered, a shared one is refused as ambiguous. The 12-hex key of a manager ask in the hand-off file
(`<!-- nightlane:ask <key> -->`) is an id too, answered and delivered the way a prose ask is.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib, datetime as dt, io, os, re, shutil, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from _fsutil import _r, _w  # noqa: E402

from nightlane import ask, backends, handoff  # noqa: E402
from nightlane import core as ap  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

AT = dt.datetime(2026, 12, 14, 11, 30)
LATER = dt.datetime(2026, 12, 15, 9, 5)
GOAL = '# {name}\n\n## Units\n\n- [x] U1 first done: abc1234\n- [ ] U2 second\n'
PROGRESS_A = '# progress\n\n### cycle 3 — U2\n**Ask:** Rename the old export flag? (recommended: no)\n**Next:** U2\n'
PROGRESS_B = '# progress\n\n### cycle 1 — U1\n**Next:** U2\n'
MANAGER_Q = "Lane x still edits nightlane/run.py: wait for it to land before U3?"
ENV = {'NIGHTLANE_DRY_SPAWN': '1', 'NIGHTLANE_LANG': 'en', 'NIGHTLANE_NO_NOTIFY': '1'}


class Lanes(unittest.TestCase):
    """Lane A: finished days ago, worktree gone, an open prose ask0. Lane B: running, its own open question."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.state)
        for p in (mock.patch.object(ap, 'STATE_DIR', self.state), mock.patch.dict(os.environ, ENV),
                  mock.patch.object(ap, 'keep_awake', lambda st: None), mock.patch.object(ap, 'notify')):
            p.start()
            self.addCleanup(p.stop)
        for k in ('NIGHTLANE_LANE', 'NIGHTLANE_SPAWN', 'NIGHTLANE_CRASH_AT'):
            os.environ.pop(k, None)
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.tmp)  # outside every lane's worktree unless a test moves in
        self.fake = FakeBackend(ready={'LANE-B': 'idle'}, agents={'LANE-B': 'agent'}, tabs={'LANE-B'})
        backends.use(self.fake)
        self.addCleanup(backends.use, None)
        self.files = {}
        for s, name, prog in (('LANE-A', 'old', PROGRESS_A), ('LANE-B', 'new', PROGRESS_B)):
            wt = os.path.join(self.tmp, 'worktrees', name)
            os.makedirs(wt)
            goal, progress = os.path.join(wt, f'NIGHTLANE-{name}.md'), os.path.join(wt, f'NIGHTLANE-{name}-PROGRESS.md')
            _w(goal, GOAL.format(name=name))
            _w(progress, prog)
            self.files[s] = {'wt': wt, 'goal': goal, 'progress': progress}
            self.lane(s)
        # lane A finished on 9 Dec and its worktree is gone; its goal and progress are kept elsewhere (history)
        keep = os.path.join(self.tmp, 'kept')
        os.makedirs(keep)
        for k in ('goal', 'progress'):
            dst = os.path.join(keep, os.path.basename(self.files['LANE-A'][k]))
            shutil.copy(self.files['LANE-A'][k], dst)
            self.files['LANE-A'][k] = dst
        self.lane('LANE-A', status='finished', finished_reason='max cycles', finished_at='2026-12-09T18:00:00',
                  summary_at=1.0, goal=self.files['LANE-A']['goal'], progress=self.files['LANE-A']['progress'])
        shutil.rmtree(self.files['LANE-A']['wt'])
        self.b_q = ask.ask('Which port should the page use?', lane='LANE-B', at=AT)

    def lane(self, s, **kw):
        f = self.files[s]
        st = dict(ap.load(s) or {}, **{'status': 'running', 'goal': f['goal'], 'progress': f['progress'], 'cycle': 2,
                                       'max_cycles': 9, 'max_agents': 3, 'backend': 'fake',
                                       'deadline': '2026-12-15T19:00:00', 'branch': f'nightlane/{s.lower()}',
                                       'repo': f['wt'], 'worktree': f['wt']})
        st.update(kw)
        ap.save(st, s)
        return st

    def run_cli(self, argv, lane=None):
        out, err = io.StringIO(), io.StringIO()
        env = {'NIGHTLANE_LANE': lane} if lane else {}
        with mock.patch.dict(os.environ, env), mock.patch.object(ap, 'spawn_next_cycle'), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = ask.answer_cli(argv, at=LATER)
        return rc, out.getvalue(), err.getvalue()

    def snapshot_a(self):
        return ap.load('LANE-A'), _r(self.files['LANE-A']['progress'])

    def answered(self, s, qid):
        return [q for q in ap.load(s).get('questions') or [] if q.get('id') == qid and q.get('answered')]


class BareIdInsideALane(Lanes):
    def assert_refused_for_b(self, rc, err, before):
        self.assertNotEqual(rc, 0)
        self.assertIn('LANE-B', err)
        self.assertIn('ask0', err)
        self.assertIn(self.b_q, err)  # B's open ids, so the caller sees what it can answer
        self.assertEqual(self.snapshot_a(), before)  # nothing written into lane A
        self.assertEqual(self.fake.sent(), [])

    def test_an_id_only_another_lane_has_is_refused_with_nightlane_lane(self):
        before = self.snapshot_a()
        rc, out, err = self.run_cli(['ask0', 'go ahead'], lane='LANE-B')
        self.assert_refused_for_b(rc, err, before)

    def test_an_id_only_another_lane_has_is_refused_from_inside_the_worktree(self):
        before = self.snapshot_a()
        os.chdir(os.path.join(self.files['LANE-B']['wt']))
        rc, out, err = self.run_cli(['ask0', 'go ahead'])
        self.assert_refused_for_b(rc, err, before)

    def test_a_subfolder_of_the_worktree_counts_as_inside(self):
        before = self.snapshot_a()
        sub = os.path.join(self.files['LANE-B']['wt'], 'tests')
        os.makedirs(sub)
        os.chdir(sub)
        rc, out, err = self.run_cli(['ask0', 'go ahead'])
        self.assert_refused_for_b(rc, err, before)

    def test_the_callers_own_id_wins_over_another_lanes_same_id(self):
        st = ap.load('LANE-A')
        st['questions'] = [{'id': self.b_q, 'question': 'Old unrelated question?', 'options': [],
                            'recommended': None, 'since': '2026-12-09T10:00:00'}]
        ap.save(st, 'LANE-A')
        before = self.snapshot_a()
        rc, out, err = self.run_cli([self.b_q, '8123'], lane='LANE-B')
        self.assertEqual(rc, 0, err)
        self.assertEqual(len(self.answered('LANE-B', self.b_q)), 1)
        self.assertEqual(self.answered('LANE-B', self.b_q)[0]['answer'], '8123')
        self.assertEqual(self.snapshot_a(), before)

    def test_the_callers_own_prose_id_wins_too(self):
        _w(self.files['LANE-B']['progress'], PROGRESS_B + '**Ask:** Keep the page on port 8123?\n')
        before = self.snapshot_a()
        rc, out, err = self.run_cli(['ask0', 'yes'], lane='LANE-B')
        self.assertEqual(rc, 0, err)
        self.assertNotIn('more than one lane', err)
        self.assertEqual(self.answered('LANE-B', 'ask0')[0]['question'], 'Keep the page on port 8123?')
        self.assertEqual(self.snapshot_a(), before)

    def test_lane_colon_id_still_reaches_another_lane(self):
        rc, out, err = self.run_cli(['LANE-A:ask0', 'no'], lane='LANE-B')
        self.assertEqual(rc, 0, err)
        q = self.answered('LANE-A', 'ask0')
        self.assertEqual(len(q), 1)
        self.assertEqual(q[0]['question'], 'Rename the old export flag? (recommended: no)')
        self.assertEqual(q[0]['answer'], 'no')

    def test_the_pages_answer_is_not_scoped_to_the_servers_folder(self):
        # the dashboard server may have been started from inside lane B's worktree: the page's id names its own lane
        from nightlane import dashboard_serve
        qa = ask.ask('Drop the old export flag?', lane='LANE-A', at=AT)
        os.chdir(self.files['LANE-B']['wt'])
        with mock.patch.object(ap, 'spawn_next_cycle'), contextlib.redirect_stderr(io.StringIO()):
            code, body = dashboard_serve.write('/answer', {'id': qa, 'text': 'yes'}, at=LATER)
        self.assertEqual(code, 200, body)
        self.assertEqual(body['lane'], 'LANE-A')
        self.assertEqual(self.answered('LANE-A', qa)[0]['answer'], 'yes')

    def test_an_unknown_nightlane_lane_falls_back_to_today(self):
        rc, out, err = self.run_cli(['ask0', 'no'], lane='MANAGER-TAB')
        self.assertEqual(rc, 0, err)
        self.assertEqual(len(self.answered('LANE-A', 'ask0')), 1)


class SurfaceOfAFinishedLane(Lanes):
    """tmux reuses pane ids: lane A, finished on 9 Dec, was recorded on the pane id this tab has now. Its id is not
    the caller's lane; only a live or held lane's surface is trusted, then the cwd, then the lookup outside lanes."""

    def setUp(self):
        super().setUp()
        _w(self.files['LANE-B']['progress'], PROGRESS_B + '**Ask:** Keep the page on port 8123?\n')  # B has ask0 too
        p = mock.patch.object(ap, 'surface', return_value='LANE-A')
        p.start()
        self.addCleanup(p.stop)

    def test_outside_every_worktree_a_shared_id_is_ambiguous_not_answered_in_the_finished_lane(self):
        before = self.snapshot_a()
        rc, out, err = self.run_cli(['ask0', 'no'])
        self.assertEqual(rc, 2, err)
        self.assertIn('more than one lane', err)
        self.assertEqual(self.snapshot_a(), before)
        self.assertEqual(self.answered('LANE-B', 'ask0'), [])

    def test_inside_lane_bs_worktree_the_id_is_answered_in_b(self):
        before = self.snapshot_a()
        os.chdir(self.files['LANE-B']['wt'])
        rc, out, err = self.run_cli(['ask0', 'yes'])
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.answered('LANE-B', 'ask0')[0]['question'], 'Keep the page on port 8123?')
        self.assertEqual(self.snapshot_a(), before)

    def test_a_held_lanes_surface_is_still_trusted(self):
        self.lane('LANE-A', status='blocked', goal=self.files['LANE-A']['goal'],
                  progress=self.files['LANE-A']['progress'])
        rc, out, err = self.run_cli(['ask0', 'no'])
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.answered('LANE-A', 'ask0')[0]['question'], 'Rename the old export flag? (recommended: no)')
        self.assertEqual(self.answered('LANE-B', 'ask0'), [])


class BareIdOutsideEveryLane(Lanes):
    def test_a_unique_bare_id_is_answered_as_today(self):
        rc, out, err = self.run_cli(['ask0', 'no'])
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.answered('LANE-A', 'ask0')[0]['answer'], 'no')

    def test_a_shared_bare_id_is_refused_as_ambiguous(self):
        _w(self.files['LANE-B']['progress'], PROGRESS_B + '**Ask:** Keep the page on port 8123?\n')
        rc, out, err = self.run_cli(['ask0', 'no'])
        self.assertEqual(rc, 2)
        self.assertIn('more than one lane', err)
        self.assertIn('LANE-A:ask0', err)
        self.assertIn('LANE-B:ask0', err)
        self.assertEqual(self.answered('LANE-A', 'ask0'), [])
        self.assertEqual(self.answered('LANE-B', 'ask0'), [])


class ManagerAskKey(Lanes):
    def setUp(self):
        super().setUp()
        _w(self.files['LANE-B']['progress'], PROGRESS_B + f'**Ask(manager):** {MANAGER_Q}\n')
        path = handoff.write_asks('LANE-B', ap.load('LANE-B'), state_dir=self.state, at=AT)
        self.assertTrue(path, 'the manager ask was not written to a hand-off file')
        keys = re.findall(r'<!-- nightlane:ask ([0-9a-f]{12}) -->', _r(path))
        self.assertEqual(len(keys), 1)
        self.key = keys[0]
        self.assertEqual(self.key, handoff.ask_key(ap.load('LANE-B'), MANAGER_Q))

    def test_the_key_answers_a_finished_lane_in_its_progress_file(self):
        self.fake.agents['LANE-B'] = 'gone'
        self.fake.tabs.discard('LANE-B')
        self.lane('LANE-B', status='finished', finished_reason='max cycles', finished_at='2026-12-14T18:00:00',
                  summary_at=1.0)
        before = self.snapshot_a()
        rc, out, err = self.run_cli([self.key, 'wait for it'])
        self.assertEqual(rc, 0, err)
        q = self.answered('LANE-B', self.key)
        self.assertEqual(len(q), 1)
        self.assertEqual(q[0]['answer'], 'wait for it')
        self.assertEqual(q[0]['question'], MANAGER_Q)
        prog = _r(self.files['LANE-B']['progress'])
        self.assertIn(f'Owner answered {self.key} ({MANAGER_Q}): wait for it', prog)
        self.assertEqual(self.snapshot_a(), before)

    def test_the_key_is_typed_into_an_idle_lane_mid_cycle(self):
        self.lane('LANE-B', cycle_started=100.0, ended_cycle_started=None)
        rc, out, err = self.run_cli([self.key, 'wait for it'], lane='LANE-B')
        self.assertEqual(rc, 0, err)
        pastes = [c[2] for c in self.fake.sent() if c[0] == 'paste']
        self.assertEqual(pastes, [f'Owner answered {self.key} ({MANAGER_Q}): wait for it'])
        self.assertEqual(self.answered('LANE-B', self.key)[0]['delivered'], 'typed')

    def test_the_key_is_answered_once(self):
        self.lane('LANE-B', cycle_started=100.0, ended_cycle_started=None)
        self.assertEqual(self.run_cli([self.key, 'wait for it'])[0], 0)
        rc, out, err = self.run_cli([self.key, 'go on'])
        self.assertEqual(rc, 1)
        self.assertIn('already answered', err)

    def test_an_unknown_key_says_unknown(self):
        rc, out, err = self.run_cli(['0123456789ab', 'wait for it'])
        self.assertEqual(rc, 2)
        self.assertIn('no open question', err)
        self.assertEqual(self.answered('LANE-B', '0123456789ab'), [])


class OneQuestionOneAnswer(Lanes):
    """An owner **Ask:** about another lane's work is listed as ask<i> and also goes to the hand-off with a key: one
    question, two ids. Answered by either, it is answered: the other id says so, and neither is listed as open."""
    OTHER = "Should U2 wait for the other lane's fix to run.py?"

    def setUp(self):
        super().setUp()
        _w(self.files['LANE-B']['progress'], PROGRESS_B + f'**Ask:** {self.OTHER}\n')
        st = ap.load('LANE-B')
        self.key = handoff.ask_key(st, self.OTHER)
        self.assertEqual(handoff.manager_asks(st), [self.OTHER])  # it is a manager ask ...
        self.assertIn('ask0', ask.open_ids(st))  # ... and an owner ask0
        self.assertIn(self.key, ask.open_ids(st))

    def assert_once(self, first, second):
        self.assertEqual(self.run_cli([first, 'yes, wait'], lane='LANE-B')[0], 0)
        rc, out, err = self.run_cli([second, 'no, go on'], lane='LANE-B')
        self.assertEqual(rc, 1, err)
        self.assertIn('already answered', err)
        self.assertIn('yes, wait', err)
        qs = [q for q in ap.load('LANE-B').get('questions') or [] if q.get('prose') and q.get('answered')]
        self.assertEqual([(q['id'], q['answer']) for q in qs], [(first, 'yes, wait')])
        self.assertEqual([c[2] for c in self.fake.sent() if c[0] == 'paste'
                          and 'no, go on' in c[2]], [])  # the agent never gets a second, different answer
        ids = ask.open_ids(ap.load('LANE-B'))
        self.assertNotIn('ask0', ids)
        self.assertNotIn(self.key, ids)
        self.assertIn(self.b_q, ids)

    def test_answered_as_ask0_its_key_is_answered_too(self):
        self.assert_once('ask0', self.key)

    def test_answered_by_its_key_ask0_is_answered_too(self):
        self.assert_once(self.key, 'ask0')

    def test_the_hand_offs_unit_prefix_is_the_same_question(self):
        self.assertTrue(ask._same_question('U3: Wait for `run.py` to land?', 'wait for run.py to land'))
        self.assertFalse(ask._same_question('U3: Wait for run.py to land?', 'Wait for core.py to land?'))


if __name__ == '__main__':
    unittest.main()
