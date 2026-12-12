"""`--fallback-agent codex|gemini` (headless). While the main agent waits out a usage limit, the SAME cycle and
the next ones run on the fallback adapter with the same goal + PROGRESS contract, then the lane switches back at the
reset. Every cycle records its agent; the report shows them. A `model:` tag on the next unit overrides --model.
Fake CLIs only (the fake claude of test_headless plus a fake `codex exec --json` below), no real API calls."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, sys, time, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import agents, core, dashboard_data, goalfile, headless, report, run  # noqa: E402
from test_headless import Base, write  # noqa: E402

# codex exec --json: a step may commit + tick + write progress; prints JSONL events; `limit` / `blocked` = error event
FAKE_CODEX = r'''#!/usr/bin/env python3
import json, os, subprocess, sys, time
plan = json.load(open(os.environ["CODEX_PLAN"]))
nf = os.environ["CODEX_PLAN"] + ".n"
n = int(open(nf).read()) if os.path.exists(nf) else 0
open(nf, "w").write(str(n + 1))
step = plan[min(n, len(plan) - 1)]
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps({"agent": "codex", "argv": sys.argv[1:]}) + "\n")
if step.get("delay"):
    time.sleep(step["delay"])
goal = os.environ["FAKE_GOAL"]
print(json.dumps({"type": "thread.started", "thread_id": f"th-{n}"}))
if step.get("error"):
    print(json.dumps({"type": "turn.failed", "error": {"message": step["error"]}}))
    sys.exit(1)
open(goal, "w").write(open(goal).read().replace("- [ ]", "- [x]", 1))
open("work.txt", "a").write(f"codex {n}\n")
subprocess.run(["git", "add", "-A"], check=True)
subprocess.run(["git", "commit", "-qm", f"codex {n}"], check=True)
open(goal[:-3] + "-PROGRESS.md", "a").write(f"### codex {n}\nResult: x\n**Next:** c{n}\n")
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message",
                  "text": step.get("result", "did a unit\nNIGHTLANE: CONTINUE")}}))
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 70, "cached_input_tokens": 5, "output_tokens": 7}}))
'''
WORK = {'commit': True, 'tick': True, 'next': 'more'}
DONE = dict(WORK, result='all done\nNIGHTLANE: DONE')


def limit_reply(secs):
    return {'is_error': True, 'result': f'Claude AI usage limit reached|{int(time.time()) + secs}'}


class Fallback(Base):
    def setUp(self):
        super().setUp()
        self.codex = os.path.join(self.state, 'fake-codex')
        write(self.codex, FAKE_CODEX)
        self.cplan = os.path.join(self.state, 'codex.json')
        os.environ['CODEX_PLAN'] = self.cplan
        os.environ['NIGHTLANE_CODEX_CMD'] = f'{sys.executable} {self.codex}'

    def codex_steps(self, *steps):
        write(self.cplan, json.dumps(list(steps)))

    def agents_called(self):
        return [c.get('agent', 'claude') for c in self.calls()]

    def test_limit_runs_the_same_cycle_on_the_fallback_then_switches_back(self):
        self.steps(limit_reply(2), DONE)
        self.codex_steps({'delay': 2.5})  # the main limit has reset by the time codex finishes cycle 1
        notes = []
        with mock.patch.object(core, 'notify', side_effect=lambda m, *a, **k: notes.append(m)):
            rc, out, st = self.run_lane('--fallback-agent', 'codex', '--model', 'opus', '--fallback-model', 'gpt-x')
        self.assertEqual(rc, 0, out)
        self.assertEqual(st['finished_reason'], 'model reported DONE')
        # claude (limited) → codex runs cycle 1 → claude runs cycle 2 (DONE) → claude summary
        self.assertEqual(self.agents_called(), ['claude', 'codex', 'claude', 'claude'])
        self.assertEqual([(c['n'], c['agent'], c.get('model'), c.get('fallback')) for c in st['cycles']],
                         [(1, 'codex', 'gpt-x', True), (2, 'claude', 'opus', None)])
        codex_argv = self.calls()[1]['argv']
        self.assertEqual(codex_argv[:2], ['exec', '--json'])
        self.assertEqual(codex_argv[codex_argv.index('--model') + 1], 'gpt-x')  # not the main agent's --model
        self.assertIn(core.RESUME_PREFIX + ' cycle 1/', codex_argv[-1])  # the same cycle, the same contract
        self.assertNotIn('fallback', st)
        self.assertNotIn('limit', st)  # the lane never parked
        self.assertEqual(st['cycles'][0]['tokens']['main']['input'], 70)
        self.assertIn('runs on codex meanwhile', out)
        self.assertIn('runs on claude again', out)
        self.assertTrue(any('codex runs the cycles' in n for n in notes), notes)
        with open(os.path.join(self.state, headless.lane_id(self.goal) + '.events.jsonl')) as f:
            ev = f.read()
        self.assertIn('back to claude from codex', ev)
        text = report.render([report.lane_report(headless.lane_id(self.goal), st)], lang='en')
        self.assertIn('agents: codex ×1 (fallback) · claude ×1', text)

    def test_fallback_keeps_the_cycles_while_the_limit_lasts(self):
        self.steps(limit_reply(3600), DONE)
        self.codex_steps({}, {}, {'result': 'finished\nNIGHTLANE: DONE'})
        rc, out, st = self.run_lane('--fallback-agent', 'codex')
        self.assertEqual(st['finished_reason'], 'model reported DONE')
        self.assertEqual([c['agent'] for c in st['cycles']], ['codex'] * 3)
        self.assertEqual(self.agents_called()[:4], ['claude', 'codex', 'codex', 'codex'])
        lane = dashboard_data.lane_reason(dict(st, status='running', fallback={'agent': 'codex', 'until': 'X'}))
        self.assertEqual(lane, 'on fallback codex until X')

    def test_a_limited_fallback_waits_for_the_sooner_reset(self):
        write(self.goal, '# goal\n- [ ] U1 a\n')  # one unit: its DONE is a real one
        self.steps(limit_reply(2), DONE)
        self.codex_steps({'error': "You've hit your usage limit. Try again in 5 hours."})
        t0 = time.time()
        rc, out, st = self.run_lane('--fallback-agent', 'codex')
        self.assertLess(time.time() - t0, 30)  # capped at claude's reset, not codex's 5 hours
        self.assertEqual(st['finished_reason'], 'model reported DONE')
        self.assertEqual(self.agents_called()[:3], ['claude', 'codex', 'claude'])
        self.assertEqual([c['agent'] for c in st['cycles']], ['claude'])

    def test_a_blocked_fallback_is_switched_off_and_the_lane_waits(self):
        self.steps(limit_reply(2), DONE)
        self.codex_steps({'error': 'Credit balance is too low'})
        rc, out, st = self.run_lane('--fallback-agent', 'codex')
        self.assertEqual(rc, 0, out)
        self.assertEqual(st['status'], 'finished')  # not blocked: the main agent still works after its reset
        self.assertIn('Credit balance', st['fallback_off'])
        self.assertEqual(self.agents_called()[:3], ['claude', 'codex', 'claude'])
        self.assertIn('switched off', out)

    def test_without_a_fallback_the_limit_parks_as_before(self):
        self.steps(limit_reply(1), DONE)
        rc, out, st = self.run_lane()
        self.assertEqual(self.agents_called()[:2], ['claude', 'claude'])
        self.assertEqual(st['cycles'][0]['agent'], 'claude')
        self.assertNotIn('fallback', st['cycles'][0])
        text = report.render([report.lane_report(headless.lane_id(self.goal), st)], lang='en')
        self.assertNotIn('agents:', text)  # one agent, no fallback: nothing to say

    def test_respawn_carries_the_fallback(self):
        st = {'goal': self.goal, 'fallback_agent': 'gemini', 'fallback_model': 'g-pro', 'fallback_agent_cmd': 'gem'}
        argv = headless.respawn_argv(st)
        for flag, v in (('--fallback-agent', 'gemini'), ('--fallback-model', 'g-pro'), ('--fallback-agent-cmd', 'gem')):
            self.assertEqual(argv[argv.index(flag) + 1], v)

    def test_bad_flags_exit_2(self):
        err = io.StringIO()
        with mock.patch('sys.stderr', err):
            self.assertEqual(headless.cli([self.goal, '--fallback-agent', 'claude']), 2)
            self.assertEqual(headless.cli([self.goal, '--fallback-model', 'x']), 2)
        self.assertIn('main agent already', err.getvalue())
        self.assertEqual(self.calls(), [])


class ModelTag(Base):
    def test_model_tag_overrides_model_for_that_units_cycle(self):
        write(self.goal, '# goal\n- [ ] U1 a model:claude-haiku-5-5\n- [ ] U2 b, a `model:` mention\n')
        self.steps(WORK, DONE)
        rc, out, st = self.run_lane('--model', 'opus')
        models = [c['argv'][c['argv'].index('--model') + 1] for c in self.calls()[:2]]
        self.assertEqual(models, ['claude-haiku-5-5', 'opus'])
        self.assertEqual([c.get('model') for c in st['cycles']], ['claude-haiku-5-5', 'opus'])

    def test_goalfile_parses_the_tag(self):
        g = goalfile.parse_goal_text('- [x] U1 a model:x. done: abc1234\n- [ ] U2 b model:opus after:U1\n'
                                     '- [ ] U3 c `model:foo`\n')
        self.assertEqual([u['model'] for u in g['units']], ['x', 'opus', None])
        self.assertEqual(goalfile.next_unit(g)['id'], 'U2')
        self.assertIsNone(goalfile.next_unit(goalfile.parse_goal_text('- [x] U1 a\n')))


# These tests run `nightlane run` against this repo's own checkout, which may be on main (CI).
@mock.patch.dict(os.environ, {'NIGHTLANE_PROTECTED_BRANCHES': 'none'})
class RunFlags(unittest.TestCase):
    def ns(self, **kw):
        base = dict(goal='g.md', until=None, for_=None, max_cycles=5, max_agents=3, model=None, permission_mode=None,
                    agent=None, agent_cmd=None, allow_push=False, max_tokens=None, max_cost=None,
                    fallback_agent='codex', fallback_agent_cmd='cx', fallback_model='m1')
        base.update(kw)
        import argparse
        return argparse.Namespace(**base)

    def test_headless_argv_passes_the_fallback(self):
        argv = run.headless_argv(self.ns(), '/r/g.md', '/r')
        self.assertEqual(argv[argv.index('--fallback-agent') + 1], 'codex')
        self.assertEqual(argv[argv.index('--fallback-agent-cmd') + 1], 'cx')
        self.assertEqual(argv[argv.index('--fallback-model') + 1], 'm1')

    def test_tab_backend_refuses_a_fallback(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, NIGHTLANE_CONFIG=os.devnull):
            rc = run.cli(['README.md', '--backend', 'tmux', '--fallback-agent', 'codex', '--dry-run'], out=out)
        self.assertEqual(rc, 2)
        self.assertIn('only with --backend headless', out.getvalue())

    def test_fallback_error(self):
        self.assertIsNone(agents.fallback_error(self.ns()))
        self.assertIn('main agent', agents.fallback_error(self.ns(agent='codex')))
        self.assertIn('need --fallback-agent', agents.fallback_error(self.ns(fallback_agent=None)))


if __name__ == '__main__':
    unittest.main()
