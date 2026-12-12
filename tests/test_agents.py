"""Agent adapters. Claude Code stays the default (its argv is unchanged); Codex CLI runs a headless lane via
`codex exec --json`, driven here by a fake `codex` that speaks the documented JSONL events in a temp git repo."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt
import io, json, os, sys, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import agents, cli as apcli, core, headless, run as aprun  # noqa: E402
from test_headless import Base, git, write  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
from _fsutil import _r  # noqa: E402

# Same plan format as test_headless.FAKE, but the output is codex exec --json JSONL.
FAKE_CODEX = r'''#!/usr/bin/env python3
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
ev = [{"type": "thread.started", "thread_id": f"thread-{n}"}, {"type": "turn.started"},
      {"type": "item.started", "item": {"id": "item_1", "type": "command_execution", "command": "bash -lc ls",
                                        "status": "in_progress"}}]
if step.get("fail"):
    ev.append({"type": "turn.failed", "error": {"message": step["fail"]}})
else:
    ev.append({"type": "item.completed", "item": {"id": "item_2", "type": "reasoning", "text": "thinking"}})
    ev.append({"type": "item.completed", "item": {"id": "item_3", "type": "agent_message",
                                                  "text": step.get("result", "did a unit\nNIGHTLANE: CONTINUE")}})
    ev.append({"type": "turn.completed", "usage": {"input_tokens": 200, "cached_input_tokens": 150,
                                                   "output_tokens": 20, "reasoning_output_tokens": 5}})
for e in ev:
    print(json.dumps(e))
sys.exit(1 if step.get("fail") else 0)
'''

WORK = {'commit': True, 'tick': True}


class CodexLane(Base):
    def setUp(self):
        super().setUp()
        self.codex = os.path.join(self.state, 'fake-codex')
        write(self.codex, FAKE_CODEX)
        os.chmod(self.codex, 0o755)
        os.environ['NIGHTLANE_CODEX_CMD'] = f'{sys.executable} {self.codex}'
        os.environ['NIGHTLANE_AGENT_CMD'] = '/nonexistent/claude'  # a claude wrapper must not leak into codex

    def test_codex_lane_runs_three_cycles_with_verified_facts_and_tokens(self):
        self.steps(dict(WORK, next='U2'), dict(WORK, next='U3'), dict(WORK, next='-', result='done\nNIGHTLANE: DONE'),
                   {'result': 'Summary: three units.'})
        rc, out, st = self.run_lane('--agent', 'codex', '--model', 'gpt-5-codex', '--max-cycles', '9')
        self.assertEqual(rc, 0, out)
        self.assertEqual(st['agent'], 'codex')
        self.assertEqual(st['finished_reason'], 'model reported DONE')
        self.assertEqual([c['marker'] for c in st['cycles']], ['CONTINUE', 'CONTINUE', 'DONE'])
        self.assertEqual([c['units_done'] for c in st['cycles']], [1, 2, 3])
        self.assertEqual(st['cycles'][-1]['sha'], git(self.repo, 'rev-parse', 'HEAD'))
        self.assertEqual(st['tokens']['main']['input'], 600)
        self.assertEqual(st['tokens']['main']['cache_read'], 450)
        self.assertEqual(st['tokens']['main']['output'], 60)
        self.assertEqual(st['tokens']['messages'], 3)
        self.assertFalse(st.get('cost_usd'))  # codex reports no cost
        self.assertEqual(st['session_id'], 'thread-2')
        a = self.calls()[0]['argv']
        self.assertEqual(a[:2], ['exec', '--json'])
        self.assertEqual(a[a.index('--model') + 1], 'gpt-5-codex')
        self.assertEqual(a[a.index('--sandbox') + 1], 'workspace-write')  # codex's read-only default can't commit
        self.assertNotIn('--append-system-prompt', a)
        self.assertIn('NIGHTLANE RULES', a[-1])
        self.assertIn(core.RESUME_PREFIX + ' cycle 1/9', a[-1])
        self.assertIn('three units', _r(os.path.join(self.state, headless.lane_id(self.goal) + '.summary.md')))

    def test_missing_progress_entry_resumes_the_codex_thread(self):
        self.steps({'commit': True, 'tick': True}, dict(next='U2', result='entry written\nNIGHTLANE: DONE'), {})
        rc, out, st = self.run_lane('--agent', 'codex')
        self.assertEqual(rc, 0, out)
        a = self.calls()[1]['argv']
        self.assertEqual(a[a.index('resume') + 1], 'thread-0')
        self.assertLess(a.index('--sandbox'), a.index('resume'))  # exec flags go before `resume`

    def test_codex_usage_limit_waits_then_reruns_the_same_cycle(self):
        write(self.goal, '# goal\n- [ ] U1 a\n')  # one unit: its DONE is a real one
        self.steps({'fail': "You've hit your usage limit. Try again in 1 second."},
                   dict(WORK, next='U2', result='NIGHTLANE: DONE'), {})
        rc, out, st = self.run_lane('--agent', 'codex')
        self.assertEqual(rc, 0, out)
        self.assertIn('usage limit', out)
        self.assertEqual([c['n'] for c in st['cycles']], [1])
        self.assertIn(core.RESUME_PREFIX + ' cycle 1/', self.calls()[1]['argv'][-1])

    def test_codex_failure_is_an_error_not_a_limit(self):
        self.steps({'fail': 'stream disconnected'})
        with mock.patch.object(headless, 'RETRIES', 2):
            rc, out, st = self.run_lane('--agent', 'codex')
        self.assertEqual(rc, 1, out)
        self.assertEqual(st['status'], 'stalled')


# These tests run `nightlane run` against this repo's own checkout, which may be on main (CI).
@mock.patch.dict(os.environ, {'NIGHTLANE_PROTECTED_BRANCHES': 'none'})
class Adapters(unittest.TestCase):
    def test_claude_argv_is_unchanged(self):
        st = {'agent_cmd': 'my-claude --x', 'model': 'm', 'permission_mode': 'dontAsk'}
        self.assertEqual(agents.get(None).argv(st, 'P', 'R', resume='s1'),
                         ['my-claude', '--x', '-p', '--output-format', 'json', '--model', 'm',
                          '--permission-mode', 'dontAsk', '--resume', 's1', '--append-system-prompt', 'R', 'P'])
        self.assertEqual(headless.agent_cmd(st)[:5], ['my-claude', '--x', '-p', '--output-format', 'json'])

    def test_codex_permission_modes_map_to_sandboxes(self):
        c = agents.get('codex')
        with mock.patch.dict(os.environ, {'NIGHTLANE_CODEX_CMD': 'codex', 'NIGHTLANE_CONFIG': os.devnull}):
            argv = lambda pm: c.argv({'permission_mode': pm}, 'P', 'R')
            self.assertEqual(argv(None)[:4], ['codex', 'exec', '--json', '--sandbox'])
            self.assertEqual(argv('plan')[argv('plan').index('--sandbox') + 1], 'read-only')
            self.assertIn('--dangerously-bypass-approvals-and-sandbox', argv('bypassPermissions'))
            self.assertEqual(argv('danger-full-access')[4], 'danger-full-access')
            self.assertEqual(argv('acceptEdits')[-1], 'R\n\n---\n\nP')

    def test_codex_parse(self):
        c = agents.get('codex')
        self.assertIsNone(c.parse('not json\n'))
        self.assertIsNone(c.parse(''))
        r = c.parse('{"type":"thread.started","thread_id":"t1"}\n{"type":"error","message":"boom"}\n')
        self.assertTrue(r['is_error'])
        self.assertEqual((r['session_id'], r['result']), ('t1', 'boom'))
        r = c.parse('{"type":"item.completed","item":{"type":"agent_message","text":"a"}}\n'
                    '{"type":"item.completed","item":{"type":"agent_message","text":"b"}}\n')
        self.assertEqual(r['result'], 'a\n\nb')
        self.assertFalse(r['is_error'])

    def test_codex_limit_only_counts_in_errors(self):
        c = agents.get('codex')
        ok = {'result': "I fixed the 'hit your usage limit' banner\nNIGHTLANE: CONTINUE", 'is_error': False}
        self.assertEqual(headless.classify(ok, 0, c), 'ok')
        lim = {'result': '', 'error': "You've hit your usage limit. Try again in 3 hours.", 'is_error': True}
        self.assertEqual(headless.classify(lim, 1, c), 'limit')
        self.assertEqual(headless.classify({'result': '', 'error': 'billing_error', 'is_error': True}, 1, c),
                         'blocked')
        self.assertEqual(headless.classify({'result': "You've hit your session limit · resets 3am"}, 1), 'limit')

    def test_codex_reset_times(self):
        c = agents.get('codex')
        base = core.now().replace(hour=10, minute=0, second=0, microsecond=0)
        at, kind = c.reset('try again in 2 hours 30 minutes.', base)
        self.assertEqual((at - base, kind), (dt.timedelta(hours=2, minutes=30), 'usage'))
        self.assertEqual(c.reset('Try again in 1 day 2h', base)[0] - base, dt.timedelta(hours=26))
        at, _ = c.reset('Try again at 3:00 PM.', base)
        self.assertEqual((at.hour, at.minute, at.date()), (15, 0, base.date()))
        self.assertIsNone(c.reset('Try again later.', base)[0])

    def test_unknown_agent(self):
        with self.assertRaises(ValueError):
            agents.get('gpt')

    def test_run_passes_agent_to_headless_and_refuses_it_for_tabs(self):
        out = io.StringIO()
        import shutil, tempfile  # the raw template is refused now; a filled-in goal
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        goal = os.path.join(d, 'NIGHTLANE-x.md')
        with open(goal, 'w') as f:
            f.write('# X\n\nGoal: x.\n\n## Units\n\n- [ ] U1 Do x\n  - verify: `true`\n')
        rc = aprun.cli([goal, '--backend', 'headless', '--agent', 'codex', '--dry-run', '--verbose'], out)
        self.assertEqual(rc, 0)
        self.assertIn('--agent codex', out.getvalue())
        out = io.StringIO()
        self.assertEqual(aprun.cli([goal, '--backend', 'tmux', '--agent', 'codex', '--dry-run', '--verbose'], out), 2)
        self.assertIn('headless', out.getvalue())

    def test_help_lists_agent(self):
        with mock.patch('sys.stdout', io.StringIO()) as out, self.assertRaises(SystemExit):
            apcli.main(['headless', '--help'])
        self.assertIn('--agent {claude,codex,gemini}', out.getvalue())


if __name__ == '__main__':
    unittest.main()
