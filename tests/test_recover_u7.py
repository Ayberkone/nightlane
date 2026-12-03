"""fix-disaster-recovery U7 (W121): `nightlane remind` — reminders kept in nightlane's state (not in a Claude
session), delivered by the supervisor into the manager tab (or --tab) through the wake path: only an idle agent tab,
never a shell; not taken → retried, then the owner's notify channels. Survives a crash / reboot (a file on disk)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt, io, json, os, shutil, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from _fsutil import _wj  # noqa: E402

from nightlane import backends, cli, remind  # noqa: E402
from nightlane import core as ap  # noqa: E402
from nightlane import supervisor as sup  # noqa: E402

NOW = dt.datetime(2026, 12, 2, 23, 30).timestamp()  # the evening before


def ts(s):
    return dt.datetime.strptime(s, '%Y-%m-%d %H:%M').timestamp()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        sup_dir = os.path.join(self.state, 'supervisor')
        os.makedirs(sup_dir)
        self.logs = []
        for mod, name, val in ((ap, 'STATE_DIR', self.state), (sup, 'SUP_DIR', sup_dir),
                               (sup, 'QUEUE', os.path.join(sup_dir, 'queue.json')),
                               (sup, 'MEM', os.path.join(sup_dir, 'mem.json')),
                               (sup, 'slog', self.logs.append)):
            p = mock.patch.object(mod, name, val)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(backends.use, None)
        _wj(sup.QUEUE, {'manager_surface': 'M'})

    def run_cli(self, *argv, now=NOW):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, 'stderr', err):
            code = remind.cli(list(argv), out=out, now=now)
        return code, out.getvalue(), err.getvalue()


class ParseWhen(unittest.TestCase):
    def test_hhmm_later_today(self):
        self.assertEqual(remind.parse_when(['23:45'], NOW), (ts('2026-12-02 23:45'), 1))

    def test_hhmm_passed_is_tomorrow(self):
        self.assertEqual(remind.parse_when(['08:00', 'x'], NOW), (ts('2026-12-03 08:00'), 1))

    def test_date_and_time_two_words_or_one(self):
        self.assertEqual(remind.parse_when(['2026-12-04', '09:30', 'x'], NOW), (ts('2026-12-04 09:30'), 2))
        self.assertEqual(remind.parse_when(['2026-12-04 09:30', 'x'], NOW), (ts('2026-12-04 09:30'), 2))

    def test_past_date_and_garbage_refused(self):
        with self.assertRaisesRegex(ValueError, 'past'):
            remind.parse_when(['2026-12-01', '08:00'], NOW)
        for bad in (['8am'], ['25:00'], [], ['tomorrow']):
            with self.assertRaisesRegex(ValueError, 'bad'):
                remind.parse_when(bad, NOW)


class Cli(Base):
    def test_add_list_rm_round_trip(self):
        code, out, _ = self.run_cli('add', '08:00', 'check', 'the', 'lanes')
        self.assertEqual(code, 0)
        self.assertIn('reminder #1 set for tomorrow 08:00 → the manager tab', out)
        code, out, _ = self.run_cli('add', '2026-12-04', '09:30', 'ask about W124', '--tab', 'surface:12')
        self.assertIn('reminder #2 set for 2026-12-04 09:30 → surface:12', out)
        _, out, _ = self.run_cli('list')
        self.assertEqual(out.splitlines(), ['#1  tomorrow 08:00  → the manager tab  check the lanes',
                                            '#2  2026-12-04 09:30  → surface:12  ask about W124'])
        self.assertEqual(self.run_cli('rm', '#1')[:2], (0, 'reminder #1 removed\n'))
        code, _, err = self.run_cli('rm', '1')
        self.assertEqual(code, 1)
        self.assertIn('no reminder #1', err)
        _, out, _ = self.run_cli('list')
        self.assertEqual(out.splitlines(), ['#2  2026-12-04 09:30  → surface:12  ask about W124'])
        # ids never repeat after a removal
        self.assertIn('#3', self.run_cli('add', '07:00', 'x')[1])

    def test_survives_a_new_process(self):
        """Durable = on disk under the state dir: a fresh load (a new supervisor after a crash/reboot) sees it."""
        self.run_cli('add', '08:00', 'morning check')
        with open(remind.path()) as f:
            data = json.load(f)
        self.assertEqual([(r['id'], r['at'], r['text'], r['tab']) for r in data['items']],
                         [(1, ts('2026-12-03 08:00'), 'morning check', None)])
        self.assertTrue(remind.path().startswith(self.state))

    def test_bad_input(self):
        self.assertEqual(self.run_cli('add', '8am', 'x')[0], 2)
        code, _, err = self.run_cli('add', '2026-12-01', '08:00', 'x')
        self.assertEqual(code, 2)
        self.assertIn('already passed', err)
        self.assertEqual(self.run_cli('add', '08:00')[0], 2)  # no text
        self.assertEqual(self.run_cli('add', '08:00', 'x', '--tab')[0], 2)
        self.assertEqual(self.run_cli('frobnicate')[0], 2)
        self.assertEqual(self.run_cli()[0], 2)
        self.assertEqual(self.run_cli('--help')[0], 0)
        self.assertFalse(os.path.exists(remind.path()))

    def test_no_manager_said(self):
        _wj(sup.QUEUE, {})
        self.assertIn('no manager tab is set yet', self.run_cli('add', '08:00', 'x')[1])

    def test_listed_and_dispatched_by_nightlane(self):
        self.assertIn('remind', cli.PUBLIC)
        self.assertIn('remind', cli.DISPATCHED)
        out = io.StringIO()
        with mock.patch.object(sys, 'stdout', out):
            self.assertEqual(cli.main(['remind', 'list']), 0)
        self.assertIn('no reminders', out.getvalue())


class Deliver(Base):
    def setUp(self):
        super().setUp()
        self.woken, self.told = [], []
        self.take = True
        self.exists = {'M': True, 'T': True}

    def wake(self, tab, text, q):
        self.woken.append((tab, text))
        return self.take

    def deliver(self, at):
        return remind.deliver(sup.jload(sup.QUEUE, {}), at, wake=self.wake, notify=self.told.append,
                              exists=lambda tab: self.exists.get(tab))

    def test_not_due_nothing(self):
        remind.add(ts('2026-12-03 08:00'), 'check', now=NOW)
        self.assertEqual(self.deliver(ts('2026-12-03 07:59')), [])
        self.assertEqual((self.woken, self.told), ([], []))
        self.assertEqual(len(remind.load()['items']), 1)

    def test_due_goes_into_manager_tab_once(self):
        remind.add(ts('2026-12-03 08:00'), 'check the lanes', now=NOW)
        remind.add(ts('2026-12-03 09:00'), 'later one', now=NOW)
        self.assertEqual(self.deliver(ts('2026-12-03 08:01')), [1])
        self.assertEqual(self.woken, [('M', 'REMINDER you set with `nightlane remind` for 2026-12-03 08:00: '
                                            'check the lanes')])
        self.assertEqual([r['id'] for r in remind.load()['items']], [2])
        self.deliver(ts('2026-12-03 08:02'))
        self.assertEqual(len(self.woken), 1)
        self.assertIn('reminder #1 delivered to M', self.logs)

    def test_own_tab(self):
        remind.add(ts('2026-12-03 08:00'), 'x', tab='T', now=NOW)
        self.deliver(ts('2026-12-03 08:00'))
        self.assertEqual(self.woken[0][0], 'T')

    def test_busy_retried_then_owner(self):
        self.take = False
        remind.add(ts('2026-12-03 08:00'), 'check', now=NOW)
        first = ts('2026-12-03 08:00')
        self.assertEqual(self.deliver(first), [])
        self.assertEqual(remind.load()['items'][0]['first_try'], first)
        self.deliver(first + 60)
        self.assertEqual(remind.load()['items'][0]['first_try'], first)  # the first try is kept
        self.assertEqual((len(self.woken), self.told), (2, []))
        self.assertEqual(self.deliver(first + remind.REMIND_WAIT), [1])
        self.assertEqual(self.told, ['reminder for 08:00: check'])
        self.assertEqual(remind.load()['items'], [])
        self.assertTrue(any('sent to the owner instead (tab M not idle' in m for m in self.logs))

    def test_no_manager_or_gone_tab_goes_to_owner_now(self):
        _wj(sup.QUEUE, {})
        remind.add(ts('2026-12-03 08:00'), 'a', now=NOW)
        remind.add(ts('2026-12-03 08:00'), 'b', tab='GONE', now=NOW)
        self.exists['GONE'] = False
        self.assertEqual(sorted(self.deliver(ts('2026-12-03 08:00'))), [1, 2])
        self.assertEqual(self.woken, [])
        self.assertEqual(sorted(self.told), ['reminder for 08:00: a', 'reminder for 08:00: b'])

    def test_unreadable_tab_keeps_trying(self):
        self.exists['M'] = None
        self.take = False
        remind.add(ts('2026-12-03 08:00'), 'a', now=NOW)
        self.deliver(ts('2026-12-03 08:00'))
        self.assertEqual((len(self.woken), self.told, len(remind.load()['items'])), (1, [], 1))

    def test_slept_through_it_delivered_late_with_its_time(self):
        remind.add(ts('2026-12-03 08:00'), 'check', now=NOW)
        self.deliver(ts('2026-12-03 10:15'))
        self.assertIn('for 2026-12-03 08:00: check', self.woken[0][1])

    def test_added_while_delivering_is_kept(self):
        remind.add(ts('2026-12-03 08:00'), 'a', now=NOW)

        def wake(tab, text, q):
            remind.add(ts('2026-12-04 08:00'), 'added meanwhile', now=NOW)
            return True
        self.wake = wake
        self.deliver(ts('2026-12-03 08:00'))
        self.assertEqual([r['text'] for r in remind.load()['items']], ['added meanwhile'])

    def test_no_file_no_work(self):
        self.assertEqual(self.deliver(ts('2026-12-03 08:00')), [])
        self.assertFalse(os.path.exists(remind.path()))


class WakePath(Base):
    """The real sup.wake_manager: a shell manager tab or a busy one gets nothing typed."""

    def setUp(self):
        super().setUp()
        self.pasted = []
        fake = mock.Mock()
        fake.paste.side_effect = lambda tab, text: self.pasted.append((tab, text)) or True
        for name, val in (('bk', lambda s=None: fake), ('safe_to_clear', lambda s: False)):
            p = mock.patch.object(sup, name, val)
            p.start()
            self.addCleanup(p.stop)
        remind.add(ts('2026-12-03 08:00'), 'check', now=NOW)

    def go(self, state, ready):
        with mock.patch.object(sup, 'agent_state', lambda s: state), mock.patch.object(sup, 'idle', lambda s: ready):
            return remind.deliver(sup.jload(sup.QUEUE, {}), ts('2026-12-03 08:00'), notify=lambda x: None,
                                  exists=lambda tab: True)

    def test_shell_never_typed_into(self):
        self.assertEqual(self.go('shell', True), [])
        self.assertEqual(self.pasted, [])

    def test_busy_agent_not_typed_into(self):
        self.assertEqual(self.go('agent', False), [])
        self.assertEqual(self.pasted, [])

    def test_idle_agent_gets_it(self):
        self.assertEqual(self.go('agent', True), [1])
        self.assertEqual(self.pasted[0][0], 'M')
        self.assertIn('REMINDER you set with `nightlane remind` for 2026-12-03 08:00: check', self.pasted[0][1])


class SupervisorTick(Base):
    def test_tick_delivers_and_one_failure_does_not_stop_it(self):
        seen = []
        with mock.patch.object(remind, 'deliver', lambda q, at: seen.append((q.get('manager_surface'), at))):
            sup.tick(at=ts('2026-12-03 08:00'))
        self.assertEqual(seen, [('M', ts('2026-12-03 08:00'))])

        def boom(q, at):
            raise RuntimeError('disk full')
        with mock.patch.object(remind, 'deliver', boom), mock.patch.object(sup, 'report_error') as rep:
            sup.tick(at=ts('2026-12-03 08:01'))
        self.assertTrue(any(c.args[0] == 'reminders' for c in rep.call_args_list))


if __name__ == '__main__':
    unittest.main()
