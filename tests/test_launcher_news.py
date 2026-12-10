"""10 Dec (carpistir): an agent tab ran `nightlane run`, said "running" and went quiet. The lane finished, the manager
landed it and the lane tab closed itself; the tab the owner watched still said "done 10:14" two hours later. The
launching tab now gets one note when the lane finishes and one when it lands (nightlane/launcher.py)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: never the real ~/.nightlane
import datetime as dt, json, os, shutil, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))

from nightlane import launcher, run  # noqa: E402
from nightlane import core as ap  # noqa: E402
from nightlane import supervisor as sup  # noqa: E402

FIN = '2026-12-10T11:39:00'
AT = dt.datetime(2026, 12, 10, 11, 50).timestamp()  # 11 min after the finish
CMUX = {'CMUX_SURFACE_ID': 'LAUNCHER-UUID'}


class FakeTab:
    def __init__(self, state='agent', ready='idle', draft=False, ok=True):
        self.state, self.ready, self.draft, self.ok, self.typed = state, ready, draft, ok, []

    def agent_state(self, t):
        return self.state

    def tab_exists(self, t):
        return self.state != 'gone'

    def readiness(self, t, ws=None):
        return self.ready

    def has_draft(self, t):
        return self.draft

    def read_screen(self, t):
        return '❯ \n'

    def paste(self, t, text):
        self.typed.append((t, text))
        return self.ok


class Env(unittest.TestCase):
    def test_tab_env_round_trip(self):
        st = {}
        line = launcher.export(CMUX)
        self.assertIn('NIGHTLANE_LAUNCHER=', line)
        value = json.loads(__import__('shlex').split(line.strip())[0].split('=', 1)[1])
        launcher.record(st, {launcher.ENV: json.dumps(value)})
        self.assertEqual(st['launched_from'], {'backend': 'cmux', 'tab': 'LAUNCHER-UUID', 'socket': None})

    def test_plain_shell_records_nothing(self):
        self.assertEqual(launcher.export({}), '')
        st = {}
        launcher.record(st, {})
        self.assertNotIn('launched_from', st)

    def test_lane_tab_command_carries_the_launcher(self):
        a = run.cli.__globals__['argparse'].Namespace(permission_mode=None, agent=None, agent_cmd=None, model=None)
        with mock.patch.dict(os.environ, CMUX), mock.patch.object(run, 'first_prompt', return_value='go'), \
                mock.patch.object(run, 'agent_words', return_value=['claude']):
            cmd = run.tab_command(a, '/g.md', 'cmux', '/tmp', 'nightlane')
        self.assertIn('NIGHTLANE_LAUNCHER=', cmd)
        self.assertIn('LAUNCHER-UUID', cmd)
        with mock.patch.dict(os.environ, CMUX):
            self.assertIn('LAUNCHER-UUID', launcher.run_line())


class Notes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-power.md')
        with open(self.goal, 'w') as f:
            f.write('# goal\n- [x] U1 a\n- [x] U2 b\n')
        self.logs, self.owner = [], []
        for mod, name, val in ((ap, 'STATE_DIR', self.tmp), (sup, 'slog', self.logs.append)):
            p = mock.patch.object(mod, name, val)
            p.start()
            self.addCleanup(p.stop)
        self.st = {'status': 'finished', 'goal': self.goal, 'finished_at': FIN, 'finished_reason': 'model reported DONE',
                   'launched_from': {'backend': 'cmux', 'tab': 'L', 'socket': None}}
        self.m, self.q = {}, {'manager_surface': 'M'}

    def tend(self, tab, at=AT, wait=900):
        return launcher.tend('LANE', self.st, self.m, self.q, at, backend=tab, notify=self.owner.append, wait=wait)

    def test_finish_is_typed_once_into_the_idle_launcher(self):
        tab = FakeTab()
        self.assertEqual(self.tend(tab), 'typed')
        self.assertEqual(len(tab.typed), 1)
        text = tab.typed[0][1]
        self.assertTrue(text.startswith('NIGHTLANE NOTE'))
        self.assertIn('NIGHTLANE-power.md', text)
        self.assertIn('2/2 units', text)
        self.assertIsNone(self.tend(tab, AT + 60))  # nothing new
        self.assertEqual(len(tab.typed), 1)

    def test_land_is_a_second_note(self):
        tab = FakeTab()
        self.tend(tab)
        self.st['landed'] = {'into': 'main', 'sha': '9abe879abc'}
        self.assertEqual(self.tend(tab, AT + 3600), 'typed')
        self.assertIn('landed into main at 9abe879', tab.typed[-1][1])
        self.assertIsNone(self.tend(tab, AT + 3700))

    def test_landed_before_the_first_note_is_one_note(self):
        tab = FakeTab()
        self.st['landed'] = {'into': 'main', 'sha': '9abe879abc'}
        self.tend(tab)
        self.assertEqual(len(tab.typed), 1)
        self.assertIn('finished', tab.typed[0][1])
        self.assertIn('landed into main', tab.typed[0][1])

    def test_not_before_the_summary_settles(self):
        tab = FakeTab()
        self.assertIsNone(self.tend(tab, sup.ts(FIN) + 10))
        self.assertEqual(tab.typed, [])

    def test_manager_or_own_tab_hears_nothing_here(self):
        tab = FakeTab()
        self.q['manager_surface'] = 'L'
        self.assertIsNone(self.tend(tab))
        self.q['manager_surface'] = 'M'
        self.st['launched_from']['tab'] = 'LANE'
        self.assertIsNone(self.tend(tab))
        self.assertEqual(tab.typed, [])

    def test_busy_waits_then_goes_to_the_owner(self):
        tab = FakeTab(ready='busy')
        self.assertEqual(self.tend(tab), 'wait')
        self.assertEqual(self.owner, [])
        self.assertEqual(self.tend(tab, AT + 901), 'wait')
        self.assertEqual(len(self.owner), 1)
        self.assertIsNone(self.tend(tab, AT + 1000))  # told, not repeated

    def test_draft_in_the_prompt_is_never_typed_over(self):
        tab = FakeTab(draft=True)
        self.assertEqual(self.tend(tab), 'wait')
        self.assertEqual(tab.typed, [])

    def test_gone_or_shell_goes_to_the_owner_at_once(self):
        for state in ('gone', 'shell'):
            self.m, self.owner[:] = {}, []
            tab = FakeTab(state=state)
            self.assertEqual(self.tend(tab), 'gone')
            self.assertEqual(tab.typed, [])
            self.assertEqual(len(self.owner), 1)

    def test_no_launcher_no_note(self):
        del self.st['launched_from']
        self.assertIsNone(self.tend(FakeTab()))


if __name__ == '__main__':
    unittest.main()
