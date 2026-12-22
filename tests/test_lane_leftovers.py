"""What a lane started ends with the lane, and doctor shows what outlived its folder.

22 Dec: the owner's Mac ran at load 30–75 with memory nearly gone; among the causes were processes that had outlived
what started them (a test's dashboard server, 10 days, its temp folder gone; two orphaned dev servers of another
project, 17 and 18 days; a simulator driver left 12 h after another project's lane finished). The supervisor now ends
the orphans (ppid 1) a lane started once that lane has ended a while ago, and tells the lane's manager what it ended
(`[sup] end_leftovers = off`: it only tells). `nightlane doctor` lists orphans whose working folder no longer exists.

A process is tied to a lane only by its environment: `NIGHTLANE_LANE=<lane id>` (headless runner and agent), or the
tab variable (cmux CMUX_SURFACE_ID) equal to the ended lane's `surface` while no running lane and no manager uses that
tab. Nothing here reads or signals a real process: the process table (`core.proc_table`) and the kills (`core.kill`,
`core.killpg`) are injected; the doctor check gets its process list and its folder lookup handed in."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt  # noqa: E402
import json, os, re, signal, tempfile, shutil, unittest  # noqa: E402
from unittest import mock  # noqa: E402

import test_supervisor_headless_fallback as hf  # noqa: E402  module import: its test classes must not run twice
from nightlane import core, doctor, supervisor  # noqa: E402

T0, MIN, HOUR, DAY = hf.T0, 60, 3600, 86400
VAR = 'CMUX_SURFACE_ID'


def proc(pid, cmd, pgid=None, ppid=1, lane=None, tab=None, age=3 * HOUR, env_tail=None):
    """One row of the fake process table (`ps -E` on macOS, /proc on Linux): `lane` is NIGHTLANE_LANE, `tab` the cmux
    tab id the process inherited, `age` seconds since it started. `env_tail`: the real macOS row shape, the
    environment (space-joined `KEY=VAL`) after the arguments in `cmd`; the arguments alone stay in `args`, which the
    fake `core.plain_cmds` hands back."""
    env = {}
    if lane:
        env['NIGHTLANE_LANE'] = lane
    if tab:
        env[VAR] = tab
    row = {'pid': pid, 'pgid': pgid or pid, 'ppid': ppid, 'cmd': cmd, 'env': env, 'age': age}
    if env_tail is not None:
        marks = ' '.join(f'{k}={v}' for k, v in env.items())
        row.update(args=cmd, cmd=' '.join(x for x in (cmd, env_tail, marks) if x))
    return row


def iso(at):
    return dt.datetime.fromtimestamp(at).isoformat(timespec='seconds')


class Base(hf.Base):
    """hf.Base gives a temp state dir, a fake cmux, a fake clock and lane S1 running in tab S1. Added here: ended lanes,
    a registered manager (tab MGR), the fake process table, the injected kills and the manager's wakes."""

    def setUp(self):
        super().setUp()
        self.procs = []
        self.kills = []      # ('pid' | 'pg', id, signal)
        self.dies_on = set()  # pids that end on SIGTERM (a group signal ends every member it reaches)
        self.reads = 0       # process-table reads

        def table():
            self.reads += 1
            return [dict(p, env=dict(p['env'])) for p in self.procs]

        def gone(pids, sig):
            if sig == signal.SIGKILL:
                self.procs = [p for p in self.procs if p['pid'] not in pids]
            else:
                self.procs = [p for p in self.procs if p['pid'] not in pids or p['pid'] not in self.dies_on]

        def kill(pid, sig):
            self.kills.append(('pid', pid, sig))
            gone({pid}, sig)

        def killpg(pgid, sig):
            self.kills.append(('pg', pgid, sig))
            gone({p['pid'] for p in self.procs if p['pgid'] == pgid}, sig)
        self.plain_reads = []  # pids each `core.plain_cmds` call asked for

        def plain(pids):  # the command without the environment, of the pids still listed
            self.plain_reads.append(list(pids))
            return {p['pid']: p.get('args', p['cmd']) for p in self.procs if p['pid'] in pids}
        for name, val in (('proc_table', table), ('kill', kill), ('killpg', killpg), ('plain_cmds', plain)):
            p = mock.patch.object(core, name, val)
            p.start(); self.addCleanup(p.stop)
        # the wait between SIGTERM and SIGKILL: short here (no wall-clock), created if the module has none yet
        p = mock.patch.object(supervisor, 'LEFTOVER_TERM_GRACE', 0.01, create=True)
        p.start(); self.addCleanup(p.stop)
        self.wakes = []

        def wake(mgr, text, q):
            self.wakes.append((mgr, text))
            return True
        p = mock.patch.object(supervisor, 'wake_manager', side_effect=wake)
        p.start(); self.addCleanup(p.stop)
        with open(supervisor.QUEUE, 'w') as f:
            json.dump({'manager_surface': 'MGR'}, f)
        os.environ.pop('NIGHTLANE_SUP_END_LEFTOVERS', None)
        os.environ.pop('NIGHTLANE_TEST_NO_LEFTOVER_SWEEP', None)  # the sandbox's switch: on here, with fakes only

    def ended(self, s, ago, backend='cmux', **kw):
        """Lane `s` (tab `s`) that finished `ago` seconds before T0, its summary done."""
        at = T0 - ago
        return self.lane(s, status='finished', finished_at=iso(at), finished_reason='DONE', summary_at=iso(at),
                         backend=backend, spawn=None, **kw)

    def signalled(self):
        """Every pid a kill reached (a group signal: every member of that group at the time)."""
        return [k[1] for k in self.kills]

    def told(self, pid):
        """The manager wakes that name `pid`."""
        return [(m, t) for m, t in self.wakes if re.search(rf'\b{pid}\b', t)]


