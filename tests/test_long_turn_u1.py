"""fix-long-turn U1: a lane stuck inside ONE reply (a background shell loop: `Waiting for background work… (2h 10m)`)
is seen — the supervisor marks it `long_turn` after NIGHTLANE_LONG_TURN_MIN minutes, never types into it, never counts
or gives up on resumes while it is marked, and drops the mark when the reply ends. Fake screens, injected clock."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, shutil, sys, tempfile, unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, ROOT)
from nightlane import backends, supervisor as sup  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

T0 = 1_800_000_000.0  # the reply started here (cycle_started)
MIN = 60
BACKGROUND = ('✻ Deploy check running in the background\n'
              '  ⎿  Waiting for background work… (2h 10m 9s · ↓ 10.7k tokens)\n\n'
              '╭──────────────╮\n│ >            │\n╰──────────────╯\n')
BACKGROUND_NO_SECS = '  ⎿  Waiting for background work… (2h 10m)\n> \n'
FOOTER = '✻ Running tests… (31m 4s · ↑ 2.1k tokens · esc to interrupt)\n'
PROMPT = '╭──────────────╮\n│ >            │\n╰──────────────╯\n  ? for shortcuts\n'
DIALOG = ('Do you want to make this edit to supervisor.py?\n❯ 1. Yes\n  2. Yes, and don\'t ask again\n  3. No, and tell'
          ' Claude what to do differently (esc)\n')


class LongTurn(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.state, True)
        sd = os.path.join(self.state, 'supervisor')
        for obj, name, val in ((sup.ap, 'STATE_DIR', self.state), (sup, 'SUP_DIR', sd), (sup, 'LOG', os.path.join(sd, 'log')),
                               (sup, 'MEM', os.path.join(sd, 'mem.json')), (sup, 'QUEUE', os.path.join(sd, 'queue.json'))):
            p = mock.patch.object(obj, name, val)
            p.start()
            self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {'NIGHTLANE_LONG_TURN_MIN': ''})
        env.start()
        self.addCleanup(env.stop)
        self.fake = FakeBackend(ready={'LANE': 'idle'})  # cmux signals called the real background wait idle
        backends.use(self.fake)
        self.addCleanup(backends.use, None)
        self.resumed, self.notified = [], []
        for name, rec in (('run_resume', self.resumed),):
            p = mock.patch.object(sup, name, side_effect=lambda *a, rec=rec: rec.append(a))
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(sup.ap, 'notify', side_effect=lambda *a, **k: self.notified.append(a[0]))
        p.start()
        self.addCleanup(p.stop)
        self.m = {}

    def lane(self, cycle=3, **kw):
        st = {'status': 'running', 'goal': '/r/NIGHTLANE-a.md', 'cycle': cycle, 'cycle_started': T0,
              'heartbeat': int(T0), 'deadline': '2099-01-01T00:00:00'}
        st.update(kw)
        with open(os.path.join(self.state, 'LANE.json'), 'w') as f:
            json.dump(st, f)
        return st

    def tick(self, mins, screen, st=None):
        self.fake.screens['LANE'] = screen
        st = st or self.lane()
        with mock.patch.object(sup, 'last_activity', return_value=T0):
            sup.act('LANE', st, self.m, {}, T0 + mins * MIN)
        return self.m.get('long_turn')

    def log(self):
        with open(sup.LOG) as f:
            return f.read()

    # ---- the screen words
    def test_the_screen_words(self):
        self.assertEqual(backends.screen_busy(BACKGROUND), 'background')
        self.assertEqual(backends.screen_busy(BACKGROUND_NO_SECS), 'background')  # past an hour: no seconds shown
        self.assertEqual(backends.screen_busy(FOOTER), 'busy')
        self.assertIsNone(backends.screen_busy(PROMPT))
        self.assertIsNone(backends.screen_busy(DIALOG))
        self.assertIsNone(backends.screen_busy(None))
        self.assertIsNone(self.fake.turn_state('nobody'))  # an unreadable screen

    # ---- marked after the limit, not before
    def test_29_min_no_mark_31_min_mark(self):
        self.assertIsNone(self.tick(29, BACKGROUND))
        self.assertNotIn(('read_screen', 'LANE'), self.fake.calls)  # young reply: the screen is not even read
        mark = self.tick(31, BACKGROUND)
        self.assertEqual(mark, {'cycle': '3', 'since': T0, 'kind': 'background', 'told': T0 + 31 * MIN})  # U2: told
        self.assertIn('LONG TURN NIGHTLANE-a.md in LANE: cycle 3 has been inside one reply for 31 min (background)',
                      self.log())

    def test_the_working_footer_is_a_long_turn_too(self):
        self.assertEqual(self.tick(31, FOOTER)['kind'], 'busy')

    def test_an_idle_prompt_is_no_long_turn(self):
        self.assertIsNone(self.tick(31, PROMPT))

    def test_the_limit_comes_from_the_setting(self):
        os.environ['NIGHTLANE_LONG_TURN_MIN'] = '60'
        self.assertIsNone(self.tick(59, BACKGROUND))
        self.assertIsNotNone(self.tick(61, BACKGROUND))

    # ---- never typed into, never counted, never given up on
    def test_no_resume_and_no_give_up_while_marked(self):
        self.m.update(resumes={'3': sup.MAX_RESUMES})  # the real lane had used up its tries
        for mins in (31, 60, 130, 131):  # quiet past SILENT from 50 min on
            self.tick(mins, BACKGROUND)
        self.assertEqual(self.resumed, [])
        self.assertEqual(len(self.notified), 1)  # U2: one long-turn alert, never the resume give-up
        self.assertEqual([k.split(':')[0] for k in self.m.get('alerts')], ['long'])
        self.assertNotIn('draft or dialog', self.log())
        self.assertEqual(self.m['resumes'], {'3': sup.MAX_RESUMES})
        self.assertNotIn(('paste', 'LANE'), [c[:2] for c in self.fake.calls])

    def test_a_marked_lane_is_not_resumed_even_with_tries_left(self):
        self.tick(60, BACKGROUND)
        self.assertEqual(self.resumed, [])
        self.assertNotIn('resumes', self.m)

    # ---- the mark ends with the reply
    def test_the_mark_is_gone_after_a_stop(self):
        self.tick(31, BACKGROUND)
        self.assertIn('long_turn', self.m)
        # Stop → the next cycle starts at T0 + 32 min with a fresh cycle_started
        self.assertIsNone(self.tick(33, PROMPT, st=self.lane(cycle=4, cycle_started=T0 + 32 * MIN)))
        self.assertNotIn('long_turn', self.m)
        self.assertIn('LONG TURN over: NIGHTLANE-a.md cycle 3', self.log())

    def test_the_mark_is_gone_when_the_tab_shows_a_prompt_again(self):
        self.tick(31, BACKGROUND)
        self.assertIsNone(self.tick(32, PROMPT))
        self.assertNotIn('long_turn', self.m)

    def test_the_mark_is_gone_when_the_lane_finished(self):
        self.tick(31, BACKGROUND)
        self.tick(32, PROMPT, st=self.lane(status='finished'))
        self.assertNotIn('long_turn', self.m)

    def test_an_unreadable_screen_keeps_the_mark(self):
        self.tick(31, BACKGROUND)
        self.assertIsNotNone(self.tick(32, None))

    # ---- a real dialog still goes the old way
    def test_a_dialog_still_goes_the_old_way(self):
        self.m.update(resumes={'3': sup.MAX_RESUMES})
        self.assertIsNone(self.tick(130, DIALOG))
        self.assertIn('resume:NIGHTLANE-a.md:3', self.m['alerts'])
        self.assertIn('draft or dialog', self.log())

    def test_a_dialog_with_tries_left_is_resumed_as_before(self):
        self.tick(130, DIALOG)
        self.assertEqual(len(self.resumed), 1)

    def test_an_input_signal_is_alerted_as_before(self):
        self.fake.ready['LANE'] = 'input'
        self.tick(130, DIALOG)
        self.assertIn('input:NIGHTLANE-a.md:3', self.m['alerts'])
        self.assertEqual(self.resumed, [])


if __name__ == '__main__':
    unittest.main()
