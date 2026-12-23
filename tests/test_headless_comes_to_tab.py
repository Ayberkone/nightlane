"""A lane that runs headless only because its terminal did not answer goes into a tab once the terminal answers.

22 Dec: the terminal app refused connections a dozen times (once for over an hour) while it stayed up. Managers in
its tabs ran `nightlane run`, got "could not open a cmux tab … Try `--backend headless`", and reran with
`--backend headless`. Those lanes were born headless, so the supervisor's move back (which only takes lanes it moved
itself, `moved_from`) never brought them into a tab: they ran out of the owner's sight until they finished.

Wanted: when the tab backend opens no tab because it does not answer, `nightlane run` starts the lane headless by
itself and records that the lane wants a tab (`wants_tab`: backend, socket, the caller's workspace). An explicit
`--backend headless` typed from inside a tab backend that does not answer gets the same record. The supervisor then
gives such a lane the same trip back into a tab as a moved lane. A lane the user chose to run headless while the
terminal answers (or from a plain shell) stays headless.

Fake backends, fake spawns (the "detached runner" starts in-process with a stub runner loop), temp state dirs: nothing
here opens a real tab, reads the real ~/.nightlane or signals a real process."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, re, shlex, time, unittest  # noqa: E402
from unittest import mock  # noqa: E402

import test_move_back_to_tab as mb  # noqa: E402  module imports: their test classes must not run twice
import test_run as tr  # noqa: E402
import test_supervisor_headless_fallback as hf  # noqa: E402
from nightlane import backends, core, headless, supervisor  # noqa: E402

KEY = 'wants_tab'  # the headless lane's "headless only because its tab backend did not answer" record
NEW, RUNNER = mb.NEW, mb.RUNNER
STEADY = mb.STEADY
CALLER_WS = 'W7'  # the workspace of the tab that ran `nightlane run`


class Cmux(hf.Cmux):
    """hf's cmux ('ok' answers, 'down' = Connection refused) whose new tabs open (`tab`) or not (None)."""

    def __init__(self, answer='ok', tab=None):
        super().__init__()
        self.answer = answer
        self.tab = tab

    def new_tab(self, cwd=None, command=None, name=None, description=None):
        self._rec('new_tab', cwd, command, name)
        return self.tab


class RunBase(tr.Base):
    """`nightlane run` with a fake cmux; the detached runner's `start` runs in-process (its loop is a stub), so the
    lane file it writes is the one a real runner would write."""

    def setUp(self):
        super().setUp()
        os.environ['NIGHTLANE_NO_CAFFEINATE'] = '1'
        self.wire_hooks()
        self.spawned = []

        def spawn(argv, cwd, lane):
            self.spawned.append((list(argv), cwd, lane))
            with mock.patch.object(headless, 'runner_for', return_value=mock.Mock(run=mock.Mock(return_value=0))):
                headless.cli(argv[argv.index('headless') + 1:], io.StringIO())
            return mock.Mock(pid=4242, returncode=None, poll=mock.Mock(return_value=None)), \
                os.path.join(self.state, f'{lane}.runner.log')
        p = mock.patch.object(headless, 'spawn', side_effect=spawn)
        p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(tr.run.time, 'sleep')  # run_headless waits half a second for a runner that exits at once
        p.start(); self.addCleanup(p.stop)
        self.hid = headless.lane_id(self.goal)

    def in_cmux_tab(self):
        os.environ.update(CMUX_SURFACE_ID='MGR', CMUX_WORKSPACE_ID=CALLER_WS)

    def use(self, answer, tab=None):
        self.cmux = Cmux(answer, tab)
        backends.use(self.cmux)

    def go(self, *extra):
        return self.run_cli(self.goal, '--cwd', self.repo, '--for', '2h', '--no-baseline',
                            '--permission-mode', 'auto', *extra)

    def lane(self):
        return core.load(self.hid) or {}

    def record(self):
        return self.lane().get(KEY)