class EndsAnEndedLanesOrphans(Base):
    def test_an_orphan_of_a_headless_lane_that_ended_15_min_ago_gets_sigterm(self):
        self.ended('H1', 15 * MIN, backend='headless', surface=None)
        self.procs = [proc(4711, 'node /w/app/node_modules/.bin/vite --port 5173', lane='H1')]
        self.dies_on = {4711}
        supervisor.tick(at=T0)
        self.assertIn(4711, self.signalled(), self.log())
        self.assertEqual([k for k in self.kills if k[2] == signal.SIGKILL], [])  # it ended on SIGTERM
        self.assertEqual(self.procs, [])

    def test_still_there_after_the_grace_gets_sigkill(self):
        self.ended('H1', 15 * MIN, backend='headless', surface=None)
        self.procs = [proc(4711, 'xcodebuild test-without-building -scheme WebDriverAgentRunner', lane='H1')]
        supervisor.tick(at=T0)  # it ignores SIGTERM
        sigs = [k[2] for k in self.kills if k[1] == 4711]
        self.assertEqual(sigs, [signal.SIGTERM, signal.SIGKILL], self.log())
        self.assertEqual(self.procs, [])

    def test_an_orphan_carrying_the_tab_of_an_ended_tab_lane_is_ended_too(self):
        self.ended('S9', 15 * MIN)
        self.procs = [proc(4712, 'pnpm dev', tab='S9')]
        self.dies_on = {4712}
        supervisor.tick(at=T0)
        self.assertIn(4712, self.signalled(), self.log())

    def test_a_lane_whose_worktree_is_gone_still_has_its_orphans_ended_and_told(self):
        gone = os.path.join(self.tmp, 'gone-worktree')  # landed: its worktree was removed, the orphan lives on
        self.ended('H1', 15 * MIN, backend='headless', surface=None, goal=os.path.join(gone, 'GOAL.md'),
                   progress=os.path.join(gone, 'GOAL-PROGRESS.md'), repo=gone)
        self.procs = [proc(4711, 'node vite', lane='H1')]
        self.dies_on = {4711}
        supervisor.tick(at=T0)
        self.assertIn(4711, self.signalled(), self.log())
        self.assertEqual(len(self.told(4711)), 1, self.wakes)

    def test_the_manager_gets_one_alert_naming_pid_age_and_command(self):
        self.ended('H1', 15 * MIN, backend='headless', surface=None)
        self.ended('S9', 20 * MIN)
        self.procs = [proc(4711, 'node /w/app/node_modules/.bin/vite --port 5173', lane='H1', age=2 * DAY),
                      proc(4712, 'pnpm dev', tab='S9', age=5 * HOUR)]
        self.dies_on = {4711, 4712}
        for i in range(3):  # three ticks: still one alert
            supervisor.tick(at=T0 + i * MIN)
        both = [(m, t) for m, t in self.wakes if '4711' in t and '4712' in t]
        self.assertEqual(len(both), 1, self.wakes)  # one prompt to the manager lists both
        self.assertEqual(len(self.told(4711)), 1, self.wakes)
        mgr, text = both[0]
        self.assertEqual(mgr, 'MGR')
        self.assertIn('vite --port 5173', text)
        self.assertIn('pnpm dev', text)
        self.assertRegex(text, r'\b2\s?d')  # its age
        self.assertRegex(text, r'\b5\s?h')

    def test_a_group_leader_whose_whole_group_is_the_lanes_gets_a_group_signal(self):
        self.ended('H1', 15 * MIN, backend='headless', surface=None)
        self.procs = [proc(4720, 'npm run dev', lane='H1'),
                      proc(4721, 'node server.js', pgid=4720, ppid=4720, lane='H1')]
        self.dies_on = {4720, 4721}
        supervisor.tick(at=T0)
        self.assertIn(('pg', 4720, signal.SIGTERM), self.kills, self.log())
        self.assertEqual(self.procs, [])

    def test_a_group_with_a_member_not_of_the_lane_is_never_signalled_as_a_group(self):
        self.ended('H1', 15 * MIN, backend='headless', surface=None)
        self.procs = [proc(4730, 'npm run dev', lane='H1'),
                      proc(4731, 'node keep.js', pgid=4730, ppid=4730)]  # no lane mark: it is not the lane's
        self.dies_on = {4730}
        supervisor.tick(at=T0)
        self.assertIn(('pid', 4730, signal.SIGTERM), self.kills, self.log())
        self.assertNotIn(4731, self.signalled())
        self.assertFalse([k for k in self.kills if k[0] == 'pg'], self.kills)

    def test_an_orphan_not_leading_its_group_gets_its_own_signal(self):
        self.ended('H1', 15 * MIN, backend='headless', surface=None)
        self.procs = [proc(4740, 'Simulator', pgid=4000, lane='H1')]
        self.dies_on = {4740}
        supervisor.tick(at=T0)
        self.assertEqual(self.kills[0], ('pid', 4740, signal.SIGTERM), self.log())


