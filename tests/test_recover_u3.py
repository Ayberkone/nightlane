"""fix-disaster-recovery U3 (W117): `nightlane recover [--dry-run]`. Per live lane: agent → nothing; shell → type the
relaunch line (cd worktree, the lane's env, `claude --resume <agent_session>` + mode; no id → `--continue`, said so),
wait for an idle agent prompt, then the normal resume; gone → a new lane tab running that line, the lane's files
follow it. The registered manager tab: shell → `claude --resume <its id>`. One line per tab; --dry-run types nothing;
a non-lane shell tab is never touched."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt, io, os, shutil, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from _fsutil import _rj, _wj  # noqa: E402

from nightlane import backends, cli, recover  # noqa: E402
from nightlane import core as ap  # noqa: E402
from nightlane import supervisor as sup  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

AT = dt.datetime(2026, 12, 1, 23, 10).timestamp()  # the crash night; deadlines are 07:00 next morning
DEADLINE = '2026-12-02T07:00:00'


class CrashedCmux(FakeBackend):
    """A fake cmux after a crash: typing the relaunch line into a shell tab (or opening a tab with it) starts an
    agent there that sits at an idle prompt."""
    name = 'cmux'

    def __init__(self, agents, start_agents=True):
        super().__init__(agents=agents)
        self.start_agents = start_agents

    def send_text(self, target, text, submit=False):
        ok = super().send_text(target, text, submit)
        if self.start_agents and self.agents.get(target) == 'shell' and 'claude' in text:
            self.agents[target] = 'agent'
        return ok

    def new_tab(self, cwd=None, command=None, name=None, description=None):
        tab = super().new_tab(cwd, command, name)
        if self.start_agents:
            self.agents[tab] = 'agent'
        return tab

    def readiness(self, target, workspace=None):
        return 'idle' if self.agents.get(target) == 'agent' else None


class Recover(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        sup_dir = os.path.join(self.state, 'supervisor')
        os.makedirs(sup_dir)
        for mod, name, val in ((ap, 'STATE_DIR', self.state), (sup, 'SUP_DIR', sup_dir),
                               (sup, 'QUEUE', os.path.join(sup_dir, 'queue.json')),
                               (sup, 'MEM', os.path.join(sup_dir, 'mem.json')),
                               (sup, 'slog', lambda *a: None)):
            p = mock.patch.object(mod, name, val)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(backends.use, None)
        self.resumed = []
        self.sleeps = []

    def lane(self, tab, name, session='sess-' + 'x', status='running', **kw):
        st = {'goal': f'/w/{name}/.claude/plans/active/NIGHTLANE-{name}.md', 'progress': f'/w/{name}/P.md',
              'status': status, 'cycle': 9, 'max_cycles': 25, 'deadline': DEADLINE, 'backend': 'cmux',
              'repo': f'/w/{name}',
              'launch': {'cwd': f'/w/{name}', 'env': {'NIGHTLANE_BACKEND': 'cmux', 'CLAUDE_CODE_RETRY_WATCHDOG': '1',
                                                        'NIGHTLANE_RUN': '1', 'NIGHTLANE_PERMISSION_MODE': 'auto'},
                         'permission_mode': 'auto', 'agent': 'claude'}}
        if session:
            st['agent_session'] = session
        st.update(kw)
        _wj(os.path.join(self.state, f'{tab}.json'), st)
        with open(os.path.join(self.state, f'{tab}.log'), 'w') as f:
            f.write('old log\n')
        return st

    def fixture(self, start_agents=True):
        self.lane('A', 'lane-agent', session='sid-a')
        self.lane('B', 'lane-shell', session='sid-b')
        self.lane('C', 'lane-nosid', session=None)
        self.lane('D', 'lane-gone', session='sid-d')
        _wj(sup.QUEUE, {'chains': {'D': [{'goal': 'next.md'}]}, 'tabs': {'D': {'backend': 'cmux'}},
                        'manager_surface': 'M', 'manager_session': 'sid-m'})
        self.fake = CrashedCmux({'A': 'agent', 'B': 'shell', 'C': 'shell', 'D': 'gone', 'M': 'shell',
                                 'X': 'shell'}, start_agents=start_agents)
        backends.use(self.fake)

    def run_recover(self, dry=False, wait=recover.WAIT_PROMPT):
        out = io.StringIO()
        clock = iter(range(0, 10 ** 6, recover.POLL))
        rc = recover.recover(dry=dry, at=AT, out=out, wait=wait, clock=lambda: next(clock),
                             sleep=self.sleeps.append, resume=lambda tab, crash_at=None: self.resumed.append(tab))
        return rc, out.getvalue().splitlines()

    def test_four_lanes_and_manager_exact_sequence(self):
        self.fixture()
        rc, lines = self.run_recover()
        self.assertEqual(rc, 0)
        env = ('export CLAUDE_CODE_RETRY_WATCHDOG=1 NIGHTLANE_BACKEND=cmux NIGHTLANE_PERMISSION_MODE=auto '
               'NIGHTLANE_RUN=1')
        typed = [c for c in self.fake.calls if c[0] in ('send_text', 'paste', 'send_key', 'new_tab')]
        self.assertEqual(typed, [
            ('send_text', 'B', f'cd /w/lane-shell && {env} && claude --resume sid-b --permission-mode auto', True),
            ('send_text', 'C', f'cd /w/lane-nosid && {env} && claude --continue --permission-mode auto', True),
            ('new_tab', '/w/lane-gone', f'cd /w/lane-gone && {env} && claude --resume sid-d --permission-mode auto',
             'lane-gone'),
            ('send_text', 'M', 'claude --resume sid-m', True),
        ])
        new = next(c for c in self.fake.calls if c[0] == 'new_tab')
        new_tab = f'fake:{self.fake.calls.index(new) + 1}'
        self.assertEqual(self.resumed, ['B', 'C', new_tab])  # A had its agent; the manager is not a lane
        self.assertEqual(sorted(lines), sorted([
            'lane-agent: agent running, nothing to do',
            'lane-shell: agent restarted, cycle 9 resumed',
            'lane-nosid: agent restarted, cycle 9 resumed (no session id recorded: --continue picks the newest '
            'session in that folder)',
            'lane-gone: agent restarted, cycle 9 resumed',
            'manager: agent restarted']))
        # the reopened lane's files and queue entries moved to the new tab id
        self.assertFalse(os.path.exists(os.path.join(self.state, 'D.json')))
        self.assertEqual(_rj(os.path.join(self.state, f'{new_tab}.json'))['agent_session'], 'sid-d')
        q = _rj(sup.QUEUE)
        self.assertIn(new_tab, q['chains'])
        self.assertNotIn('D', q['chains'])
        self.assertIn(new_tab, q['tabs'])

    def test_a_non_lane_shell_tab_is_never_touched(self):
        self.fixture()
        self.run_recover()
        self.assertFalse([c for c in self.fake.calls if 'X' in c[1:2]], self.fake.calls)

    def test_dry_run_types_nothing(self):
        self.fixture()
        rc, lines = self.run_recover(dry=True)
        self.assertEqual(rc, 0)
        self.assertEqual([c for c in self.fake.calls if c[0] in ('send_text', 'paste', 'send_key', 'new_tab')], [])
        self.assertEqual(self.resumed, [])
        self.assertTrue(os.path.exists(os.path.join(self.state, 'D.json')))
        text = '\n'.join(lines)
        self.assertIn('lane-shell: would type `cd /w/lane-shell && ', text)
        self.assertIn('claude --resume sid-b --permission-mode auto`, then resume', text)
        self.assertIn('lane-gone: tab is gone — would open a new lane tab', text)
        self.assertIn('--continue picks the newest session', text)
        self.assertIn('manager: would type `claude --resume sid-m`', text)
        self.assertEqual(lines[-1], '(dry run: nothing was typed)')

    def test_agent_never_reaches_its_prompt_no_resume(self):
        self.fixture(start_agents=False)
        rc, lines = self.run_recover(wait=12)
        self.assertEqual(self.resumed, [])
        self.assertIn('lane-shell: agent restarted but not at its prompt after 12 s — not resumed; run '
                      '`nightlane resume` in the tab', lines)
        self.assertTrue(self.sleeps and all(s == recover.POLL for s in self.sleeps))

    def test_paused_lane_is_restarted_not_resumed(self):
        self.lane('P', 'lane-paused', session='sid-p', status='paused')
        backends.use(CrashedCmux({'P': 'shell'}))
        rc, lines = self.run_recover()
        self.assertEqual(self.resumed, [])
        self.assertEqual(lines, ['lane-paused: agent restarted, lane stays paused (`nightlane unpause` continues)'])

    def test_not_live_past_deadline_headless_are_skipped(self):
        self.lane('F', 'lane-done', status='finished')
        self.lane('L', 'lane-late', deadline='2026-12-01T23:00:00')
        self.lane('H', 'lane-headless', backend='headless')
        fake = CrashedCmux({'F': 'shell', 'L': 'shell', 'H': 'shell'})
        backends.use(fake)
        rc, lines = self.run_recover()
        self.assertEqual(lines, ['nothing to recover: no live lane and no manager tab'])
        self.assertEqual(fake.sent(), [])

    def test_unknown_state_and_other_agent_left_alone(self):
        self.lane('U', 'lane-unknown')
        self.lane('G', 'lane-gemini', launch={'cwd': '/w', 'env': {}, 'permission_mode': None, 'agent': 'gemini'})
        fake = CrashedCmux({'G': 'shell'})
        backends.use(fake)
        rc, lines = self.run_recover()
        self.assertEqual(fake.sent(), [])
        self.assertIn('lane-unknown: cannot tell what runs in tab U — left alone', lines)
        self.assertIn('lane-gemini: only a shell is left, but nightlane cannot restart gemini by itself — left alone',
                      lines)

    def test_manager_without_session_and_gone(self):
        _wj(sup.QUEUE, {'manager_surface': 'M'})
        fake = CrashedCmux({'M': 'shell'})
        backends.use(fake)
        rc, lines = self.run_recover()
        self.assertEqual(fake.sent(), [('send_text', 'M', 'claude --continue', True)])
        self.assertIn('--continue picks the newest session', lines[0])
        fake2 = CrashedCmux({'M': 'gone'})
        backends.use(fake2)
        rc, lines = self.run_recover()
        self.assertEqual(fake2.calls, [])
        self.assertEqual(lines, ['manager: tab is gone — open a tab and run `claude --continue`'])


class RelaunchLine(unittest.TestCase):
    def test_venv_and_old_state(self):
        st = {'agent_session': 'abc', 'launch': {'cwd': '/w t', 'env': {'VIRTUAL_ENV': '/v'}, 'agent': 'claude',
                                                 'permission_mode': None}}
        line, resumed = recover.relaunch_line(st)
        self.assertTrue(resumed)
        self.assertEqual(line, "cd '/w t' && export PATH=/v/bin:\"$PATH\" VIRTUAL_ENV=/v && claude --resume abc")
        # a state from before W115: no launch record → the repo and the recorded mode
        line, resumed = recover.relaunch_line({'repo': '/r', 'permission_mode': 'plan'})
        self.assertFalse(resumed)
        self.assertEqual(line, 'cd /r && claude --continue --permission-mode plan')


class Cli(unittest.TestCase):
    def test_dispatch_and_bad_argument(self):
        with mock.patch.object(recover, 'recover', return_value=0) as r:
            self.assertEqual(cli.main(['recover', '--dry-run']), 0)
        self.assertTrue(r.call_args.kwargs['dry'])
        with mock.patch('sys.stderr', io.StringIO()):
            self.assertEqual(cli.main(['recover', '--now']), 2)
        self.assertIn('recover', cli.PUBLIC)


if __name__ == '__main__':
    unittest.main()
