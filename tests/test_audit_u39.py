"""v3 U39: fixes from the Wave-4 newcomer walk-through (a budget-capped headless lane with a codex fallback, and
`verify --at-commit` through the Action's own step).

- `nightlane status|start|stop|pause|unpause|resume|supervisor|dashboard|statusline --help` print their usage
  (before: a "needs a terminal tab" error, `supervisor status`, or the legacy chain page's docstring);
- `--max-cost` can't see a codex/gemini cycle (no price): the start line says so, the cycle is marked `unpriced`,
  and the report's spend line counts those cycles;
- English "1 units open" → "1 unit open";
- the overnight-prompt hint is neutral (no private ops notes, no cmux-only advice);
- argparse progs say `nightlane report|start`, not `nightlane.py`."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib, io, os, sys, time, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import cli, core, headless, i18n, report  # noqa: E402
import test_fallback_u33 as fb  # noqa: E402  (a module import, so its tests aren't collected twice here)
DONE, limit_reply = fb.DONE, fb.limit_reply


def run_cli(*argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
        try:
            rc = cli.main(list(argv))
        except SystemExit as e:  # argparse's own --help
            rc = e.code
    return rc, buf.getvalue()


class SubHelp(unittest.TestCase):
    def test_every_command_without_its_own_help_prints_usage(self):
        for cmd in cli.OWN_HELP_MISSING:
            for flag in ('--help', '-h'):
                rc, out = run_cli(cmd, flag)
                self.assertEqual(rc, 0, cmd)
                self.assertTrue(out.startswith('usage: nightlane '), (cmd, out))
                self.assertIn(cmd, out.splitlines()[0])
                self.assertNotIn('terminal tab', out)
                self.assertNotIn('run-chain', out)

    def test_blocks(self):
        self.assertIn('--max-cost', cli.sub_help('start'))
        self.assertIn('--serve', cli.sub_help('dashboard'))
        self.assertIn('install-systemd', cli.sub_help('supervisor'))
        self.assertIn('re-send the prompt', cli.sub_help('resume'))

    def test_top_usage_names_wave4_flags(self):
        for flag in ('--max-tokens', '--max-cost', '--fallback-agent', '--worktree', '--at-commit'):
            self.assertIn(flag, cli.USAGE)

    def test_progs(self):
        rc, out = run_cli('report', '--help')
        self.assertEqual(rc, 0)
        self.assertTrue(out.startswith('usage: nightlane report'), out[:60])


class Singular(unittest.TestCase):
    def test_english(self):
        self.assertEqual(i18n.t('report.spendcap', 'en', why='x', n=1), 'spend cap reached (x), 1 unit open')
        self.assertEqual(i18n.t('report.spendcap', 'en', why='x', n=21), 'spend cap reached (x), 21 units open')
        self.assertEqual(i18n.t('report.spendcap', 'en', why='$1 of $1', n=3), 'spend cap reached ($1 of $1), 3 units open')
        self.assertIn('1 unit is waiting', i18n.t('sup.owner', 'en', name='g', n=1, qs='q'))
        self.assertEqual(i18n.singular('11 units, 0.1 units, 1 lanes'), '11 units, 0.1 units, 1 lane')

    def test_turkish_untouched(self):
        self.assertEqual(i18n.t('report.spendcap', 'tr', why='x', n=1), 'harcama sınırı doldu (x), 1 iş açık')


class Unpriced(unittest.TestCase):
    def test_agents(self):
        self.assertEqual(headless.unpriced_agents({'fallback_agent': 'codex'}), [])  # no cost cap
        self.assertEqual(headless.unpriced_agents({'max_cost_usd': 1, 'fallback_agent': 'codex'}), ['codex'])
        self.assertEqual(headless.unpriced_agents({'max_cost_usd': 1, 'agent': 'gemini', 'fallback_agent': 'codex'}),
                         ['gemini', 'codex'])
        self.assertEqual(headless.unpriced_agents({'max_cost_usd': 1}), [])

    def test_spend_text(self):
        st = {'cost_usd': 0.4, 'max_cost_usd': 0.5, 'cycles': [{'unpriced': True}, {}, {'unpriced': True}]}
        self.assertEqual(report.spend_text(core.spend(st)), '$0.40 / $0.50 (+2 unpriced cycles)')
        st['cycles'] = [{'unpriced': True}]
        self.assertEqual(report.spend_text(core.spend(st)), '$0.40 / $0.50 (+1 unpriced cycle)')
        self.assertEqual(report.spend_text(core.spend({'max_tokens': 100, 'cycles': [{'unpriced': True}]})),
                         '0 / 100 tokens')  # no cost shown, nothing to qualify


class UnpricedLane(fb.Fallback):
    def test_fallback_cycles_are_marked_and_the_start_line_warns(self):
        self.steps(limit_reply(2), DONE)
        self.codex_steps({'delay': 2.5})
        with mock.patch.object(core, 'notify'):
            rc, out, st = self.run_lane('--fallback-agent', 'codex', '--max-cost', '5')
        self.assertEqual(rc, 0, out)
        self.assertIn("codex reports no price, so --max-cost doesn't count its cycles", out)
        self.assertEqual([(c['agent'], bool(c.get('unpriced'))) for c in st['cycles']],
                         [('codex', True), ('claude', False)])
        self.assertEqual(core.spend(st)['unpriced'], 1)

    def test_no_note_without_a_cost_cap(self):
        self.steps(DONE)
        with mock.patch.object(core, 'notify'):
            rc, out, st = self.run_lane('--fallback-agent', 'codex')
        self.assertNotIn('no price', out)


class PastEpoch(unittest.TestCase):
    """A limit epoch that has already passed when the reply is parsed (a slow agent, a loaded CI box) means
    "retry now"; it used to fall back to 45 minutes, which made test_fallback_u33 take 45 min under load."""
    def test_just_passed_is_now(self):
        import datetime as dt
        base = dt.datetime(2030, 1, 2, 3, 4, 5, 678)
        for back in (1, 30, 3600):
            at, kind = core.parse_reset(f'Claude AI usage limit reached|{int(base.timestamp()) - back}', base=base)
            self.assertEqual((at, kind), (base.replace(microsecond=0), 'legacy'))
        at, _ = core.parse_reset(f'Claude AI usage limit reached|{int(base.timestamp()) - 3 * 86400}', base=base)
        self.assertIsNone(at)  # days old: not a reset we can trust
        at, _ = core.parse_reset(f'Claude AI usage limit reached|{int(base.timestamp()) + 60}', base=base)
        self.assertEqual(at, dt.datetime.fromtimestamp(int(base.timestamp()) + 60))


for _name in dir(fb.Fallback):  # run only the two tests below, not test_fallback_u33's again
    if _name.startswith('test_') and _name not in UnpricedLane.__dict__:
        setattr(UnpricedLane, _name, None)


class OvernightHint(unittest.TestCase):
    def test_neutral(self):
        h = core.overnight_hint()
        for bad in ('owner', 'Nov', 'cmux new-workspace', 'run-chain', '150M'):
            self.assertNotIn(bad, h)
        self.assertIn(' start <that file> --until 08:00', h)
        self.assertIn('nightlane run <goal.md>', h)

    def test_command(self):
        with mock.patch('shutil.which', return_value='/x/nightlane'):
            self.assertIn('`nightlane start <that file>', core.overnight_hint())
        with mock.patch('shutil.which', return_value=None):
            self.assertIn('python3 ', core.overnight_hint())


if __name__ == '__main__':
    unittest.main()