class LeavesEverythingElse(Base):
    def setUp(self):
        super().setUp()
        self.ended('H1', 15 * MIN, backend='headless', surface=None)
        self.ended('H2', 2 * MIN, backend='headless', surface=None)  # ended 2 min ago: inside the grace
        self.lane('H3', status='running', backend='headless', surface=None)
        self.ended('OLD', 30 * MIN, surface='S1')     # an ended lane whose tab S1 the running lane S1 uses now
        self.ended('OLDM', 30 * MIN, surface='MGR')   # an ended lane whose tab is the manager's now
        self.ended('S9', 15 * MIN)

    def tick_none(self, *procs):
        self.procs = list(procs)
        self.dies_on = {p['pid'] for p in procs}
        supervisor.tick(at=T0)
        self.assertEqual(self.kills, [], self.log())

    def test_a_process_of_a_running_lane(self):
        self.tick_none(proc(5001, 'node vite', lane='H3'), proc(5002, 'pnpm dev', tab='S1'))

    def test_a_process_of_a_lane_that_ended_2_min_ago(self):
        self.tick_none(proc(5003, 'node vite', lane='H2'))

    def test_a_process_that_is_not_an_orphan(self):
        self.tick_none(proc(5004, 'node vite', lane='H1', ppid=4242), proc(5005, 'pnpm dev', tab='S9', ppid=4243))

    def test_a_tab_a_running_lane_or_a_manager_uses_now(self):
        self.tick_none(proc(5006, 'pnpm dev', tab='S1'), proc(5007, 'pnpm dev', tab='MGR'))

    def test_a_tab_a_manager_registered_per_repo_uses_now(self):
        with open(supervisor.QUEUE, 'w') as f:
            json.dump({'managers': {self.repo: {'surface': 'S9'}}}, f)
        self.tick_none(proc(5008, 'pnpm dev', tab='S9'))

    def test_nightlane_processes_of_an_ended_lane(self):
        self.tick_none(proc(5010, 'python3 -m nightlane supervisor run', lane='H1'),
                       proc(5011, '/usr/bin/python3 -m nightlane headless /w/GOAL.md --max-cycles 9', lane='H1'),
                       proc(5012, '/Users/u/.local/bin/nightlane rules-end H1', lane='H1'),
                       proc(5013, 'python3 -m nightlane slots wait suite', lane='H1'),
                       proc(5014, 'python3 -m nightlane dashboard --serve --host 0.0.0.0', tab='S9'))

    def test_a_process_with_no_lane_mark(self):
        self.tick_none(proc(5020, 'node /old/app/node_modules/.bin/vite'),
                       proc(5021, 'pnpm dev', lane='NO-SUCH-LANE'))

    def test_the_supervisor_itself(self):
        self.tick_none(proc(os.getpid(), 'python3 -m unittest', lane='H1'))

    def test_a_lane_of_another_state_dir_is_not_this_supervisors(self):
        self.tick_none(proc(5030, 'node vite', lane='other-install-lane'))


class TabTiesOnlyWhatStartedBeforeTheEnd(Base):
    """Review R2: a tab outlives its lane, and whatever is started in it later carries the same tab id. Only a process
    that started before the lane ended can be the lane's; NIGHTLANE_LANE is set by nightlane alone and stays a tie."""

    def test_a_process_started_in_the_tab_after_the_lane_ended_is_left(self):
        self.ended('S9', 30 * MIN)
        self.procs = [proc(4712, 'pnpm dev', tab='S9', age=20 * MIN)]  # the owner's, started 10 min after the end
        supervisor.tick(at=T0)
        self.assertEqual(self.kills, [], self.log())
        self.assertEqual(self.told(4712), [])

    def test_a_process_started_in_the_tab_before_the_lane_ended_is_ended(self):
        self.ended('S9', 30 * MIN)
        self.procs = [proc(4712, 'pnpm dev', tab='S9', age=40 * MIN)]
        self.dies_on = {4712}
        supervisor.tick(at=T0)
        self.assertIn(4712, self.signalled(), self.log())

    def test_a_tab_process_of_unknown_age_is_left(self):
        self.ended('S9', 30 * MIN)
        self.procs = [proc(4712, 'pnpm dev', tab='S9', age=None)]
        supervisor.tick(at=T0)
        self.assertEqual(self.kills, [], self.log())

    def test_two_ended_runs_in_one_tab_what_started_after_both_ends_is_left(self):
        self.ended('S8', 3 * HOUR, surface='T')
        self.ended('S9', 30 * MIN, surface='T')
        self.procs = [proc(4712, 'pnpm dev', tab='T', age=4 * HOUR),   # before both ends: the newest run hears it
                      proc(4713, 'vite', tab='T', age=10 * MIN)]       # after both ends: nobody's
        self.dies_on = {4712, 4713}
        supervisor.tick(at=T0)
        self.assertEqual(self.signalled(), [4712], self.log())

    def test_the_lane_mark_ties_whatever_its_age(self):
        self.ended('H1', 30 * MIN, backend='headless', surface=None)
        self.procs = [proc(4711, 'vite --port 5173', lane='H1', age=5 * MIN)]  # an orphan's own detached child
        self.dies_on = {4711}
        supervisor.tick(at=T0)
        self.assertIn(4711, self.signalled(), self.log())


