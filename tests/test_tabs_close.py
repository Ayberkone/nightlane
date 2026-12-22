"""`nightlane tabs close` — the owner chooses what closes (fake backend, no real cmux call)."""
import io, json, os, sys, tempfile, unittest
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

TREE = {'windows': [{'workspaces': w89.TREE['windows'][0]['workspaces'] + [
    w89.ws('workspace:7', 'UUID-FIN7', 'api', w89.surf('S-FIN7', 'api', 'ttys007')),
    w89.ws('workspace:8', 'UUID-RUN8', 'perf',
           w89.surf('S-RUN8', 'perf', 'ttys008'),
           w89.surf('S-FIN9', 'perf-old', 'ttys009')),   # a finished lane sharing a running lane's workspace
]}]}
LANES = dict(w89.LANES, **{
    'S-FIN7': {'status': 'finished', 'goal': '/r/NIGHTLANE-api.md', 'workspace': 'UUID-FIN7', 'backend': 'cmux'},
    'S-RUN8': {'status': 'running', 'goal': '/r/NIGHTLANE-perf.md', 'workspace': 'UUID-RUN8', 'backend': 'cmux'},
    'S-FIN9': {'status': 'stopped', 'goal': '/r/NIGHTLANE-perf-old.md', 'workspace': 'UUID-RUN8',
               'backend': 'cmux'},
})
CAN = ['S-FIN5', 'S-FIN7', 'S-FIN9']


class FakeBackend:
    """Records every close; any other cmux call is a harmless failure."""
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


