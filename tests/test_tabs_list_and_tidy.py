"""`nightlane tabs` lists open lane tabs by project; `tabs tidy` groups the loose ones (mocked cmux CLI)."""
import io, json, os, stat, subprocess, sys, tempfile, unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _r, _w  # noqa: E402
from nightlane import core, tabs  # noqa: E402

# A cmux that remembers its groups in $FAKE_STATE: create (--from a,b: a is the header), add, set-color change it.
# `old` = no workspace-group commands at all (older cmux / no cmux).
FAKE = '''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
open(os.environ["FAKE_LOG"], "a").write(json.dumps(a) + "\\n")
p = os.environ["FAKE_STATE"]; st = json.load(open(p))
def opt(k):
    return a[a.index(k) + 1] if k in a else None
if st.get("old") and a[0] == "workspace-group":
    sys.stderr.write("Error: Unknown command"); sys.exit(1)
if a[0] == "tree":
    print(json.dumps(st["tree"]))
elif a[:2] == ["workspace-group", "list"]:
    print(json.dumps({"groups": st["groups"]}))
elif a[:2] == ["workspace-group", "create"]:
    ref = "workspace_group:%d" % (len(st["groups"]) + 1)
    frm = (opt("--from") or "").split(",") if opt("--from") else []
    st["groups"].append({"ref": ref, "name": opt("--name"), "anchor_workspace_ref": frm[0] if frm else None,
                         "member_workspace_refs": frm})
    print("OK " + ref)
elif a[:2] == ["workspace-group", "add"]:
    g = [g for g in st["groups"] if g["ref"] == opt("--group")][0]
    g["member_workspace_refs"].append(opt("--workspace"))
    print("OK")
elif a[:2] == ["workspace-group", "set-color"]:
    print("OK")
json.dump(st, open(p, "w"))
'''


def ws(ref, uuid, title, *surfaces):
    return {'id': uuid, 'ref': ref, 'title': title,
            'panes': [{'surfaces': [{'id': s, 'ref': 'surface:' + s[-1]} for s in surfaces]}]}


def _git(*a, cwd):
    subprocess.run(['git', *a], cwd=cwd, check=True, capture_output=True)


