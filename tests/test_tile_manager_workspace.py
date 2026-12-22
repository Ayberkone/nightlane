"""The manager workspace is named `<project> ★ talk here`, is first in its pinned group
`<project> ★`, and its description is live (`2 lanes running · 1 question for you` / `all quiet`); put back when it
drifts. Only the manager's workspace and group are touched."""
import json, os, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401
from nightlane import i18n, supervisor  # noqa: E402
from nightlane.backends import cmux_group, cmux_home  # noqa: E402

PROJ = '/work/shopapp'
MUTATE = ('workspace-action', 'workspace-group')


def ws(ref, title, desc, *surfaces):
    return {'id': 'UUID-' + ref, 'ref': ref, 'title': title, 'description': desc,
            'panes': [{'id': 'UUID-P' + ref, 'ref': 'pane:' + ref.split(':')[1],
                       'surfaces': [{'id': 'UUID-' + s, 'ref': s, 'title': '★ manager'} for s in surfaces]}]}


class Fake:
    name = 'cmux'

    def __init__(self, workspaces, groups=None, refuse=()):
        self.tree = {'windows': [{'ref': 'window:1', 'workspaces': workspaces}]}
        self.groups, self.refuse, self.calls = groups, refuse, []

    def run(self, *a, timeout=None):
        a = list(a)
        self.calls.append(a)
        done = lambda out='OK': subprocess.CompletedProcess(a, 0, out, '')  # noqa: E731
        if a[0] == 'tree':
            return done(json.dumps(self.tree))
        if a[:2] == ['workspace-group', 'list']:
            if self.groups is None:
                return subprocess.CompletedProcess(a, 1, '', 'Error: unknown command')
            return done(json.dumps({'groups': self.groups}))
        if a[0] in self.refuse or a[:2] in [list(x) for x in self.refuse if isinstance(x, tuple)]:
            return subprocess.CompletedProcess(a, 1, '', 'Error: refused')
        if a[:2] == ['workspace-group', 'create']:
            return done('OK workspace_group:9')
        return done()

    def changes(self):
        return [c for c in self.calls if c[0] in MUTATE and c[:2] != ['workspace-group', 'list']]


def group(ref, name, anchor, members, pinned=True):
    return {'ref': ref, 'name': name, 'anchor_workspace_ref': anchor, 'member_workspace_refs': members,
            'is_pinned': pinned}


Q = {'manager_surface': 'surface:1', 'handoff': PROJ + '/.claude/handoff.md'}
GOOD = [ws('workspace:1', 'shopapp ★ talk here', 'all quiet', 'surface:1'),
        ws('workspace:2', 'my shell', None, 'surface:2')]
LANE2 = [('surface:2', {'repo': PROJ + '-wt'})]  # workspace:2 holds a shopapp lane → a sure group
GOOD_G = [group('workspace_group:1', 'shopapp ★', 'workspace:1', ['workspace:1', 'workspace:2'])]


class Base(unittest.TestCase):
    def setUp(self):
        self.lang = mock.patch.object(i18n, 'lang', return_value='en')
        self.proj = mock.patch.object(cmux_group, 'project_of', side_effect=lambda p: PROJ
                                      if p.startswith(PROJ) else p)
        self.env = mock.patch.dict(os.environ, {'NIGHTLANE_CMUX_HOME': 'auto'})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.lang.start()
        self.proj.start()
        self.addCleanup(self.lang.stop)
        self.addCleanup(self.proj.stop)


class Words(Base):
    def test_names(self):
        self.assertEqual(cmux_home.home_name(PROJ), 'shopapp ★ talk here')
        self.assertEqual(cmux_home.tab_title(), '★ manager')
        self.assertEqual(cmux_home.group_name(PROJ), 'shopapp ★')

    def test_description(self):
        self.assertEqual(cmux_home.describe(0, 0), 'all quiet')
        self.assertEqual(cmux_home.describe(2, 1), '2 lanes running · 1 question for you')
        self.assertEqual(cmux_home.describe(1, 0), '1 lane running')
        self.assertEqual(cmux_home.describe(0, 3), '3 questions for you')

    def test_turkish_in_step(self):
        for k in ('home.name', 'home.tab', 'home.running', 'home.questions', 'home.quiet'):
            self.assertIn(k, i18n.STRINGS['tr'])
            self.assertNotEqual(i18n.STRINGS['tr'][k], i18n.STRINGS['en'][k])


