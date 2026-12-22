"""`nightlane tabs close` also offers idle finished-lane tabs in other workspaces nightlane opened,
keeps the unsafe ones (open question, typed into, agent still working), closes a whole lane workspace with its last
tab, and `--yes` skips the y/N. Fake backend and a real-shaped `cmux tree`; no real cmux call."""
import io, os, sys, tempfile, unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (clean NIGHTLANE_* environment)
from _fsutil import _wj  # noqa: E402
from nightlane import tabs  # noqa: E402
import test_tabs_roles as w89  # noqa: E402  (module alias: its tests are not collected twice)

REAL_BUSY = tabs.busy  # the real reader, before setUp patches it

SECRET = 'acme-payroll secret roadmap'
# workspace:10 — opened by `nightlane run` for an older lane; its lane tab came back with a new surface id after a
# cmux restart (no state for it), plus two finished lanes that both live there.
TREE = {'windows': [{'workspaces': w89.TREE['windows'][0]['workspaces'] + [
    w89.ws('workspace:10', 'UUID-OLD', 'old lanes',
           w89.surf('S-OLDA', 'fix-a · 3/3', 'ttys010'),
           w89.surf('S-OLDB', 'fix-b · 5/5', 'ttys011')),
    w89.ws('workspace:12', 'UUID-RECOV', 'fix-gone', w89.surf('S-NEW12', 'zsh', 'ttys012')),
    w89.ws('workspace:13', 'UUID-Q', 'fix-q', w89.surf('S-Q13', 'fix-q', 'ttys013')),
    w89.ws('workspace:14', 'UUID-TYPED', 'fix-t', w89.surf('S-T14', 'fix-t', 'ttys014')),
    w89.ws('workspace:15', 'UUID-BUSY', 'fix-busy', w89.surf('S-B15', 'fix-busy', 'ttys015')),
    w89.ws('workspace:16', 'UUID-OWNER', SECRET, w89.surf('S-O16', SECRET, 'ttys016')),
]}]}


def lane(goal, ws, **kw):
    return dict({'status': 'finished', 'goal': f'/r/NIGHTLANE-{goal}.md', 'workspace': ws, 'backend': 'cmux',
                 'launcher': 'run', 'finished_at': '2026-12-01T05:00:00'}, **kw)


LANES = dict(w89.LANES, **{
    'S-OLDA': lane('fix-a', 'UUID-OLD'),
    'S-OLDB': lane('fix-b', 'UUID-OLD'),
    'S-GONE12': lane('fix-gone', 'UUID-RECOV'),            # its old surface is gone; the workspace is still nightlane's
    'S-Q13': lane('fix-q', 'UUID-Q', questions=[{'id': 'q1', 'question': 'Which colour?'}]),
    'S-T14': lane('fix-t', 'UUID-TYPED', human_at=1796000000),
    'S-B15': lane('fix-busy', 'UUID-BUSY'),
    'S-OWN': lane('fix-own', 'UUID-OWNER', launcher=None),  # `nightlane start` in an owner chat: not nightlane's tab
})


class FakeBackend:
    calls = []

    def __init__(self, *a, **kw):
        pass

    def close_tab(self, target, workspace=None):
        FakeBackend.calls.append(('close_tab', target, workspace))
        return True

    def ok(self, *args):
        FakeBackend.calls.append(('ok',) + args)
        return True

    def run(self, *args, **kw):
        return mock.Mock(returncode=1, stdout='', stderr='')


