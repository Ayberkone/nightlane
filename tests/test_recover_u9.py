"""fix-disaster-recovery U9 (W123): the drill. Three lanes mid-cycle and the manager, then cmux "crashes": every tab
comes back as a bare shell and one lane tab is gone. The supervisor alone (watch_backends + auto_recover ticks, no
owner) brings all three lanes and the manager back, each cut cycle's resume prompt carries the crash note, and no
keystroke other than the relaunch line ever reaches a shell. The owner's own chat stays untouched."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt, io, os, shutil, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from _fsutil import _wj  # noqa: E402

from nightlane import backends, recover  # noqa: E402
from nightlane import core as ap  # noqa: E402
from nightlane import supervisor as sup  # noqa: E402
from test_recover_u3 import CrashedCmux  # noqa: E402
from test_recover_u5 import git  # noqa: E402

CRASH = dt.datetime(2026, 12, 1, 22, 58).timestamp()
DEADLINE = '2026-12-02T07:00:00'
LANES = (('A', 'lane-a'), ('B', 'lane-b'), ('C', 'lane-c'))


class DrillCmux(CrashedCmux):
    """CrashedCmux that answers a ping only when up and notes, for every keystroke, what was in front of the tab."""

    def __init__(self, agents):
        super().__init__(agents)
        self.up = True
        self.keys = []  # (method, tab, text, state of the tab at that moment)

    def ping(self):
        return None if self.up else 'socket gone'

    @property
    def down(self):  # how the cmux backend names "the program does not answer" (W25)
        return None if self.up else 'socket gone'

    def _key(self, method, target, text):
        self.keys.append((method, target, text, self.agents.get(target)))

    def send_text(self, target, text, submit=False):
        self._key('send_text', target, text)
        return super().send_text(target, text, submit)

    def paste(self, target, text, submit=True):
        self._key('paste', target, text)
        return super().paste(target, text, submit)

    def send_key(self, target, key):
        self._key('send_key', target, key)
        return super().send_key(target, key)


class Drill(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        sup_dir = os.path.join(self.state, 'supervisor')
        os.makedirs(sup_dir)
        self.alerts, self.spawned = [], []
        self.pid = 100
        for mod, name, val in ((ap, 'STATE_DIR', self.state), (sup, 'SUP_DIR', sup_dir),
                               (sup, 'QUEUE', os.path.join(sup_dir, 'queue.json')),
                               (sup, 'MEM', os.path.join(sup_dir, 'mem.json')),
                               (sup, 'slog', lambda *a: None),
                               (sup, 'alert', lambda m, key, msg, en, **k: self.alerts.append((key, msg))),
                               (sup, 'run_resume', self.run_resume),
                               (sup, 'fallback_after', lambda: None),
                               (sup, '_BOOT', {'at': None}),
                               (recover, 'app_pid', lambda: self.pid),
                               (recover, 'tree', self.tree),
                               (recover, 'WAIT_PROMPT', 6),
                               (recover, 'POLL', 3),
                               (ap, 'spawn_next_cycle', self.spawn),
                               (ap, 'keep_awake', lambda st: None),
                               (ap, 'event', lambda *a, **k: None)):
            p = mock.patch.object(mod, name, val)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(backends.use, None)
        for k in ('NIGHTLANE_SUP_AUTO_RECOVER', ap.CRASH_ENV, 'NIGHTLANE_LANE'):
            os.environ.pop(k, None)
        for tab, name in LANES:  # three lanes, each in the middle of cycle 9 with uncommitted work
            repo = os.path.join(self.tmp, name)
            os.makedirs(repo)
            git(repo, 'init', '-q')
            with open(os.path.join(repo, 'a.py'), 'w') as f:
                f.write('a\n')
            git(repo, 'add', 'a.py')
            git(repo, 'commit', '-qm', 'base')
            with open(os.path.join(repo, f'{name}.py'), 'w') as f:
                f.write('half done\n')
            _wj(os.path.join(self.state, f'{tab}.json'), {
                'goal': f'{repo}/G.md', 'progress': f'{repo}/P.md', 'status': 'running', 'cycle': 9,
                'max_cycles': 25, 'deadline': DEADLINE, 'backend': 'cmux', 'repo': repo,
                'cycle_started': CRASH - 900, 'heartbeat': int(CRASH - 20), 'agent_session': f'sid-{tab}',
                'launch': {'cwd': repo, 'env': {'NIGHTLANE_RUN': '1'}, 'permission_mode': 'auto', 'agent': 'claude'}})
        _wj(sup.QUEUE, {'manager_surface': 'M', 'manager_session': 'sid-m'})
        # before the crash: every lane, the manager and the owner's chat X run their agents
        self.fake = DrillCmux({'A': 'agent', 'B': 'agent', 'C': 'agent', 'M': 'agent', 'X': 'agent'})
        backends.use(self.fake)
        self.mem = {}

    # -- seams ------------------------------------------------------------------------------------------------------
    def tree(self, b=None):
        if not self.fake.up:
            return None
        live = [t for t, a in sorted(self.fake.agents.items()) if a != 'gone']
        return [{'id': t, 'ref': f'surface:{n}', 'tty': f'/dev/ttys{n}'} for n, t in enumerate(live)]

    def run_resume(self, s, name, why, crash_at=None):
        """The real `nightlane resume` command, in-process (spawn_next_cycle captured instead of typing)."""
        env = {'NIGHTLANE_LANE': s, 'CMUX_SURFACE_ID': s}
        if crash_at:
            env[ap.CRASH_ENV] = str(int(crash_at))
        with mock.patch.dict(os.environ, env), mock.patch('sys.stdout', io.StringIO()):
            self.assertEqual(ap.cli(['resume']), 0)

    def spawn(self, st, s, prompt=None):
        # the spawn script types through `core.py type`, which refuses a shell (W116): record what it would face
        self.spawned.append((s, prompt or ap.resume_prompt(st), self.fake.agents.get(s)))

    def tick(self, at):
        lanes = list(sup.lanes())
        sup.watch_backends(lanes, self.mem, at)
        return sup.auto_recover(list(sup.lanes()), self.mem, at)

    def crash(self):
        self.fake.up = False
        self.fake.agents.update({'A': 'shell', 'B': 'shell', 'C': 'gone', 'M': 'shell', 'X': 'shell'})

    # -- the drill --------------------------------------------------------------------------------------------------
    def test_crash_drill(self):
        self.assertEqual(self.tick(CRASH - 60), set())  # a quiet night: nothing typed
        self.crash()
        self.tick(CRASH)                                 # cmux does not answer
        self.tick(CRASH + 60)
        self.assertEqual(self.fake.keys, [])
        self.fake.up, self.pid = True, 200               # cmux is back (a new process), every tab a bare shell
        handled = set()
        for n in range(1, 8):
            handled |= self.tick(CRASH + 120 + 20 * n)
        self.assertEqual(len([a for a in self.alerts if a[1].startswith('cmux restarted')]), 1, self.alerts)

        # all three lanes and the manager are back
        lanes = dict(sup.lanes())
        self.assertEqual(sorted(st['goal'].split('/')[-2] for st in lanes.values()), ['lane-a', 'lane-b', 'lane-c'])
        new_c = [s for s, st in lanes.items() if st['goal'].endswith('lane-c/G.md')][0]
        self.assertNotEqual(new_c, 'C')                  # the gone tab: a new one, the lane's state followed it
        self.assertFalse(os.path.exists(os.path.join(self.state, 'C.json')))
        self.assertLessEqual({'A', 'B', 'M'}, handled)
        for s in ('A', 'B', new_c, 'M'):
            self.assertEqual(self.fake.agents[s], 'agent', s)
        relaunched = {c[1]: c[2] for c in self.fake.calls if c[0] == 'send_text'}
        self.assertIn('claude --resume sid-A', relaunched['A'])
        self.assertIn('claude --resume sid-B', relaunched['B'])
        self.assertIn('claude --resume sid-m', relaunched['M'])
        opened = [c for c in self.fake.calls if c[0] == 'new_tab']
        self.assertEqual(len(opened), 1)
        self.assertIn('claude --resume sid-C', opened[0][2])

        # each lane resumed once, at an agent prompt, with the crash note naming 22:58 and its own unfinished file
        self.assertEqual(sorted(s for s, _, _ in self.spawned), sorted(['A', 'B', new_c]))
        for s, prompt, front in self.spawned:
            self.assertEqual(front, 'agent', s)
            self.assertTrue(prompt.startswith(ap.RESUME_PREFIX))
            self.assertIn('22:58', prompt)
            self.assertIn('cut cycle 9', prompt)
            self.assertIn('run them again', prompt)
            name = lanes[s]['goal'].split('/')[-2]
            self.assertIn(f'?? {name}.py', prompt)

        # no keystroke reached a shell except the relaunch line; the owner's chat X got none at all
        for method, tab, text, front in self.fake.keys:
            if front != 'agent':
                self.assertEqual(method, 'send_text')
                self.assertIn('claude --resume', text)
        self.assertNotIn('X', [k[1] for k in self.fake.keys])
        self.assertEqual(self.fake.agents['X'], 'shell')
        msg = [a for a in self.alerts if a[1].startswith('cmux restarted')][0][1]
        self.assertEqual(msg, 'cmux restarted at 22:58 — 3 lanes back, manager back; 1 other chat is a shell: '
                              '`nightlane recover --chats`')

        # once: later ticks type nothing more
        before = len(self.fake.calls)
        self.tick(CRASH + 600)
        self.assertEqual([c for c in self.fake.calls[before:] if c[0] in ('send_text', 'paste', 'new_tab')], [])

    def test_off_switch_types_nothing(self):
        os.environ['NIGHTLANE_SUP_AUTO_RECOVER'] = '0'
        self.addCleanup(os.environ.pop, 'NIGHTLANE_SUP_AUTO_RECOVER', None)
        self.tick(CRASH - 60)
        self.crash()
        self.tick(CRASH)
        self.fake.up, self.pid = True, 200
        for n in range(1, 8):
            self.tick(CRASH + 120 + 20 * n)
        self.assertEqual(self.fake.keys, [])
        self.assertEqual(self.spawned, [])


class Guide(unittest.TestCase):
    def test_recovery_guide_covers_the_commands(self):
        path = os.path.join(HERE, '..', 'docs', 'guides', 'recovery.md')
        with open(path, encoding='utf-8') as f:
            text = f.read()
        for word in ('nightlane recover', '--dry-run', '--chats', 'nightlane remind', 'doctor', 'install-launchd',
                     'NIGHTLANE_SUP_AUTO_RECOVER'):
            self.assertIn(word, text)
        self.assertLessEqual(len(text.splitlines()), 80)  # one screen-ish


if __name__ == '__main__':
    unittest.main()
