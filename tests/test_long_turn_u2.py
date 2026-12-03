"""fix-long-turn U2: a lane stuck inside one reply is said plainly — one alert per long turn (again at most every
2 h), and `nightlane status [--all]`, the dashboard and the morning report show `stuck in one reply · N min`.
Fake screens, injected clock, temp state dir."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib, io, json, os, shutil, sys, tempfile, unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, ROOT)
from nightlane import backends, core, dashboard_data, dashboard_page, i18n, report, supervisor as sup  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

T0 = 1_800_000_000.0
MIN = 60
BACKGROUND = '  ⎿  Waiting for background work… (2h 10m)\n> \n'


class LongTurnSaid(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.state, True)
        sd = os.path.join(self.state, 'supervisor')
        os.makedirs(sd)
        for obj, name, val in ((core, 'STATE_DIR', self.state), (sup, 'SUP_DIR', sd), (sup, 'LOG', os.path.join(sd, 'log')),
                               (sup, 'MEM', os.path.join(sd, 'mem.json')), (sup, 'QUEUE', os.path.join(sd, 'queue.json'))):
            p = mock.patch.object(obj, name, val)
            p.start()
            self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {'NIGHTLANE_LONG_TURN_MIN': '', 'NIGHTLANE_LANG': 'en'})
        env.start()
        self.addCleanup(env.stop)
        self.fake = FakeBackend(ready={'LANE': 'idle'})
        self.fake.screens['LANE'] = BACKGROUND
        backends.use(self.fake)
        self.addCleanup(backends.use, None)
        self.resumed, self.notified = [], []
        for obj, name, rec in ((sup, 'run_resume', self.resumed), (sup.ap, 'notify', self.notified)):
            p = mock.patch.object(obj, name, side_effect=lambda *a, rec=rec, **k: rec.append(a))
            p.start()
            self.addCleanup(p.stop)
        self.m = {}
        self.st = {'status': 'running', 'goal': os.path.join(self.state, 'NIGHTLANE-mail.md'), 'cycle': 3,
                   'max_cycles': 12, 'cycle_started': T0, 'heartbeat': int(T0), 'deadline': '2099-01-01T00:00:00'}
        with open(os.path.join(self.state, 'LANE.json'), 'w') as f:
            json.dump(self.st, f)

    def tick(self, mins):
        with mock.patch.object(sup, 'last_activity', return_value=T0):
            sup.act('LANE', self.st, self.m, {}, T0 + mins * MIN)
        with open(sup.MEM, 'w') as f:  # what the supervisor's run loop saves after the tick
            json.dump({'LANE': self.m}, f)

    def alerts(self):
        return [k for k in self.m.get('alerts', []) if k.startswith('long:')]

    # ---- the alert
    def test_one_alert_at_31_none_at_60_one_more_after_2_h(self):
        self.tick(29)
        self.assertEqual(self.alerts(), [])
        self.tick(31)
        self.assertEqual(len(self.alerts()), 1)
        self.assertEqual(len(self.notified), 1)
        self.tick(60)
        self.tick(150)
        self.assertEqual(len(self.alerts()), 1)  # 2 h after 31 min is 151 min
        self.tick(151)
        self.assertEqual(len(self.alerts()), 2)
        self.assertEqual(len(self.notified), 2)
        self.assertEqual(self.resumed, [])  # nothing typed into it, ever

    def test_the_words_say_what_and_what_to_do(self):
        self.tick(45)
        msg = self.notified[0][0]
        self.assertIn('NIGHTLANE-mail.md has been inside one reply for 45 min', msg)
        self.assertIn("the screen says 'Waiting for background work', usually a background loop/sleep (deploy or CI poll)",
                      msg)
        self.assertIn('Nothing was typed into it. Look at the tab, or press Esc there to end the turn.', msg)
        self.assertNotIn('draft or dialog', msg)
        self.assertIn('NIGHTLANE-mail.md has been inside one reply for 45 min', self.m['wake'])  # the manager tab
        self.assertIn('tab LANE', self.m['wake'])

    def test_a_working_footer_says_so(self):
        self.fake.screens['LANE'] = '✻ Running tests… (31m 4s · ↑ 2.1k tokens · esc to interrupt)\n'
        self.tick(31)
        self.assertIn('the screen shows it still working', self.notified[0][0])

    def test_a_new_reply_is_a_new_long_turn(self):
        self.tick(31)
        self.st['cycle_started'] = T0 + 40 * MIN  # a resume landed: a new reply
        self.tick(72)
        self.assertEqual(len(self.alerts()), 2)

    # ---- status, dashboard, report
    def status(self, *args):
        out = io.StringIO()
        with mock.patch.object(core.time, 'time', return_value=T0 + 45 * MIN), contextlib.redirect_stdout(out), \
                mock.patch.object(core, 'load', return_value=self.st), mock.patch.object(core, 'units_label',
                                                                                          return_value='0/4 units'):
            core.cli(['status', *args])
        return out.getvalue()

    def test_status_and_status_all(self):
        self.tick(31)
        with mock.patch.dict(os.environ, {'NIGHTLANE_LANE': 'LANE'}):
            one = self.status()
            every = self.status('--all')
        self.assertIn('stuck in one reply · 45 min', one.splitlines()[1])
        row = next(l for l in every.splitlines() if 'NIGHTLANE-mail.md' in l)
        self.assertIn('stuck in one reply · 45 min', row)

    def test_no_line_without_a_mark_or_after_the_reply(self):
        with mock.patch.dict(os.environ, {'NIGHTLANE_LANE': 'LANE'}):
            self.assertNotIn('stuck', self.status())
        self.tick(31)
        self.st['cycle'] = 4  # the cycle ended; the supervisor has not looked again yet: the old mark is stale
        with mock.patch.dict(os.environ, {'NIGHTLANE_LANE': 'LANE'}):
            self.assertNotIn('stuck', self.status())

    def test_dashboard(self):
        self.tick(31)
        model = dashboard_data.build(self.state, at=T0 + 45 * MIN)
        lane = model['lanes'][0]
        self.assertEqual(lane['long_turn']['min'], 45)
        item = next(a for a in model['attention'] if a['kind'] == 'long_turn')
        self.assertEqual(item['message'], 'stuck in one reply · 45 min')
        self.assertIn('press Esc', item['command'])
        html = dashboard_page.now_card(model, lane, T0 + 45 * MIN)
        self.assertIn('stuck in one reply · 45 min', html)
        self.assertIn('tek bir yanıtta takılı · 45 dk', html)

    def test_morning_report_lists_it_under_needs_you(self):
        self.tick(31)
        with mock.patch.object(report.time, 'time', return_value=T0 + 45 * MIN):
            r = report.lane_report('LANE', self.st, self.state)
        self.assertEqual(r['outcome'], 'r_needs_stuck')
        self.assertTrue(report.needs_you(r))
        text = report.render([r], lang='en', at=T0 + 45 * MIN, width=200)
        self.assertIn('needs you: stuck in one reply · 45 min', text)
        self.assertIn('1 needs you: NIGHTLANE-mail', text)

    def test_strings_in_both_languages(self):
        for key in ('sup.long_turn', 'sup.long_turn_bg', 'sup.long_turn_busy', 'lane.long_turn',
                    'report.r_needs_stuck'):
            self.assertIn(key, i18n.STRINGS['en'])
            self.assertIn(key, i18n.STRINGS['tr'])
        self.assertEqual(i18n.t('lane.long_turn', 'tr', min=45), 'tek bir yanıtta takılı · 45 dk')


if __name__ == '__main__':
    unittest.main()
