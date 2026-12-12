"""The headless backend — one `claude -p --output-format json` process per cycle, driven by a fake agent in a
temp git repo (real commits, ticks and progress entries), with the same verified-git accounting as a tab lane."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, subprocess, sys, tempfile, time, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import cli as apcli, core, headless, supervisor  # noqa: E402

# Plays the steps in $FAKE_PLAN (a JSON list), one per invocation (counter in $FAKE_PLAN.n). A step may: commit,
# tick the next unit, append a progress entry with **Next:** <next>, then print the --output-format json object.
FAKE = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
plan = json.load(open(os.environ["FAKE_PLAN"]))
nf = os.environ["FAKE_PLAN"] + ".n"
n = int(open(nf).read()) if os.path.exists(nf) else 0
open(nf, "w").write(str(n + 1))
step = plan[min(n, len(plan) - 1)]
if step.get("delay"):
    import time; time.sleep(step["delay"])
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "lane": os.environ.get("NIGHTLANE_LANE"),
                        "headless": os.environ.get("NIGHTLANE_HEADLESS"), "cwd": os.getcwd(),
                        "surface": os.environ.get("CMUX_SURFACE_ID")}) + "\n")
goal = os.environ["FAKE_GOAL"]
uid = ""
if step.get("tick"):
    t = open(goal).read()
    i = t.find("- [ ]")
    if i >= 0:
        uid = t[i + 6:].split()[0] + " "  # W52: a unit's commit subject starts with its id, as nightlane checks
    t = t.replace("- [ ]", "- [x]", 1)
    open(goal, "w").write(t)
if step.get("commit"):
    open("work.txt", "a").write(f"step {n}\n")
    subprocess.run(["git", "add", "-A"], check=True)
    subprocess.run(["git", "commit", "-qm", f"{uid}step {n}"], check=True)
if "next" in step:
    open(goal[:-3] + "-PROGRESS.md", "a").write(f"### step {n}\nResult: x\n**Next:** {step['next']}\n")
if step.get("raw") is not None:
    sys.stdout.write(step["raw"])
    sys.exit(step.get("exit", 0))
print(json.dumps({"type": "result", "subtype": "success", "is_error": step.get("is_error", False),
                  "result": step.get("result", "did a unit\nNIGHTLANE: CONTINUE"), "session_id": f"sess-{n}",
                  "num_turns": 4, "total_cost_usd": 0.25,
                  "usage": {"input_tokens": 100, "output_tokens": 10, "cache_read_input_tokens": 1000,
                            "cache_creation_input_tokens": 50}}))
sys.exit(step.get("exit", 0))
'''


def write(path, text):
    with open(path, 'w') as f:
        f.write(text)


def git(repo, *a):
    return subprocess.run(['git', '-C', repo, *a], capture_output=True, text=True, check=True).stdout.strip()


class Base(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.repo = os.path.realpath(tempfile.mkdtemp())
        git(self.repo, 'init', '-q')
        git(self.repo, 'config', 'user.email', 't@example.invalid')
        git(self.repo, 'config', 'user.name', 'T')
        git(self.repo, 'config', 'commit.gpgsign', 'false')
        write(os.path.join(self.repo, 'README'), 'x\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'first')
        self.goal = os.path.join(self.repo, 'NIGHTLANE-demo.md')
        write(self.goal, '# goal\n- [ ] U1 a\n- [ ] U2 b\n- [ ] U3 c\n')
        self.agent = os.path.join(self.state, 'fake-claude')
        write(self.agent, FAKE)
        os.chmod(self.agent, 0o755)
        self.plan = os.path.join(self.state, 'plan.json')
        self.alog = os.path.join(self.state, 'agent.jsonl')
        env = {'NIGHTLANE_NO_NOTIFY': '1', 'NIGHTLANE_DRY_SPAWN': '1', 'NIGHTLANE_HEADLESS_RETRY_WAIT': '0',
               'FAKE_PLAN': self.plan, 'FAKE_LOG': self.alog, 'FAKE_GOAL': self.goal,
               'NIGHTLANE_AGENT_CMD': f'{sys.executable} {self.agent}'}
        drop = ('CMUX_SURFACE_ID', 'TMUX', 'TMUX_PANE', 'HERDR_PANE_ID', 'HERDR_ENV', 'NIGHTLANE_LANE', 'NIGHTLANE_CONFIG')
        self.envp = mock.patch.dict(os.environ, env)
        self.envp.start()
        for k in drop:
            os.environ.pop(k, None)
        os.environ['NIGHTLANE_CONFIG'] = os.devnull
        self.patches = [mock.patch.object(core, 'STATE_DIR', self.state), mock.patch.object(headless, 'POLL', 0.2),
                        mock.patch.object(headless, 'PAUSE_POLL', 0.2),
                        mock.patch.object(headless.random, 'uniform', return_value=0)]
        for p in self.patches:
            p.start()
        self.cwd = os.getcwd()
        os.chdir(self.repo)

    def tearDown(self):
        os.chdir(self.cwd)
        for p in self.patches:
            p.stop()
        self.envp.stop()

    def steps(self, *steps):
        write(self.plan, json.dumps(list(steps)))

    def run_lane(self, *extra):
        out = io.StringIO()
        rc = headless.cli([self.goal, '--for', '2h', *extra], out=out)
        return rc, out.getvalue(), core.load(headless.lane_id(self.goal))

    def calls(self):
        if not os.path.exists(self.alog):
            return []
        with open(self.alog) as f:
            return [json.loads(l) for l in f]


WORK = {'commit': True, 'tick': True}


class FullRun(Base):
    def test_three_cycles_then_done_with_verified_facts_tokens_cost_and_summary(self):
        start = git(self.repo, 'rev-parse', 'HEAD')
        self.steps(dict(WORK, next='U2'), dict(WORK, next='U3'),
                   dict(WORK, next='-', result='all done\nNIGHTLANE: DONE'), {'result': 'Summary: three units shipped.', 'delay': 0.6})  # slower than POLL
        rc, out, st = self.run_lane('--model', 'sonnet', '--max-cycles', '9')
        self.assertEqual(rc, 0, out)
        self.assertEqual(st['status'], 'finished')
        self.assertEqual(st['finished_reason'], 'model reported DONE')
        self.assertEqual(st['backend'], 'headless')
        self.assertEqual(st['start_sha'], start)
        self.assertEqual([c['n'] for c in st['cycles']], [1, 2, 3])
        self.assertEqual([c['marker'] for c in st['cycles']], ['CONTINUE', 'CONTINUE', 'DONE'])
        self.assertEqual([c['units_done'] for c in st['cycles']], [1, 2, 3])
        self.assertTrue(all(c['progress'] for c in st['cycles']))
        self.assertEqual(st['cycles'][-1]['sha'], git(self.repo, 'rev-parse', 'HEAD'))
        self.assertEqual(st['tokens']['main']['input'], 300)
        self.assertEqual(st['tokens']['main']['cache_read'], 3000)
        self.assertEqual(st['tokens']['messages'], 12)
        self.assertAlmostEqual(st['cost_usd'], 0.75)
        calls = self.calls()
        self.assertEqual(len(calls), 4, (out, [c["argv"][-1][:60] for c in calls]))  # 3 cycles + the summary
        a = calls[0]['argv']
        self.assertEqual(a[:3], ['-p', '--output-format', 'json'])
        self.assertIn('--model', a)
        self.assertEqual(a[a.index('--model') + 1], 'sonnet')
        self.assertIn('--append-system-prompt', a)
        self.assertIn('NIGHTLANE RULES', a[a.index('--append-system-prompt') + 1])
        self.assertTrue(a[-1].startswith(core.RESUME_PREFIX + ' cycle 1/9'))
        self.assertTrue(calls[2]['argv'][-1].startswith(core.RESUME_PREFIX + ' cycle 3/9'))
        self.assertTrue(calls[3]['argv'][-1].startswith(core.SUMMARY_PREFIX))
        lane = headless.lane_id(self.goal)
        self.assertTrue(lane.startswith('headless-nightlane-demo-'))
        self.assertTrue(all(c['lane'] == lane and c['headless'] == '1' and c['cwd'] == self.repo for c in calls))
        with open(os.path.join(self.state, lane + '.summary.md')) as f:
            summary = f.read()
        self.assertIn('three units shipped', summary)
        with open(os.path.join(self.state, lane + '.events.jsonl')) as f:
            kinds = [json.loads(l)['kind'] for l in f]
        self.assertEqual(kinds.count('cycle_end'), 3)
        self.assertIn('finish', kinds)

    def test_missing_progress_entry_gets_one_follow_up_in_the_same_session(self):
        write(self.goal, '# goal\n- [ ] U1 a\n')  # one unit: its DONE is a real one
        self.steps({'commit': True, 'tick': True}, dict(next='U2', result='entry written\nNIGHTLANE: DONE'), {})
        rc, out, st = self.run_lane()
        self.assertEqual(rc, 0, out)
        calls = self.calls()
        a = calls[1]['argv']
        self.assertEqual(a[a.index('--resume') + 1], 'sess-0')
        self.assertIn('was not updated this cycle', a[-1])
        self.assertEqual(len(st['cycles']), 1)
        self.assertEqual(st['cycles'][0]['marker'], 'DONE')
        self.assertEqual(st['tokens']['main']['input'], 200)  # both turns counted
        self.assertAlmostEqual(st['cost_usd'], 0.5)

    def test_no_progress_breaker(self):
        self.steps({'next': 'U1'})  # writes progress but never commits, ticks or moves Next
        rc, out, st = self.run_lane('--max-cycles', '10')
        self.assertEqual(rc, 0, out)
        self.assertEqual(st['finished_reason'], f'no progress in {core.NO_PROGRESS_LIMIT} cycles')
        self.assertEqual(len(st['cycles']), 1 + core.NO_PROGRESS_LIMIT)

    def test_max_cycles_budget(self):
        self.steps(dict(WORK, next='a'), dict(WORK, next='b'), {})
        rc, out, st = self.run_lane('--max-cycles', '2')
        self.assertEqual(rc, 0, out)
        self.assertEqual(st['finished_reason'], 'max cycles reached (2)')


class Failures(Base):
    def test_usage_limit_waits_for_the_reset_then_reruns_the_same_cycle(self):
        write(self.goal, '# goal\n- [ ] U1 a\n')  # one unit: its DONE is a real one
        reset = int(time.time()) + 2
        self.steps({'is_error': True, 'result': f'Claude AI usage limit reached|{reset}'},
                   dict(WORK, next='U2', result='NIGHTLANE: DONE'), {})
        t0 = time.time()
        rc, out, st = self.run_lane()
        self.assertEqual(rc, 0, out)
        self.assertGreaterEqual(time.time() - t0, 1)
        self.assertEqual(st['finished_reason'], 'model reported DONE')
        self.assertEqual([c['n'] for c in st['cycles']], [1])  # the limited run did not burn a cycle
        self.assertNotIn('limit', st)
        calls = self.calls()
        self.assertTrue(calls[1]['argv'][-1].startswith(core.RESUME_PREFIX + ' cycle 1/'))
        with open(os.path.join(self.state, headless.lane_id(self.goal) + '.events.jsonl')) as f:
            ev = f.read()
        self.assertIn('"limit"', ev)

    def test_limit_past_the_deadline_finishes(self):
        self.steps({'is_error': True, 'result': f'usage limit reached|{int(time.time()) + 5 * 3600}'})
        rc, out, st = self.run_lane()
        self.assertEqual(st['status'], 'finished')
        self.assertIn('past the deadline', st['finished_reason'])

    def test_spend_limit_blocks(self):
        self.steps({'is_error': True, 'result': 'Credit balance is too low'})
        rc, out, st = self.run_lane()
        self.assertEqual(rc, 1)
        self.assertEqual(st['status'], 'blocked')

    def test_crashes_retry_then_stall_and_the_same_command_continues(self):
        write(self.goal, '# goal\n- [ ] U1 a\n')  # one unit: its DONE is a real one
        self.steps({'raw': 'boom', 'exit': 1}, {'raw': 'boom', 'exit': 1}, {'raw': '', 'exit': 1},
                   dict(WORK, next='U2', result='NIGHTLANE: DONE'), {})
        rc, out, st = self.run_lane()
        self.assertEqual(rc, 1, out)
        self.assertEqual(st['status'], 'stalled')
        self.assertIn('STALLED', out)
        rc, out, st = self.run_lane()  # the runner is gone → the same command picks the lane up
        self.assertEqual(rc, 0, out)
        self.assertIn('continuing lane', out)
        self.assertEqual(st['finished_reason'], 'model reported DONE')

    def test_a_live_runner_is_not_doubled(self):
        s = headless.lane_id(self.goal)
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
        try:
            core.save({'status': 'running', 'goal': self.goal, 'cycle': 2, 'runner_pid': child.pid,
                       'heartbeat': int(time.time()), 'deadline': '2999-01-01T00:00:00'}, s)  # U27: a fresh beat
            with mock.patch('sys.stderr', io.StringIO()) as err:
                rc = headless.cli([self.goal], out=io.StringIO())
            self.assertEqual(rc, 1)
            self.assertIn('already running', err.getvalue())
        finally:
            child.kill()
            child.wait()

    def test_stop_from_another_shell_ends_the_agent_process(self):
        slow = os.path.join(self.state, 'slow-agent')
        write(slow, '#!/bin/sh\nsleep 30\n')
        os.chmod(slow, 0o755)
        os.environ['NIGHTLANE_AGENT_CMD'] = slow
        s = headless.lane_id(self.goal)

        def stopper():
            time.sleep(0.8)
            env = dict(os.environ, NIGHTLANE_LANE=s, NIGHTLANE_STATE_DIR=self.state)
            subprocess.run([sys.executable, '-m', 'nightlane', 'stop'], env=env, cwd=ROOT, capture_output=True)
        import threading
        th = threading.Thread(target=stopper)
        th.start()
        t0 = time.time()
        rc, out, st = self.run_lane()
        th.join()
        self.assertLess(time.time() - t0, 15)
        self.assertEqual(st['status'], 'finished')
        self.assertEqual(st['finished_reason'], 'stopped by command')
        self.assertEqual(rc, 0)


class Integration(Base):
    def test_surface_honours_nightlane_lane(self):
        os.environ['NIGHTLANE_LANE'] = 'headless-x-1'
        self.assertEqual(core.surface(), 'headless-x-1')

    def test_stop_hook_and_spawn_stay_out_of_a_headless_lane(self):
        s = 'headless-x-2'
        os.environ['NIGHTLANE_LANE'] = s
        st = {'status': 'running', 'backend': 'headless', 'goal': self.goal, 'progress': self.goal, 'cycle': 1,
              'max_cycles': 5, 'max_agents': 3, 'deadline': '2999-01-01T00:00:00', 'cycle_started': 0}
        core.save(st, s)
        with mock.patch('sys.stdout', io.StringIO()) as out:
            self.assertEqual(core.hook_stop({'last_assistant_message': 'NIGHTLANE: CONTINUE', 'session_id': 'x'}), 0)
        self.assertEqual(out.getvalue(), '')
        self.assertEqual(core.load(s)['cycle'], 1)
        with mock.patch.dict(os.environ, {'NIGHTLANE_DRY_SPAWN': ''}), mock.patch.object(core.subprocess, 'Popen') as po:
            core.spawn_next_cycle(core.load(s), s)
        po.assert_not_called()

    def test_subagent_cap_reaches_the_lane_through_nightlane_lane(self):
        s = 'headless-x-3'
        os.environ['NIGHTLANE_LANE'] = s
        core.save({'status': 'running', 'backend': 'headless', 'goal': self.goal, 'cycle': 1, 'max_agents': 1,
                   'agents_this_cycle': 1, 'max_cycles': 5, 'deadline': '2999-01-01T00:00:00'}, s)
        with mock.patch('sys.stdout', io.StringIO()) as out:
            core.hook_agent({'tool_name': 'Agent'})
        self.assertIn('"deny"', out.getvalue())

    def test_supervisor_leaves_headless_lanes_to_their_runner(self):
        core.save({'status': 'stalled', 'backend': 'headless', 'goal': self.goal, 'cycle': 1,
                   'deadline': '2999-01-01T00:00:00'}, 'headless-x-4')
        with mock.patch.object(supervisor.ap, 'STATE_DIR', self.state), \
                mock.patch.object(supervisor, 'QUEUE', os.path.join(self.state, 'q.json')), \
                mock.patch.object(supervisor, 'MEM', os.path.join(self.state, 'm.json')), \
                mock.patch.object(supervisor, 'handle') as h, mock.patch.object(supervisor, 'refresh_sidebar'), \
                mock.patch.object(supervisor, 'watchdog') as w, \
                mock.patch.object(supervisor, 'write_heartbeat'), mock.patch.object(supervisor, 'morning_report'), \
                mock.patch.object(supervisor, 'tidy_manager'):
            supervisor.tick()
        h.assert_not_called()
        self.assertEqual(w.call_args[0][0], 'headless-x-4')  # only the runner watchdog looks at it

    def test_cli_help_lists_headless(self):
        with mock.patch('sys.stdout', io.StringIO()) as out:
            apcli.main(['help', 'all'])
        self.assertIn('headless <goal.md>', out.getvalue())
        with mock.patch('sys.stdout', io.StringIO()) as out, self.assertRaises(SystemExit):
            apcli.main(['headless', '--help'])
        self.assertIn('--permission-mode', out.getvalue())

    def test_parse_and_classify(self):
        self.assertEqual(headless.parse_result('noise\n{"result": "x"}\n')['result'], 'x')
        self.assertIsNone(headless.parse_result('not json'))
        self.assertEqual(headless.classify(None, 1), 'error')
        self.assertEqual(headless.classify({'result': "You've hit your session limit · resets 3am"}, 1), 'limit')
        self.assertEqual(headless.classify({'result': 'x', 'api_error_status': 429}, 1), 'limit')
        self.assertEqual(headless.classify({'result': 'billing_error'}, 1), 'blocked')
        self.assertEqual(headless.classify({'result': 'x', 'is_error': True}, 0), 'error')
        self.assertEqual(headless.classify({'result': 'x'}, 0), 'ok')
        self.assertEqual(headless.agent_cmd({'agent_cmd': 'my-claude --x', 'model': 'm', 'permission_mode': 'dontAsk'}),
                         ['my-claude', '--x', '-p', '--output-format', 'json', '--model', 'm',
                          '--permission-mode', 'dontAsk'])


if __name__ == '__main__':
    unittest.main()