class ReportOnly(Base):
    def test_end_leftovers_off_tells_the_same_list_and_ends_nothing(self):
        self.ended('H1', 15 * MIN, backend='headless', surface=None)
        self.ended('S9', 15 * MIN)
        self.procs = [proc(4711, 'node vite --port 5173', lane='H1', age=2 * DAY),
                      proc(4712, 'pnpm dev', tab='S9', age=5 * HOUR)]
        for off in ('off', '0', 'no', 'false', 'never'):
            with self.subTest(off=off):
                self.kills.clear(); self.wakes.clear()
                os.remove(supervisor.MEM) if os.path.exists(supervisor.MEM) else None
                with mock.patch.dict(os.environ, NIGHTLANE_SUP_END_LEFTOVERS=off):
                    for i in range(2):  # two sweeps 15 min apart: one alert
                        supervisor.tick(at=T0 + i * 15 * MIN)
                self.assertEqual(self.kills, [], self.log())
                both = [(m, t) for m, t in self.wakes if '4711' in t and '4712' in t]
                self.assertEqual(len(both), 1, self.wakes)
                self.assertIn('vite --port 5173', both[0][1])
                self.assertEqual(len(self.procs), 2)

    def test_report_only_logs_each_leftover_once(self):
        """Report-only finds the same pids every sweep: the log names each once, as the manager hears it once."""
        self.ended('H1', 15 * MIN, backend='headless', surface=None)
        self.procs = [proc(4711, 'node vite --port 5173', lane='H1', age=2 * DAY)]
        with mock.patch.dict(os.environ, NIGHTLANE_SUP_END_LEFTOVERS='off'):
            for i in range(3):  # three sweeps, each more than LEFTOVER_EVERY apart
                supervisor.tick(at=T0 + i * 15 * MIN)
        self.assertGreaterEqual(self.reads, 3, self.log())  # each sweep read the table
        lines = [ln for ln in self.log().splitlines() if 'leftover of lane H1' in ln]
        self.assertEqual(len(lines), 1, self.log())
        self.assertIn('would end pid 4711', lines[0])

    def test_on_is_the_default_and_on_ends(self):
        self.ended('H1', 15 * MIN, backend='headless', surface=None)
        self.procs = [proc(4711, 'node vite', lane='H1')]
        self.dies_on = {4711}
        with mock.patch.dict(os.environ, NIGHTLANE_SUP_END_LEFTOVERS='on'):
            supervisor.tick(at=T0)
        self.assertIn(4711, self.signalled(), self.log())


class SignalErrorsNeverStopTheReport(Base):
    """A kill that fails with any OSError (not only 'no such process' / 'not permitted') counts as refused: the other
    targets are still signalled and the manager still hears what was, and was not, ended."""

    def failing(self, pids, err):
        real = core.kill

        def kill(pid, sig):
            if pid in pids:
                self.kills.append(('pid', pid, sig))
                raise err
            return real(pid, sig)
        p = mock.patch.object(core, 'kill', kill)
        p.start(); self.addCleanup(p.stop)

    def test_an_oserror_on_sigterm_still_signals_the_rest_and_reports(self):
        self.ended('H1', 15 * MIN, backend='headless', surface=None)
        self.procs = [proc(4711, 'node vite', pgid=4000, lane='H1'),
                      proc(4712, 'pnpm dev', pgid=4000, lane='H1')]
        self.dies_on = {4712}
        self.failing({4711}, OSError(22, 'Invalid argument'))
        supervisor.tick(at=T0)
        self.assertIn(('pid', 4712, signal.SIGTERM), self.kills, self.log())
        self.assertEqual([k for k in self.kills if k[1] == 4711], [('pid', 4711, signal.SIGTERM)])  # no SIGKILL try
        told = [t for _m, t in self.told(4711)]
        self.assertEqual(len(told), 1, self.wakes)
        self.assertRegex(told[0], r'could not end pid 4711\b')
        self.assertRegex(told[0], r'ended pid 4712\b')
        self.assertIn('could not end pid 4711', self.log())

    def test_an_oserror_on_sigkill_reports_could_not_end(self):
        self.ended('H1', 15 * MIN, backend='headless', surface=None)
        self.procs = [proc(4711, 'xcodebuild test', pgid=4000, lane='H1')]  # ignores SIGTERM

        real = core.kill

        def kill(pid, sig):
            if sig == signal.SIGKILL:
                self.kills.append(('pid', pid, sig))
                raise OSError(5, 'Input/output error')
            return real(pid, sig)
        p = mock.patch.object(core, 'kill', kill)
        p.start(); self.addCleanup(p.stop)
        supervisor.tick(at=T0)
        self.assertEqual([k[2] for k in self.kills if k[1] == 4711], [signal.SIGTERM, signal.SIGKILL], self.log())
        told = [t for _m, t in self.told(4711)]
        self.assertEqual(len(told), 1, self.wakes)
        self.assertRegex(told[0], r'could not end pid 4711\b')

    def test_gone_by_the_sigkill_reports_ended(self):
        # still listed after the grace, then exits before the SIGKILL lands: it ended, it was not refused
        self.ended('H1', 15 * MIN, backend='headless', surface=None)
        self.procs = [proc(4711, 'xcodebuild test', pgid=4000, lane='H1')]
        real = core.kill

        def kill(pid, sig):
            if sig == signal.SIGKILL:
                self.kills.append(('pid', pid, sig))
                raise ProcessLookupError(3, 'No such process')
            return real(pid, sig)
        p = mock.patch.object(core, 'kill', kill)
        p.start(); self.addCleanup(p.stop)
        supervisor.tick(at=T0)
        self.assertEqual([k[2] for k in self.kills if k[1] == 4711], [signal.SIGTERM, signal.SIGKILL], self.log())
        told = [t for _m, t in self.told(4711)]
        self.assertEqual(len(told), 1, self.wakes)
        self.assertRegex(told[0], r'(?<!not )ended pid 4711\b')
        self.assertNotIn('could not end', told[0])
        self.assertNotIn('could not end pid 4711', self.log())