class RunWhileTabBackendDown(RunBase):
    """(a) The backend comes from the caller's cmux tab; cmux opens no tab and does not answer its ping."""

    def test_the_lane_starts_headless_and_wants_a_tab(self):
        self.in_cmux_tab()
        self.use('down')
        rc, out = self.go()
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.spawned), 1, out)
        _argv, cwd, lane = self.spawned[0]
        self.assertEqual((cwd, lane), (self.repo, self.hid))
        st = self.lane()
        self.assertEqual((st.get('status'), st.get('backend')), ('running', 'headless'), out)
        rec = self.record()
        self.assertIsInstance(rec, dict, st)
        self.assertEqual(rec.get('backend'), 'cmux')
        self.assertIn('backend_socket', rec)
        self.assertEqual(rec.get('workspace'), CALLER_WS)
        self.assertNotIn('moved_from', st)  # born headless: not a lane the supervisor moved

    def test_one_line_says_why_it_runs_headless_and_that_it_comes_into_a_tab(self):
        self.in_cmux_tab()
        self.use('down')
        rc, out = self.go()
        self.assertEqual(rc, 0, out)
        said = [ln for ln in out.splitlines()
                if re.search(r'(?i)cmux', ln) and re.search(r'(?i)answer', ln) and re.search(r'(?i)headless', ln)
                and re.search(r'(?i)\btab\b', ln)]
        self.assertEqual(len(said), 1, out)
        self.assertNotIn('--backend headless', out)
        self.assertNotIn('could not open', out)
        # no lane tab was opened or recorded (the caller's own tab may be kept as the manager, as for any run)
        self.assertEqual(set(self.queue().get('tabs') or {}) - {'MGR'}, set())

    def test_a_tab_backend_that_answers_but_opens_no_tab_still_fails_without_the_headless_advice(self):
        self.in_cmux_tab()
        self.use('ok')
        rc, out = self.go()
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.spawned, [])
        self.assertNotIn('--backend headless', out)
        self.assertEqual(self.lane(), {})


class ExplicitHeadlessWhileDown(RunBase):
    """(b) `--backend headless` typed from inside a cmux tab while cmux does not answer: headless only because of
    the outage, so the lane wants a tab too."""

    def test_the_explicit_headless_lane_wants_a_tab(self):
        self.in_cmux_tab()
        self.use('down')
        rc, out = self.go('--backend', 'headless')
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.spawned), 1, out)
        rec = self.record()
        self.assertIsInstance(rec, dict, self.lane())
        self.assertEqual(rec.get('backend'), 'cmux')
        self.assertEqual(rec.get('workspace'), CALLER_WS)
        self.assertEqual(self.cmux.calls and [c for c in self.cmux.calls if c[0] == 'new_tab'], [])


class MissingCmux(Cmux):
    """A cmux whose program cannot be run at all: its ping says 'not found' (backends.down_reason(missing=True))."""

    def ping(self):
        self.down = backends.down_reason(None, missing=True)
        return self.down


class MissingProgram(RunBase):
    """R6: a tab backend whose program is missing (not installed, not on PATH) is no outage. backends.md says "does
    not answer" means connection refused / no socket; a missing program never answers, so a lane started headless
    "until cmux answers" would wait out of sight for nothing. A tab run keeps the "is it installed?" error and
    starts nothing; an explicit `--backend headless` runs headless with no record and no tab promise."""

    def use_missing(self):
        self.cmux = MissingCmux()
        backends.use(self.cmux)

    def test_a_tab_run_fails_and_asks_whether_it_is_installed(self):
        self.in_cmux_tab()
        self.use_missing()
        rc, out = self.go()
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.spawned, [], out)
        self.assertEqual(self.lane(), {})
        self.assertIn('installed', out)
        self.assertNotIn('moves into a cmux tab', out)
        self.assertNotIn('answers but opened none', out)  # it does not answer: it is not there
        self.assertNotIn('--backend headless', out)

    def test_an_explicit_headless_run_stays_headless_without_a_promise(self):
        self.in_cmux_tab()
        self.use_missing()
        rc, out = self.go('--backend', 'headless')
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.spawned), 1, out)
        self.assertIsNone(self.record(), self.lane())
        self.assertNotIn('moves into a cmux tab', out)
        self.assertNotIn('did not answer', out)


