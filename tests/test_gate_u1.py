"""fix-gate-sharper U1 (W104): quota pacing. `--max-weekly <pct>` / config `[lane] max_weekly` (default off). Before
each cycle the lane reads `seven_day.used_percentage` from the statusline's ratelimits.json; a snapshot older than
30 minutes (or none) never blocks. At or over the cap the lane stops with a plain reason, no extra summary run, and
the report says "stopped at 70 % of your week (cap 70 %)"."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import argparse, datetime as dt, io, json, os, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import core, headless, i18n, report, run, statusline  # noqa: E402

AT = dt.datetime(2026, 12, 1, 3, 0, 0)


def write_limits(d, used, age_secs):
    with open(os.path.join(d, 'ratelimits.json'), 'w') as f:
        json.dump({'ts': AT.timestamp() - age_secs, 'seven_day': {'used_percentage': used, 'resets_at': None},
                   'five_hour': None}, f)


def lane(**kw):
    st = {'cycle': 2, 'max_cycles': 25, 'deadline': (AT + dt.timedelta(hours=3)).isoformat(timespec='seconds')}
    st.update(kw)
    return st


class Parse(unittest.TestCase):
    def test_pct(self):
        self.assertEqual(core.parse_pct('70'), 70.0)
        self.assertEqual(core.parse_pct('30%'), 30.0)
        self.assertEqual(core.parse_pct(' 45.5 % '), 45.5)
        for bad in ('0', '-5', '101', 'half', ''):
            with self.assertRaises(ValueError):
                core.parse_pct(bad)

    def test_flag_then_config_default_off(self):
        a = argparse.Namespace(max_weekly=None)
        env = {k: v for k, v in os.environ.items() if k != 'NIGHTLANE_LANE_MAX_WEEKLY'}
        env['NIGHTLANE_CONFIG'] = os.devnull
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertIsNone(core.weekly_cap(a))  # default: off
            os.environ['NIGHTLANE_LANE_MAX_WEEKLY'] = '60%'
            self.assertEqual(core.weekly_cap(a), 60.0)
            self.assertEqual(core.weekly_cap(argparse.Namespace(max_weekly=40.0)), 40.0)  # the flag wins
            os.environ['NIGHTLANE_LANE_MAX_WEEKLY'] = 'lots'
            self.assertIsNone(core.weekly_cap(a))  # a bad config value never stops a lane
        st = {}
        core.set_caps(st, argparse.Namespace(max_tokens=None, max_cost=None, max_weekly=70.0))
        self.assertEqual(st['max_weekly'], 70.0)
        self.assertIn('cap 70 % of the week', core.caps_text(st))

    def test_argparse_says_why(self):
        p = argparse.ArgumentParser(prog='x')
        core.add_budget_args(p)
        self.assertEqual(p.parse_args(['--max-weekly', '70%']).max_weekly, 70.0)
        err = io.StringIO()
        with mock.patch('sys.stderr', err), self.assertRaises(SystemExit):
            p.parse_args(['--max-weekly', '150'])
        self.assertIn('1 and 100', err.getvalue())


class Read(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def test_fresh_snapshot(self):
        write_limits(self.d, 71.6, age_secs=29 * 60)
        self.assertEqual(statusline.weekly_used(self.d, at=AT.timestamp()), 71.6)

    def test_stale_missing_or_bad_never_block(self):
        write_limits(self.d, 99, age_secs=31 * 60)
        self.assertIsNone(statusline.weekly_used(self.d, at=AT.timestamp()))
        self.assertIsNone(statusline.weekly_used(tempfile.mkdtemp(), at=AT.timestamp()))
        with open(os.path.join(self.d, 'ratelimits.json'), 'w') as f:
            json.dump({'ts': AT.timestamp(), 'seven_day': None}, f)
        self.assertIsNone(statusline.weekly_used(self.d, at=AT.timestamp()))


class Gate(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        p = mock.patch.object(core, 'STATE_DIR', self.d)
        p.start()
        self.addCleanup(p.stop)

    def test_over_cap_stops(self):
        write_limits(self.d, 70.2, age_secs=60)
        why = core.budget_left(lane(max_weekly=70.0), at=AT)
        self.assertEqual(why, 'weekly cap reached: 70 % of your week used (cap 70 %)')
        self.assertTrue(why.startswith(core.NO_SUMMARY))  # no extra summary run past a cap

    def test_under_cap_off_or_stale_runs_on(self):
        write_limits(self.d, 69.0, age_secs=60)
        self.assertIsNone(core.budget_left(lane(max_weekly=70.0), at=AT))
        write_limits(self.d, 95.0, age_secs=60)
        self.assertIsNone(core.budget_left(lane(), at=AT))  # no cap set → off
        write_limits(self.d, 95.0, age_secs=45 * 60)
        self.assertIsNone(core.budget_left(lane(max_weekly=70.0), at=AT))  # stale → don't block

    def test_cycles_and_deadline_come_first(self):
        write_limits(self.d, 95.0, age_secs=60)
        self.assertTrue(core.budget_left(lane(max_weekly=70.0, cycle=25), at=AT).startswith('max cycles'))


class Shown(unittest.TestCase):
    def test_verdict_and_words(self):
        st = {'status': 'finished', 'finished_reason': 'weekly cap reached: 70 % of your week used (cap 70 %)'}
        g = {'open': 2, 'actionable': 2, 'blocked': 0, 'owner_questions': [], 'total': 3}
        self.assertEqual(report.verdict(st, g), ('weeklycap', {'used': '70', 'cap': '70', 'n': 2}))
        en = i18n.t('report.weeklycap', 'en', used='70', cap='70', n=2)
        self.assertEqual(en, 'stopped at 70 % of your week (cap 70 %), 2 units open')
        self.assertIn('70', i18n.t('report.weeklycap', 'tr', used='70', cap='70', n=2))
        self.assertIn('weeklycap', report.ICON)
        self.assertIn('weeklycap', report.PR_VERDICT)

    def test_run_passes_the_flag_on(self):
        p = argparse.Namespace(for_='2h', until=None, max_cycles=5, max_agents=3, max_tokens=None, max_cost=None,
                               max_weekly=70.0, model=None, permission_mode=None, agent=None, agent_cmd=None,
                               allow_push=False)
        args = run.lane_args(p)
        self.assertEqual(args[args.index('--max-weekly') + 1], '70')
        st = {'goal': '/g.md', 'max_weekly': 70.0}
        argv = headless.respawn_argv(st)  # the runner watchdog keeps the cap
        self.assertEqual(argv[argv.index('--max-weekly') + 1], '70')


if __name__ == '__main__':
    unittest.main()
