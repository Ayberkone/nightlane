"""A new cmux lane tab joins its project's workspace group (mocked cmux CLI, real temp git repos)."""
import json, os, stat, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _r, _w  # noqa: E402
from nightlane.backends import cmux_group  # noqa: E402
from nightlane.backends.cmux import CmuxBackend  # noqa: E402

# Logs each argv; answers from $FAKE_STATE (JSON): groups, tree, and `old` (= every workspace-group call is unknown).
FAKE = '''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
open(os.environ["FAKE_LOG"], "a").write(json.dumps(a) + "\\n")
st = json.load(open(os.environ["FAKE_STATE"]))
if st.get("old") and (a[0] == "workspace-group" or "--group" in a):
    sys.stderr.write("Error: Unknown command"); sys.exit(1)
if a[0] == "workspace-group" and a[1] == "list":
    print(json.dumps({"groups": st.get("groups", [])}))
elif a[0] == "workspace-group" and a[1] == "create":
    print("OK workspace_group:99")
elif a[0] == "tree":
    print(json.dumps(st.get("tree", {})))
elif a[0] == "new-workspace":
    print("OK workspace:7")
'''

TREE = {'windows': [{'workspaces': [
    {'id': 'UUID-MGR', 'ref': 'workspace:1', 'title': 'manager', 'panes': []},
    {'id': 'UUID-OTHER', 'ref': 'workspace:2', 'title': 'other', 'panes': []}]}]}


def _git(*a, cwd):
    subprocess.run(['git', *a], cwd=cwd, check=True, capture_output=True)