class ExplicitHeadlessWhileDownNoHooks(RunBase):
    """R1: `--backend headless` typed in a cmux tab during an outage, in the user's own checkout where the Stop hook
    is not wired. A headless lane there runs without it, but the supervisor keeps a lane without it headless (a tab
    would stop after one cycle), so the promised tab never came. The hooks are wired as for a tab lane; where they
    cannot be (git tracks settings.local.json), the lane runs headless for good and nothing promises a tab."""

    def wire_hooks(self):  # RunBase wires them; here they are missing
        pass

    def test_the_hooks_are_wired_so_the_lane_can_come_into_a_tab(self):
        self.in_cmux_tab()
        self.use('down')
        self.assertIsNot(tr.run.hooks_wired(self.repo), True)
        rc, out = self.go('--backend', 'headless')
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.spawned), 1, out)
        self.assertIsInstance(self.record(), dict, self.lane())
        self.assertIs(tr.run.hooks_wired(self.repo), True, out)  # the move back's `hooks_wired` check passes
        self.assertIn('moves into a cmux tab', out)

    def test_a_tracked_settings_file_keeps_it_headless_without_a_promise(self):
        import subprocess
        git = lambda *a: subprocess.run(['git', '-C', self.repo, *a], check=True, capture_output=True)  # noqa: E731
        git('init', '-q')
        os.makedirs(os.path.join(self.repo, '.claude'))
        with open(os.path.join(self.repo, '.claude', 'settings.local.json'), 'w') as f:
            f.write('{}\n')
        git('add', '.claude/settings.local.json')
        git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'settings')
        self.in_cmux_tab()
        self.use('down')
        rc, out = self.go('--backend', 'headless')
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.spawned), 1, out)  # still started: headless was what the user typed
        self.assertIsNone(self.record(), self.lane())
        self.assertNotIn('moves into a cmux tab', out)
        said = [ln for ln in out.splitlines() if 'cmux did not answer' in ln and 'stays headless' in ln]
        self.assertEqual(len(said), 1, out)
        self.assertNotIn('not started', out)
        with open(os.path.join(self.repo, '.claude', 'settings.local.json')) as f:
            self.assertEqual(f.read(), '{}\n')  # the owner's tracked file is left alone


class UntrustedCheckout(RunBase):
    """R2: a lane in a folder Claude Code never trusted. The "tab opens on 'Do you trust…'" warning printed before
    the tab failed to open, for a lane that then ran headless; and the supervisor would open its tab on the trust
    prompt, fail the move and alert on every answer streak. Now the warning comes only with a tab that opened, and
    the outage line says the lane comes into a tab once the folder is trusted (the supervisor waits for that)."""

    WARNING = 'the lane waits there until someone answers'

    def setUp(self):
        super().setUp()
        with open(os.path.join(self.home, '.claude.json'), 'w') as f:  # Claude Code has never trusted the repo
            json.dump({'projects': {}}, f)

    def assert_trust_said_once(self, out):
        said = [ln for ln in out.splitlines() if 'moves into a cmux tab' in ln and 'Claude Code trusts' in ln]
        self.assertEqual(len(said), 1, out)
        self.assertIn('answer Yes, then /exit', out)
        self.assertNotIn(self.WARNING, out)  # no tab opened, so no tab waits on the prompt

    def test_the_fallback_names_the_trust_prompt_instead_of_a_tab_warning(self):
        self.in_cmux_tab()
        self.use('down')
        rc, out = self.go()
        self.assertEqual(rc, 0, out)
        self.assertIsInstance(self.record(), dict, self.lane())
        self.assert_trust_said_once(out)

    def test_explicit_headless_during_the_outage_names_the_trust_prompt(self):
        self.in_cmux_tab()
        self.use('down')
        rc, out = self.go('--backend', 'headless')
        self.assertEqual(rc, 0, out)
        self.assertIsInstance(self.record(), dict, self.lane())
        self.assert_trust_said_once(out)

    def test_explicit_headless_in_its_own_worktree_marks_it_trusted(self):  # nightlane's checkout: no prompt later
        from nightlane import trust, worktree
        wt = os.path.join(self.tmp, 'wt', 'repo-x')
        os.makedirs(os.path.join(wt, '.claude'))
        with open(os.path.join(wt, '.claude', 'settings.json'), 'w') as f:  # its Stop hook is wired
            json.dump({'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'nightlane hook-stop'}]}]}}, f)
        rec = {'path': wt, 'branch': 'nightlane/x', 'action': 'create', 'goal': None, 'repo': self.repo}
        for p in (mock.patch.object(worktree, 'ensure', return_value=dict(rec)),
                  mock.patch.object(worktree, 'plan', return_value=dict(rec)),
                  mock.patch.object(tr.run, 'goal_untracked', return_value=False),
                  mock.patch.object(tr.run, 'on_protected', return_value=None)):
            p.start(); self.addCleanup(p.stop)
        self.in_cmux_tab()
        self.use('down')
        rc, out = self.go('--backend', 'headless', '--worktree')
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.spawned), 1, out)
        self.assertIsInstance(self.record(), dict, self.lane())
        self.assertIs(trust.trusted(wt), True, out)
        self.assertIn('trusting', out)
        self.assertNotIn('Claude Code trusts', out)  # the plain promise: nothing left for the owner to do
        self.assertFalse(trust.trusted(self.repo))  # the user's own checkout stays their call

    def test_a_tab_that_opens_still_warns(self):
        self.in_cmux_tab()
        self.use('ok', tab='T9')
        rc, out = self.go()
        self.assertEqual(rc, 0, out)
        self.assertIn(self.WARNING, out)
        self.assertNotIn('Claude Code trusts', out)

    def test_a_trusted_folder_gets_the_plain_line(self):
        with open(os.path.join(self.home, '.claude.json'), 'w') as f:
            json.dump({'projects': {self.repo: {'hasTrustDialogAccepted': True}}}, f)
        self.in_cmux_tab()
        self.use('down')
        rc, out = self.go()
        self.assertEqual(rc, 0, out)
        self.assertNotIn('Claude Code trusts', out)
        self.assertNotIn(self.WARNING, out)