class SigkillOnlyWhatIsStillTheLanes(Base):
    """Between SIGTERM and SIGKILL the system may hand the pid (or the group id) of what ended to a new process. The
    SIGKILL goes only to what is still tied to the same lane (review U6)."""

    def reuse_after_sigterm(self, newcomer):
        """The SIGTERM ends its target; a new process (`newcomer`) then takes the freed id."""
        real_kill, real_killpg = core.kill, core.killpg

        def swap(real):
            def f(n, sig):
                real(n, sig)
                if sig == signal.SIGTERM:
                    self.procs.append(newcomer)
            return f
        for name, real in (('kill', real_kill), ('killpg', real_killpg)):
            p = mock.patch.object(core, name, swap(real))
            p.start(); self.addCleanup(p.stop)

    def test_a_pid_taken_by_a_new_process_is_not_sigkilled(self):
        self.ended('H1', 15 * MIN, backend='headless', surface=None)
        self.procs = [proc(4711, 'node vite', pgid=4000, lane='H1')]
        self.dies_on = {4711}
        self.reuse_after_sigterm(proc(4711, 'node vite', pgid=4900, ppid=1, age=2))  # same pid and command, no mark
        supervisor.tick(at=T0)
        self.assertEqual([k for k in self.kills if k[1] == 4711], [('pid', 4711, signal.SIGTERM)], self.log())
        self.assertEqual([p['pid'] for p in self.procs], [4711])  # the newcomer lives

    def test_a_group_id_taken_by_a_new_process_is_not_sigkilled(self):
        self.ended('H1', 15 * MIN, backend='headless', surface=None)
        self.procs = [proc(4720, 'pnpm dev', lane='H1'), proc(4721, 'node vite', pgid=4720, ppid=4720, lane='H1')]
        self.dies_on = {4720, 4721}
        self.reuse_after_sigterm(proc(4720, 'zsh -l', ppid=1, age=2))  # leads its own group 4720 now, no mark
        supervisor.tick(at=T0)
        self.assertEqual([k for k in self.kills if k[1] == 4720], [('pg', 4720, signal.SIGTERM)], self.log())
        self.assertEqual([p['cmd'] for p in self.procs], ['zsh -l'])

    def test_a_group_still_the_lanes_is_sigkilled(self):
        self.ended('H1', 15 * MIN, backend='headless', surface=None)
        self.procs = [proc(4720, 'pnpm dev', lane='H1'), proc(4721, 'node vite', pgid=4720, ppid=4720, lane='H1')]
        supervisor.tick(at=T0)  # both ignore SIGTERM
        self.assertEqual([k for k in self.kills if k[1] == 4720],
                         [('pg', 4720, signal.SIGTERM), ('pg', 4720, signal.SIGKILL)], self.log())
        self.assertEqual(self.procs, [])


class ReportShowsNoEnvironment(Base):
    """On macOS `core.proc_table` reads `ps -E`: each row's `cmd` is the arguments, then the whole environment (API
    keys, tokens). The sweep's log line and its message to the manager (or the owner's channels) show the command
    without it."""
    SECRET = 'sk-ant-secret-0123456789'
    TAIL = f'HOME=/Users/o ANTHROPIC_API_KEY={SECRET} GITHUB_TOKEN=ghp_tok PATH=/usr/bin:/bin'

    def sup_log(self):
        try:
            with open(supervisor.LOG) as f:
                return f.read()
        except OSError:
            return ''

    def assertNoSecret(self, text):
        for leak in (self.SECRET, 'ghp_tok', 'ANTHROPIC_API_KEY', 'GITHUB_TOKEN', 'HOME=/Users/o'):
            self.assertNotIn(leak, text)

    def test_the_alert_and_the_log_line_show_the_arguments_only(self):
        self.ended('S9', 15 * MIN)
        self.procs = [proc(4712, 'pnpm dev', tab='S9', env_tail=self.TAIL)]
        self.dies_on = {4712}
        supervisor.tick(at=T0)
        self.assertIn(4712, self.signalled(), self.log())
        (mgr, text), = self.told(4712)
        self.assertIn('pnpm dev', text)
        self.assertNoSecret(text)
        log = self.sup_log()
        self.assertIn('leftover of lane S9', log)
        self.assertIn('pnpm dev', log)
        self.assertNoSecret(log)

    def test_report_only_shows_the_arguments_only(self):
        self.ended('H1', 15 * MIN, backend='headless', surface=None)
        self.procs = [proc(4711, 'node vite --port 5173', lane='H1', env_tail=self.TAIL)]
        with mock.patch.dict(os.environ, NIGHTLANE_SUP_END_LEFTOVERS='off'):
            supervisor.tick(at=T0)
        self.assertEqual(self.kills, [])
        (mgr, text), = self.told(4711)
        self.assertIn('node vite --port 5173', text)
        self.assertNoSecret(text)
        self.assertNoSecret(self.sup_log())

    def test_a_command_that_cannot_be_read_again_shows_the_program_name_only(self):
        self.ended('H1', 15 * MIN, backend='headless', surface=None)
        self.procs = [proc(4711, '/opt/bin/vite --port 5173', lane='H1', env_tail=self.TAIL)]
        self.dies_on = {4711}
        with mock.patch.object(core, 'plain_cmds', return_value={}):  # gone before the clean read
            supervisor.tick(at=T0)
        (mgr, text), = self.told(4711)
        self.assertIn('vite …', text)
        self.assertNoSecret(text)
        self.assertNoSecret(self.sup_log())

    def test_the_clean_read_is_one_call_for_the_found_pids_only(self):
        self.ended('H1', 15 * MIN, backend='headless', surface=None)
        self.procs = [proc(4711, 'node vite', lane='H1', env_tail=self.TAIL),
                      proc(4713, 'node vite', lane='H1', env_tail=self.TAIL),
                      proc(4800, 'unrelated thing', env_tail=self.TAIL)]
        with mock.patch.dict(os.environ, NIGHTLANE_SUP_END_LEFTOVERS='off'):
            supervisor.tick(at=T0)
        self.assertEqual([sorted(r) for r in self.plain_reads], [[4711, 4713]])

    def test_nothing_found_no_clean_read(self):
        self.procs = [proc(4800, 'unrelated thing', env_tail=self.TAIL)]
        supervisor.tick(at=T0)
        self.assertEqual(self.plain_reads, [])


