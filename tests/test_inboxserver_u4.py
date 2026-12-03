"""fix-inbox-server U4 (W135 + W138): the SUPERVISOR EVENT prompt tells the manager to propose follow-up work with
`nightlane suggest`, and `nightlane doctor` says how many inbox servers run for this state dir (warn when > 1)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, sys, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from nightlane import dashboard_serve as ds, doctor, i18n, supervisor  # noqa: E402
import test_inbox_u6 as u6  # noqa: E402
import test_inboxserver_u2 as u2  # noqa: E402


class Fake:
    def __init__(self):
        self.pasted = []

    def paste(self, s, text):
        self.pasted.append((s, text))
        return True


class WakePrompt(unittest.TestCase):
    def wake(self):
        f = Fake()
        with mock.patch.object(supervisor, 'agent_state', lambda s: 'claude'), \
                mock.patch.object(supervisor, 'idle', lambda s, ws=None: True), \
                mock.patch.object(supervisor, 'safe_to_clear', lambda s: False), \
                mock.patch.object(supervisor, 'bk', lambda s=None: f), \
                mock.patch.object(supervisor, 'slog', lambda *a, **k: None):
            self.assertTrue(supervisor.wake_manager('MGR', 'lane x finished.', {'handoff': '/h/PLAN.md'}))
        self.assertEqual(len(f.pasted), 1)
        return f.pasted[0][1]

    def test_prompt_names_nightlane_suggest(self):
        p = self.wake()
        self.assertTrue(p.startswith('SUPERVISOR EVENT — lane x finished. Read /h/PLAN.md'))
        self.assertIn('nightlane suggest "', p)
        self.assertIn('follow-up', p)

    def test_the_sentence_is_short(self):
        p = self.wake()
        i = p.index('follow-up')
        sentence = p[p.rfind('. ', 0, i) + 2:]
        self.assertLess(len(sentence.split()), 30)


class DoctorCount(u2.Base):
    def setUp(self):
        super().setUp()
        self.procs = [(4400, u2.spawned(self.other)), (4501, '/bin/zsh -l')]

    def checks(self):
        return doctor.c_inbox_servers(procs=lambda: list(self.procs))

    def test_count_counts_only_this_state_dir(self):
        self.procs += [(4242, u2.spawned(self.state, 8765)), (4300, u2.spawned(os.path.realpath(self.state)))]
        self.assertEqual(sorted(ds.servers(procs=lambda: list(self.procs))), [4242, 4300])

    def test_count_skips_this_process(self):
        self.procs.append((os.getpid(), u2.spawned(self.state)))
        self.assertEqual(ds.servers(procs=lambda: list(self.procs)), [])

    def test_none_or_one_server_no_extra_line(self):
        self.assertEqual(self.checks(), [])
        self.procs.append((4242, u2.spawned(self.state, 8765)))
        self.assertEqual(self.checks(), [])

    def test_more_than_one_warns_with_the_count_and_pids(self):
        ds.record('127.0.0.1', 8765, pid=4242)
        self.procs += [(4242, u2.spawned(self.state, 8765)), (4300, u2.spawned(self.state)),
                       (4500, f'/usr/bin/python3 -m nightlane dashboard --serve --port 9 --state-dir {self.state}')]
        (c,) = self.checks()
        self.assertEqual(c['status'], doctor.WARN)
        self.assertEqual(c['name'], 'inbox')
        self.assertIn('3 inbox servers', c['detail'])
        self.assertIn('4300', c['fix'])
        self.assertIn('4500', c['fix'])
        self.assertNotIn('4242', c['fix'].split('keep')[0])  # the recorded one is the one to keep
        self.assertIn('4242', c['fix'])

    def test_turkish(self):
        self.procs += [(4242, u2.spawned(self.state, 8765)), (4300, u2.spawned(self.state))]
        with mock.patch.dict(os.environ, {'NIGHTLANE_LANG': 'tr'}):
            (c,) = self.checks()
        self.assertIn('2 gelen kutusu sunucusu', c['detail'])
        en, tr = i18n.STRINGS['en'], i18n.STRINGS['tr']
        for k in ('inbox.doctor_many', 'inbox.doctor_many_fix'):
            self.assertIn(k, en)
            self.assertIn(k, tr)

    def test_no_record_keeps_one(self):
        self.procs += [(4300, u2.spawned(self.state)), (4301, u2.spawned(self.state))]
        (c,) = self.checks()
        self.assertIn('kill 4301', c['fix'])
        self.assertIn('4300', c['fix'].split('kill 4301')[1])

    def test_doctor_runs_the_check(self):
        self.procs += [(4300, u2.spawned(self.state)), (4301, u2.spawned(self.state))]
        with mock.patch.object(ds, '_procs', lambda: list(self.procs)):
            out = doctor.diagnose(cwd=self.tmp, which=lambda _n: None)
        self.assertTrue(any(r['name'] == 'inbox' and r['status'] == doctor.WARN and '2 inbox servers' in r['detail']
                            for r in out))


if __name__ == '__main__':
    unittest.main()