class ExplicitHeadlessWhileUp(RunBase):
    """(c) A lane the user chose to run headless stays headless: no record, and the move back never touches it."""

    def never_moves(self):
        st = self.lane()
        mem = {}
        for i in range(int(STEADY // 60) + 3):
            supervisor.move_back_to_tab([(self.hid, core.load(self.hid))], mem, hf.T0 + i * 60)
        self.assertFalse(self.lane().get('move_back'), self.lane())
        self.assertFalse(self.lane().get('move_back_ready'))
        self.assertEqual([c for c in self.cmux.calls if c[0] == 'new_tab'], [])
        self.assertEqual(self.lane().get('status'), st.get('status'))

    def test_inside_a_cmux_tab_that_answers(self):
        self.in_cmux_tab()
        self.use('ok', tab='S5')
        rc, out = self.go('--backend', 'headless')
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.spawned), 1, out)
        self.assertEqual(self.lane().get('backend'), 'headless')
        self.assertIsNone(self.record(), self.lane())
        self.never_moves()

    def test_from_a_plain_shell(self):
        self.use('down', tab='S5')  # even a cmux that does not answer: the caller is in no terminal at all
        rc, out = self.go('--backend', 'headless')
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.spawned), 1, out)
        self.assertIsNone(self.record(), self.lane())
        self.never_moves()

    def test_picked_headless_from_a_plain_shell(self):
        self.use('ok', tab='S5')
        rc, out = self.go()  # no terminal, no config: headless is the pick
        self.assertEqual(rc, 0, out)
        self.assertIsNone(self.record(), self.lane())


class RecordPassing(unittest.TestCase):
    """How the runner's `start` takes the record `nightlane run` hands it (headless.WANTS_TAB_ENV)."""

    def test_a_dict_sets_it_and_the_variable_never_reaches_the_agents(self):
        env, st = {headless.WANTS_TAB_ENV: json.dumps({'backend': 'cmux', 'backend_socket': None, 'workspace': 'W'})}, {}
        headless.keep_wants_tab(st, env)
        self.assertEqual(st[KEY], {'backend': 'cmux', 'backend_socket': None, 'workspace': 'W'})
        self.assertNotIn(headless.WANTS_TAB_ENV, env)

    def test_null_drops_an_old_record(self):  # a rerun the user chose headless while the terminal answers
        st = {KEY: {'backend': 'cmux'}}
        headless.keep_wants_tab(st, {headless.WANTS_TAB_ENV: 'null'})
        self.assertNotIn(KEY, st)

    def test_no_variable_keeps_it(self):  # the supervisor respawns a dead runner without `nightlane run`
        st = {KEY: {'backend': 'cmux'}}
        headless.keep_wants_tab(st, {})
        self.assertEqual(st[KEY], {'backend': 'cmux'})


class ParkedLaneWakeLine(RunBase):
    """R4: the command that starts a parked lane again (supervisor.parked_cmd, in the wake line) leaves out
    `--backend headless` for a lane headless only because its tab backend did not answer: a parked lane is
    `finished`, so a headless rerun while cmux answers would start it without its record, out of sight for good."""

    def parked_fallback_lane(self):
        self.in_cmux_tab()
        self.use('down')
        rc, out = self.go()
        self.assertEqual(rc, 0, out)
        st = self.lane()
        self.assertIsInstance(st.get(KEY), dict, st)
        # the temp repo is no git checkout, so core.repo_root fell back past it: pin it, or the rerun's --cwd
        # would name a real folder
        st.update(status='finished', finished_reason='parked: until a date', repo=self.repo)
        core.save(st, self.hid)
        return st

    @staticmethod
    def pairs(w):
        return [w[i:i + 2] for i in range(len(w) - 1)]

    def test_a_lane_that_wants_a_tab_gets_no_headless_flag(self):
        w = shlex.split(supervisor.parked_cmd(self.parked_fallback_lane()))
        self.assertNotIn('--backend', w)
        self.assertIn(['--permission-mode', 'auto'], self.pairs(w))  # its other flags stay

    def test_followed_while_cmux_answers_it_opens_a_tab(self):
        w = shlex.split(supervisor.parked_cmd(self.parked_fallback_lane()))
        self.use('ok', tab='S5')
        self.spawned.clear()
        rc, out = self.run_cli(*w[2:], '--no-baseline')
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.spawned, [], out)  # no headless runner
        self.assertEqual(len([c for c in self.cmux.calls if c[0] == 'new_tab']), 1, out)

    def test_a_lane_started_headless_by_choice_keeps_the_flag(self):
        self.in_cmux_tab()
        self.use('ok', tab='S5')
        rc, out = self.go('--backend', 'headless')
        self.assertEqual(rc, 0, out)
        self.assertIsNone(self.record(), self.lane())
        w = shlex.split(supervisor.parked_cmd(dict(self.lane(), status='finished', repo=self.repo)))
        self.assertIn(['--backend', 'headless'], self.pairs(w))


