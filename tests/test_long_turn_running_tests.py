"""A lane whose reply is running its tests (a child process still gaining CPU time) is not
alerted as "inside one reply"; it is once that child has been idle or gone for LONG_TURN_TAIL (the lane writes up
the result first), and always after the hard cap. Fake process tables (never the real `ps`), fake screens, injected
clock."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, shutil, sys, tempfile, unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, ROOT)
from nightlane import backends, proctree, recover, supervisor as sup  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

T0 = 1_800_000_000.0
MIN = 60
FOOTER = '✻ Running tests… (31m 4s · ↑ 2.1k tokens · esc to interrupt)\n'


def ps_text(test_cpu, test=True, tty='ttys004'):
    """A macOS-style table: login shell → claude → zsh -c → python3 -m unittest (on the lane's tty), plus noise."""
    rows = [
        (1, 0, '??', '9:00.00', '/sbin/launchd'),
        (500, 1, tty, '0:00.10', '-zsh'),
        (501, 500, tty, '12:30.50', 'claude --dangerously-skip-permissions'),
        (502, 501, tty, '0:00.02', '/bin/zsh -c -l source ~/.zshrc; eval python3 -m unittest'),
        (503, 501, '??', '0:03.00', 'node /opt/mcp/server.js'),
    ]
    if test_cpu is not None:
        rows.append((504, 502, tty, test_cpu, 'python3 -m unittest discover -s tests -p test_*.py' if test
                     else 'make dist'))
    rows.append((900, 1, 'ttys009', '55:00.00', 'python3 -m unittest other-lane'))  # another tab: never counted
    return ''.join(f'{p:>5} {pp:>5} {t:<8} {c:>10} {cmd}\n' for p, pp, t, c, cmd in rows)


class Helper(unittest.TestCase):
    def test_cputime(self):
        self.assertEqual(proctree.cputime('1:02.50'), 62.5)
        self.assertEqual(proctree.cputime('01:02:03'), 3723)
        self.assertEqual(proctree.cputime('2-00:00:01'), 172801)
        self.assertIsNone(proctree.cputime('n/a'))

    def test_parse_skips_bad_rows(self):
        rows = proctree.parse('  x  1 ?? 0:00 junk\n 7 1 ?? 0:01.00 sleep 9\n\n 8 1\n')
        self.assertEqual(rows, [{'pid': 7, 'ppid': 1, 'tty': '??', 'cpu': 1.0, 'cmd': 'sleep 9'}])

    def test_tty_roots_and_names(self):
        rows = proctree.parse(ps_text('1:00.00'))
        self.assertEqual(proctree.tty_roots(rows, '/dev/ttys004'), [500])
        self.assertEqual(proctree.tty_roots(rows, '??'), [])
        self.assertEqual(proctree.short_name('python3 -m unittest discover'), 'tests')
        self.assertEqual(proctree.short_name('/usr/bin/pytest -q'), 'tests')
        self.assertEqual(proctree.short_name('npm run test'), 'tests')
        self.assertEqual(proctree.short_name('python3 -m build --wheel'), 'build')
        self.assertEqual(proctree.short_name('/usr/bin/make dist'), 'make')
        self.assertTrue(proctree.is_agent_or_shell('node /usr/local/lib/node_modules/@anthropic-ai/claude-code/cli.js'))

    def test_table_failure_is_none(self):
        def boom(*a, **k):
            raise OSError('no ps')
        self.assertIsNone(proctree.table(run=boom))
        self.assertIsNone(proctree.table(run=lambda *a, **k: mock.Mock(returncode=1, stdout='')))


class CmuxFake(FakeBackend):
    name = 'cmux'


class LongTurnTests(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.state, True)
        sd = os.path.join(self.state, 'supervisor')
        for obj, name, val in ((sup.ap, 'STATE_DIR', self.state), (sup, 'SUP_DIR', sd), (sup, 'LOG', os.path.join(sd, 'log')),
                               (sup, 'MEM', os.path.join(sd, 'mem.json')), (sup, 'QUEUE', os.path.join(sd, 'queue.json'))):
            p = mock.patch.object(obj, name, val)
            p.start()
            self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {'NIGHTLANE_LONG_TURN_MIN': '', 'NIGHTLANE_LONG_TURN_CAP_MIN': ''})
        env.start()
        self.addCleanup(env.stop)
        self.fake = CmuxFake(ready={'LANE': 'busy'})
        self.fake.screens['LANE'] = FOOTER
        backends.use(self.fake)
        self.addCleanup(backends.use, None)
        p = mock.patch.object(recover, 'tree', return_value=[{'id': 'LANE', 'ref': 'surface:4', 'tty': 'ttys004'}])
        p.start()
        self.addCleanup(p.stop)
        self.ps = None  # the fake `ps` output; None → ps fails
        self.ps_calls = 0

        def table():
            self.ps_calls += 1
            return proctree.parse(self.ps) or None if self.ps is not None else None
        p = mock.patch.object(sup.proctree, 'table', side_effect=table)
        p.start()
        self.addCleanup(p.stop)
        self.resumed, self.notified = [], []
        p = mock.patch.object(sup, 'run_resume', side_effect=lambda *a: self.resumed.append(a))
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(sup.ap, 'notify', side_effect=lambda *a, **k: self.notified.append(a[0]))
        p.start()
        self.addCleanup(p.stop)
        self.m = {}
        self.st = {'status': 'running', 'goal': '/r/NIGHTLANE-a.md', 'cycle': 3, 'cycle_started': T0,
                   'heartbeat': int(T0), 'deadline': '2099-01-01T00:00:00', 'backend': 'cmux'}
        with open(os.path.join(self.state, 'LANE.json'), 'w') as f:
            json.dump(self.st, f)

    def tick(self, mins, ps, prime=True):
        if prime and 'long_turn_cpu' not in self.m and mins >= 30:
            self.tick(28, ps_text('1:00.00'), prime=False)  # the first read, 5 min before the limit
        self.ps = ps
        with mock.patch.object(sup, 'last_activity', return_value=T0):
            sup.act('LANE', self.st, self.m, {}, T0 + mins * MIN)
        return self.m.get('long_turn')

    def test_busy_tests_no_alert(self):
        for mins, cpu in ((31, '2:00.00'), (32, '2:40.00'), (40, '7:00.00'), (60, '20:00.00')):
            mark = self.tick(mins, ps_text(cpu))
            self.assertEqual((mark['kind'], mark['cmd']), ('tests', 'tests'))
        self.assertEqual(self.notified, [])
        self.assertEqual(self.resumed, [])  # still a running reply: never typed into
        self.assertNotIn('told', mark)

    def test_idle_child_alerts(self):
        self.tick(31, ps_text('2:00.00'))
        self.assertEqual(self.notified, [])
        self.tick(33, ps_text('2:00.10'))  # 0.1 s of CPU in two minutes: waiting on nothing
        self.assertEqual(self.notified, [])  # busy 2 min ago: still inside the tail
        mark = self.tick(36.5, ps_text('2:00.20'))
        self.assertEqual(mark['kind'], 'busy')
        self.assertNotIn('cmd', mark)
        self.assertEqual(len(self.notified), 1)

    def test_child_gone_alerts(self):
        self.tick(31, ps_text('2:00.00'))
        self.tick(33, ps_text(None))
        self.assertEqual(self.notified, [])
        self.tick(36.5, ps_text(None))
        self.assertEqual(len(self.notified), 1)

    def test_suite_just_ended_no_alert_20_dec(self):
        """20 Dec: weekly-hold's Verify-all ran to ~31 min; at 32 min the suite was gone and the lane was ticking and
        committing; the alert said "press Esc" 3 s before the lane said DONE."""
        self.tick(30, ps_text('2:00.00'))
        self.assertEqual(self.m['long_turn_cpu']['busy_at'], T0 + 30 * MIN)
        mark = self.tick(32, ps_text(None))
        self.assertEqual(mark['kind'], 'busy')
        self.assertEqual(self.notified, [])
        self.assertEqual(self.resumed, [])
        self.assertEqual(self.m['long_turn_cpu']['busy_at'], T0 + 30 * MIN)  # an idle read keeps when it was busy

    def test_tail_ends_at_the_hard_cap(self):
        cpu = 60
        for mins in (31, 60, 88):
            cpu += 600
            self.tick(mins, ps_text(f'{cpu // 60}:00.00'))
        self.tick(91, ps_text(None))  # busy 3 min ago, but past 3 × 30 min
        self.assertEqual(len(self.notified), 1)

    def test_busy_only_before_the_prime_read_alerts_as_before(self):
        self.tick(28, ps_text(None), prime=False)  # the suite already ended before the first read
        self.tick(31, ps_text(None))
        self.assertIsNone(self.m['long_turn_cpu'].get('busy_at'))
        self.assertEqual(len(self.notified), 1)

    def test_hard_cap_alerts_while_busy(self):
        cpu = 60
        for mins in (31, 60, 89):
            cpu += 600
            self.tick(mins, ps_text(f'{cpu // 60}:00.00'))
        self.assertEqual(self.notified, [])
        mark = self.tick(91, ps_text(f'{(cpu + 60) // 60}:00.00'))  # past 3 × 30 min: a hung test still surfaces
        self.assertEqual((mark['kind'], mark['cmd']), ('tests', 'tests'))
        self.assertEqual(len(self.notified), 1)

    def test_cap_from_setting(self):
        os.environ['NIGHTLANE_LONG_TURN_CAP_MIN'] = '45'
        self.tick(31, ps_text('2:00.00'))
        self.tick(44, ps_text('9:00.00'))
        self.assertEqual(self.notified, [])
        self.tick(46, ps_text('11:00.00'))
        self.assertEqual(len(self.notified), 1)

    def test_other_command_named(self):
        mark = self.tick(31, ps_text('2:00.00', test=False))
        self.assertEqual(mark['cmd'], 'make')
        self.assertEqual(self.notified, [])

    def test_ps_failure_is_todays_behaviour(self):
        self.tick(31, None)
        self.assertEqual(len(self.notified), 1)
        self.assertEqual(self.m['long_turn']['kind'], 'busy')

    def test_tab_not_in_tree_is_todays_behaviour(self):
        with mock.patch.object(recover, 'tree', return_value=None):
            self.tick(31, ps_text('2:00.00'))
        self.assertEqual(len(self.notified), 1)

    def test_other_tab_busy_does_not_count(self):
        self.tick(31, ps_text(None))  # only the other lane's tests run
        self.assertEqual(len(self.notified), 1)

    def test_headless_runner_pid_is_the_root(self):
        self.st['runner_pid'] = 501  # the tree under the runner, whatever its tty
        with mock.patch.object(recover, 'tree', side_effect=AssertionError('no tab tree for a runner')):
            self.tick(31, ps_text('2:00.00', tty='??'))
        self.assertEqual(self.notified, [])

    def test_reads_closer_than_min_gap_reuse_the_verdict(self):
        self.tick(31, ps_text('2:00.00'))
        n = self.ps_calls
        self.tick(31.1, ps_text('2:00.00'))
        self.assertEqual(self.ps_calls, n)
        self.assertEqual(self.notified, [])

    def test_no_pid_source_never_reads_ps(self):
        backends.use(FakeBackend(ready={'LANE': 'busy'}, screens={'LANE': FOOTER}))
        self.tick(31, ps_text('2:00.00'))
        self.assertEqual(self.ps_calls, 0)
        self.assertEqual(len(self.notified), 1)

    def test_first_read_proves_nothing(self):
        mark = self.tick(31, ps_text('2:00.00'), prime=False)  # supervisor restarted: no earlier read
        self.assertEqual(mark['kind'], 'busy')
        self.assertEqual(len(self.notified), 1)  # unknown → the alert as before

    def test_primed_before_the_limit_without_a_screen_read(self):
        self.tick(28, ps_text('1:00.00'), prime=False)
        self.assertIsNone(self.m.get('long_turn'))
        self.assertIn('long_turn_cpu', self.m)
        self.assertNotIn(('read_screen', 'LANE'), self.fake.calls)

    def test_new_cycle_drops_the_cpu_memo(self):
        self.tick(31, ps_text('2:00.00'))
        self.assertIn('long_turn_cpu', self.m)
        self.st.update(cycle=4, cycle_started=T0 + 40 * MIN)
        self.tick(41, ps_text('2:00.00'))
        self.assertNotIn('long_turn_cpu', self.m)

    def test_busy_at_is_per_reply(self):
        self.tick(31, ps_text('2:00.00'))
        self.st.update(cycle_started=T0 + 32 * MIN)  # a resume prompt landed: a new reply
        self.tick(32 + 28, ps_text(None), prime=False)
        self.assertIsNone(self.m['long_turn_cpu'].get('busy_at'))


if __name__ == '__main__':
    unittest.main()