class ChecksIgnoreTheEnvironment(Base):
    """The sweep's own checks (is it nightlane's? is it the tab's agent? may its whole group go?) read the command
    without the environment, not the macOS `ps -E` row: a `nightlane` in PATH or another variable does not hide a
    lane's orphan, and nightlane's own arguments still keep it safe."""
    TAIL = 'HOME=/Users/o PATH=/Users/o/nightlane/bin:/usr/bin NIGHTLANE_HOME=/Users/o/.nightlane'

    def test_nightlane_in_the_environment_does_not_hide_an_orphan(self):
        self.ended('H1', 15 * MIN, backend='headless', surface=None)
        self.procs = [proc(4711, 'node vite --port 5173', lane='H1', env_tail=self.TAIL)]
        self.dies_on = {4711}
        supervisor.tick(at=T0)
        self.assertIn(4711, self.signalled(), self.log())
        self.assertEqual(len(self.told(4711)), 1)

    def test_nightlanes_own_arguments_still_keep_it(self):
        self.ended('H1', 15 * MIN, backend='headless', surface=None)
        self.procs = [proc(4711, 'python3 -m nightlane headless /w/GOAL.md', lane='H1', env_tail=self.TAIL),
                      proc(4712, '/Users/o/.local/bin/nightlane rules-end H1', lane='H1', env_tail=self.TAIL)]
        supervisor.tick(at=T0)
        self.assertEqual(self.kills, [], self.log())
        self.assertEqual(self.told(4711) + self.told(4712), [])

    def test_a_group_member_with_nightlane_in_its_environment_lets_the_group_go(self):
        self.ended('H1', 15 * MIN, backend='headless', surface=None)
        self.procs = [proc(4711, 'pnpm dev', lane='H1', env_tail=self.TAIL),
                      proc(4713, 'node vite', pgid=4711, ppid=4711, lane='H1', env_tail=self.TAIL)]
        self.dies_on = {4711, 4713}
        supervisor.tick(at=T0)
        self.assertEqual(self.kills[0], ('pg', 4711, signal.SIGTERM), self.log())
        self.assertEqual([sorted(r) for r in self.plain_reads], [[4711, 4713]])  # still one clean read

    def test_a_command_that_cannot_be_read_again_is_judged_by_its_whole_row(self):
        self.ended('H1', 15 * MIN, backend='headless', surface=None)
        self.procs = [proc(4711, 'node vite', lane='H1', env_tail=self.TAIL)]
        with mock.patch.object(core, 'plain_cmds', return_value={}):  # fail-safe: the old, wider skip
            supervisor.tick(at=T0)
        self.assertEqual(self.kills, [], self.log())


class PlainCmdsReadsNoEnvironment(unittest.TestCase):
    """`core.plain_cmds`, the clean read the sweep's report uses (no real `ps` here: subprocess.run is faked)."""

    def test_plain_cmds_on_macos_asks_ps_without_the_environment(self):
        out = '  4711 node vite --port 5173\n  4713 pnpm dev\n'
        with mock.patch.object(core.os.path, 'isdir', return_value=False), \
                mock.patch.object(core.subprocess, 'run',
                                  return_value=mock.Mock(stdout=out, returncode=1)) as run:
            got = core.plain_cmds([4711, 4713, 4999])
        argv = run.call_args[0][0]
        self.assertNotIn('-E', argv)
        self.assertIn('4711,4713,4999', argv)
        self.assertEqual(got, {4711: 'node vite --port 5173', 4713: 'pnpm dev'})
        self.assertEqual(core.plain_cmds([]), {})


class RunsNowAndThen(Base):
    def test_two_ticks_a_minute_apart_read_the_process_table_once(self):
        self.ended('H1', 15 * MIN, backend='headless', surface=None)
        self.procs = [proc(4711, 'node vite', pgid=4000, ppid=4242, lane='H1')]  # not an orphan: stays
        supervisor.tick(at=T0)
        supervisor.tick(at=T0 + MIN)
        self.assertEqual(self.reads, 1, self.log())
        supervisor.tick(at=T0 + 15 * MIN)  # a while later: it looks again
        self.assertEqual(self.reads, 2, self.log())


class SandboxKeepsItOff(Base):
    def test_under_the_test_sandbox_switch_a_tick_reads_no_process_table(self):
        """tests/_fsutil.py sets NIGHTLANE_TEST_NO_LEFTOVER_SWEEP for the whole suite: a test that ticks the
        supervisor without faking the process table must never read (or signal) a real process."""
        self.ended('H1', 15 * MIN, backend='headless', surface=None)
        self.procs = [proc(4711, 'node vite', lane='H1')]
        with mock.patch.dict(os.environ, NIGHTLANE_TEST_NO_LEFTOVER_SWEEP='1'):
            supervisor.tick(at=T0)
        self.assertEqual((self.reads, self.kills, self.told(4711)), (0, [], []), self.log())

    def test_the_sandbox_sets_it(self):
        self.assertEqual(_fsutil.SUITE_VARS.count('NIGHTLANE_TEST_NO_LEFTOVER_SWEEP'), 1)