class DoctorRerunKeepsTheRecord(RunBase):
    """R7: doctor's fix for a dead headless runner is `nightlane run <goal> --backend headless` ("rerun to continue at
    the same cycle"). For a lane that wants a tab that rerun continues the same live lane, so it keeps its record and
    still comes into a tab; dropping `--backend` from doctor's line instead would be refused (the dead lane is still
    live on that goal). A lane chosen headless gets no record from the same rerun."""

    def kill_runner(self):
        import subprocess, sys
        p = subprocess.Popen([sys.executable, '-c', 'pass']); p.wait()  # a pid that is gone
        st = self.lane()
        st.update(runner_pid=p.pid, heartbeat=0, repo=self.repo)
        core.save(st, self.hid)
        self.assertEqual(headless.runner_state(core.load(self.hid), self.hid), 'dead')

    def doctors_fix(self):
        from nightlane import doctor
        r = doctor.c_headless()
        self.assertEqual(r['status'], doctor.FAIL, r)
        m = re.search(r'same cycle: (nightlane run .*?) — or', r['fix'])
        self.assertTrue(m, r['fix'])
        return shlex.split(m.group(1))

    def follow(self, w):
        self.spawned.clear()
        return self.run_cli(*w[2:], '--cwd', self.repo, '--no-baseline')  # --cwd: never the real checkout

    def fallback_lane_with_a_dead_runner(self):
        self.in_cmux_tab()
        self.use('down')
        rc, out = self.go()
        self.assertEqual(rc, 0, out)
        self.assertIsInstance(self.record(), dict, self.lane())
        self.kill_runner()

    def test_followed_in_a_cmux_tab_that_answers_it_keeps_the_record_and_moves(self):
        self.fallback_lane_with_a_dead_runner()
        self.use('ok', tab='S5')
        rc, out = self.follow(self.doctors_fix())
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.spawned), 1, out)  # the same lane, continued headless
        self.assertEqual(self.spawned[0][2], self.hid)
        rec = self.record()
        self.assertIsInstance(rec, dict, self.lane())
        self.assertEqual((rec.get('backend'), rec.get('workspace')), ('cmux', CALLER_WS))
        self.assertEqual(len([ln for ln in out.splitlines() if re.search(r'(?i)cmux tab', ln)]), 1, out)
        mem, t0 = {}, time.time()  # the lane's deadline is real time (2 h from now)
        for i in range(int(STEADY // 60) + 3):
            supervisor.move_back_to_tab([(self.hid, core.load(self.hid))], mem, t0 + i * 60)
        self.assertTrue(self.lane().get('move_back'), self.lane())

    def test_followed_from_a_plain_shell_it_keeps_the_record(self):
        self.fallback_lane_with_a_dead_runner()
        for k in ('CMUX_SURFACE_ID', 'CMUX_WORKSPACE_ID'):
            os.environ.pop(k, None)
        self.use('ok', tab='S5')
        rc, out = self.follow(self.doctors_fix())
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.spawned), 1, out)
        self.assertEqual((self.record() or {}).get('backend'), 'cmux', self.lane())

    def test_where_its_hooks_cannot_be_wired_it_says_it_stays_headless(self):  # U5: no silent drop of the record
        import subprocess
        self.fallback_lane_with_a_dead_runner()
        os.remove(os.path.join(self.repo, '.claude', 'settings.json'))  # the hooks are gone, and the file nightlane
        with open(os.path.join(self.repo, '.claude', 'settings.local.json'), 'w') as f:  # would write is tracked
            f.write('{}\n')
        git = lambda *a: subprocess.run(['git', '-C', self.repo, *a], check=True, capture_output=True)  # noqa: E731
        git('init', '-q')
        git('add', '.claude/settings.local.json')
        git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'settings')
        self.assertIsNot(tr.run.hooks_wired(self.repo), True)
        self.use('ok', tab='S5')
        rc, out = self.follow(self.doctors_fix())
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.spawned), 1, out)  # still continued headless
        self.assertIsNone(self.record(), self.lane())
        self.assertNotIn('moves into a cmux tab', out)
        said = [ln for ln in out.splitlines() if 'cmux did not answer' in ln and 'stays headless' in ln]
        self.assertEqual(len(said), 1, out)
        with open(os.path.join(self.repo, '.claude', 'settings.local.json')) as f:
            self.assertEqual(f.read(), '{}\n')  # the owner's tracked file is left alone

    def test_a_lane_chosen_headless_gets_no_record(self):
        self.in_cmux_tab()
        self.use('ok', tab='S5')
        rc, out = self.go('--backend', 'headless')
        self.assertEqual(rc, 0, out)
        self.kill_runner()
        rc, out = self.follow(self.doctors_fix())
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.spawned), 1, out)
        self.assertIsNone(self.record(), self.lane())
        self.assertNotIn('cmux tab', out)