class Tabs(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        exe = os.path.join(self.tmp, 'cmux'); _w(exe, FAKE)
        os.chmod(exe, os.stat(exe).st_mode | stat.S_IEXEC)
        self.log = os.path.join(self.tmp, 'calls'); self.state = os.path.join(self.tmp, 'cmux.json')
        self.sd = os.path.join(self.tmp, 'state'); os.makedirs(os.path.join(self.sd, 'supervisor'))
        # two projects: alpha (with a worktree alpha-wt) and beta
        self.alpha = os.path.join(self.tmp, 'alpha'); self.beta = os.path.join(self.tmp, 'beta')
        for d in (self.alpha, self.beta):
            os.makedirs(d); _git('init', '-q', cwd=d)
            _git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'x', cwd=d)
        self.alpha_wt = os.path.join(self.tmp, 'alpha-wt')
        _git('worktree', 'add', '-q', '-b', 'lane', self.alpha_wt, cwd=self.alpha)
        self.tree = {'windows': [{'workspaces': [
            ws('workspace:1', 'UUID-MGR', 'manager', 'S-MGR1'),
            ws('workspace:2', 'UUID-A', 'batch-tabs', 'S-A2'),
            ws('workspace:3', 'UUID-B', 'fix-login', 'S-B3'),
            ws('workspace:4', 'UUID-X', 'my own shell', 'S-X4'),  # not a lane: never touched
            ws('workspace:5', 'UUID-C', 'docs', 'S-C5')]}]}
        self.set_cmux(groups=[])
        self.lane('S-A2', os.path.join(self.alpha_wt, 'NIGHTLANE-batch-tabs.md'), self.alpha_wt, 'UUID-A')
        self.lane('S-B3', os.path.join(self.beta, 'NIGHTLANE-fix-login.md'), self.beta, 'UUID-B')
        self.lane('S-C5', os.path.join(self.alpha, 'NIGHTLANE-docs.md'), self.alpha, 'UUID-C', status='paused')
        self.lane('S-OLD', os.path.join(self.beta, 'NIGHTLANE-old.md'), self.beta, 'UUID-GONE', status='finished')
        _w(os.path.join(self.sd, 'supervisor', 'queue.json'),
           json.dumps({'manager_surface': 'S-MGR1', 'handoff': os.path.join(self.alpha, 'HANDOFF.md')}))
        env = {'CMUX_BUNDLED_CLI_PATH': exe, 'FAKE_LOG': self.log, 'FAKE_STATE': self.state, 'NIGHTLANE_LANG': 'en'}
        p = mock.patch.dict(os.environ, env); p.start(); self.addCleanup(p.stop)
        os.environ.pop('CMUX_WORKSPACE_ID', None)
        p = mock.patch.object(core, 'STATE_DIR', self.sd); p.start(); self.addCleanup(p.stop)

    def lane(self, s, goal, repo, ws_id, status='running', backend='cmux'):
        _w(os.path.join(self.sd, s + '.json'), json.dumps(
            {'status': status, 'goal': goal, 'repo': repo, 'workspace': ws_id, 'backend': backend,
             'deadline': '2026-12-01T06:00:00', 'cycle': 1}))

    def set_cmux(self, **st):
        st.setdefault('tree', self.tree)
        _w(self.state, json.dumps(st))

    def calls(self):
        return [json.loads(x) for x in _r(self.log).splitlines()] if os.path.exists(self.log) else []

    def changes(self):
        return [c for c in self.calls() if c[0] == 'workspace-group' and c[1] != 'list']

    def cli(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            code = tabs.cli(list(argv))
        return code, out.getvalue()

    def groups(self):
        return {g['name']: g for g in json.loads(_r(self.state))['groups']}

    # ---- listing
    def test_lists_two_projects_apart(self):
        code, out = self.cli('--json')
        self.assertEqual(code, 0)
        rows = json.loads(out)['tabs']
        by = {r['tab']: r for r in rows}
        self.assertEqual(set(by), {'manager', 'batch-tabs', 'fix-login', 'docs'})  # no finished lane, no own shell
        self.assertEqual(by['batch-tabs']['project'], 'alpha')  # a worktree belongs to its main checkout
        self.assertEqual(by['docs']['project'], 'alpha')
        self.assertEqual(by['fix-login']['project'], 'beta')
        self.assertEqual(by['manager']['project'], 'alpha')  # from the hand-off file's folder
        self.assertTrue(by['manager']['manager'])
        self.assertEqual(by['docs']['state'], 'paused')
        self.assertEqual(by['batch-tabs']['goal'], 'NIGHTLANE-batch-tabs.md')
        self.assertIsNone(by['fix-login']['group'])
        self.assertTrue(json.loads(out)['cmux'])

    def test_text_list_groups_by_project_and_says_not_grouped(self):
        self.set_cmux(groups=[{'ref': 'workspace_group:1', 'name': 'beta', 'anchor_workspace_ref': 'workspace:3',
                               'member_workspace_refs': ['workspace:3']}])
        code, out = self.cli()
        self.assertEqual(code, 0)
        sections, head = {}, None
        for ln in out.splitlines():
            if ln and not ln.startswith(' '):
                head = ln.split()[0]
            elif ln.strip():
                sections.setdefault(head, []).append(ln.split()[0])
        self.assertEqual(sorted(sections['alpha']), ['batch-tabs', 'docs', 'manager'])
        self.assertEqual(sections['beta'], ['fix-login'])
        self.assertIn('not grouped', out)
        line = next(x for x in out.splitlines() if 'fix-login' in x)
        self.assertIn('beta', line); self.assertNotIn('not grouped', line)
        self.assertEqual(self.changes(), [])

    def test_outside_cmux_says_so_and_still_lists(self):
        self.set_cmux(groups=[], old=True)
        code, out = self.cli()
        self.assertEqual(code, 0)
        self.assertIn('needs cmux', out)
        self.assertIn('fix-login', out)

    # ---- tidy
    def test_tidy_groups_only_lane_workspaces_with_the_manager_as_header(self):
        code, out = self.cli('tidy')
        self.assertEqual(code, 0, out)
        g = self.groups()
        self.assertEqual(set(g), {'alpha', 'beta'})
        self.assertEqual(g['alpha']['anchor_workspace_ref'], 'workspace:1')  # the manager heads its project's group
        self.assertEqual(set(g['alpha']['member_workspace_refs']), {'workspace:1', 'workspace:2', 'workspace:5'})
        self.assertEqual(g['beta']['member_workspace_refs'], ['workspace:3'])
        touched = json.dumps(self.changes())
        self.assertNotIn('workspace:4', touched)  # someone else's tab is left alone
        self.assertEqual(len([x for x in out.splitlines() if x.strip()]), len(
            [c for c in self.changes() if c[1] in ('create', 'add')]) + 1)  # one line per change (+ the manager)

    def test_tidy_dry_run_changes_nothing(self):
        code, out = self.cli('tidy', '--dry-run')
        self.assertEqual(code, 0)
        self.assertEqual(self.changes(), [])
        self.assertIn('alpha', out); self.assertIn('beta', out); self.assertIn('fix-login', out)

    def test_second_tidy_changes_nothing(self):
        self.cli('tidy')
        n = len(self.changes())
        code, out = self.cli('tidy')
        self.assertEqual(code, 0)
        self.assertEqual(len(self.changes()), n)
        self.assertIn('nothing to tidy', out.lower())

    def test_tidy_joins_an_existing_project_group(self):
        self.set_cmux(groups=[{'ref': 'workspace_group:1', 'name': 'beta', 'anchor_workspace_ref': 'workspace:4',
                               'member_workspace_refs': ['workspace:4']}])
        self.cli('tidy')
        self.assertIn(['workspace-group', 'add', '--group', 'workspace_group:1', '--workspace', 'workspace:3'],
                      self.calls())

    def test_tidy_outside_cmux_says_so(self):
        self.set_cmux(groups=[], old=True)
        code, out = self.cli('tidy')
        self.assertEqual(code, 1)
        self.assertIn('needs cmux', out)
        self.assertEqual(self.changes(), [])

    def test_tidy_moves_a_shared_workspace_once_and_never_the_managers_twice(self):
        # A lane split beside the manager lives in the manager's workspace; two stacked lanes share one
        w = self.tree['windows'][0]['workspaces']
        w[0]['panes'].append({'surfaces': [{'id': 'S-L6', 'ref': 'surface:6'}]})
        w[2]['panes'].append({'surfaces': [{'id': 'S-L7', 'ref': 'surface:7'}]})
        self.set_cmux(groups=[])
        self.lane('S-L6', os.path.join(self.alpha, 'NIGHTLANE-split.md'), self.alpha, 'UUID-MGR')
        self.lane('S-L7', os.path.join(self.beta, 'NIGHTLANE-stacked.md'), self.beta, 'UUID-B')
        code, out = self.cli('tidy')
        self.assertEqual(code, 0, out)
        g = self.groups()
        self.assertEqual(sorted(g['alpha']['member_workspace_refs']), ['workspace:1', 'workspace:2', 'workspace:5'])
        self.assertEqual(g['beta']['member_workspace_refs'], ['workspace:3'])
        self.assertNotIn('workspace:1', json.dumps([c for c in self.changes() if c[1] == 'add']))
        self.assertEqual(self.cli('tidy')[0], 0)
        self.assertIn('nothing to tidy', self.cli('tidy')[1].lower())

    def test_closed_lane_tab_is_not_listed(self):
        self.lane('S-Z9', os.path.join(self.beta, 'NIGHTLANE-gone.md'), self.beta, 'UUID-Z')  # no such surface
        rows = json.loads(self.cli('--json')[1])['tabs']
        self.assertNotIn('gone', json.dumps(rows))


if __name__ == '__main__':
    unittest.main()
