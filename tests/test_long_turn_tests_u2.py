"""fix-long-turn-tests U2: a long reply whose command (tests, a build) still uses CPU is said as `running tests for
N min` / `running <cmd> for N min` in `nightlane status [--all]`, `nightlane supervisor status`, the dashboard and the
morning report (en + tr), is not a "needs you" item before the cap, and the alert after the cap names the command.
Fake screens, a faked busy command (no real process is read), injected clock, temp state dir."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _changelog  # noqa: E402
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib, io, json, os, shutil, sys, tempfile, unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, ROOT)
from nightlane import backends, core, dashboard_data, dashboard_page, i18n, report, supervisor as sup  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

T0 = 1_800_000_000.0
MIN = 60
WORKING = '✻ Running tests… (31m 4s · ↑ 2.1k tokens · esc to interrupt)\n'


class RunningTestsSaid(unittest.TestCase):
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
        env = mock.patch.dict(os.environ, {'NIGHTLANE_LONG_TURN_MIN': '', 'NIGHTLANE_LONG_TURN_CAP_MIN': '',
                                           'NIGHTLANE_LANG': 'en'})
        env.start()
        self.addCleanup(env.stop)
        self.fake = FakeBackend(ready={'LANE': 'idle'})
        self.fake.screens['LANE'] = WORKING
        backends.use(self.fake)
        self.addCleanup(backends.use, None)
        self.resumed, self.notified = [], []
        for obj, name, rec in ((sup, 'run_resume', self.resumed), (sup.ap, 'notify', self.notified)):
            p = mock.patch.object(obj, name, side_effect=lambda *a, rec=rec, **k: rec.append(a))
            p.start()
            self.addCleanup(p.stop)
        self.busy = 'tests'
        p = mock.patch.object(sup, 'busy_command', side_effect=lambda *a, **k: self.busy)
        p.start()
        self.addCleanup(p.stop)
        self.m = {}
        self.st = {'status': 'running', 'goal': os.path.join(self.state, 'NIGHTLANE-mail.md'), 'cycle': 3,
                   'max_cycles': 12, 'cycle_started': T0, 'heartbeat': int(T0), 'deadline': '2099-01-01T00:00:00'}
        with open(self.st['goal'], 'w') as f:
            f.write('# mail\n\n## Units\n\n- [ ] U1 send mail\n  - verify: `true`\n')
        with open(os.path.join(self.state, 'LANE.json'), 'w') as f:
            json.dump(self.st, f)

    def tick(self, mins):
        with mock.patch.object(sup, 'last_activity', return_value=T0):
            sup.act('LANE', self.st, self.m, {}, T0 + mins * MIN)
        with open(sup.MEM, 'w') as f:
            json.dump({'LANE': self.m}, f)

    def status(self, *args, mins=42):
        out = io.StringIO()
        with mock.patch.object(core.time, 'time', return_value=T0 + mins * MIN), contextlib.redirect_stdout(out), \
                mock.patch.dict(os.environ, {'NIGHTLANE_LANE': 'LANE'}), \
                mock.patch.object(core, 'load', return_value=self.st), \
                mock.patch.object(core, 'units_label', return_value='0/4 units'):
            core.cli(['status', *args])
        return out.getvalue()

    # ---- nightlane status
    def test_status_and_status_all_say_running_tests(self):
        self.tick(31)
        self.assertEqual(self.notified, [])
        one = self.status()
        self.assertIn('running tests for 42 min', one.splitlines()[1])
        self.assertNotIn('stuck', one)
        row = next(l for l in self.status('--all').splitlines() if 'NIGHTLANE-mail.md' in l)
        self.assertIn('running tests for 42 min', row)

    def test_another_command_is_named(self):
        self.busy = 'make'
        self.tick(31)
        self.assertIn('running make for 42 min', self.status())

    def test_idle_command_is_stuck_again(self):
        self.tick(31)
        self.busy = None
        self.tick(35)
        self.assertEqual(len(self.notified), 1)
        self.assertIn('stuck in one reply · 42 min', self.status())

    # ---- supervisor status
    def test_supervisor_status_lists_it(self):
        self.tick(31)
        lines = sup.running_lines(at=T0 + 42 * MIN)
        self.assertEqual(lines, ['  running tests for 42 min: NIGHTLANE-mail.md (tab LANE)'])
        out = io.StringIO()
        with mock.patch.object(sup, 'running_pid', return_value=None), mock.patch.object(sup.time, 'time',
                                                                                          return_value=T0 + 42 * MIN), \
                contextlib.redirect_stdout(out):
            sup.cli(['status'])
        self.assertIn('running tests for 42 min: NIGHTLANE-mail.md (tab LANE)', out.getvalue())

    def test_supervisor_status_skips_a_stuck_lane_and_a_stale_mark(self):
        self.busy = None
        self.tick(31)
        self.assertEqual(sup.running_lines(at=T0 + 42 * MIN), [])
        self.busy = 'tests'
        self.tick(32)
        self.st['cycle'] = 4  # the reply ended; the mark is stale
        with open(os.path.join(self.state, 'LANE.json'), 'w') as f:
            json.dump(self.st, f)
        self.assertEqual(sup.running_lines(at=T0 + 42 * MIN), [])

    # ---- dashboard
    def test_dashboard_says_it_and_it_is_not_an_attention_item(self):
        self.tick(31)
        model = dashboard_data.build(self.state, at=T0 + 42 * MIN)
        lane = model['lanes'][0]
        self.assertEqual(lane['long_turn']['cmd'], 'tests')
        self.assertFalse([a for a in model['attention'] if a['kind'] == 'long_turn'])
        html = dashboard_page.now_card(model, lane, T0 + 42 * MIN)
        self.assertIn('running tests for 42 min', html)
        self.assertIn('42 dakikadır testler çalışıyor', html)
        self.assertNotIn('stuck in one reply', html)

    def test_past_the_cap_it_alerts_and_names_the_command(self):
        self.tick(31)
        self.tick(91)
        self.assertEqual(len(self.notified), 1)
        msg = self.notified[0][0]
        self.assertIn('has been inside one reply for 91 min', msg)
        self.assertIn('tests in it has kept using CPU past the 90 min cap, so it may be hung', msg)
        model = dashboard_data.build(self.state, at=T0 + 91 * MIN)
        item = next(a for a in model['attention'] if a['kind'] == 'long_turn')
        self.assertEqual(item['message'], 'running tests for 91 min')

    # ---- morning report
    def test_morning_report_says_still_running_not_needs_you(self):
        self.tick(31)
        with mock.patch.object(report.time, 'time', return_value=T0 + 42 * MIN):
            r = report.lane_report('LANE', self.st, self.state)
        self.assertEqual(r['outcome'], 'r_running')
        self.assertFalse(report.needs_you(r))
        self.assertEqual(report.outcome_text(r, 'en'), 'still running · running tests for 42 min')
        self.assertEqual(report.outcome_text(r, 'tr'), 'hâlâ çalışıyor · 42 dakikadır testler çalışıyor')
        self.busy = None  # the command went idle: the alert, and the report says it needs you
        self.tick(43)
        with mock.patch.object(report.time, 'time', return_value=T0 + 43 * MIN):
            r = report.lane_report('LANE', self.st, self.state)
        self.assertEqual(r['outcome'], 'r_needs_stuck')
        self.assertTrue(report.needs_you(r))

    def test_strings_in_both_languages(self):
        for key in ('lane.running_tests', 'lane.running_cmd', 'sup.long_turn_cmd'):
            self.assertIn(key, i18n.STRINGS['en'])
            self.assertIn(key, i18n.STRINGS['tr'])
        self.assertEqual(i18n.t('lane.running_cmd', 'tr', cmd='make', min=5), '5 dakikadır make çalışıyor')

    def test_docs_and_changelog(self):
        with open(os.path.join(ROOT, 'docs', 'reference', 'configuration.md')) as f:
            doc = f.read()
        self.assertIn('NIGHTLANE_LONG_TURN_CAP_MIN', doc)
        self.assertIn('running tests for N min', doc)
        with open(os.path.join(ROOT, 'CHANGELOG.md')) as f:
            text = f.read()
        self.assertTrue(_changelog.has(text, 'running tests for N min'))


if __name__ == '__main__':
    unittest.main()
