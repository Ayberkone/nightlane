"""One manager per project. A lane started from a second tab of the same project names the
current manager and, at a terminal, asks once (y/N) whether this tab takes over; `nightlane supervisor manager`
asks before replacing a live manager and always says what changed. On a take-over the old manager's workspace
drops `<project> ★ talk here` and the new one gets it."""
import io, json, os, subprocess, sys, tempfile, unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401
from nightlane import backends, i18n, run, supervisor  # noqa: E402
from nightlane.backends import cmux_group, cmux_home  # noqa: E402

A, B = '/work/alpha', '/work/beta'


def proj(p):
    for top in (A, B):
        if p == top or p.startswith(top + '/'):
            return top
    return p


class Tab:
    name = 'cmux'

    def __init__(self, exists=True):
        self.exists = exists

    def tab_exists(self, s):
        return self.exists


class Sandbox(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        sup = os.path.join(self.tmp, 'supervisor')
        os.makedirs(sup)
        self.queue = os.path.join(sup, 'queue.json')
        for k, v in (('SUP_DIR', sup), ('QUEUE', self.queue), ('LOG', os.path.join(sup, 'log'))):
            p = mock.patch.object(supervisor, k, v)
            p.start()
            self.addCleanup(p.stop)
        self.exists = True
        for p in (mock.patch.object(run, 'inside', return_value='cmux'),
                  mock.patch.object(backends, 'target_id', side_effect=lambda here, env=None: 'HERE'),
                  mock.patch.object(backends, 'detect', return_value='cmux'),
                  mock.patch.object(supervisor, 'bk', side_effect=lambda s=None: Tab(self.exists)),
                  mock.patch.object(cmux_group, 'project_of', side_effect=proj),
                  mock.patch('os.getcwd', return_value=A + '/sub'),
                  mock.patch.object(i18n, 'lang', return_value='en', create=True)):
            p.start()
            self.addCleanup(p.stop)
        self.handed = []
        p = mock.patch.object(supervisor, 'hand_over', side_effect=lambda old: self.handed.append(old))
        p.start()
        self.addCleanup(p.stop)

    def mgr(self, tab='OLD', project=A):
        with open(self.queue, 'w') as f:
            json.dump({'manager_surface': tab, 'handoff': project + '/docs/PLAN.md'}, f)

    def q(self):
        with open(self.queue) as f:
            return json.load(f)


class StartFromSecondTab(Sandbox):
    def adopt(self, ask=None, dry=False):
        return supervisor.adopt_manager(env={'CMUX_SURFACE_ID': 'HERE'}, dry=dry, ask=ask)

    def test_same_project_without_a_terminal_names_the_manager_and_how_to_take_over(self):
        self.mgr()
        out = self.adopt()
        self.assertIn('The manager of alpha is tab OLD', out)
        self.assertIn('nightlane supervisor manager HERE', out)
        self.assertEqual(self.q()['manager_surface'], 'OLD')
        self.assertNotIn('takeover_asked', self.q())

    def test_another_projects_manager_is_left_alone_silently(self):
        self.mgr(project=B)
        self.assertIsNone(self.adopt(ask=mock.Mock(return_value=True)))
        self.assertEqual(self.q()['manager_surface'], 'OLD')

    def test_a_manager_with_no_known_project_is_left_alone_silently(self):
        with open(self.queue, 'w') as f:
            json.dump({'manager_surface': 'OLD'}, f)
        self.assertIsNone(self.adopt(ask=mock.Mock(return_value=True)))

    def test_yes_makes_this_tab_the_manager_and_hands_the_name_over(self):
        self.mgr()
        ask = mock.Mock(return_value=True)
        out = self.adopt(ask=ask)
        ask.assert_called_once()
        self.assertIn('Make this tab the manager instead? [y/N]', ask.call_args[0][0])
        self.assertIn('This tab is now the manager instead of tab OLD', out)
        self.assertIn(A + '/docs/PLAN.md', out)  # the project's own handoff file is kept
        self.assertEqual(self.q()['manager_surface'], 'HERE')
        self.assertEqual(self.q()['handoff'], A + '/docs/PLAN.md')
        self.assertEqual(self.handed, ['OLD'])

    def test_no_keeps_the_manager_and_is_asked_only_once(self):
        self.mgr()
        ask = mock.Mock(return_value=False)
        self.assertEqual(self.adopt(ask=ask), 'Kept tab OLD as the manager.')
        self.assertEqual(self.q()['manager_surface'], 'OLD')
        out = self.adopt(ask=ask)
        self.assertEqual(ask.call_count, 1)
        self.assertEqual(out, 'The manager of alpha is tab OLD (`nightlane go`).')
        self.assertEqual(self.handed, [])

    def test_a_new_manager_is_asked_about_again(self):
        self.mgr()
        ask = mock.Mock(return_value=False)
        self.adopt(ask=ask)
        self.mgr(tab='NEWER')
        self.adopt(ask=ask)
        self.assertEqual(ask.call_count, 2)

    def test_dry_run_names_the_manager_and_asks_nothing(self):
        self.mgr()
        ask = mock.Mock(return_value=True)
        self.assertIn('The manager of alpha is tab OLD', self.adopt(ask=ask, dry=True))
        ask.assert_not_called()
        self.assertEqual(self.q()['manager_surface'], 'OLD')

    def test_a_gone_manager_is_still_replaced_without_asking(self):
        self.mgr()
        self.exists = False
        ask = mock.Mock(return_value=False)
        self.assertIn('This tab is now the manager', self.adopt(ask=ask))
        ask.assert_not_called()
        self.assertEqual(self.q()['manager_surface'], 'HERE')

    def test_run_passes_no_question_when_not_at_a_terminal(self):
        with mock.patch.object(supervisor, 'can_ask', return_value=False), \
                mock.patch.object(supervisor, 'adopt_manager', return_value=None) as m:
            run.adopt_manager(io.StringIO(), 'LANE')
        self.assertIsNone(m.call_args[1]['ask'])
        with mock.patch.object(supervisor, 'can_ask', return_value=True), \
                mock.patch.object(supervisor, 'adopt_manager', return_value=None) as m:
            run.adopt_manager(io.StringIO(), 'LANE')
        self.assertIs(m.call_args[1]['ask'], supervisor.ask_yes)


class SupervisorManagerCommand(Sandbox):
    def cli(self, args, ask=None):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = supervisor.set_manager_cli(args, ask=ask)
        return rc, out.getvalue().strip()

    def test_no_keeps_the_live_manager(self):
        self.mgr()
        rc, out = self.cli(['NEW'], ask=mock.Mock(return_value=False))
        self.assertEqual((rc, out), (1, 'Kept tab OLD as the manager.'))
        self.assertEqual(self.q()['manager_surface'], 'OLD')

    def test_yes_replaces_it_and_says_so(self):
        self.mgr()
        rc, out = self.cli(['NEW'], ask=mock.Mock(return_value=True))
        self.assertEqual((rc, out), (0, 'Tab NEW is now the manager instead of tab OLD.'))
        self.assertEqual(self.q()['manager_surface'], 'NEW')
        self.assertEqual(self.handed, ['OLD'])

    def test_yes_flag_skips_the_question(self):
        self.mgr()
        ask = mock.Mock(return_value=False)
        rc, out = self.cli(['NEW', '--yes', '/x/h.md'], ask=ask)
        ask.assert_not_called()
        self.assertEqual(rc, 0)
        self.assertEqual((self.q()['manager_surface'], self.q()['handoff']), ('NEW', '/x/h.md'))

    def test_without_a_terminal_it_replaces_and_says_so(self):
        self.mgr()
        rc, out = self.cli(['NEW'])
        self.assertEqual((rc, out), (0, 'Tab NEW is now the manager instead of tab OLD.'))

    def test_no_previous_or_same_or_gone_manager_asks_nothing_and_prints_nothing(self):
        ask = mock.Mock(return_value=False)
        self.assertEqual(self.cli(['NEW'], ask=ask), (0, ''))
        self.assertEqual(self.cli(['NEW'], ask=ask), (0, ''))
        self.mgr()
        self.exists = False
        self.assertEqual(self.cli(['NEW'], ask=ask), (0, ''))
        ask.assert_not_called()

    def test_no_tab_prints_the_usage(self):
        rc, out = self.cli([])
        self.assertEqual(rc, 2)
        self.assertIn('usage: nightlane supervisor manager <tab>', out)


class CanAsk(unittest.TestCase):
    def test_only_a_terminal_and_never_a_lane(self):
        tty = mock.Mock(isatty=mock.Mock(return_value=True))
        with mock.patch.object(sys, 'stdin', tty), mock.patch.object(sys, 'stdout', tty):
            self.assertTrue(supervisor.can_ask({}))
            self.assertFalse(supervisor.can_ask({'NIGHTLANE_LANE': 'x'}))
        self.assertFalse(supervisor.can_ask({}))  # the test runner's captured output is no terminal

    def test_answers(self):
        for a, want in (('y', True), ('Yes', True), ('e', True), ('', False), ('n', False)):
            with mock.patch('builtins.input', return_value=a):
                self.assertIs(supervisor.ask_yes('?'), want)
        with mock.patch('builtins.input', side_effect=EOFError), redirect_stdout(io.StringIO()):
            self.assertFalse(supervisor.ask_yes('?'))


def ws(ref, title, surface, desc='', tab='★ manager'):
    return {'id': 'UUID-' + ref, 'ref': ref, 'title': title, 'description': desc,
            'panes': [{'id': 'UUID-P' + ref, 'ref': 'pane:' + ref.split(':')[1],
                       'surfaces': [{'id': 'UUID-' + surface, 'ref': surface, 'title': tab}]}]}


class Fake:
    name = 'cmux'

    def __init__(self, tree):
        self.tree, self.calls = tree, []

    def run(self, *a, timeout=None):
        a = list(a)
        self.calls.append(a)
        out = json.dumps(self.tree) if a[0] == 'tree' else 'OK'
        return subprocess.CompletedProcess(a, 0, out, '')

    def changes(self):
        return [c for c in self.calls if c[0] != 'tree']


class HandOverNames(unittest.TestCase):
    Q = {'manager_surface': 'surface:2', 'handoff': A + '/docs/PLAN.md'}

    def setUp(self):
        for p in (mock.patch.object(cmux_group, 'project_of', side_effect=proj),
                  mock.patch.object(cmux_group, 'enabled', return_value=False),
                  mock.patch.object(cmux_home, 'enabled', return_value=True)):
            p.start()
            self.addCleanup(p.stop)

    def tree(self, *w):
        return {'windows': [{'ref': 'window:1', 'workspaces': list(w)}]}

    def test_the_old_workspace_gives_the_name_back_and_the_new_one_gets_it(self):
        b = Fake(self.tree(ws('workspace:1', 'alpha ★ talk here', 'surface:1', '1 lanes running'),
                           ws('workspace:2', 'zsh', 'surface:2', tab='zsh')))
        done = cmux_home.hand_over(b, self.Q, 'surface:1', 0, 0)
        self.assertEqual(done, ['old-name', 'old-description', 'old-tab', 'name', 'tab', 'description'])
        self.assertIn(['tab-action', '--action', 'clear-name', '--workspace', 'workspace:1', '--tab', 'surface:1'],
                      b.changes())
        self.assertIn(['rename-tab', '--workspace', 'workspace:2', '--surface', 'surface:2', '--', '★ manager'],
                      b.changes())
        self.assertIn(['workspace-action', '--action', 'clear-name', '--workspace', 'workspace:1'], b.changes())
        self.assertIn(['workspace-action', '--action', 'rename', '--workspace', 'workspace:2', '--title',
                       'alpha ★ talk here'], b.changes())

    def test_same_workspace_keeps_its_name(self):
        w = ws('workspace:1', 'alpha ★ talk here', 'surface:1', 'all quiet')
        w['panes'][0]['surfaces'].append({'id': 'UUID-surface:2', 'ref': 'surface:2', 'title': 'chat'})
        b = Fake(self.tree(w))  # the workspace name stays; only the ★ manager tab title moves to the new tab
        self.assertEqual(cmux_home.hand_over(b, self.Q, 'surface:1', 0, 0), ['old-tab', 'tab'])
        self.assertFalse([c for c in b.changes() if c[0] == 'workspace-action'])

    def test_an_old_workspace_with_the_owners_own_name_is_not_touched(self):
        b = Fake(self.tree(ws('workspace:1', 'my notes', 'surface:1', 'mine', tab='my tab'),
                           ws('workspace:2', 'alpha ★ talk here', 'surface:2', 'all quiet')))
        self.assertEqual(cmux_home.hand_over(b, self.Q, 'surface:1', 0, 0), [])
        self.assertEqual(b.changes(), [])

    def test_off_does_nothing(self):
        b = Fake(self.tree())
        with mock.patch.object(cmux_home, 'enabled', return_value=False):
            self.assertEqual(cmux_home.hand_over(b, self.Q, 'surface:1', 0, 0), [])
        self.assertEqual(b.calls, [])


class Strings(unittest.TestCase):
    def test_every_new_string_has_a_turkish_twin(self):
        keys = ('sup.manager_is', 'sup.manager_is_short', 'sup.take_over_q', 'sup.replace_q', 'sup.kept_manager',
                'sup.took_over', 'sup.replaced', 'sup.manager_usage')
        for k in keys:
            self.assertIn(k, i18n.STRINGS['en'])
            self.assertIn(k, i18n.STRINGS['tr'])


if __name__ == '__main__':
    unittest.main()