class KeepHome(Base):
    def test_in_place_reads_only(self):
        b = Fake(json.loads(json.dumps(GOOD)), json.loads(json.dumps(GOOD_G)))
        self.assertEqual(cmux_home.keep_home(b, Q, 0, 0), [])
        self.assertEqual(b.changes(), [])

    def test_claude_retitled_workspace_is_put_back(self):
        w = json.loads(json.dumps(GOOD))
        w[0]['title'] = 'Nightlane on shopapp sessions'
        b = Fake(w, json.loads(json.dumps(GOOD_G)))
        self.assertEqual(cmux_home.keep_home(b, Q, 0, 0), ['name'])
        self.assertEqual(b.changes(), [['workspace-action', '--action', 'rename', '--workspace', 'workspace:1',
                                        '--title', 'shopapp ★ talk here']])

    def test_claude_retitled_manager_tab_is_put_back(self):
        t = [ws('workspace:1', 'shopapp ★ talk here', 'all quiet', 'surface:1'), GOOD[1]]
        t[0]['panes'][0]['surfaces'][0]['title'] = 'Fix the login bug'  # Claude Code titles the tab per chat
        b = Fake(t, GOOD_G)
        self.assertEqual(cmux_home.keep_home(b, Q, 0, 0, lanes=LANE2), ['tab'])
        self.assertIn(['rename-tab', '--workspace', 'workspace:1', '--surface', 'surface:1', '--', '★ manager'],
                      b.calls)

    def test_only_the_manager_tab_is_retitled(self):
        t = [ws('workspace:1', 'shopapp ★ talk here', 'all quiet', 'surface:1', 'surface:3'), GOOD[1]]
        t[0]['panes'][0]['surfaces'][1]['title'] = 'some lane'
        b = Fake(t, GOOD_G)
        cmux_home.keep_home(b, Q, 0, 0, lanes=LANE2)
        self.assertFalse([c for c in b.calls if c[0] == 'rename-tab'])

    def test_live_description(self):
        b = Fake(json.loads(json.dumps(GOOD)), json.loads(json.dumps(GOOD_G)))
        self.assertEqual(cmux_home.keep_home(b, Q, 2, 1), ['description'])
        self.assertEqual(b.changes(), [['workspace-action', '--action', 'set-description', '--workspace',
                                        'workspace:1', '--description', '2 lanes running · 1 question for you']])

    def test_group_first_named_pinned(self):
        g = [group('workspace_group:1', 'shopapp', 'workspace:2', ['workspace:2', 'workspace:1'], pinned=False)]
        b = Fake(json.loads(json.dumps(GOOD)), g)
        self.assertEqual(cmux_home.keep_home(b, Q, 0, 0, lanes=LANE2), ['group-first', 'group-name', 'group-pin'])
        self.assertEqual(b.changes(), [
            ['workspace-group', 'set-anchor', '--group', 'workspace_group:1', '--workspace', 'workspace:1'],
            ['workspace-group', 'rename', 'workspace_group:1', '--name', 'shopapp ★'],
            ['workspace-group', 'pin', 'workspace_group:1']])

    def test_loose_manager_joins_project_group(self):
        g = [group('workspace_group:4', 'shopapp', 'workspace:2', ['workspace:2'])]
        b = Fake(json.loads(json.dumps(GOOD)), g)
        self.assertEqual(cmux_home.keep_home(b, Q, 0, 0, lanes=LANE2), ['group-join', 'group-first', 'group-name'])
        self.assertIn(['workspace-group', 'add', '--group', 'workspace_group:4', '--workspace', 'workspace:1'],
                      b.changes())

    def test_loose_manager_no_group_makes_one(self):
        b = Fake(json.loads(json.dumps(GOOD)), [])
        done = cmux_home.keep_home(b, Q, 0, 0)
        self.assertEqual(done, ['group-new', 'group-name', 'group-pin'])
        create = next(c for c in b.changes() if c[:2] == ['workspace-group', 'create'])
        self.assertEqual(create[create.index('--from') + 1], 'workspace:1')

    def test_other_workspaces_and_groups_never_touched(self):
        w = json.loads(json.dumps(GOOD)) + [ws('workspace:3', 'nightlane manager', 'x', 'surface:3')]
        w[0]['title'] = 'drifted'
        g = json.loads(json.dumps(GOOD_G)) + [group('workspace_group:2', 'nightlane', 'workspace:3',
                                                    ['workspace:3'], pinned=False)]
        b = Fake(w, g)
        cmux_home.keep_home(b, Q, 1, 0)
        flat = [x for c in b.changes() for x in c]
        for other in ('workspace:2', 'workspace:3', 'workspace_group:2'):
            self.assertNotIn(other, flat)

    def test_no_manager_or_not_in_tree(self):
        b = Fake(json.loads(json.dumps(GOOD)), json.loads(json.dumps(GOOD_G)))
        self.assertEqual(cmux_home.keep_home(b, {}, 1, 0), [])
        self.assertEqual(cmux_home.keep_home(b, {'manager_surface': 'surface:1'}, 1, 0), [])  # project unknown
        self.assertEqual(cmux_home.keep_home(b, dict(Q, manager_surface='surface:77'), 1, 0), [])
        self.assertEqual(b.changes(), [])

    def test_old_cmux_without_groups_still_names(self):
        w = json.loads(json.dumps(GOOD))
        w[0]['title'] = 'x'
        b = Fake(w, None)
        self.assertEqual(cmux_home.keep_home(b, Q, 0, 0), ['name'])

    def test_refused_rename_not_reported(self):
        w = json.loads(json.dumps(GOOD))
        w[0]['title'] = 'x'
        b = Fake(w, json.loads(json.dumps(GOOD_G)), refuse=('workspace-action',))
        self.assertEqual(cmux_home.keep_home(b, Q, 0, 0), [])

    def test_group_off(self):
        g = [group('workspace_group:1', 'shopapp', 'workspace:2', ['workspace:2', 'workspace:1'], pinned=False)]
        b = Fake(json.loads(json.dumps(GOOD)), g)
        with mock.patch.dict(os.environ, {'NIGHTLANE_CMUX_GROUP': 'off'}):
            self.assertEqual(cmux_home.keep_home(b, Q, 0, 0), [])

    def test_lane_finds_renamed_group(self):
        b = Fake([], json.loads(json.dumps(GOOD_G)))
        self.assertEqual(cmux_group.pick_group(b, PROJ + '/sub'), 'workspace_group:1')