class OneCommandStartConfigHeadless(RunBase):
    """R5: the one-command start (`nightlane "<task>"`) hands `nightlane run` a `--backend` only when the user typed
    one. With config `NIGHTLANE_BACKEND = headless` the lane was chosen headless, so it gets no record even when it
    starts from a cmux tab during an outage (run.cli reads a `--backend headless` it is given as typed)."""

    def setUp(self):
        super().setUp()
        os.environ['NIGHTLANE_BACKEND'] = 'headless'
        self.in_cmux_tab()
        self.use('down')

    def backend_flag(self, *words):
        """The `--backend` pair of the argv the one-command start gives run.cli ([] when it gives none)."""
        from nightlane import oneshot, run
        task = oneshot.parse(['add a greet function', *words])
        w = oneshot.run_argv(task, self.goal, 'nightlane/greet', self.repo, run.pick_backend(task.backend))
        return w[w.index('--backend'):w.index('--backend') + 2] if '--backend' in w else []

    def test_a_config_pick_reaches_run_as_no_flag_and_stays_headless(self):
        flag = self.backend_flag()
        self.assertEqual(flag, [])
        rc, out = self.go(*flag)
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.spawned), 1, out)
        self.assertIsNone(self.record(), self.lane())
        self.assertNotRegex(out, r'(?i)moves into a cmux tab')

    def test_a_typed_backend_still_reaches_run(self):
        flag = self.backend_flag('--backend', 'headless')
        self.assertEqual(flag, ['--backend', 'headless'])
        rc, out = self.go(*flag)
        self.assertEqual(rc, 0, out)
        self.assertIsInstance(self.record(), dict, self.lane())  # typed during the outage: it wants a tab


class BornHeadlessBase(mb.Base):
    """A lane born headless with the record (and no `moved_from`): no tab record of its own exists."""

    def setUp(self):
        super().setUp()
        os.remove(os.path.join(self.tmp, 'S1.json'))  # mb.Base's tab lane: this lane never had a tab
        self.rec = {'backend': 'cmux', 'backend_socket': None, 'workspace': 'W1'}
        self.lane(s=self.hid, backend='headless', surface=self.hid, workspace=None, cwd=self.repo, spawn=None,
                  human_at=None, runner_pid=RUNNER, heartbeat=self.at, **{KEY: dict(self.rec)})
        self.procs = [mb.proc(RUNNER, f'python3 -m nightlane headless {self.goal}')]
        with open(os.path.join(self.tmp, f'{self.hid}.log'), 'a') as f:
            f.write('cycle 4 ran headless\n')
        self.wired = True  # the Stop hook is wired in the lane's checkout (run.hooks_wired reads the real ~ otherwise)
        p = mock.patch('nightlane.run.hooks_wired', side_effect=lambda cwd: self.wired)
        p.start()
        self.addCleanup(p.stop)
        self.trusted = True  # Claude Code trusts the lane's checkout (trust.trusted reads ~/.claude.json otherwise)
        p = mock.patch('nightlane.trust.trusted', side_effect=lambda path, env=None: self.trusted)
        p.start()
        self.addCleanup(p.stop)