class DoctorListsOrphansOfGoneFolders(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.tmp, True)
        self.here = os.path.join(self.tmp, 'here'); os.makedirs(self.here)
        self.gone = os.path.join(self.tmp, 'gone-tmp-folder')  # never created: the folder no longer exists
        self.looked = []

    def run_check(self, procs, cwds):
        def lookup(pids):
            self.looked.append(sorted(pids))
            return {p: cwds[p] for p in pids if p in cwds}
        r = doctor.c_leftover_processes(procs=procs, cwds=lookup)
        return r if isinstance(r, list) else [r]

    def test_an_old_orphan_of_a_gone_folder_is_listed_with_a_kill_hint(self):
        cmd = 'python3 -m http.server 8100 ' + 'x' * 300
        r = self.run_check([proc(6001, cmd, age=10 * DAY)], {6001: self.gone})
        self.assertEqual(len(r), 1, r)
        c = r[0]
        self.assertEqual((c['name'], c['status']), ('leftover processes', doctor.WARN), c)
        self.assertIn('6001', c['detail'])
        self.assertRegex(c['detail'], r'\b10\s?d')
        self.assertIn('python3 -m http.server 8100', c['detail'])
        self.assertIn(self.gone, c['detail'])
        self.assertNotIn('x' * 150, c['detail'])  # the command is cut
        self.assertIn('kill 6001', c['fix'] or '')

    def test_a_test_dashboard_server_whose_folder_is_gone_is_listed(self):
        r = self.run_check([proc(6002, 'python3 -m nightlane dashboard --serve --host 0.0.0.0', age=10 * DAY)],
                           {6002: self.gone})
        self.assertEqual(r[0]['status'], doctor.WARN, r)
        self.assertIn('6002', r[0]['detail'])

    def test_what_is_not_listed(self):
        procs = [proc(6010, 'python3 -m nightlane supervisor run', age=DAY),          # nightlane's own
                 proc(6011, 'python3 -m nightlane headless /w/GOAL.md', age=DAY),
                 proc(6012, '/Users/u/.local/bin/nightlane rules-end S1', age=DAY),
                 proc(6013, 'node vite', age=10 * MIN),                               # young
                 proc(6014, 'node vite', age=DAY),                                    # its folder exists
                 proc(6015, 'node vite', ppid=4242, age=DAY)]                         # not an orphan
        r = self.run_check(procs, {p['pid']: self.gone for p in procs} | {6014: self.here})
        self.assertEqual([c['status'] for c in r], [doctor.OK], r)
        for pid in range(6010, 6016):
            self.assertNotIn(str(pid), r[0]['detail'])

    def test_the_folder_lookup_asks_once_and_only_for_candidates(self):
        procs = [proc(6020, 'node vite', age=DAY), proc(6021, 'node vite', age=DAY),
                 proc(6022, 'node vite', age=5 * MIN), proc(6023, 'node vite', ppid=4242, age=DAY),
                 proc(6024, 'python3 -m nightlane supervisor run', age=DAY)]
        self.run_check(procs, {6020: self.gone, 6021: self.here})
        self.assertEqual(self.looked, [[6020, 6021]])

    def test_no_orphan_no_folder_lookup(self):
        r = self.run_check([proc(6030, 'node vite', ppid=4242, age=DAY)], {})
        self.assertEqual(self.looked, [])
        self.assertEqual([c['status'] for c in r], [doctor.OK], r)

    def test_it_is_in_diagnose(self):
        import inspect
        self.assertIn('c_leftover_processes', inspect.getsource(doctor.diagnose))


class DoctorPrintsNoEnvironment(unittest.TestCase):
    """U4: doctor prints commands, so it reads its own plain table (macOS `ps -E` appends the whole environment, keys
    and tokens included, to the command); it finds folders with one `lsof` for the candidates; a long check name
    keeps a space before its detail."""

    def test_the_table_on_macos_is_read_without_the_environment(self):
        import subprocess
        out = subprocess.CompletedProcess([], 0, '  701   701     1 3-00:00:00 node vite --port 5173\n', '')
        with mock.patch.object(doctor.os.path, 'isdir', return_value=False), \
                mock.patch.object(doctor.subprocess, 'run', return_value=out) as run:
            rows = doctor._plain_proc_table()
        argv = run.call_args[0][0]
        self.assertEqual(argv[0], 'ps')
        self.assertNotIn('-E', argv)
        self.assertEqual((rows[0]['pid'], rows[0]['ppid'], rows[0]['age'], rows[0]['cmd']),
                         (701, 1, 3 * DAY, 'node vite --port 5173'))

    def test_the_default_check_never_uses_the_environment_table(self):
        with mock.patch.object(doctor, '_plain_proc_table', return_value=[]) as plain, \
                mock.patch.dict(os.environ, {'NIGHTLANE_TEST_NO_LEFTOVER_SWEEP': ''}), \
                mock.patch.object(core, 'proc_table', side_effect=AssertionError('ps -E')):
            r = doctor.c_leftover_processes(cwds=lambda pids: {})
        plain.assert_called_once_with()
        self.assertEqual(r['status'], doctor.OK)

    def test_under_the_test_sandbox_switch_doctor_reads_no_real_process(self):
        self.assertEqual(os.environ.get('NIGHTLANE_TEST_NO_LEFTOVER_SWEEP'), '1')
        with mock.patch.object(doctor, '_plain_proc_table', side_effect=AssertionError('real ps')), \
                mock.patch.object(doctor, '_cwds', side_effect=AssertionError('real lsof')):
            self.assertEqual(doctor.c_leftover_processes()['status'], doctor.OK)

    def test_lsof_output_gives_each_pid_its_folder(self):
        import subprocess
        out = subprocess.CompletedProcess([], 1, 'p701\nfcwd\nn/tmp/gone one\np702\nfcwd\nn/w/here\n', '')
        with mock.patch.object(doctor.os.path, 'isdir', return_value=False), \
                mock.patch.object(doctor.subprocess, 'run', return_value=out) as run:
            got = doctor._cwds([701, 702, 703])
        self.assertEqual(got, {701: '/tmp/gone one', 702: '/w/here'})
        self.assertEqual(run.call_count, 1)
        self.assertIn('701,702,703', run.call_args[0][0])

    def test_a_long_check_name_keeps_a_space_before_its_detail(self):
        text = doctor.render([doctor.check('leftover processes', doctor.OK, 'none'),
                              doctor.check('python', doctor.OK, '3.12')])
        self.assertIn('leftover processes none', text)
        self.assertIn('python     3.12', text)  # short names line up as before