class Tick(Base):
    def lanes(self, tmp):
        goal = os.path.join(tmp, 'g.md')
        with open(goal, 'w') as f:
            f.write('# g\n')
        return [('surface:5', {'status': 'running', 'repo': PROJ + '-wt', 'goal': goal}),
                ('surface:6', {'status': 'running', 'cwd': PROJ, 'goal': goal}),
                ('surface:7', {'status': 'blocked', 'cwd': PROJ, 'goal': goal}),
                ('surface:8', {'status': 'finished', 'cwd': PROJ, 'goal': goal}),
                ('surface:9', {'status': 'running', 'cwd': '/work/other', 'goal': goal})]

    def test_counts(self):
        supervisor._PROJECTS.clear()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(supervisor, 'goal_facts', side_effect=lambda g: {
                    'owner_questions': [{'id': 'U3', 'question': 'which?'}]}):
            self.assertEqual(supervisor.home_counts(PROJ, self.lanes(tmp)), (2, 3))

    def test_tend_home_writes_live_line(self):
        supervisor._PROJECTS.clear()
        b = Fake(json.loads(json.dumps(GOOD)), json.loads(json.dumps(GOOD_G)))
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(supervisor, 'bk', return_value=b), \
                mock.patch.object(supervisor, 'goal_facts', return_value={'owner_questions': []}), \
                mock.patch.object(supervisor, 'slog') as log:
            self.assertEqual(supervisor.tend_home(Q, self.lanes(tmp)), ['description'])
        self.assertIn('2 lanes running', b.changes()[0][-1])
        log.assert_not_called()  # the live line is not news

    def test_tend_home_logs_put_back(self):
        w = json.loads(json.dumps(GOOD))
        w[0]['title'] = 'drifted'
        b = Fake(w, json.loads(json.dumps(GOOD_G)))
        with mock.patch.object(supervisor, 'bk', return_value=b), mock.patch.object(supervisor, 'slog') as log:
            supervisor.tend_home(Q, [])
        log.assert_called_once()
        self.assertIn('name', log.call_args[0][0])

    def test_off_no_read(self):
        with mock.patch.dict(os.environ, {'NIGHTLANE_CMUX_HOME': 'off'}), mock.patch.object(supervisor, 'bk') as bk:
            self.assertEqual(supervisor.tend_home(Q, []), [])
        bk.assert_not_called()

    def test_no_manager_no_read(self):
        with mock.patch.object(supervisor, 'bk') as bk:
            self.assertEqual(supervisor.tend_home({}, []), [])
        bk.assert_not_called()

    def test_not_cmux_no_read(self):
        b = Fake([], [])
        b.name = 'tmux'
        with mock.patch.object(supervisor, 'bk', return_value=b):
            self.assertEqual(supervisor.tend_home(Q, []), [])
        self.assertEqual(b.calls, [])


if __name__ == '__main__':
    unittest.main()
