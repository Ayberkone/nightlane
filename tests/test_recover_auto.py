"""Automatic recovery. The supervisor sees a terminal restart (it answers again after
being down, the cmux app pid changed, or a lane tab turned into a bare shell), waits for the tabs to settle (tree
unchanged 30 s, at most 3 min), runs `nightlane recover` once — each lane counted by the quarantine gate — and sends
ONE notify naming what came back and how many other chats are shells."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt, os, shutil, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from _fsutil import _wj  # noqa: E402

from nightlane import backends, recover  # noqa: E402
from nightlane import core as ap  # noqa: E402
from nightlane import supervisor as sup  # noqa: E402
from test_recover_command import CrashedCmux  # noqa: E402

AT = dt.datetime(2026, 12, 1, 22, 58).timestamp()  # the crash night
DEADLINE = '2026-12-02T07:00:00'


def surfaces(*ids, tty='ttys0'):
    return [{'id': i, 'ref': f'surface:{n}', 'tty': f'/dev/{tty}{n}'} for n, i in enumerate(ids)]


class AutoRecover(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        sup_dir = os.path.join(self.state, 'supervisor')
        os.makedirs(sup_dir)
        self.alerts, self.resumed, self.logs = [], [], []
        self.pid = 100
        self.tree = surfaces('A', 'B', 'M', 'X', 'Y')
        for mod, name, val in ((ap, 'STATE_DIR', self.state), (sup, 'SUP_DIR', sup_dir),
                               (sup, 'QUEUE', os.path.join(sup_dir, 'queue.json')),
                               (sup, 'MEM', os.path.join(sup_dir, 'mem.json')),
                               (sup, 'slog', self.logs.append),
                               (sup, 'alert', lambda m, key, msg, en, **k: self.alerts.append((key, msg))),
                               (sup, 'run_resume', lambda s, name, why, crash_at=None: self.resumed.append(s)),
                               (recover, 'app_pid', lambda: self.pid),
                               (recover, 'tree', lambda b: list(self.tree) if self.tree else None)):
            p = mock.patch.object(mod, name, val)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(backends.use, None)
        os.environ.pop('NIGHTLANE_SUP_AUTO_RECOVER', None)
        for tab, name in (('A', 'lane-a'), ('B', 'lane-b')):
            _wj(os.path.join(self.state, f'{tab}.json'), {
                'goal': f'/w/{name}/NIGHTLANE-{name}.md', 'status': 'running', 'cycle': 9, 'deadline': DEADLINE,
                'backend': 'cmux', 'repo': f'/w/{name}', 'agent_session': f'sid-{tab}',
                'launch': {'cwd': f'/w/{name}', 'env': {}, 'permission_mode': 'auto', 'agent': 'claude'}})
        _wj(sup.QUEUE, {'manager_surface': 'M', 'manager_session': 'sid-m'})
        # after the crash: both lanes and the manager are shells, X is the owner's other chat (shell), Y runs claude
        self.fake = CrashedCmux({'A': 'shell', 'B': 'shell', 'M': 'shell', 'X': 'shell', 'Y': 'agent'})
        backends.use(self.fake)
        self.mem = {}

    def tick(self, at, hold=None):
        return sup.auto_recover(list(sup.lanes()), self.mem, at, hold)

    def typed(self):
        return [c[1] for c in self.fake.calls if c[0] in ('send_text', 'paste', 'send_key', 'new_tab')]

    def test_app_pid_change_settle_then_recover_once(self):
        self.tick(AT - 60)                       # the supervisor learns the pid
        self.assertEqual(self.typed(), [])
        self.pid = 200                           # cmux came back as a new process
        self.assertEqual(self.tick(AT), set())   # restart seen, tabs not settled yet
        self.assertEqual(self.tick(AT + 20), set())
        self.assertEqual(self.typed(), [])
        done = self.tick(AT + 31)                # tree unchanged for 31 s → recover
        self.assertEqual(done, {'A', 'B', 'M'})
        self.assertEqual(self.typed(), ['A', 'B', 'M'])
        self.assertEqual(self.resumed, ['A', 'B'])
        self.assertEqual(len(self.alerts), 1)
        self.assertEqual(self.alerts[0][1], 'cmux restarted at 22:58 — 2 lanes back, manager back; 1 other chat is a '
                                            'shell: `nightlane recover --chats`')
        self.assertNotIn('X', self.typed())      # the owner's other chat is only counted
        self.assertEqual(self.tick(AT + 90), set())  # once
        self.assertEqual(len(self.alerts), 1)

    def test_tabs_still_changing_wait_until_the_cap(self):
        self.tick(AT - 60)
        self.pid = 200
        self.tick(AT)
        for n in range(1, 6):                    # a tab comes back every 30 s
            self.tree = surfaces('A', 'B', 'M', 'X', 'Y', tty=f't{n}')
            self.assertEqual(self.tick(AT + 30 * n), set())
        self.tree = surfaces('A', 'B', 'M', 'X', 'Y', tty='t9')
        self.assertEqual(self.tick(AT + 180), {'A', 'B', 'M'})  # the 3 min cap

    def test_unreadable_tree_waits_for_the_cap(self):
        self.tick(AT - 60)
        self.pid, self.tree = 200, None
        self.tick(AT)
        self.assertEqual(self.tick(AT + 60), set())
        self.assertEqual(self.typed(), [])

    def test_down_then_answering_is_a_restart(self):
        sup.restart_seen(self.mem, AT + 600, 'cmux answers again', 'cmux', crash=AT)
        self.tick(AT + 600)
        self.tick(AT + 640)
        self.assertEqual(self.resumed, ['A', 'B'])
        self.assertIn('restarted at 22:58', self.alerts[0][1])  # when it went down, not when it answered

    def test_watch_backends_marks_the_restart(self):
        class Pinged(CrashedCmux):
            answers = False

            def ping(self):
                return None if self.answers else 'socket gone'
        fake = Pinged({})
        fake.down = 'socket gone'
        backends.use(fake)
        lanes = list(sup.lanes())
        with mock.patch.object(sup, 'fallback_after', lambda: None):
            sup.watch_backends(lanes, self.mem, AT)
            self.assertNotIn('since', self.mem.get('~recover') or {})
            fake.answers, fake.down = True, None
            sup.watch_backends(lanes, self.mem, AT + 300)
        r = self.mem['~recover']
        self.assertEqual((r['since'], r['crash']), (AT + 300, AT))

    def test_a_shell_lane_tab_is_the_sign_and_no_alert_yet(self):
        m = self.mem.setdefault('B', {})
        st = sup.ap.load('B')
        self.assertTrue(sup.gone_or_unreadable('B', st, m, 'lane-b', '9', AT))
        self.assertEqual(self.alerts, [])        # not "agent gone" yet: recovery comes first
        self.tick(AT)
        self.assertEqual(self.mem['~recover']['since'], AT)
        self.tick(AT + 31)
        self.assertEqual(self.resumed, ['A', 'B'])
        # still a shell right after recovery tried → now the owner hears it
        self.fake.agents['B'] = 'shell'
        self.assertTrue(sup.gone_or_unreadable('B', st, self.mem['B'], 'lane-b', '9', AT + 60))
        self.assertTrue(self.alerts[-1][0].startswith('agentgone:lane-b'))

    def test_hold_waits(self):
        self.tick(AT - 60)
        self.pid = 200
        self.tick(AT)
        self.assertEqual(self.tick(AT + 200, hold='breaker'), set())
        self.assertEqual(self.typed(), [])

    def test_quarantine_gate_counts_it(self):
        self.mem['A'] = {'acts': [AT - i for i in range(1, sup.QUAR_MAX + 2)]}
        self.tick(AT - 60)
        self.pid = 200
        self.tick(AT)
        self.tick(AT + 31)
        self.assertNotIn('A', self.typed())
        self.assertEqual(sup.ap.load('A')['status'], 'quarantined')
        self.assertIn(AT + 31, self.mem['B']['acts'])
        self.assertIn('cmux restarted at 22:58 — 1 of 2 lanes back, manager back', self.alerts[-1][1])
        self.assertIn('lane-a: quarantined', self.alerts[-1][1])

    def test_failed_relaunch_is_named(self):
        self.fake.start_agents = False           # claude never comes up in B
        self.fake.agents['A'] = 'agent'
        with mock.patch.object(recover, 'WAIT_PROMPT', 0), \
                mock.patch.object(recover, 'run_step',
                                  lambda step, resume, _r=recover.run_step: _r(step, wait=0, resume=resume)):
            self.tick(AT - 60)
            self.pid = 200
            self.tick(AT)
            self.tick(AT + 31)
        self.assertEqual(self.resumed, [])
        msg = self.alerts[-1][1]
        self.assertTrue(msg.startswith('cmux restarted at 22:58 — 0 of 1 lane back, manager back'), msg)
        self.assertIn('; lane-b: agent restarted but not at its prompt after 0 s — not resumed', msg)

    def test_off_switch(self):
        os.environ['NIGHTLANE_SUP_AUTO_RECOVER'] = '0'
        self.addCleanup(os.environ.pop, 'NIGHTLANE_SUP_AUTO_RECOVER', None)
        self.tick(AT - 60)
        self.pid = 200
        self.tick(AT)
        self.tick(AT + 400)
        self.assertEqual(self.typed(), [])
        st = sup.ap.load('B')
        self.assertTrue(sup.gone_or_unreadable('B', st, {}, 'lane-b', '9', AT))
        self.assertTrue(self.alerts[-1][0].startswith('agentgone:'))


class Helpers(unittest.TestCase):
    def test_app_pid_from_ps(self):
        out = ('  4435  4400 /Applications/cmux.app/Contents/Resources/bin/cmux\n'
               ' 15981     1 /Applications/cmux.app/Contents/MacOS/cmux\n')
        run = mock.Mock(return_value=mock.Mock(stdout=out))
        self.assertEqual(recover.app_pid(run), 15981)
        self.assertEqual(run.call_args[0][0], ['ps', '-axo', 'pid=,ppid=,comm='])
        self.assertIsNone(recover.app_pid(mock.Mock(return_value=mock.Mock(stdout='1 0 /sbin/launchd\n'))))
        self.assertIsNone(recover.app_pid(mock.Mock(side_effect=OSError)))

    def test_app_pid_is_the_app_launchd_started_not_a_lower_pid_of_the_same_binary(self):
        # 21 Dec: the app was 60909 (since 14 Dec); a short-lived 23011 of the same binary read as a restart
        out = (' 23011 60909 /Applications/cmux.app/Contents/MacOS/cmux\n'
               '  3646 12000 /Applications/cmux.app/Contents/MacOS/cmux\n'
               ' 60909     1 /Applications/cmux.app/Contents/MacOS/cmux\n')
        self.assertEqual(recover.app_pid(mock.Mock(return_value=mock.Mock(stdout=out))), 60909)
        # no launchd-started one (a test harness, another launcher): the lowest pid, as before
        out = (' 23011 500 /Applications/cmux.app/Contents/MacOS/cmux\n'
               ' 60909 400 /Applications/cmux.app/Contents/MacOS/cmux\n')
        self.assertEqual(recover.app_pid(mock.Mock(return_value=mock.Mock(stdout=out))), 23011)

    def test_tree_print_ignores_order(self):
        a = surfaces('A', 'B')
        self.assertEqual(recover.tree_print(None, a), recover.tree_print(None, list(reversed(a))))
        self.assertNotEqual(recover.tree_print(None, a), recover.tree_print(None, surfaces('A', 'B', tty='x')))
        self.assertIsNone(recover.tree_print(None, []))


if __name__ == '__main__':
    unittest.main()
