"""v3 U32: per-lane spend caps (`--max-tokens` / `--max-cost`, `[lane]` config). The headless runner stops a lane
between cycles once the tokens/cost it already measures reach the cap, with a `budget cap reached: …` reason, a
notification and no extra summary run. Tab lanes get the same token check through the Stop hook's budget_left."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import argparse, io, json, os, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import core, headless, report, run  # noqa: E402
from nightlane import dashboard_page as dp  # noqa: E402
from test_headless import Base  # noqa: E402
from test_dashboard_page import lane as card_lane, NOW  # noqa: E402
from _fsutil import _rj, _w  # noqa: E402

HOOK = os.path.join(HERE, '..', 'nightlane', 'core.py')
WORK = {'commit': True, 'tick': True, 'next': 'more'}  # one fake cycle: 160 tokens (100+10+50), $0.25


class Parse(unittest.TestCase):
    def test_tokens(self):
        self.assertEqual(core.parse_tokens('2000000'), 2000000)
        self.assertEqual(core.parse_tokens('500k'), 500000)
        self.assertEqual(core.parse_tokens('1.5M'), 1500000)
        for bad in ('0', '-3', 'lots', '2G', ''):
            with self.assertRaises(ValueError):
                core.parse_tokens(bad)

    def test_cost(self):
        self.assertEqual(core.parse_cost('5'), 5.0)
        self.assertEqual(core.parse_cost('$2.50'), 2.5)
        for bad in ('0', 'free', '-1'):
            with self.assertRaises(ValueError):
                core.parse_cost(bad)

    def test_argparse_says_why(self):
        p = argparse.ArgumentParser(prog='x')
        core.add_budget_args(p)
        err = io.StringIO()
        with mock.patch('sys.stderr', err), self.assertRaises(SystemExit) as cm:
            p.parse_args(['--max-tokens', 'lots'])
        self.assertEqual(cm.exception.code, 2)
        self.assertIn('use 2000000, 500k or 2M', err.getvalue())

    def test_caps_from_flags_then_config(self):
        a = argparse.Namespace(max_tokens=None, max_cost=None)
        with mock.patch.dict(os.environ, NIGHTLANE_LANE_MAX_TOKENS='1M', NIGHTLANE_LANE_MAX_COST='3'):
            self.assertEqual(core.budget_caps(a), (1000000, 3.0))
            self.assertEqual(core.budget_caps(argparse.Namespace(max_tokens=7, max_cost=None)), (7, 3.0))
        with mock.patch.dict(os.environ, NIGHTLANE_LANE_MAX_TOKENS='nonsense', NIGHTLANE_CONFIG=os.devnull):
            os.environ.pop('NIGHTLANE_LANE_MAX_COST', None)
            self.assertEqual(core.budget_caps(a), (None, None))  # a bad config value never stops a lane

    def test_config_file_lane_section(self):
        d = tempfile.mkdtemp()
        cfg = os.path.join(d, 'config.toml')
        _w(cfg, '[lane]\nmax_tokens = "2M"\nmax_cost = 4.5\n')
        env = {k: v for k, v in os.environ.items() if not k.startswith('NIGHTLANE_LANE_MAX')}
        env['NIGHTLANE_CONFIG'] = cfg
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(core.budget_caps(), (2000000, 4.5))


class BudgetLeft(unittest.TestCase):
    def st(self, **kw):
        st = {'cycle': 2, 'max_cycles': 25, 'deadline': '2999-01-01T00:00:00',
              'tokens': {'main': {'input': 900, 'output': 100, 'cache_read': 10 ** 9, 'cache_create': 0}, 'side': {}}}
        st.update(kw)
        return st

    def test_token_cap(self):
        self.assertIsNone(core.budget_left(self.st()))
        self.assertIsNone(core.budget_left(self.st(max_tokens=1001)))  # cache reads don't count
        self.assertEqual(core.budget_left(self.st(max_tokens=1000)), 'budget cap reached: 1k tokens of 1k')

    def test_cost_cap(self):
        self.assertIsNone(core.budget_left(self.st(cost_usd=4.99, max_cost_usd=5)))
        self.assertEqual(core.budget_left(self.st(cost_usd=5.2, max_cost_usd=5)), 'budget cap reached: $5.20 of $5.00')

    def test_cycles_and_deadline_still_come_first(self):
        self.assertTrue(core.budget_left(self.st(cycle=25, max_tokens=1)).startswith('max cycles'))


class Headless(Base):
    def test_token_cap_stops_between_cycles_without_a_summary(self):
        self.steps(WORK, WORK, WORK)
        notes = []
        with mock.patch.object(core, 'notify', side_effect=lambda m, *a, **k: notes.append(m)):
            rc, out, st = self.run_lane('--max-tokens', '300')
        self.assertEqual(rc, 0, out)
        self.assertEqual(st['status'], 'finished')
        self.assertEqual(st['finished_reason'], 'budget cap reached: 320 tokens of 300')
        self.assertEqual(st['max_tokens'], 300)
        self.assertEqual(len(self.calls()), 2)  # two cycles, and no summary run past the cap
        self.assertIn('cap 300 tokens', out)
        self.assertTrue(any('budget cap reached' in n for n in notes), notes)

    def test_cost_cap(self):
        self.steps(WORK, WORK, WORK)
        rc, out, st = self.run_lane('--max-cost', '0.5')
        self.assertEqual(st['finished_reason'], 'budget cap reached: $0.50 of $0.50')
        self.assertEqual(st['max_cost_usd'], 0.5)
        self.assertEqual(len(self.calls()), 2)

    def test_config_cap_and_respawn_carries_it(self):
        self.steps(WORK, WORK, WORK)
        with mock.patch.dict(os.environ, NIGHTLANE_LANE_MAX_TOKENS='200'):
            rc, out, st = self.run_lane()
        self.assertEqual(st['max_tokens'], 200)
        self.assertTrue(st['finished_reason'].startswith('budget cap reached'))
        argv = headless.respawn_argv(dict(st, max_cost_usd=2.5))
        self.assertEqual(argv[argv.index('--max-tokens') + 1], '200')
        self.assertEqual(argv[argv.index('--max-cost') + 1], '2.5')

    def test_no_cap_runs_on(self):
        self.steps(WORK, WORK, dict(WORK, result='all done\nNIGHTLANE: DONE'))
        rc, out, st = self.run_lane()
        self.assertEqual(st['finished_reason'], 'model reported DONE')
        self.assertNotIn('max_tokens', st)


def _read_logs(d):
    out = ''
    for n in os.listdir(d):
        if n.endswith('.log'):
            with open(os.path.join(d, n)) as f:
                out += f.read()
    return out


class TabLane(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = dict(os.environ, NIGHTLANE_STATE_DIR=self.tmp, CMUX_SURFACE_ID='SURF-TEST', NIGHTLANE_DRY_SPAWN='1',
                        NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_NO_CAFFEINATE='1', NIGHTLANE_SUP_NO_DAEMON='1', NIGHTLANE_CONFIG=os.devnull)
        for k in ('TMUX', 'TMUX_PANE', 'HERDR_PANE_ID', 'HERDR_ENV', 'NIGHTLANE_BACKEND', 'NIGHTLANE_LANE_MAX_TOKENS',
                  'NIGHTLANE_LANE_MAX_COST'):
            self.env.pop(k, None)
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-x.md')
        _w(self.goal, '# goal\n- [ ] U1 a\n')

    def run_(self, *args, stdin=''):
        return subprocess.run([sys.executable, HOOK, *args], input=stdin, capture_output=True, text=True, env=self.env)

    def test_start_records_caps_and_warns_about_cost(self):
        r = self.run_('start', self.goal, '--max-tokens', '2M', '--max-cost', '5')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        st = _rj(os.path.join(self.tmp, 'SURF-TEST.json'))
        self.assertEqual((st['max_tokens'], st['max_cost_usd']), (2000000, 5.0))
        self.assertIn('cap 2.0M tokens', r.stdout)
        self.assertIn('--max-cost is not enforced in a tab lane', r.stdout)

    def test_stop_hook_finishes_on_the_token_cap_without_a_summary(self):
        self.assertEqual(self.run_('start', self.goal, '--max-tokens', '100').returncode, 0)
        p = os.path.join(self.tmp, 'SURF-TEST.json')
        st = _rj(p)
        st['tokens'] = {'main': {'input': 150, 'output': 0, 'cache_read': 0, 'cache_create': 0}, 'side': {}}
        _w(p, json.dumps(st))
        _w(self.goal[:-3] + '-PROGRESS.md', '- did a unit\n', 'a')
        r = self.run_('hook-stop', stdin=json.dumps({'last_assistant_message': 'x\nNIGHTLANE: CONTINUE'}))
        self.assertEqual(r.returncode, 0, r.stderr)
        st = _rj(p)
        self.assertEqual(st['status'], 'finished')
        self.assertEqual(st['finished_reason'], 'budget cap reached: 150 tokens of 100')
        log = _read_logs(self.tmp)
        self.assertIn('FINISHED: budget cap reached', log)
        self.assertNotIn('final /clear + summary scheduled', log)


class Run(unittest.TestCase):
    def test_flags_reach_both_launch_paths(self):
        p = argparse.Namespace(for_='2h', until=None, max_cycles=5, max_agents=3, max_tokens=500000, max_cost=2.5,
                               model=None, permission_mode=None, agent=None, agent_cmd=None, allow_push=False)
        args = run.lane_args(p)
        self.assertEqual(args[args.index('--max-tokens') + 1], '500000')
        self.assertEqual(args[args.index('--max-cost') + 1], '2.5')
        self.assertIn('--max-tokens 500000', run.first_prompt(p, '/g.md', 'tmux', 'nightlane'))
        self.assertIn('--max-cost', run.headless_argv(p, '/g.md', '/tmp'))
        # and what lane_args hands over parses on the other side
        q = argparse.ArgumentParser()
        core.add_budget_args(q)
        q.add_argument('rest', nargs='*')
        self.assertEqual(q.parse_args(args[args.index('--max-tokens'):]).max_tokens, 500000)


class Shown(unittest.TestCase):
    def test_report_spend_and_verdict(self):
        st = {'status': 'finished', 'finished_reason': 'budget cap reached: 2.1M tokens of 2.0M',
              'tokens': {'main': {'input': 2100000, 'output': 0, 'cache_create': 0}, 'side': {}},
              'max_tokens': 2000000, 'cost_usd': 1.234, 'max_cost_usd': 5}
        g = {'open': 2, 'actionable': 2, 'blocked': 0, 'owner_questions': [], 'total': 3}
        self.assertEqual(report.verdict(st, g), ('spendcap', {'why': '2.1M tokens of 2.0M', 'n': 2}))
        self.assertEqual(report.spend_text(core.spend(st)), '2.1M / 2.0M tokens · $1.23 / $5.00')
        self.assertEqual(report.spend_text(core.spend({'cost_usd': 0.5})), '$0.50')
        self.assertEqual(report.spend_text(core.spend({})), '')
        r = {'surface': 'S', 'goal_name': 'G.md', 'verdict': 'spendcap', 'verdict_args': {'why': '2.1M tokens of 2.0M',
             'n': 2}, 'verified': {'git': False, 'tokens': 2100000}, 'spend': core.spend(st),
             'claimed': {'units_ticked': None, 'done': 1, 'total': 3, 'unproven': [], 'result': ''},
             'questions': [], 'next': None, 'next_text': None}
        en = report.render([r], 'en', 0)
        self.assertIn('💸 G.md — spend cap reached (2.1M tokens of 2.0M), 2 units open', en)
        self.assertIn('  spend: 2.1M / 2.0M tokens · $1.23 / $5.00', en)
        self.assertIn('harcama sınırı doldu', report.render([r], 'tr', 0))

    def test_dashboard_card(self):
        m = {'generated_ts': NOW, 'attention': []}
        card = dp.now_card(m, card_lane(tokens={'main': {'input': 1500000}, 'side': {}}, max_tokens=2000000,
                                        cost_usd=1.5, max_cost_usd=5.0), NOW)
        self.assertIn('<b>1.5M</b> / 2M', card)
        self.assertIn('$1.50</b> / $5.00', card)
        self.assertNotIn('$', dp.now_card(m, card_lane(), NOW))


if __name__ == '__main__':
    unittest.main()