class TabGroup(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        exe = os.path.join(self.tmp, 'cmux'); _w(exe, FAKE)
        os.chmod(exe, os.stat(exe).st_mode | stat.S_IEXEC)
        self.log = os.path.join(self.tmp, 'calls'); self.state = os.path.join(self.tmp, 'state.json')
        self.set_state(groups=[], tree=TREE)
        # a project `proj` with a linked worktree `proj-wt`, and a plain folder that is no git repo
        self.proj = os.path.join(self.tmp, 'proj'); os.makedirs(self.proj)
        _git('init', '-q', cwd=self.proj)
        _git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'x', cwd=self.proj)
        self.wt = os.path.join(self.tmp, 'proj-wt')
        _git('worktree', 'add', '-q', '-b', 'lane', self.wt, cwd=self.proj)
        self.plain = os.path.join(self.tmp, 'plain'); os.makedirs(self.plain)
        env = {'CMUX_BUNDLED_CLI_PATH': exe, 'FAKE_LOG': self.log, 'FAKE_STATE': self.state,
               'CMUX_WORKSPACE_ID': 'UUID-MGR', 'NIGHTLANE_CMUX_LAYOUT': 'workspace'}  # U5 split: own tests
        p = mock.patch.dict(os.environ, env); p.start(); self.addCleanup(p.stop)
        os.environ.pop('NIGHTLANE_CMUX_GROUP', None)
        self.b = CmuxBackend()

    def set_state(self, **st):
        _w(self.state, json.dumps(st))

    def calls(self):
        return [json.loads(x) for x in _r(self.log).splitlines()] if os.path.exists(self.log) else []

    def opened(self):
        return [c for c in self.calls() if c[0] == 'new-workspace']

    def changes(self):
        return [c for c in self.calls() if c[0] == 'workspace-group' and c[1] != 'list']

    def new_tab(self, cwd, caller_cwd=None):
        with mock.patch('os.getcwd', return_value=caller_cwd or self.tmp):
            return self.b.new_tab(cwd=cwd, command='claude', name='lane')

    # ---- the project
    def test_worktree_and_main_checkout_are_one_project(self):
        self.assertEqual(cmux_group.project_of(self.wt), self.proj)
        self.assertEqual(cmux_group.project_of(os.path.join(self.proj)), self.proj)

    def test_no_git_repo_is_the_folder_itself(self):
        self.assertEqual(cmux_group.project_of(self.plain), self.plain)

    def test_same_colour_for_the_same_project_every_time(self):
        c = cmux_group.color_for(self.proj)
        self.assertIn(c, cmux_group.PALETTE)
        self.assertEqual([cmux_group.color_for(self.proj) for _ in range(5)], [c] * 5)
        self.assertEqual(cmux_group.color_for('/x/nightlane'), cmux_group.color_for('/x/nightlane'))
        self.assertEqual(len({cmux_group.color_for(f'/p/{i}') for i in range(40)}) > 1, True)

    # ---- (1) the starting tab's group
    def test_starting_tab_already_in_a_group_wins(self):
        self.set_state(tree=TREE, groups=[
            {'ref': 'workspace_group:5', 'name': 'proj', 'member_workspace_refs': ['workspace:2']},
            {'ref': 'workspace_group:3', 'name': 'Elsewhere', 'anchor_workspace_ref': 'workspace:1',
             'member_workspace_refs': ['workspace:1']}])
        self.assertEqual(self.new_tab(self.wt), 'workspace:7')
        self.assertEqual(self.opened(), [['new-workspace', '--name', 'lane', '--cwd', self.wt, '--command', 'claude',
                                          '--group', 'workspace_group:3']])
        self.assertEqual(self.changes(), [])

    # ---- (2) a group named like the project
    def test_group_named_like_the_project(self):
        self.set_state(tree=TREE, groups=[
            {'ref': 'workspace_group:5', 'name': 'proj', 'member_workspace_refs': ['workspace:2']}])
        self.new_tab(self.wt)
        self.assertEqual(self.opened()[0][-2:], ['--group', 'workspace_group:5'])
        self.assertEqual(self.changes(), [])

    # ---- (3) create it
    def test_create_with_the_starting_tab_as_header_when_same_project(self):
        self.new_tab(self.wt, caller_cwd=self.proj)
        create, colour = self.changes()
        self.assertEqual(create, ['workspace-group', 'create', '--name', 'proj', '--cwd', self.proj,
                                  '--idempotency-key', f'nightlane:{self.proj}', '--from', 'workspace:1'])
        self.assertEqual(colour, ['workspace-group', 'set-color', 'workspace_group:99', '--hex',
                                  cmux_group.color_for(self.proj)])
        self.assertEqual(self.opened()[0][-2:], ['--group', 'workspace_group:99'])

    def test_create_without_header_when_starting_tab_is_another_project(self):
        self.new_tab(self.wt, caller_cwd=self.plain)
        create = self.changes()[0]
        self.assertNotIn('--from', create)
        self.assertEqual(create[3], 'proj')

    def test_create_without_header_outside_cmux(self):
        os.environ.pop('CMUX_WORKSPACE_ID')
        self.new_tab(self.wt, caller_cwd=self.proj)
        self.assertNotIn('--from', self.changes()[0])
        self.assertEqual(self.opened()[0][-2:], ['--group', 'workspace_group:99'])

    def test_no_git_repo_groups_by_folder_name(self):
        self.new_tab(self.plain)
        create = self.changes()[0]
        self.assertEqual(create[3:6], ['plain', '--cwd', self.plain])
        self.assertIn(f'nightlane:{self.plain}', create)

    # ---- failures and off
    def test_old_cmux_opens_a_loose_tab_without_error(self):
        self.set_state(old=True, tree=TREE)
        self.assertEqual(self.new_tab(self.wt), 'workspace:7')
        self.assertEqual(self.opened(), [['new-workspace', '--name', 'lane', '--cwd', self.wt, '--command', 'claude']])

    def test_refused_group_flag_falls_back_to_a_loose_tab(self):
        self.set_state(tree=TREE, groups=[{'ref': 'workspace_group:5', 'name': 'proj'}])
        with mock.patch.object(cmux_group, 'pick_group', return_value='workspace_group:5'):
            self.set_state(old=True, tree=TREE)
            self.assertEqual(self.new_tab(self.wt), 'workspace:7')
        self.assertEqual([c[-1] for c in self.opened()], ['workspace_group:5', 'claude'])

    def test_garbage_from_cmux_is_a_loose_tab(self):
        real = self.b.run
        self.b.run = lambda *a, **k: subprocess.CompletedProcess(a, 0, 'not json', '') \
            if a[:2] == ('workspace-group', 'list') else real(*a, **k)
        self.assertEqual(self.new_tab(self.wt), 'workspace:7')
        self.assertEqual(self.changes(), [])

    def test_off_makes_no_group_calls(self):
        for how in ('env', 'config'):
            open(self.log, 'w').close()
            if how == 'env':
                ctx = mock.patch.dict(os.environ, NIGHTLANE_CMUX_GROUP='off')
            else:
                cfg = os.path.join(self.tmp, 'config.toml'); _w(cfg, 'cmux_group = "off"\n')
                ctx = mock.patch.dict(os.environ, NIGHTLANE_CONFIG=cfg)
            with ctx:
                self.new_tab(self.wt)
            self.assertEqual(self.calls(), [['new-workspace', '--name', 'lane', '--cwd', self.wt,
                                             '--command', 'claude']], how)

    def test_no_cwd_means_no_group(self):
        self.b.new_tab(command='claude')
        self.assertEqual(self.calls(), [['new-workspace', '--command', 'claude']])


if __name__ == '__main__':
    unittest.main()