class ProcTableKeepsTheLaneMark(unittest.TestCase):
    """U2: the process table keeps NIGHTLANE_LANE (the lane mark every child of a headless lane inherits) and each
    process's age, on macOS (`ps -E … etime=`) and on Linux (/proc stat starttime); the tab variables stay as they
    were."""

    def test_macos_row_with_etime_keeps_the_lane_mark_and_the_age(self):
        text = ('  701   701     1  2-03:04:05 node vite --port 5173 NIGHTLANE_LANE=H1 SECRET=x CMUX_SURFACE_ID=S9\n'
                '  702   702   701       07:09 pnpm dev NIGHTLANE_LANE=H1\n'
                '  703   703     1 01:02:03 -zsh\n')
        rows = core._parse_ps_env(text, {'NIGHTLANE_LANE', VAR})
        self.assertEqual(rows[0]['env'], {'NIGHTLANE_LANE': 'H1', VAR: 'S9'})  # never the rest of the environment
        self.assertEqual(rows[0]['age'], ((2 * 24 + 3) * 60 + 4) * 60 + 5)
        self.assertTrue(rows[0]['cmd'].startswith('node vite --port 5173'))  # the etime is not part of the command
        self.assertEqual((rows[1]['age'], rows[1]['cmd'].split()[0]), (7 * 60 + 9, 'pnpm'))
        self.assertEqual((rows[2]['age'], rows[2]['cmd'], rows[2]['env']), (3723, '-zsh', {}))

    def test_a_row_without_etime_has_no_age(self):
        rows = core._parse_ps_env('  501   501   500 claude CMUX_SURFACE_ID=S1\n', {VAR})
        self.assertNotIn('age', rows[0])
        self.assertEqual((rows[0]['cmd'], rows[0]['env']), ('claude CMUX_SURFACE_ID=S1', {VAR: 'S1'}))

    def test_proc_table_on_macos_asks_for_etime_and_keeps_the_lane_mark(self):
        import subprocess
        out = subprocess.CompletedProcess([], 0, '  701   701     1    05:00 node vite NIGHTLANE_LANE=H1 HOME=/x\n', '')
        with mock.patch.object(core.os.path, 'isdir', return_value=False), \
                mock.patch.object(core.subprocess, 'run', return_value=out) as run:
            rows = core.proc_table()
        self.assertIn('etime=', run.call_args[0][0][-1])
        self.assertEqual((rows[0]['env'], rows[0]['age']), ({'NIGHTLANE_LANE': 'H1'}, 300))

    def test_linux_row_keeps_the_lane_mark_and_the_age(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        d = os.path.join(root, '701')
        os.makedirs(d)
        hz = os.sysconf('SC_CLK_TCK')
        rest = ' '.join(['0'] * 15) + f' {100 * hz} 0 0'  # fields 7–21, then starttime (22): 100 s
        for name, data in (('stat', f'701 (node vite) S 1 701 701 {rest}'.encode()),
                           ('cmdline', b'node\0vite\0'), ('environ', b'NIGHTLANE_LANE=H1\0SECRET=x\0')):
            with open(os.path.join(d, name), 'wb') as f:
                f.write(data)
        with open(os.path.join(root, 'uptime'), 'w') as f:
            f.write('3700.5 12.0\n')
        rows = core._proc_linux(root, {'NIGHTLANE_LANE'})
        self.assertEqual(rows, [{'pid': 701, 'pgid': 701, 'ppid': 1, 'cmd': 'node vite',
                                 'env': {'NIGHTLANE_LANE': 'H1'}, 'age': 3600}])

    def test_proc_table_on_linux_asks_for_the_lane_mark(self):
        with mock.patch.object(core.os.path, 'isdir', return_value=True), \
                mock.patch.object(core, '_proc_linux', return_value=[]) as lin:
            core.proc_table()
        self.assertIn('NIGHTLANE_LANE', lin.call_args[1]['names'])


class HowItWorksNamesTheSweep(unittest.TestCase):
    """R6: docs/how-it-works.md's Supervisor row says the supervisor ends the orphans of a lane that ended over
    10 minutes ago, and that `[sup] end_leftovers = off` only reports them (the other pages said so; this one did not)."""

    def test_the_supervisor_row_names_the_orphan_ending_and_its_switch(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'docs', 'how-it-works.md')
        with open(path, encoding='utf-8') as f:
            sup_row = next(ln for ln in f.read().splitlines() if ln.startswith('| Supervisor |'))
        self.assertIn('orphan', sup_row)
        self.assertIn('10 min', sup_row)
        self.assertIn('end_leftovers', sup_row)


if __name__ == '__main__':
    unittest.main()
