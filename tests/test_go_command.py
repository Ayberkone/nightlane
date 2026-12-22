"""`nightlane go [project]` brings the manager tab of this (or the named) project to the
front from any shell; the start's last line and every notification say "talk here: `nightlane go`"; with no manager
it says how to make one."""
import io, json, os, subprocess, sys, tempfile, unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401
from nightlane import cli, core, i18n  # noqa: E402
from nightlane.backends import cmux_group, cmux_home, cmux_tile  # noqa: E402

FARMA, NL = '/work/shopapp', '/work/nightlane'
FOCUS = ('focus-window', 'select-workspace', 'focus-panel')


def ws(ref, title, *surfaces):
    return {'id': 'UUID-' + ref, 'ref': ref, 'title': title,
            'panes': [{'id': 'UUID-P' + ref, 'ref': 'pane:' + ref.split(':')[1],
                       'surfaces': [{'id': 'UUID-' + s, 'ref': s, 'title': 'chat'} for s in surfaces]}]}


TREE = {'windows': [{'ref': 'window:1', 'workspaces': [ws('workspace:1', 'shopapp ★ talk here', 'surface:1'),
                                                       ws('workspace:2', 'my shell', 'surface:2')]},
                    {'ref': 'window:2', 'workspaces': [ws('workspace:3', 'nightlane ★ talk here', 'surface:3')]}]}


class Fake:
    name = 'cmux'

    def __init__(self, tree=TREE, refuse=(), down=False):
        self.tree, self.refuse, self.down, self.calls = tree, refuse, down, []

    def run(self, *a, timeout=None):
        a = list(a)
        self.calls.append(a)
        if self.down:
            return subprocess.CompletedProcess(a, 1, '', 'Error: socket not found')
        if a[0] == 'tree':
            return subprocess.CompletedProcess(a, 0, json.dumps(self.tree), '')
        if a[0] in self.refuse:
            return subprocess.CompletedProcess(a, 1, '', 'Error: refused')
        return subprocess.CompletedProcess(a, 0, 'OK', '')

    def focus(self):
        return [c for c in self.calls if c[0] in FOCUS]

    def changes(self):
        return [c for c in self.calls if c[0] not in FOCUS + ('tree',)]


def go(argv, mgrs, b, cwd=FARMA):
    out = io.StringIO()
    with mock.patch.object(cmux_tile, 'managers', return_value=mgrs), \
            mock.patch.object(cmux_group, 'project_of', side_effect=lambda p: p), redirect_stdout(out):
        rc = cmux_home.go(argv, b=b, cwd=cwd)
    return rc, out.getvalue()


MGRS = [('surface:1', FARMA), ('surface:3', NL)]


class Go(unittest.TestCase):
    def test_focuses_this_projects_manager(self):
        b = Fake()
        rc, out = go([], MGRS, b)
        self.assertEqual(rc, 0)
        self.assertEqual(b.focus(), [['focus-window', '--window', 'window:1'],
                                     ['select-workspace', '--workspace', 'workspace:1', '--window', 'window:1'],
                                     ['focus-panel', '--panel', 'surface:1', '--workspace', 'workspace:1',
                                      '--window', 'window:1']])
        self.assertIn('talk here: shopapp ★ talk here (surface:1)', out)
        self.assertEqual(b.changes(), [])  # nothing renamed, moved or closed

    def test_named_project_from_another_repo(self):
        b = Fake()
        rc, out = go(['nightlane'], MGRS, b, cwd='/somewhere/else')
        self.assertEqual(rc, 0)
        self.assertIn(['focus-panel', '--panel', 'surface:3', '--workspace', 'workspace:3', '--window', 'window:2'],
                      b.focus())

    def test_named_by_path(self):
        b = Fake()
        rc, _ = go([NL], MGRS, b, cwd='/tmp')
        self.assertEqual(rc, 0)
        self.assertEqual(b.focus()[-1][2], 'surface:3')

    def test_no_manager_says_how_to_make_one(self):
        b = Fake()
        rc, out = go([], [('surface:3', NL)], b)
        self.assertEqual(rc, 1)
        self.assertIn('No manager tab for shopapp.', out)
        self.assertIn('nightlane supervisor manager', out)
        self.assertIn('Projects with a manager tab: nightlane (nightlane go <project>)', out)
        self.assertEqual(b.calls, [])  # cmux not even read

    def test_no_manager_anywhere(self):
        rc, out = go([], [], Fake())
        self.assertEqual(rc, 1)
        self.assertNotIn('Projects with a manager tab', out)

    def test_unknown_project_name(self):
        rc, out = go(['nosuch'], MGRS, Fake(), cwd='/tmp')
        self.assertEqual(rc, 1)
        self.assertIn('No manager tab for nosuch.', out)

    def test_cmux_unreachable(self):
        rc, out = go([], MGRS, Fake(down=True))
        self.assertEqual(rc, 1)
        self.assertIn('cmux is not reachable', out)

    def test_manager_tab_closed(self):
        tree = {'windows': [{'ref': 'window:1', 'workspaces': [ws('workspace:2', 'my shell', 'surface:2')]}]}
        b = Fake(tree=tree)
        rc, out = go([], MGRS, b)
        self.assertEqual(rc, 1)
        self.assertIn('is not open any more', out)
        self.assertEqual(b.focus(), [])

    def test_refused(self):
        rc, out = go([], MGRS, Fake(refuse=('select-workspace',)))
        self.assertEqual(rc, 1)
        self.assertIn('cmux refused', out)

    def test_help(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(['go', '--help']), 0)
        self.assertIn('usage: nightlane go [project]', out.getvalue())

    def test_cli_dispatches_and_lists_go(self):
        with mock.patch.object(cmux_home, 'go', return_value=0) as g:
            self.assertEqual(cli.main(['go', 'shopapp']), 0)
        g.assert_called_once_with(['shopapp'])
        self.assertIn('go [project]', cli.USAGE)
        self.assertIn('go', cli.PUBLIC)

    def test_tr_strings(self):
        for k in ('go.usage', 'go.none', 'go.others', 'go.no_cmux', 'go.refused', 'go.gone', 'go.done', 'go.hint'):
            self.assertIn(k, i18n.STRINGS['tr'])


class Hint(unittest.TestCase):
    def test_every_notification_says_talk_here(self):
        sent = []
        fake = mock.Mock(send=lambda text, lane=None: sent.append(text))
        with mock.patch.object(core, 'notifier', fake):
            core.notify('lane finished')
            core.notify('already says nightlane go')
        self.assertEqual(sent[0], 'lane finished\ntalk here: `nightlane go`')
        self.assertEqual(sent[1], 'already says nightlane go')

    def test_start_last_line(self):
        tmp = tempfile.mkdtemp()
        goal = os.path.join(tmp, 'NIGHTLANE-demo.md')
        with open(goal, 'w') as f:
            f.write('# goal\n- [ ] U1 a\n')
        out = io.StringIO()
        from nightlane import supervisor
        with mock.patch.object(core, 'STATE_DIR', tmp), mock.patch.object(supervisor, 'ensure'), \
                mock.patch.dict(os.environ, {'NIGHTLANE_LANE': 'tab-u7', 'NIGHTLANE_NO_CAFFEINATE': '1',
                                             'HOME': tmp}), redirect_stdout(out):
            rc = core.cli(['start', goal, '--for', '1h', '--no-baseline'])
        self.assertEqual(rc, 0, out.getvalue())
        self.assertEqual(out.getvalue().rstrip('\n').splitlines()[-1], 'talk here: `nightlane go`')

if __name__ == '__main__':
    unittest.main()
