"""A command the manager's own tab runs counts its repo busy for the idle-manager nudge.

The evidence, 19 Dec 08:15: the supervisor nudged a manager "nothing has run for 15 min" while that manager's own
tab ran a release (`bash scripts/release.sh` → an 18-minute `python3 -m unittest` suite) in a background Bash tool
call. Only lanes counted a repo busy, so the manager was woken mid-work and the backoff counted a spell that was not
idle. Now a command in the manager tab's tool shell that gains CPU between two reads holds the nudge off (and resets
its spell, as a busy lane does), `supervisor status` names it, and a command busy longer than MGR_CMD_CAP (a forgotten
dev server, a hung process) no longer does. Fake cmux tree, fake process table, fake clock: never the real `ps`,
never a real tab."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, unittest
from unittest import mock

import test_supervisor_nudges_idle_manager as n1  # noqa: E402  module import: its test classes must not run twice
from nightlane import backends, proctree, recover, supervisor  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

T0 = n1.T0
MIN = 60
CAP = 3 * 3600  # the default NIGHTLANE_SUP_MGR_CMD_CAP


class CmuxFake(FakeBackend):
    name = 'cmux'


def cpu(secs):
    return None if secs is None else f'{int(secs // 60)}:{secs % 60:05.2f}'


def ps(cmd=None, agent=750.0, mcp=3.0, other=None, dev=None, worker=None):
    """cmux → login → -zsh (the manager tab, ttys003) → claude → {the Bash tool's `zsh -c` (tty ??) → `bash
    scripts/release.sh` → `python3 -m unittest`, an MCP server, and with `dev` a second tool shell running a dev
    server}; a second manager tab (ttys007) runs its own suite when `other` is given. Arguments are CPU seconds;
    None leaves that command out. `worker` = (pid, cpu): a child the dev server started (a respawned worker)."""
    rows = [
        (1, 0, '??', 540.0, '/sbin/launchd'),
        (400, 1, '??', 60.0, '/Applications/cmux.app/Contents/MacOS/cmux'),
        (401, 400, 'ttys003', 0.01, 'login -pflq user /bin/zsh'),
        (402, 401, 'ttys003', 0.1, '-zsh'),
        (403, 402, 'ttys003', agent, 'claude --dangerously-skip-permissions'),
        (404, 403, '??', 0.02, '/bin/zsh -c source /u/.claude/shell-snapshots/snapshot-zsh.sh && eval '
                               'bash scripts/release.sh 3.7.0'),
        (405, 404, '??', 0.05, 'bash scripts/release.sh 3.7.0'),
        (407, 403, '??', mcp, 'node /opt/mcp/server.js'),
        (600, 400, 'ttys007', 0.01, 'login -pflq user /bin/zsh'),
        (601, 600, 'ttys007', 0.1, '-zsh'),
        (602, 601, 'ttys007', 300.0, 'claude'),
        (603, 602, '??', 0.02, '/bin/zsh -c eval python3 -m unittest'),
    ]
    if cmd is not None:
        rows.append((406, 405, '??', cmd, 'python3 -m unittest discover -s tests -p test_*.py'))
    if dev is not None:
        rows += [(408, 403, '??', 0.02, '/bin/zsh -c eval node devserver.js'),
                 (409, 408, '??', dev, 'node devserver.js')]
    if worker is not None:
        rows.append((worker[0], 409, '??', worker[1], 'node worker.js'))
    if other is not None:
        rows.append((604, 603, '??', other, 'python3 -m unittest discover -s tests'))
    return ''.join(f'{p:>5} {pp:>5} {t:<8} {cpu(c):>10} {c_}\n' for p, pp, t, c, c_ in rows)


TREE = [{'id': 'MGR', 'ref': 'surface:3', 'tty': 'ttys003'}, {'id': 'MGR2', 'ref': 'surface:7', 'tty': 'ttys007'}]


class Base(n1.Base):
    def setUp(self):
        super().setUp()
        self.fake = CmuxFake(ready={'MGR': 'idle', 'MGR2': 'idle'})
        backends.use(self.fake)
        self.addCleanup(backends.use, None)
        self.tree = TREE
        p = mock.patch.object(recover, 'tree', side_effect=lambda b: self.tree)
        p.start(); self.addCleanup(p.stop)
        self.ps, self.ps_calls = None, 0  # the fake `ps` output; None → ps cannot be read

        def table():
            self.ps_calls += 1
            return proctree.parse(self.ps) or None if self.ps is not None else None
        p = mock.patch.object(supervisor.proctree, 'table', side_effect=table)
        p.start(); self.addCleanup(p.stop)
        self.sent, self.now = [], None  # (tab, at, text) of every nudge
        p = mock.patch.object(supervisor, 'wake_manager',
                              side_effect=lambda tab, text, q: self.sent.append((tab, self.now, text)) or True)
        p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(supervisor.ap, 'head_sha', return_value=None)
        p.start(); self.addCleanup(p.stop)
        self.repo_a, self.repo_b = os.path.join(self.tmp, 'A'), os.path.join(self.tmp, 'B')
        self.q = {'managers': {self.repo_a: {'surface': 'MGR'}, self.repo_b: {'surface': 'MGR2'}}}
        self.mem = {}

    def ticks(self, start, n, step=MIN, **table):
        """n supervisor ticks from `start`, `step` s apart. Each keyword is a CPU start (seconds) and gains
        `<name>_gain` CPU seconds per tick (default 0)."""
        for k in range(n):
            self.now = at = start + step * k
            kw = {name: (v if v is None else v + k * table.get(name + '_gain', 0))
                  for name, v in table.items() if not name.endswith('_gain')}
            self.ps = ps(**kw)
            supervisor.nudge_idle_managers(self.q, self.mem, at, [])
        return start + step * n

    def nudged(self, tab='MGR'):
        return [(at, text) for t, at, text in self.sent if t == tab and text.startswith('nothing has run')]

    def line(self, tab='MGR'):
        return next(x for x in supervisor.nudge_lines(self.mem, self.now) if f'nudge {tab} ' in x)


class ManagerCommandHoldsTheNudge(Base):
    def test_a_release_suite_in_the_manager_tab_is_not_nudged(self):
        # (a) the 08:15 case: no lane anywhere, 30 min of a suite gaining CPU in the manager's own tab
        self.ticks(T0, 30, cmd=60.0, cmd_gain=30.0)
        self.assertEqual(self.nudged(), [])
        self.assertNotIn('MGR', self.mem.get('~nudge', {}))

    def test_its_busy_spell_resets_the_quiet_spell(self):
        # (a) idle 20 min (nudged once), then the manager runs a suite for 20 min, then nothing again
        t = self.ticks(T0, 20)
        self.assertEqual(len(self.nudged()), 1, self.sent)
        t = self.ticks(t, 20, cmd=10.0, cmd_gain=30.0)
        self.assertEqual(len(self.nudged()), 1, self.sent)
        self.assertNotIn('MGR', self.mem['~nudge'])  # the spell is gone, as a busy lane drops it
        t = self.ticks(t, 14)
        self.assertEqual(len(self.nudged()), 1, self.sent)  # a new spell: MGR_NUDGE from the suite's end
        self.ticks(t, 2)
        self.assertEqual(len(self.nudged()), 2, self.sent)
        self.assertIn('for 15 min', self.nudged()[-1][1])

    def test_status_names_the_command(self):
        # (b)
        self.ticks(T0, 5, cmd=60.0, cmd_gain=30.0)
        self.assertIn('busy: manager command tests', self.line())
        self.assertIn('next none while busy', self.line())


class NotACommand(Base):
    """(c) what does not count: a command gaining no CPU, an MCP server, the agent itself."""

    def test_a_command_gaining_no_cpu(self):
        self.ticks(T0, 30, cmd=60.0)
        self.assertEqual(len(self.nudged()), 1, self.sent)
        self.assertNotIn('busy', self.line())

    def test_an_mcp_server_gaining_cpu(self):
        self.ticks(T0, 30, mcp=3.0, mcp_gain=30.0)
        self.assertEqual(len(self.nudged()), 1, self.sent)

    def test_the_agent_gaining_cpu(self):
        self.ticks(T0, 30, cmd=60.0, agent=750.0, agent_gain=30.0)
        self.assertEqual(len(self.nudged()), 1, self.sent)


class Cap(Base):
    """(d) a command busy longer than MGR_CMD_CAP (default 3 h, measured from the first read that saw it busy) no
    longer holds the nudge off; the status line says so."""

    def test_past_the_cap_the_manager_is_nudged(self):
        self.ticks(T0, 43, step=300, cmd=60.0, cmd_gain=150.0)  # 3 h 35 min, busy all along
        times = [at for at, _ in self.nudged()]
        self.assertTrue(times, self.sent)
        self.assertGreaterEqual(min(times), T0 + CAP, self.sent)  # nothing while under the cap
        self.assertLessEqual(min(times), T0 + 300 + CAP + 900 + 300, self.sent)  # MGR_NUDGE after the cap passed
        line = self.line()
        self.assertNotIn('busy:', line)
        self.assertIn('manager command tests', line)
        self.assertIn('cap', line)

    def test_past_the_cap_the_nudge_names_the_running_command(self):
        # R8: the manager can see its own command still running; the nudge says it ran past the cap and no longer
        # counts, instead of a bare "nothing has run" the manager has to puzzle over
        self.ticks(T0, 43, step=300, cmd=60.0, cmd_gain=150.0)
        texts = [text for _, text in self.nudged()]
        self.assertTrue(texts, self.sent)
        self.assertIn("Your own tab's command tests has been busy past the 3 h cap, so it no longer counts as work",
                      texts[0])

    def test_an_idle_nudge_does_not_name_a_command(self):
        # R8 guard: with no command in the manager's tab the nudge reads as before
        self.ticks(T0, 20)
        texts = [text for _, text in self.nudged()]
        self.assertTrue(texts, self.sent)
        self.assertNotIn('command', texts[0])

    def test_the_docs_example_is_what_status_prints(self):
        # R7: the quiet spell starts when the cap passed, not when the command started; docs/reference/cli.md quotes
        # the line 10 min past the 3 h cap, so it must read "10 min" there, not the command's whole run time
        self.ticks(T0, 40, step=300, cmd=60.0, cmd_gain=150.0)  # busy from T0; the cap passed at about T0 + 3 h 5 min
        self.assertFalse(self.nudged(), self.sent)
        want = 'nothing working for 10 min (manager command tests busy past the 3 h cap)'
        self.assertIn(want, self.line())
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, '..', 'docs', 'reference', 'cli.md'), encoding='utf-8') as f:
            doc = f.read()
        self.assertIn(f'10 minutes past the cap it reads "{want}"', doc)
        self.assertIn('the quiet spell then starts when the cap passed', doc)

    def test_the_cap_knob(self):
        with mock.patch.object(supervisor, 'MGR_CMD_CAP', 3600, create=True):
            self.ticks(T0, 20, step=300, cmd=60.0, cmd_gain=150.0)
        times = [at for at, _ in self.nudged()]
        self.assertTrue(times, self.sent)
        self.assertGreaterEqual(min(times), T0 + 3600)
        self.assertLess(min(times), T0 + 3600 + 900 + 900)

    def test_a_cap_below_an_hour_reads_in_minutes(self):
        # R4: the knob is in seconds; a 600 s cap reads "10 min", not "0.166667 h"
        with mock.patch.object(supervisor, 'MGR_CMD_CAP', 600, create=True):
            self.ticks(T0, 12, step=300, cmd=60.0, cmd_gain=150.0)
            line = self.line()
        self.assertIn('manager command tests busy past the 10 min cap', line)

    def test_the_status_names_the_cap_the_supervisor_applied(self):
        # R5: `supervisor status` runs in its own process, maybe with another NIGHTLANE_SUP_MGR_CMD_CAP; the line names
        # the cap the running supervisor applied (kept in the row), not the status process's own MGR_CMD_CAP
        with mock.patch.object(supervisor, 'MGR_CMD_CAP', 600, create=True):
            self.ticks(T0, 12, step=300, cmd=60.0, cmd_gain=150.0)
        line = self.line()  # here MGR_CMD_CAP is the default 3 h again
        self.assertIn('manager command tests busy past the 10 min cap', line)
        self.assertNotIn('3 h', line)

    def test_an_older_row_with_only_a_name_still_reads(self):
        # R5: a row a supervisor wrote before the cap was kept holds only the name; the line falls back to MGR_CMD_CAP
        self.ticks(T0, 43, step=300, cmd=60.0, cmd_gain=150.0)
        row = self.mem['~mgrstat']['MGR']
        self.assertEqual(row['cmd_cap'], ['tests', CAP])
        row['cmd_cap'] = 'tests'
        self.assertIn('manager command tests busy past the 3 h cap', self.line())

    def test_cap_text(self):
        # R4: whole hours read in hours, anything else in minutes, below a minute in seconds
        for sec, text in ((600, '10 min'), (5400, '90 min'), (3 * 3600, '3 h'), (3600, '1 h'), (30, '30 s'),
                          (90.0, '2 min')):
            self.assertEqual(supervisor.cap_text(sec), text)

    def test_a_new_command_counts_beside_a_busier_one_past_the_cap(self):
        # R1: a dev server busy for 3 h 40 min (past the cap) gains more CPU than a suite the manager starts then;
        # the cap retires the old process, not the new suite: the repo stays busy and the status names the suite
        t = self.ticks(T0, 44, step=300, dev=60.0, dev_gain=300.0)
        self.assertTrue(self.nudged(), self.sent)  # the dev server alone is past the cap
        before = len(self.nudged())
        self.ticks(t, 12, step=300, dev=60.0 + 44 * 300.0, dev_gain=300.0, cmd=10.0, cmd_gain=150.0)
        self.assertEqual(len(self.nudged()), before, self.sent)
        self.assertIn('busy: manager command tests', self.line())

    def test_a_command_that_keeps_respawning_children_still_hits_the_cap(self):
        # R6: a forgotten dev server restarts its worker every 5 min (a new pid each time, each one gaining CPU); it is
        # the same command running for hours, so the cap counts from the first busy read under its tool shell
        for k in range(50):  # 4 h 10 min
            self.now = at = T0 + 300 * k
            self.ps = ps(dev=1.0, worker=(2000 + k, 100.0))
            supervisor.nudge_idle_managers(self.q, self.mem, at, [])
        times = [at for at, _ in self.nudged()]
        self.assertTrue(times, self.sent)
        self.assertGreaterEqual(min(times), T0 + CAP, self.sent)  # nothing while under the cap
        self.assertLessEqual(min(times), T0 + 300 + CAP + 900 + 300, self.sent)
        self.assertIn('cap', self.line())

    def busy_with_failed_reads(self, fail):
        """A suite busy all along for 4 h 10 min (5-min ticks); `fail(k)` makes tick k's read unreadable."""
        for k in range(50):
            self.now = at = T0 + 300 * k
            self.ps, self.tree = ps(cmd=60.0 + 150.0 * k), TREE
            fail(k)
            supervisor.nudge_idle_managers(self.q, self.mem, at, [])

    def test_a_failed_read_now_and_then_does_not_restart_the_cap(self):
        # R2: `ps` fails once every 100 min; the cap still counts from the first read that saw the suite busy
        self.busy_with_failed_reads(lambda k: k in (20, 40) and setattr(self, 'ps', None))
        times = [at for at, _ in self.nudged()]
        self.assertTrue(times, self.sent)
        self.assertGreaterEqual(min(times), T0 + CAP, self.sent)
        self.assertLessEqual(min(times), T0 + 300 + CAP + 900 + 300, self.sent)

    def test_an_unreadable_tree_now_and_then_does_not_restart_the_cap(self):
        # R2: same with `cmux tree` failing
        self.busy_with_failed_reads(lambda k: k in (20, 40) and setattr(self, 'tree', None))
        times = [at for at, _ in self.nudged()]
        self.assertTrue(times, self.sent)
        self.assertLessEqual(min(times), T0 + 300 + CAP + 900 + 300, self.sent)

    def test_a_tab_gone_from_a_readable_tree_is_forgotten(self):
        # R2: only a readable tree without the tab clears the saved read (its first-busy times included)
        self.ticks(T0, 3, cmd=60.0, cmd_gain=30.0)
        self.assertIn('first', self.mem['~mgrcmd']['MGR'])
        self.tree = [x for x in TREE if x['id'] != 'MGR']
        self.ticks(T0 + 3 * MIN, 1, cmd=150.0)
        self.assertNotIn('MGR', self.mem['~mgrcmd'])

    def test_cap_zero_turns_the_sign_off(self):
        with mock.patch.object(supervisor, 'MGR_CMD_CAP', 0, create=True):
            self.ticks(T0, 30, cmd=60.0, cmd_gain=30.0)
        self.assertEqual(len(self.nudged()), 1, self.sent)
        self.assertNotIn('busy', self.line())


class Reads(Base):
    """R3: how manager_command uses its saved read (called directly, one read per call)."""

    def test_tool_shell_is_the_shell_under_the_agent(self):
        # R6: what the cap is keyed by: the Bash tool's shell a command runs under, however deep the command is
        rows = proctree.parse(ps(cmd=60.0, dev=1.0, worker=(2000, 5.0)))
        self.assertEqual(proctree.tool_shell(rows, 406), 404)  # python3 → bash release.sh → zsh -c (404)
        self.assertEqual(proctree.tool_shell(rows, 2000), 408)  # worker → node devserver.js → zsh -c (408)
        self.assertEqual(proctree.tool_shell(rows, 400), 400)  # no agent above: the pid itself
        self.assertEqual(proctree.tool_shell(rows, 99999), 99999)  # not in the table

    def read(self, at, **table):
        self.ps = ps(**table)
        return supervisor.manager_command('MGR', self.mem, at)

    def test_a_read_older_than_ten_minutes_is_no_cpu_baseline(self):
        # the manager went unread for 11 min (a lane kept its repo busy): CPU gained over that gap is no busy
        # command; the read only starts a fresh baseline, and the next read compares against it
        self.assertIsNone(self.read(T0, cmd=60.0))
        self.assertIsNone(self.read(T0 + 660, cmd=60.0 + 600.0))
        self.assertEqual(self.read(T0 + 720, cmd=60.0 + 630.0), ('tests', False))

    def test_a_read_within_ten_minutes_is_the_baseline(self):
        # the guard beside it: a 10-min-old read still counts the gain
        self.assertIsNone(self.read(T0, cmd=60.0))
        self.assertEqual(self.read(T0 + 600, cmd=60.0 + 300.0), ('tests', False))

    def test_reads_closer_than_min_gap_reuse_the_last_verdict(self):
        # a read every tick would show no gain (and run `ps` each time): closer than MIN_GAP the saved one stands
        self.assertIsNone(self.read(T0, cmd=60.0))
        self.assertEqual(self.read(T0 + MIN, cmd=90.0), ('tests', False))
        self.assertEqual(self.ps_calls, 2)
        gap = proctree.MIN_GAP
        self.assertEqual(self.read(T0 + MIN + gap - 1, cmd=90.0), ('tests', False))  # no gain shown, still busy
        self.assertEqual(self.ps_calls, 2)  # and no `ps` read
        self.assertIsNone(self.read(T0 + MIN + gap, cmd=90.0))  # MIN_GAP on: a real read, which sees no gain
        self.assertEqual(self.ps_calls, 3)


class CannotTell(Base):
    """(e) an unreadable process table, a tab missing from the cmux tree or no cmux tree at all: today's
    behaviour (nudged after MGR_NUDGE), never a crash."""

    def check(self):
        self.ticks(T0, 30, cmd=60.0, cmd_gain=30.0)
        self.assertEqual(len(self.nudged()), 1, self.sent)

    def test_unreadable_process_table(self):
        with mock.patch.object(supervisor.proctree, 'table', return_value=None):
            self.check()

    def test_tab_missing_from_the_tree(self):
        self.tree = [x for x in TREE if x['id'] != 'MGR']
        self.check()

    def test_no_tree(self):
        self.tree = None
        self.check()

    def test_a_backend_without_a_tree_reads_no_process_table(self):
        backends.use(FakeBackend(ready={'MGR': 'idle', 'MGR2': 'idle'}))
        self.check()
        self.assertEqual(self.ps_calls, 0)


class OtherManager(Base):
    def test_another_managers_command_keeps_only_its_own_repo_busy(self):
        # (f) MGR2's tab runs a suite; MGR's repo has nothing running and is nudged as before
        self.ticks(T0, 30, other=60.0, other_gain=30.0)
        self.assertEqual(len(self.nudged('MGR')), 1, self.sent)
        self.assertEqual(self.nudged('MGR2'), [])
        self.assertIn('busy: manager command tests', self.line('MGR2'))
        self.assertNotIn('busy', self.line('MGR'))

    def test_one_process_table_read_per_tick_for_all_managers(self):
        self.ticks(T0, 10, cmd=60.0, cmd_gain=30.0, other=60.0, other_gain=30.0)
        self.assertGreater(self.ps_calls, 0)
        self.assertLessEqual(self.ps_calls, 10)
        self.assertIn('busy: manager command tests', self.line('MGR'))
        self.assertIn('busy: manager command tests', self.line('MGR2'))


class Docstring(unittest.TestCase):
    def test_the_nudge_docstring_names_the_manager_command_sign_and_its_cap(self):
        # R9: the next reader of nudge_idle_managers learns that the manager's own tab can keep its repo busy
        doc = ' '.join(supervisor.nudge_idle_managers.__doc__.split())
        self.assertIn("a command in the manager's own tab gaining CPU", doc)
        self.assertIn('manager_command', doc)
        self.assertIn('NIGHTLANE_SUP_MGR_CMD_CAP', doc)
        self.assertIn('past that cap it no longer counts', doc)


if __name__ == '__main__':
    unittest.main()