class BornHeadlessMovesBack(BornHeadlessBase):
    """(d) The born-headless lane with the record moves into a tab like a moved lane."""

    def test_steady_answers_ask_the_runner_to_leave(self):
        self.answers()
        self.assertTrue(self.asked(), self.log())
        self.assertEqual(self.new_tabs(), [])  # its runner still lives: no second agent
        self.assertEqual(self.state(self.hid)['status'], 'running')

    def test_once_the_runner_left_a_tab_opens_and_the_lane_follows_it(self):
        before = self.state(self.hid)
        self.answers()
        self.runner_leaves()
        self.tab_ready()
        self.run_ticks(2, 'ok')
        self.assertEqual(len(self.new_tabs()), 1, self.log())
        new = self.state(NEW)
        self.assertEqual((new['status'], new['backend'], new['surface'], new['workspace']),
                         ('running', 'cmux', NEW, 'W1'))
        self.assertIn('backend_socket', new)
        for k in ('goal', 'cycle', 'deadline', 'max_cycles', 'max_agents', 'permission_mode', 'repo'):
            self.assertEqual(new.get(k), before.get(k), k)
        for k in ('runner_pid', 'agent_pid', 'move_back', 'move_back_ready', KEY):
            self.assertFalse(new.get(k), k)  # the record does not follow the lane into its tab
        old = self.state(self.hid)
        self.assertEqual((old['status'], old['moved_to']), ('finished', NEW))
        self.assertEqual(self.resumed, [NEW], self.log())
        self.assertEqual(len(self.live_records()), 1, self.live_records())

    def test_nothing_while_cmux_does_not_answer(self):
        self.run_ticks(int(STEADY // 60) + 2, 'down')
        self.assertFalse(self.asked(), self.log())
        self.assertEqual(self.new_tabs(), [])

    def test_move_back_off_keeps_it_headless(self):
        os.environ['NIGHTLANE_SUP_MOVE_BACK'] = 'off'
        self.answers()
        self.assertFalse(self.asked(), self.log())
        self.assertEqual(self.new_tabs(), [])


class BornHeadlessSafeties(BornHeadlessBase):
    """U3: the moved path's safeties hold for the born-headless lane too."""

    def test_without_the_stop_hook_in_its_checkout_it_stays_headless(self):  # a tab there stops after one cycle
        self.wired = False
        self.answers()
        self.assertFalse(self.asked(), self.log())
        self.assertEqual(self.new_tabs(), [])

    def test_in_a_folder_claude_code_never_trusted_it_stays_headless(self):  # R2: a tab there waits on the prompt
        self.trusted = False
        self.answers()
        self.assertFalse(self.asked(), self.log())
        self.assertEqual(self.new_tabs(), [])
        self.assertNotIn('move_back_failed', json.dumps(self.state(self.hid)))

    def test_no_tab_it_goes_on_headless_and_keeps_its_record(self):
        self.answers()
        self.cmux.fail_tab = True
        self.runner_leaves()
        self.run_ticks(2, 'ok')
        self.assertEqual(len(self.new_tabs()), 1, self.log())
        self.assertEqual(len(self.spawned), 1, self.log())  # its runner respawned
        st = self.state(self.hid)
        self.assertEqual((st['status'], st['backend'], st.get(KEY)), ('running', 'headless', self.rec))
        self.assertFalse(st.get('moved_from') or st.get('move_back') or st.get('move_back_ready'), st)
        self.assertEqual([s for s, _ in self.live_records()], [self.hid])

    def test_no_prompt_in_its_new_tab_it_goes_on_headless_and_keeps_its_record(self):  # U5
        self.answers()
        self.runner_leaves()
        self.run_ticks(1, 'ok')
        self.assertEqual(len(self.new_tabs()), 1, self.log())
        self.assertNotIn(KEY, self.state(NEW))
        self.procs.append(mb.proc(77001, 'claude --permission-mode auto', NEW))  # the tab's agent, never at a prompt
        self.dies_on = {77001}
        self.cmux.agents[NEW] = 'agent'
        self.cmux.ready[NEW] = 'busy'
        self.run_ticks(int(mb.PROMPT_WAIT // mb.MIN) + 3, 'ok')
        self.assertEqual(self.resumed, [])
        self.assertEqual({k[0] for k in self.kills}, {77001})  # only the new tab's agent, ended before the respawn
        self.assertEqual(len(self.spawned), 1, self.log())  # its runner respawned, once
        st = self.state(self.hid)
        self.assertEqual((st['status'], st['backend'], st.get(KEY)), ('running', 'headless', self.rec))
        self.assertFalse(st.get('moved_from') or st.get('moved_to') or st.get('move_back') or
                         st.get('move_back_ready'), st)
        self.assertEqual([s for s, _ in self.live_records()], [self.hid])  # neither a tab lane nor two lanes
        self.assertEqual(supervisor.tab_to_go_to(self.hid, st), self.rec)  # it comes into a tab at a later streak

    def test_near_its_deadline_it_stays_headless(self):
        self.update(self.hid, deadline=supervisor.dt.datetime.fromtimestamp(
            self.at + (STEADY // mb.MIN + 2) * mb.MIN + supervisor.MOVE_BACK_MIN_LEFT // 2).isoformat())
        self.answers()
        self.assertFalse(self.asked(), self.log())
        self.assertEqual(self.new_tabs(), [])

    def test_a_record_naming_headless_is_no_tab_to_go_to(self):
        self.update(self.hid, **{KEY: {'backend': 'headless'}})
        self.answers()
        self.assertFalse(self.asked(), self.log())
        self.assertEqual(self.new_tabs(), [])


class BornHeadlessOneAgent(BornHeadlessBase):
    """R3: the runner said it left (`move_back_ready`) but it, or its agent, still lives → no tab (never two agents);
    the tab opens once it is gone."""

    def still_on_its_way_out(self):
        self.assertTrue(supervisor.move_back_step(self.hid, self.state(self.hid), {}, self.at, None, True))
        self.assertEqual(self.new_tabs(), [], self.log())
        self.assertEqual(self.kills, [])
        self.procs = []
        self.run_ticks(1, 'ok')
        self.assertEqual(len(self.new_tabs()), 1, self.log())

    def test_no_tab_while_the_runner_lives(self):
        self.answers()
        self.update(self.hid, move_back_ready=self.at)  # it said it left, but its process is still exiting
        self.run_ticks(5, 'ok')
        self.still_on_its_way_out()

    def test_no_tab_while_the_lanes_agent_lives(self):
        self.answers()
        self.update(self.hid, move_back_ready=self.at, agent_pid=mb.AGENT)
        self.procs = [mb.proc(mb.AGENT, 'claude -p --output-format json')]
        self.run_ticks(5, 'ok')
        self.still_on_its_way_out()


class MovedLaneUnchanged(mb.Base):
    """(e) A lane the supervisor moved (`moved_from`, no record) goes back exactly as today."""

    def test_the_moved_lane_goes_back_into_its_old_tabs_workspace(self):
        self.moved_back()
        new = self.state(NEW)
        self.assertEqual((new['status'], new['backend'], new['surface'], new['moved_from'], new['workspace']),
                         ('running', 'cmux', NEW, self.hid, 'W1'))
        self.assertNotIn(KEY, new)
        old = self.state(self.hid)
        self.assertEqual((old['status'], old['moved_to']), ('finished', NEW))
        self.assertNotIn(KEY, old)

    def test_a_moved_lane_whose_old_tab_lost_its_pointer_stays_headless(self):
        self.moved()
        self.update('S1', moved_to=None)
        self.answers()
        self.assertFalse(self.asked(), self.log())
        self.assertEqual(self.new_tabs(), [])


class NoStartWords(unittest.TestCase):
    """U4: the "lane did not start" alert and the docs no longer send a reader to `--backend headless` when a tab
    does not open (that is what kept 23 lanes out of sight): `nightlane run` falls back by itself."""
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    KW = dict(goal='NIGHTLANE-x.md', backend='cmux', tab='T1', secs=60, script='/s/launch.sh')

    def test_the_alert_says_run_falls_back_by_itself_in_both_languages(self):
        from nightlane import i18n
        for lang, run_line in (('en', '`nightlane run <goal>`'), ('tr', '`nightlane run <hedef>`')):
            msg = i18n.t('sup.no_start', lang, **self.KW)
            self.assertNotIn('--backend headless', msg, lang)
            self.assertIn(run_line, msg, lang)
            self.assertIn('cmux', msg.split(run_line, 1)[1], lang)  # names the backend it waits on

    def test_the_docs_say_a_lane_run_started_headless_comes_into_a_tab(self):
        def read(rel):
            with open(os.path.join(self.ROOT, rel), encoding='utf-8') as f:
                return f.read()
        backends_md = read('docs/reference/backends.md')
        self.assertIn('**When a tab does not open:**', backends_md)
        for rel in ('docs/reference/backends.md', 'docs/reference/cli.md', 'docs/reference/configuration.md'):
            text = read(rel)
            self.assertNotRegex(text, r'(?i)a lane started headless is never moved', rel)
            self.assertNotIn('Never for a lane started headless,', text, rel)
        import _changelog
        lines = _changelog.current(read('CHANGELOG.md'))
        # a released line keeps its shipped words (v3.7.3's move-back line); only unreleased words must not say it
        self.assertNotIn('Lanes started headless are never touched', _changelog.newest(read('CHANGELOG.md')))
        self.assertIn('runs headless and comes into a tab later', lines)


if __name__ == '__main__':
    unittest.main()
