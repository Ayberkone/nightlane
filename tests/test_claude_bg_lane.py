"""A claude-bg lane end-to-end. The headless runner drives it, but every Claude Code run is a
background session started with `claude --bg -- "<prompt>"` (never typed) and watched with `claude agents --json`.
A FAKE `claude` (NIGHTLANE_CLAUDE_BIN) plays one plan step per `--bg` call in a temp git repo: commit, tick, progress
entry, then a session that reports `working` for a few polls and then its final state. The runner's sleep is a fake
clock that also ticks the supervisor's watchdog, so nothing here waits on the wall clock."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import core, headless, run, supervisor  # noqa: E402
from nightlane.backends import claude_bg  # noqa: E402

FAKE = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
d = os.environ["FAKE_DIR"]
a = sys.argv[1:]
with open(os.path.join(d, "calls.jsonl"), "a") as f:
    f.write(json.dumps({"argv": a, "cwd": os.getcwd()}) + "\n")
sp = os.path.join(d, "sessions.json")
S = json.load(open(sp)) if os.path.exists(sp) else {}
def save():
    json.dump(S, open(sp, "w"))
if a[:1] == ["--bg"]:
    plan = json.load(open(os.path.join(d, "plan.json")))
    n = len([k for k in S])
    step = plan[min(n, len(plan) - 1)]
    sid = "a%07x" % n
    goal = os.environ["FAKE_GOAL"]
    uid = ""
    if step.get("tick"):
        t = open(goal).read()
        i = t.find("- [ ]")
        if i >= 0:
            uid = t[i + 6:].split()[0] + " "
        open(goal, "w").write(t.replace("- [ ]", "- [x]", 1))
    if step.get("commit"):
        open("work.txt", "a").write("step %d\n" % n)
        subprocess.run(["git", "add", "-A"], check=True)
        subprocess.run(["git", "commit", "-qm", "%sstep %d" % (uid, n)], check=True)
    if "next" in step:
        open(goal[:-3] + "-PROGRESS.md", "a").write("### step %d\nResult: x\n**Next:** %s\n" % (n, step["next"]))
    prompt = a[a.index("--") + 1]
    open(os.path.join(d, "logs-%s.txt" % sid), "w").write(
        "> " + prompt + "\n\n" + step.get("result", "did a unit\n\nNIGHTLANE: CONTINUE") + "\n")
    S[sid] = {"state": step.get("state", "done"), "working": step.get("working", 2),
              "waitingFor": step.get("waitingFor")}
    save()
    print("backgrounded · %s · nl-lane" % sid)
    sys.exit(0)
if a[:2] == ["agents", "--help"]:
    print("Usage: claude agents [--json] [--all] [--cwd <path>]"); sys.exit(0)
if a[:2] == ["agents", "--json"]:
    rows = []
    for sid, s in S.items():
        st = s["state"]
        if s["working"] > 0 and st != "stopped":
            s["working"] -= 1
            st = "working"
        row = {"id": sid, "kind": "background", "state": st, "sessionId": sid + "-full-uuid"}
        if st == "blocked":
            row["waitingFor"] = s.get("waitingFor") or "permission prompt"
        rows.append(row)
    save()
    print(json.dumps(rows)); sys.exit(0)
if a[:1] == ["logs"]:
    p = os.path.join(d, "logs-%s.txt" % a[1])
    if not os.path.exists(p):
        sys.exit(1)
    sys.stdout.write(open(p).read()); sys.exit(0)
if a[:1] == ["stop"]:
    if a[1] in S:
        S[a[1]]["state"] = "stopped"; save(); sys.exit(0)
    sys.exit(1)
sys.exit(3)
'''

WORK = {'commit': True, 'tick': True}


def write(path, text):
    with open(path, 'w') as f:
        f.write(text)


def git(repo, *a):
    return subprocess.run(['git', '-C', repo, *a], capture_output=True, text=True, check=True).stdout.strip()


class Base(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.fake = tempfile.mkdtemp()
        self.repo = os.path.realpath(tempfile.mkdtemp())
        for d in (self.state, self.fake, self.repo):
            self.addCleanup(shutil.rmtree, d, True)
        git(self.repo, 'init', '-q')
        git(self.repo, 'config', 'user.email', 't@example.invalid')
        git(self.repo, 'config', 'user.name', 'T')
        git(self.repo, 'config', 'commit.gpgsign', 'false')
        write(os.path.join(self.repo, 'README'), 'x\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'first')
        self.goal = os.path.join(self.repo, 'NIGHTLANE-demo.md')
        write(self.goal, '# goal\n- [ ] U1 a\n- [ ] U2 b\n- [ ] U3 c\n')
        self.bin = os.path.join(self.fake, 'claude')
        write(self.bin, FAKE)
        os.chmod(self.bin, 0o755)
        env = {'NIGHTLANE_NO_NOTIFY': '1', 'NIGHTLANE_DRY_SPAWN': '1', 'NIGHTLANE_HEADLESS_RETRY_WAIT': '0',
               'NIGHTLANE_CLAUDE_BIN': self.bin, 'FAKE_DIR': self.fake, 'FAKE_GOAL': self.goal,
               'HOME': self.state, 'NIGHTLANE_CONFIG': os.devnull}
        self.envp = mock.patch.dict(os.environ, env)
        self.envp.start()
        self.addCleanup(self.envp.stop)
        for k in ('CMUX_SURFACE_ID', 'TMUX', 'TMUX_PANE', 'HERDR_PANE_ID', 'HERDR_ENV', 'NIGHTLANE_LANE',
                  'CLAUDE_CONFIG_DIR'):
            os.environ.pop(k, None)
        self.clock = [1_000_000.0]
        self.ticks = []
        for p in (mock.patch.object(core, 'STATE_DIR', self.state), mock.patch.object(headless, 'POLL', 5),
                  mock.patch.object(headless, 'PAUSE_POLL', 5), mock.patch.object(headless, 'SLEEP', self.sleep),
                  mock.patch.object(headless.random, 'uniform', return_value=0)):
            p.start()
            self.addCleanup(p.stop)
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)
        self.lane = headless.lane_id(self.goal)

    def sleep(self, secs):
        """The runner's sleep: the fake clock moves on and the supervisor's watchdog ticks at that time."""
        self.clock[0] += secs
        st = core.load(self.lane)
        if st:
            with mock.patch.object(supervisor, 'slog', lambda *a, **k: None):
                self.ticks.append(supervisor.watchdog(self.lane, st, {}, self.clock[0]))

    def units(self, n):
        """A goal of n units, for a test whose DONE comes after n ticks (a DONE with units open is refused)."""
        write(self.goal, '# goal\n' + ''.join(f'- [ ] U{i} u{i}\n' for i in range(1, n + 1)))

    def steps(self, *steps):
        write(os.path.join(self.fake, 'plan.json'), json.dumps(list(steps)))

    def run_lane(self, *extra):
        out = io.StringIO()
        rc = headless.cli([self.goal, '--for', '2h', '--claude-bg', *extra], out=out)
        return rc, out.getvalue(), core.load(self.lane)

    def calls(self):
        p = os.path.join(self.fake, 'calls.jsonl')
        if not os.path.exists(p):
            return []
        with open(p) as f:
            return [json.loads(x)['argv'] for x in f]

    def bg_calls(self):
        return [a for a in self.calls() if a[:1] == ['--bg']]


class EndToEnd(Base):
    def test_three_unit_lane_runs_to_done_on_background_sessions(self):
        self.steps(dict(WORK, next='U2'), dict(WORK, next='U3'),
                   dict(WORK, next='-', result='all three done\n\nNIGHTLANE: DONE'),
                   {'result': 'Summary: three units shipped.'})
        rc, out, st = self.run_lane('--max-cycles', '9', '--model', 'sonnet')
        self.assertEqual(rc, 0, out)
        self.assertEqual(st['status'], 'finished')
        self.assertEqual(st['finished_reason'], 'model reported DONE')
        self.assertEqual(st['via'], 'claude-bg')
        self.assertEqual([c['marker'] for c in st['cycles']], ['CONTINUE', 'CONTINUE', 'DONE'])
        self.assertEqual([c['units_done'] for c in st['cycles']], [1, 2, 3])
        self.assertEqual([c['session'] for c in st['cycles']], ['a0000000', 'a0000001', 'a0000002'])
        self.assertEqual(st['cycles'][-1]['sha'], git(self.repo, 'rev-parse', 'HEAD'))
        bg = self.bg_calls()
        self.assertEqual(len(bg), 4, out)  # 3 cycles + the summary, each its own session
        a = bg[0]
        self.assertEqual(a[a.index('--model') + 1], 'sonnet')
        self.assertIn('NIGHTLANE RULES', a[a.index('--append-system-prompt') + 1])
        settings = json.loads(a[a.index('--settings') + 1])
        self.assertEqual(settings['env']['NIGHTLANE_LANE'], self.lane)
        self.assertEqual(a[a.index('--name') + 1], claude_bg.session_name(self.lane, 1))
        self.assertTrue(a[a.index('--') + 1].startswith(core.RESUME_PREFIX + ' cycle 1/9'))
        self.assertTrue(bg[2][bg[2].index('--') + 1].startswith(core.RESUME_PREFIX + ' cycle 3/9'))
        self.assertTrue(bg[3][bg[3].index('--') + 1].startswith(core.SUMMARY_PREFIX))
        with open(os.path.join(self.state, self.lane + '.summary.md')) as f:
            self.assertIn('three units shipped', f.read())
        self.assertIn('claude attach a0000000', out.replace(self.bin, 'claude'))
        polls = [x for x in self.calls() if x[:2] == ['agents', '--json']]
        self.assertGreaterEqual(len(polls), 4 * 3)  # working, working, done for every session
        self.assertTrue(self.ticks)
        self.assertNotIn('restart', self.ticks)  # the supervisor never restarts a runner that is polling
        self.assertNotIn('bg_open', st)

    def test_the_prompt_echo_is_not_read_as_the_marker(self):
        # the logs show the prompt ("… `NIGHTLANE: CONTINUE` … or `NIGHTLANE: DONE` …"); the answer has no marker
        self.units(2)
        self.steps(dict(WORK, next='U2', result='did a unit, forgot the line'),
                   dict(WORK, next='-', result='NIGHTLANE: DONE'), {'result': 'summary'})
        rc, out, st = self.run_lane()
        self.assertEqual(rc, 0, out)
        self.assertEqual([c['marker'] for c in st['cycles']], ['NONE', 'DONE'])

    def test_missing_progress_entry_resumes_the_same_session_once(self):
        self.units(1)
        self.steps(dict(WORK, result='NIGHTLANE: CONTINUE'), dict(next='U2', result='entry written\nNIGHTLANE: DONE'),
                   {'result': 'summary'})
        rc, out, st = self.run_lane()
        self.assertEqual(rc, 0, out)
        bg = self.bg_calls()
        self.assertEqual(bg[1][bg[1].index('--resume') + 1], 'a0000000-full-uuid')
        self.assertIn('was not updated this cycle', bg[1][bg[1].index('--') + 1])
        self.assertEqual(len(st['cycles']), 1)
        self.assertEqual(st['cycles'][0]['marker'], 'DONE')


class Stalls(Base):
    def test_usage_limit_parks_then_reruns_the_same_cycle_in_a_new_session(self):
        self.units(1)
        self.steps({'state': 'failed', 'result': "You've hit your session limit · resets 3am"},
                   dict(WORK, next='-', result='NIGHTLANE: DONE'), {'result': 'summary'})
        parked = []
        with mock.patch.object(headless.Runner, 'park', lambda self, st, at, kind, text, parsed:
                               parked.append((kind, text)) or True):
            rc, out, st = self.run_lane()
        self.assertEqual(rc, 0, out)
        self.assertEqual(parked[0][0], 'session')
        self.assertIn('resets 3am', parked[0][1])
        bg = self.bg_calls()
        self.assertTrue(bg[0][bg[0].index('--') + 1].startswith(core.RESUME_PREFIX + ' cycle 1/'))
        self.assertTrue(bg[1][bg[1].index('--') + 1].startswith(core.RESUME_PREFIX + ' cycle 1/'))
        self.assertEqual([c['session'] for c in st['cycles']], ['a0000001'])

    def test_a_session_waiting_for_input_is_stopped_after_the_grace_and_retried_fresh(self):
        os.environ['NIGHTLANE_BG_WAIT_GRACE'] = '10'
        self.units(1)
        self.steps({'state': 'blocked', 'working': 0, 'result': 'Allow this command?'},
                   dict(WORK, next='-', result='NIGHTLANE: DONE'), {'result': 'summary'})
        rc, out, st = self.run_lane()
        self.assertEqual(rc, 0, out)
        self.assertIn(['stop', 'a0000000'], self.calls())
        self.assertIn('waited for input', out)
        with open(os.path.join(self.state, self.lane + '.events.jsonl')) as f:
            self.assertTrue(any('a0000000 is waiting for input' in json.loads(x).get('detail', '') + x for x in f))
        self.assertEqual(st['finished_reason'], 'model reported DONE')

    def test_a_session_that_keeps_vanishing_stalls_the_lane(self):
        self.steps({'state': 'stopped', 'working': 0})
        rc, out, st = self.run_lane()
        self.assertEqual(rc, 1, out)
        self.assertEqual(st['status'], 'stalled')
        self.assertEqual(len(self.bg_calls()), headless.RETRIES)  # each retry is a fresh session, nothing typed

    def test_stopping_the_lane_stops_the_running_session(self):
        self.steps({'working': 50})
        real = self.sleep

        def sleep(secs):
            real(secs)
            st = core.load(self.lane)
            if st and st.get('bg_session') and st['status'] == 'running':
                st['status'] = 'stopped'
                core.save(st, self.lane)
        with mock.patch.object(headless, 'SLEEP', sleep):
            rc, out, st = self.run_lane()
        self.assertIn(['stop', 'a0000000'], self.calls())
        self.assertIn('the lane was stopped', out)

    def test_dispatch_failure_is_retried_then_stalls(self):
        os.environ['NIGHTLANE_CLAUDE_BIN'] = os.path.join(self.fake, 'missing-claude')
        rc, out, st = self.run_lane()
        self.assertEqual(rc, 1, out)
        self.assertEqual(st['status'], 'stalled')
        self.assertIn('did not start a session', out)


class Respawn(Base):
    def test_respawn_argv_keeps_the_lane_on_claude_bg(self):
        st = {'goal': self.goal, 'via': 'claude-bg', 'cwd': self.repo}
        self.assertIn('--claude-bg', headless.respawn_argv(st))
        self.assertNotIn('--claude-bg', headless.respawn_argv({'goal': self.goal}))

    def test_runner_for_picks_the_bg_runner(self):
        self.assertIsInstance(headless.runner_for({'via': 'claude-bg'}, 'x'), headless.BgRunner)
        self.assertNotIsInstance(headless.runner_for({}, 'x'), headless.BgRunner)

    def test_a_new_runner_picks_up_the_open_session_instead_of_starting_a_second(self):
        self.steps({'working': 3})
        sid, _ = claude_bg.dispatch(self.repo, 'p')
        r = headless.BgRunner('x')
        self.assertEqual(r.adopt({'bg_open': {'id': sid, 'key': 'k'}}, 'k', self.repo), sid)
        self.assertIsNone(r.adopt({'bg_open': {'id': sid, 'key': 'k'}}, 'other call', self.repo))
        claude_bg.stop(sid)
        self.assertIsNone(r.adopt({'bg_open': {'id': sid, 'key': 'k'}}, 'k', self.repo))


class RunCommand(Base):
    def run_cmd(self, *argv):
        git(self.repo, 'switch', '-qc', 'nightlane/work')  # not a protected branch
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'goal')
        out = io.StringIO()
        with mock.patch.object(run, 'adopt_manager', lambda *a, **k: None):
            rc = run.cli([self.goal, '--backend', 'claude-bg', '--for', '2h', *argv], out=out)
        return rc, out.getvalue()

    def trust_repo(self):
        write(os.path.join(self.state, '.claude.json'),
              json.dumps({'projects': {self.repo: {'hasTrustDialogAccepted': True}}}))

    def test_dry_run_shows_the_headless_runner_with_claude_bg(self):
        self.trust_repo()
        rc, out = self.run_cmd('--dry-run', '--permission-mode', 'auto')
        self.assertEqual(rc, 0, out)
        self.assertIn('backend:   claude-bg', out)  # the 5-line dry run names it; --verbose shows the command
        self.assertNotIn('cannot run a lane yet', out)

    def test_verbose_dry_run_shows_the_claude_bg_command(self):
        self.trust_repo()
        rc, out = self.run_cmd('--dry-run', '--verbose', '--permission-mode', 'auto')
        self.assertEqual(rc, 0, out)
        self.assertIn('--claude-bg', out)
        self.assertIn('backend: claude-bg (detached', out)
        self.assertNotIn('cannot run a lane yet', out)

    def test_untrusted_folder_is_refused_with_the_hint(self):
        rc, out = self.run_cmd('--dry-run', '--permission-mode', 'auto')
        self.assertEqual(rc, 2, out)
        self.assertIn('never trusted', out)

    def test_other_agents_are_refused(self):
        self.trust_repo()
        rc, out = self.run_cmd('--dry-run', '--agent', 'codex')
        self.assertEqual(rc, 2, out)
        self.assertIn('runs Claude Code itself', out)

    def test_old_claude_without_background_sessions_is_refused(self):
        self.trust_repo()
        write(self.bin, '#!/bin/sh\nexit 1\n')
        rc, out = self.run_cmd('--dry-run')
        self.assertEqual(rc, 2, out)
        self.assertIn('needs Claude Code with background sessions', out)


if __name__ == '__main__':
    unittest.main()
