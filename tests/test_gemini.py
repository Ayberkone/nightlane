"""The Gemini CLI headless adapter (`--agent gemini`). A fake `gemini` prints what Gemini CLI 0.71.1 prints:
one pretty-printed `{session_id, response, stats}` object on stdout, or `{session_id, error: {type, message, code}}` on
stderr with the code as the exit status. When the real `gemini` is installed, one test runs it in a temp HOME with no
credentials and checks that its auth error parks the lane as blocked (no network: it fails before any request)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt
import io, json, os, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import agents, core, doctor, headless, run as aprun  # noqa: E402
from test_headless import Base, git, write  # noqa: E402

FAKE_GEMINI = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
plan = json.load(open(os.environ["FAKE_PLAN"]))
nf = os.environ["FAKE_PLAN"] + ".n"
n = int(open(nf).read()) if os.path.exists(nf) else 0
open(nf, "w").write(str(n + 1))
step = plan[min(n, len(plan) - 1)]
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "lane": os.environ.get("NIGHTLANE_LANE"), "cwd": os.getcwd()}) + "\n")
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
sid = f"sess-{n}"
if step.get("fail"):
    sys.stderr.write("Loaded cached credentials.\n")
    err = {"type": step.get("type", "Error"), "message": step["fail"]}
    if step.get("code"):
        err["code"] = step["code"]
    sys.stderr.write(json.dumps({"session_id": sid, "error": err}, indent=2) + "\n")
    sys.exit(step["code"] if isinstance(step.get("code"), int) and step["code"] < 256 else 1)
tokens = {"input": 150, "prompt": 400, "candidates": 30, "total": 450, "cached": 250, "thoughts": 10, "tool": 0}
out = {"session_id": sid, "response": step.get("result", "did a unit\nNIGHTLANE: CONTINUE"),
       "stats": {"models": {"gemini-2.5-pro": {"api": {"totalRequests": 2, "totalErrors": 0, "totalLatencyMs": 9},
                                               "tokens": tokens, "roles": {}}},
                 "tools": {"totalCalls": 1}, "files": {"totalLinesAdded": 1, "totalLinesRemoved": 0}}}
print(json.dumps(out, indent=2))
'''

WORK = {'commit': True, 'tick': True}


class GeminiLane(Base):
    def setUp(self):
        super().setUp()
        self.gemini = os.path.join(self.state, 'fake-gemini')
        write(self.gemini, FAKE_GEMINI)
        os.chmod(self.gemini, 0o755)
        os.environ['NIGHTLANE_GEMINI_CMD'] = f'{sys.executable} {self.gemini}'
        os.environ['NIGHTLANE_AGENT_CMD'] = '/nonexistent/claude'  # a claude wrapper must not leak into gemini

    def test_gemini_lane_runs_three_cycles_with_verified_facts_and_tokens(self):
        self.steps(dict(WORK, next='U2'), dict(WORK, next='U3'), dict(WORK, next='-', result='done\nNIGHTLANE: DONE'),
                   {'result': 'Summary: three units.'})
        rc, out, st = self.run_lane('--agent', 'gemini', '--model', 'gemini-2.5-pro', '--permission-mode',
                                    'bypassPermissions', '--max-cycles', '9')
        self.assertEqual(rc, 0, out)
        self.assertEqual(st['agent'], 'gemini')
        self.assertEqual(st['finished_reason'], 'model reported DONE')
        self.assertEqual([c['marker'] for c in st['cycles']], ['CONTINUE', 'CONTINUE', 'DONE'])
        self.assertEqual([c['units_done'] for c in st['cycles']], [1, 2, 3])
        self.assertEqual(st['cycles'][-1]['sha'], git(self.repo, 'rev-parse', 'HEAD'))
        self.assertEqual(st['tokens']['main']['input'], 450)  # tokens.input = prompt - cached
        self.assertEqual(st['tokens']['main']['cache_read'], 750)
        self.assertEqual(st['tokens']['main']['output'], 120)  # candidates + thoughts
        self.assertEqual(st['tokens']['messages'], 6)  # api.totalRequests
        self.assertFalse(st.get('cost_usd'))  # gemini reports no cost
        self.assertEqual(st['session_id'], 'sess-2')
        a = self.calls()[0]['argv']
        self.assertEqual(a[:3], ['--output-format', 'json', '--skip-trust'])
        self.assertEqual(a[a.index('--model') + 1], 'gemini-2.5-pro')
        self.assertEqual(a[a.index('--approval-mode') + 1], 'yolo')
        self.assertEqual(a[-2], '--prompt')
        self.assertIn('NIGHTLANE RULES', a[-1])
        self.assertIn(core.RESUME_PREFIX + ' cycle 1/9', a[-1])
        self.assertNotIn('--append-system-prompt', a)
        with open(os.path.join(self.state, headless.lane_id(self.goal) + '.summary.md')) as f:
            self.assertIn('three units', f.read())

    def test_missing_progress_entry_resumes_the_gemini_session(self):
        self.steps({'commit': True, 'tick': True}, dict(next='U2', result='entry written\nNIGHTLANE: DONE'), {})
        rc, out, st = self.run_lane('--agent', 'gemini')
        self.assertEqual(rc, 0, out)
        a = self.calls()[1]['argv']
        self.assertEqual(a[a.index('--resume') + 1], 'sess-0')
        self.assertNotIn('--approval-mode', self.calls()[0]['argv'])  # none given → gemini's own settings decide

    def test_gemini_quota_error_on_stderr_waits_then_reruns_the_same_cycle(self):
        write(self.goal, '# goal\n- [ ] U1 a\n')  # one unit: its DONE is a real one
        self.steps({'fail': 'You have exhausted your capacity on this model. Your quota will reset after 1s.',
                    'type': 'TerminalQuotaError', 'code': 429},
                   dict(WORK, next='U2', result='NIGHTLANE: DONE'), {})
        rc, out, st = self.run_lane('--agent', 'gemini')
        self.assertEqual(rc, 0, out)
        self.assertEqual([c['n'] for c in st['cycles']], [1])
        self.assertIn(core.RESUME_PREFIX + ' cycle 1/', self.calls()[1]['argv'][-1])
        with open(os.path.join(core.STATE_DIR, headless.lane_id(self.goal) + '.agent.log')) as f:
            self.assertIn('TerminalQuotaError', f.read())  # stderr still reaches the agent log

    def test_gemini_auth_error_blocks_the_lane(self):
        self.steps({'fail': 'Please set an Auth method in your settings.json', 'code': 41})
        rc, out, st = self.run_lane('--agent', 'gemini')
        self.assertEqual(len(self.calls()), 1, out)  # no retries: it needs the owner
        self.assertNotEqual(st['status'], 'running')
        self.assertIn('Auth method', json.dumps(st))

    def test_gemini_turn_limit_is_an_error_not_a_limit(self):
        self.steps({'fail': 'Reached max session turns', 'code': 53})
        with mock.patch.object(headless, 'RETRIES', 2):
            rc, out, st = self.run_lane('--agent', 'gemini')
        self.assertEqual(rc, 1, out)
        self.assertEqual(st['status'], 'stalled')


# These tests run `nightlane run` against this repo's own checkout, which may be on main (CI).
@mock.patch.dict(os.environ, {'NIGHTLANE_PROTECTED_BRANCHES': 'none'})
class Adapter(unittest.TestCase):
    g = agents.get('gemini')

    def test_permission_modes_map_to_approval_modes(self):
        with mock.patch.dict(os.environ, {'NIGHTLANE_GEMINI_CMD': 'gemini', 'NIGHTLANE_CONFIG': os.devnull}):
            argv = lambda pm: self.g.argv({'permission_mode': pm}, 'P', 'R')
            mode = lambda pm: argv(pm)[argv(pm).index('--approval-mode') + 1]
            self.assertEqual(argv(None), ['gemini', '--output-format', 'json', '--skip-trust', '--prompt',
                                          'R\n\n---\n\nP'])
            self.assertEqual([mode(m) for m in ('acceptEdits', 'auto', 'plan', 'bypassPermissions', 'yolo')],
                             ['auto_edit', 'auto_edit', 'plan', 'yolo', 'yolo'])

    def test_parse(self):
        self.assertIsNone(self.g.parse('not json', 'Loaded cached credentials.\n'))
        self.assertIsNone(self.g.parse('', ''))
        pretty = json.dumps({'session_id': 's', 'response': 'hi', 'stats': {'models': {}}}, indent=2)
        r = self.g.parse('Warning: something\n' + pretty + '\n', '')
        self.assertEqual((r['result'], r['session_id'], r['is_error']), ('hi', 's', False))
        r = self.g.parse('', json.dumps({'session_id': 's2', 'error': {'type': 'X', 'message': 'boom', 'code': 1}},
                                        indent=2))
        self.assertTrue(r['is_error'])
        self.assertEqual((r['session_id'], r['error'], r['result']), ('s2', 'X: boom', 'X: boom'))
        # no `input` field (older versions): prompt - cached
        r = self.g.parse(json.dumps({'response': '', 'stats': {'models': {'m': {'tokens': {
            'prompt': 100, 'cached': 40, 'candidates': 5}}}}}), '')
        self.assertEqual(r['usage'], {'input_tokens': 60, 'output_tokens': 5, 'cache_read_input_tokens': 40})

    def test_limit_counts_only_in_errors(self):
        ok = {'result': 'I documented the "exhausted your daily quota" message\nNIGHTLANE: CONTINUE'}
        self.assertEqual(headless.classify(ok, 0, self.g), 'ok')
        lim = {'result': '', 'error': 'TerminalQuotaError: You have exhausted your daily quota on this model.',
               'is_error': True}
        self.assertEqual(headless.classify(lim, 1, self.g), 'limit')
        self.assertEqual(headless.classify({'result': '', 'error': 'X', 'is_error': True, 'api_error_status': 429},
                                           1, self.g), 'limit')
        self.assertEqual(headless.classify({'result': '', 'error': 'Error: no auth', 'error_code': 41,
                                            'is_error': True}, 41, self.g), 'blocked')

    def test_reset_times(self):
        base = core.now().replace(hour=10, minute=0, second=0, microsecond=0)
        at, kind = self.g.reset('Your quota will reset after 2h30m15s.', base)
        self.assertEqual((at - base, kind), (dt.timedelta(hours=2, minutes=30, seconds=15), 'usage'))
        self.assertEqual(self.g.reset('quota will reset after 45s', base)[0] - base, dt.timedelta(seconds=45))
        self.assertEqual(self.g.reset('Please try again in 3 hours', base)[0] - base, dt.timedelta(hours=3))
        self.assertIsNone(self.g.reset('You have exhausted your daily quota on this model.', base)[0])

    def test_run_passes_gemini_to_headless_and_refuses_it_for_tabs(self):
        import shutil, tempfile  # the raw template is refused now; a filled-in goal
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        goal = os.path.join(d, 'NIGHTLANE-x.md')
        with open(goal, 'w') as f:
            f.write('# X\n\nGoal: x.\n\n## Units\n\n- [ ] U1 Do x\n  - verify: `true`\n')
        out = io.StringIO()
        self.assertEqual(aprun.cli([goal, '--backend', 'headless', '--agent', 'gemini', '--dry-run', '--verbose'], out), 0)
        self.assertIn('--agent gemini', out.getvalue())
        self.assertEqual(aprun.cli([goal, '--backend', 'tmux', '--agent', 'gemini', '--dry-run'], io.StringIO()), 2)

    def test_doctor_says_which_agent_clis_have_adapters(self):
        which = lambda n: f'/bin/{n}' if n in ('claude', 'gemini', 'aider') else None
        with mock.patch.dict(os.environ, {'NIGHTLANE_CONFIG': os.devnull}):
            os.environ.pop('NIGHTLANE_AGENT_CMD', None)
            d = doctor.c_agent(which)['detail']
        self.assertIn('--agent ready: gemini', d)
        self.assertIn('aider (no adapter yet)', d)


@unittest.skipUnless(shutil.which('gemini'), 'gemini CLI not installed')
class RealGemini(unittest.TestCase):
    def test_real_gemini_without_credentials_is_parsed_as_blocked(self):
        home = tempfile.mkdtemp()
        g = agents.get('gemini')
        argv = g.argv({'agent_cmd': shutil.which('gemini')}, 'say hi', 'rules')
        env = {'PATH': os.environ.get('PATH', ''), 'HOME': home}
        wait = _fsutil.scaled(90)
        try:
            p = subprocess.run(argv, cwd=home, env=env, capture_output=True, text=True, timeout=wait)
        except subprocess.TimeoutExpired:
            self.skipTest(f'gemini did not exit within {wait:g} s')
        finally:
            shutil.rmtree(home, ignore_errors=True)
        res = g.parse(p.stdout, p.stderr)
        self.assertIsNotNone(res, (p.returncode, p.stdout[-500:], p.stderr[-500:]))
        self.assertTrue(res['is_error'])
        self.assertTrue(res['session_id'])
        self.assertEqual(headless.classify(res, p.returncode, g), 'blocked', res)


class RealGeminiSkipMessage(unittest.TestCase):
    def test_the_skip_names_the_scaled_wait_it_used(self):
        # load 70 on 14 cores: the 90 s wait becomes 450 s, and the skip says so (it said 90 s whatever the load)
        t = RealGemini('test_real_gemini_without_credentials_is_parsed_as_blocked')
        def slow(*a, **kw):
            raise subprocess.TimeoutExpired(a[0], kw['timeout'])
        with mock.patch.object(_fsutil, 'load_now', lambda: 70.0), mock.patch.object(_fsutil, 'cpu_cores', lambda: 14), \
                mock.patch.object(shutil, 'which', lambda n: f'/bin/{n}'), mock.patch.object(subprocess, 'run', slow):
            with self.assertRaises(unittest.SkipTest) as cm:
                t.test_real_gemini_without_credentials_is_parsed_as_blocked()
        self.assertEqual(str(cm.exception), 'gemini did not exit within 450 s')


if __name__ == '__main__':
    unittest.main()