class Base(unittest.TestCase):
    def setUp(self):
        self.sd = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.sd, 'supervisor'))
        for s, st in LANES.items():
            _wj(os.path.join(self.sd, s + '.json'), st)
        _wj(os.path.join(self.sd, 'supervisor', 'queue.json'), dict(w89.Q))
        _wj(os.path.join(self.sd, 'supervisor', 'mem.json'),  # every hand-off went out (test_tabs_close_needs_hand_off checks it)
            {s: {'handoff': st.get('finished_at')} for s, st in LANES.items()})
        FakeBackend.calls = []
        patches = [mock.patch.object(tabs, '_tree', lambda b: TREE),
                   mock.patch.object(tabs.cmux_group, 'groups', lambda b: []),
                   mock.patch.object(tabs, 'claude_ttys', lambda: w89.CLAUDE_TTYS | {'ttys010', 'ttys011'}),
                   mock.patch.object(tabs, 'busy', lambda s, st, b=None: s == 'S-B15'),
                   mock.patch('nightlane.backends.cmux.CmuxBackend', FakeBackend),
                   mock.patch.dict(os.environ, {'NIGHTLANE_LANG': 'en'})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def which(self):
        return {r['surface']: r for r in tabs.classify(TREE, tabs.lane_states(self.sd), w89.Q,
                                                       w89.CLAUDE_TTYS, busy=tabs.busy)}

    def run_cli(self, *argv, answer=None):
        out, asked = io.StringIO(), []

        def fake_input(prompt=''):
            asked.append(prompt)
            if answer is None:
                raise AssertionError('asked unexpectedly: ' + prompt)
            return answer
        tty = mock.Mock(isatty=lambda: True)  # s5: with no terminal, close never asks
        with mock.patch('builtins.input', fake_input), mock.patch.object(tabs.sys, 'stdin', tty), \
                redirect_stdout(out):
            code = tabs.cli(['close'] + list(argv), state_dir=self.sd)
        return code, out.getvalue(), asked

    def closed(self):
        return [c[1] for c in FakeBackend.calls if c[0] == 'close_tab'] + [
            c[c.index('--surface') + 1] for c in FakeBackend.calls if c[0] == 'ok' and 'close-surface' in c]


class Offered(Base):
    def test_older_finished_lanes_in_other_nightlane_workspaces_are_offered(self):
        by = self.which()
        for s in ('S-OLDA', 'S-OLDB'):
            self.assertEqual(by[s]['action'], tabs.CAN_CLOSE, s)

    def test_a_nightlane_workspace_without_a_live_lane_is_still_listed_but_its_shell_is_not_closable(self):
        r = self.which()['S-NEW12']
        self.assertEqual(r['role'], tabs.SHELL)
        self.assertEqual(r['action'], '')

    def test_open_question_typed_into_and_busy_tabs_stay(self):
        by = self.which()
        self.assertEqual(by['S-Q13']['action'], tabs.LEAVE_IT)
        self.assertIn('Which colour?', by['S-Q13']['why'])
        self.assertEqual(by['S-T14']['action'], tabs.LEAVE_IT)
        self.assertIn('typed', by['S-T14']['why'])
        self.assertEqual(by['S-B15']['action'], tabs.LEAVE_IT)
        self.assertIn('working', by['S-B15']['why'])

    def test_an_owner_workspace_a_lane_was_started_in_stays_private(self):
        r = self.which()['S-O16']
        self.assertEqual(r['role'], tabs.NOT_NIGHTLANE)
        self.assertEqual(r['title'], '')

    def test_busy_reads_the_tab_readiness(self):
        b = mock.Mock()
        b.readiness.side_effect = lambda s, ws: {'S-1': 'busy', 'S-2': 'input', 'S-3': 'idle'}.get(s)
        self.assertEqual([REAL_BUSY(s, {}, b) for s in ('S-1', 'S-2', 'S-3', 'S-4')],
                         [True, True, False, False])
        self.assertFalse(REAL_BUSY('S-1', {}, object()))  # a backend that cannot tell

    def test_no_busy_reader_means_unknown_not_busy(self):
        by = {r['surface']: r for r in tabs.classify(TREE, tabs.lane_states(self.sd), w89.Q, w89.CLAUDE_TTYS)}
        self.assertEqual(by['S-B15']['action'], tabs.CAN_CLOSE)


class Closing(Base):
    def test_yes_skips_the_question_and_closes_every_offered_tab(self):
        code, out, asked = self.run_cli('--yes')
        self.assertEqual((code, asked), (0, []))
        self.assertEqual(sorted(self.closed()), ['S-FIN5', 'S-OLDA', 'S-OLDB'])
        for s in ('S-Q13', 'S-T14', 'S-B15', 'S-O16', 'S-NEW12', 'S-MGR1'):
            self.assertNotIn(s, self.closed())
        self.assertNotIn(SECRET, out)

    def test_the_last_tab_of_a_lane_workspace_closes_the_workspace(self):
        self.run_cli('--yes')
        old = [c for c in FakeBackend.calls if 'S-OLDA' in c or 'S-OLDB' in c]
        self.assertEqual(old[0][0], 'ok')                       # the first goes alone
        self.assertEqual(old[-1][0], 'close_tab')               # the last takes its workspace with it
        self.assertEqual(old[-1][2], 'workspace:10')

    def test_a_workspace_with_a_tab_left_keeps_it(self):
        self.run_cli('S-OLDA', '--yes')
        self.assertEqual(FakeBackend.calls, [('ok', 'close-surface', '--surface', 'S-OLDA', '--force')])

    def test_without_yes_it_still_asks_once(self):
        code, out, asked = self.run_cli(answer='n')
        self.assertEqual(len(asked), 1)
        self.assertEqual(self.closed(), [])

    def test_a_kept_tab_named_is_refused(self):
        code, out, _ = self.run_cli('S-Q13', '--yes')
        self.assertEqual(code, 1)
        self.assertEqual(self.closed(), [])

    def test_yes_in_the_parser_help(self):
        self.assertIn('--yes', tabs.parser().format_help())


if __name__ == '__main__':
    unittest.main()