class Close(unittest.TestCase):
    def setUp(self):
        self.sd = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.sd, 'supervisor'))
        for s, st in LANES.items():
            _wj(os.path.join(self.sd, s + '.json'), st)
        _wj(os.path.join(self.sd, 'supervisor', 'queue.json'), dict(w89.Q))
        FakeBackend.calls = []
        patches = [mock.patch.object(tabs, '_tree', lambda b: TREE),
                   mock.patch.object(tabs.cmux_group, 'groups', lambda b: []),
                   mock.patch.object(tabs, 'claude_ttys', lambda: w89.CLAUDE_TTYS),
                   mock.patch('nightlane.backends.cmux.CmuxBackend', FakeBackend),
                   mock.patch.dict(os.environ, {'NIGHTLANE_LANG': 'en'})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def run_cli(self, *argv, answer=None, tty=True):
        out = io.StringIO()
        asked = []

        def fake_input(prompt=''):
            asked.append(prompt)
            if answer is None:
                raise AssertionError('asked unexpectedly: ' + prompt)
            return answer
        stdin = mock.Mock(isatty=lambda: tty)
        with mock.patch('builtins.input', fake_input), mock.patch.object(tabs.sys, 'stdin', stdin), \
                redirect_stdout(out):
            code = tabs.cli(['close'] + list(argv), state_dir=self.sd)
        return code, out.getvalue(), asked

    def closed(self):
        return [c[1] for c in FakeBackend.calls if c[0] == 'close_tab'] + [
            c[c.index('--surface') + 1] for c in FakeBackend.calls if c[0] == 'ok' and 'close-surface' in c]

    def test_lists_the_can_close_rows_with_reasons_and_asks_once(self):
        code, out, asked = self.run_cli(answer='n')
        self.assertEqual(code, 0)
        self.assertEqual(asked, ['Close these 3 tabs? [y/N] '])
        for title in ('docs', 'api', 'perf-old'):
            self.assertIn(title, out)
        self.assertIn('lane NIGHTLANE-docs.md is finished', out)
        self.assertNotIn('acme', out)
        self.assertEqual(FakeBackend.calls, [])

    def test_no_or_empty_closes_nothing(self):
        for ans in ('n', '', 'N', 'no', 'maybe'):
            FakeBackend.calls = []
            self.run_cli(answer=ans)
            self.assertEqual(FakeBackend.calls, [], ans)

    def test_yes_closes_exactly_the_can_close_rows(self):
        code, out, asked = self.run_cli(answer='y')
        self.assertEqual(code, 0)
        self.assertEqual(sorted(self.closed()), CAN)
        self.assertEqual(len(FakeBackend.calls), 3)

    def test_a_shared_workspace_closes_only_the_tab(self):
        self.run_cli(answer='y')
        # S-FIN9 shares the running lane's workspace: its workspace is never closed
        for c in FakeBackend.calls:
            self.assertNotIn('workspace:8', c)
            self.assertNotIn('UUID-RUN8', c)
            self.assertFalse(c[0] == 'ok' and 'workspace' in c[1:2], c)
        self.assertIn(('close_tab', 'S-FIN5', 'workspace:5'), FakeBackend.calls)

    def test_no_terminal_never_waits_and_closes_nothing(self):
        # s5: a scripted call hung on the y/N prompt; with no tty it lists, points at --yes and returns
        code, out, asked = self.run_cli(tty=False)
        self.assertEqual((code, asked, FakeBackend.calls), (0, [], []))
        self.assertIn('nightlane tabs close --yes', out)
        code, out, asked = self.run_cli('--yes', tty=False)
        self.assertEqual(sorted(self.closed()), CAN)

    def test_nothing_to_close_does_not_ask(self):
        for s in CAN:
            os.remove(os.path.join(self.sd, s + '.json'))
        code, out, asked = self.run_cli()
        self.assertEqual((code, asked, FakeBackend.calls), (0, [], []))
        self.assertIn('nothing', out.lower())

    def test_a_named_row_closes_only_that_row(self):
        for name in ('api', 'S-FIN7', 'surface:7', '2'):
            FakeBackend.calls = []
            code, out, asked = self.run_cli(name)
            self.assertEqual(code, 0, name)
            self.assertEqual(asked, [], name)  # naming is the owner's choice: no extra question
            self.assertEqual(self.closed(), ['S-FIN7'], name)

    def test_naming_a_tab_that_is_not_can_close_is_refused(self):
        for name in ('batch manager', 'S-MGR1', 'fix-login', 'S-RUN4', 'zsh', '✳ quick question', 'surface:6',
                     'S-OTH6', 'no-such-tab', '9'):
            FakeBackend.calls = []
            code, out, asked = self.run_cli(name)
            self.assertEqual(code, 1, name)
            self.assertEqual(FakeBackend.calls, [], name)
            self.assertIn('not closing', out.lower(), name)
            self.assertNotIn('acme', out)

    def test_a_lane_tab_is_named_by_its_lane_even_when_its_title_says_more(self):
        # 16 Dec: `tabs close manager-stopfail` was refused while the row's title read "manager-stopfail · 9/9 done"
        tree = json.loads(json.dumps(TREE))
        for w in tree['windows'][0]['workspaces']:
            for x in w.get('surfaces') or w.get('panes', [{}])[0].get('surfaces', []):
                if x.get('id') == 'S-FIN7':
                    x['title'] = 'api · 9/9 done'
        with mock.patch.object(tabs, '_tree', lambda b: tree):
            for name in ('api', 'NIGHTLANE-api.md', 'api · 9/9 done'):
                FakeBackend.calls = []
                code, out, asked = self.run_cli(name)
                self.assertEqual((code, self.closed()), (0, ['S-FIN7']), (name, out))

    def test_a_lane_name_two_can_close_tabs_share_is_refused(self):
        rows = [{'surface': s, 'surface_ref': None, 'title': f'api · {k}', 'lane': 'api', 'action': tabs.CAN_CLOSE,
                 'role': tabs.LANE_FINISHED} for k, s in ((1, 'S-A'), (2, 'S-B'))]
        picked, refused = tabs._pick(rows, ['api'])
        self.assertEqual((picked, refused), ([], ['api']))
        self.assertIn('2 "can close" tabs go by that name', tabs._refusal(rows, 'api'))

    def test_one_refused_name_closes_nothing(self):
        code, out, asked = self.run_cli('api', 'batch manager')
        self.assertEqual(code, 1)
        self.assertEqual(FakeBackend.calls, [])

    def test_plain_tabs_never_closes(self):
        out = io.StringIO()
        with mock.patch('builtins.input', side_effect=AssertionError), redirect_stdout(out):
            self.assertEqual(tabs.cli([], state_dir=self.sd), 0)
        self.assertEqual(FakeBackend.calls, [])


if __name__ == '__main__':
    unittest.main()
