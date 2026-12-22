"""Tile, don't stack — a fake `b.run` records argv and keeps a cmux tree with its `layout`."""
import json, os, shlex, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _w  # noqa: E402
from nightlane import core  # noqa: E402
from nightlane.backends import cmux_group, cmux_split, cmux_tile  # noqa: E402
from nightlane.backends.cmux import CmuxBackend  # noqa: E402

FIXTURE = os.path.join(HERE, 'fixtures', 'cmux_tree_tile.json')  # a real `cmux tree --all --json --id-format both`


def ws_node(ref, uid, panes, layout):
    return {'id': uid, 'ref': ref, 'title': 'redacted', 'panes': panes, 'layout': layout}


def pane(n, *surfaces):
    return {'id': f'UUID-P{n}', 'ref': f'pane:{n}', 'surface_count': len(surfaces),
            'surfaces': [{'id': f'UUID-{s}', 'ref': f'surface:{s}', 'pane_ref': f'pane:{n}'} for s in surfaces]}


def leaf(n):
    return {'pane': {'id': f'UUID-P{n}', 'ref': f'pane:{n}'}}


class FakeCmux:
    """`tree`, `new-split <dir> --surface`, `new-surface --pane`, `new-workspace`; answers like cmux 0.65."""

    def __init__(self, workspaces):
        self.tree = {'windows': [{'ref': 'window:1', 'workspaces': workspaces}]}
        self.calls, self.n = [], 100

    def wss(self):
        return self.tree['windows'][0]['workspaces']

    def run(self, *a, timeout=None):
        a = list(a)
        self.calls.append(a)
        opt = lambda k: a[a.index(k) + 1] if k in a else None  # noqa: E731
        ok = lambda out: subprocess.CompletedProcess(a, 0, out, '')  # noqa: E731
        if a[0] == 'tree':
            return ok(json.dumps(self.tree))
        if a[0] == 'new-split':
            for w in self.wss():
                for p in w['panes']:
                    if any(opt('--surface') in (x['id'], x['ref']) for x in p['surfaces']):
                        self.n += 1
                        n = self.n
                        w['panes'].append(pane(n, str(n)))
                        d = 'horizontal' if a[1] in ('left', 'right') else 'vertical'
                        self._replace(w, p['ref'], {'direction': d, 'split': 0.5,
                                                    'children': [leaf(p['ref'].split(':')[1]), leaf(n)]})
                        return ok(f'OK surface:{n} {w["ref"]}')
            return subprocess.CompletedProcess(a, 1, '', 'Error: no such surface')
        if a[0] == 'new-surface':
            for w in self.wss():
                for p in w['panes']:
                    if opt('--pane') in (p['id'], p['ref']):
                        self.n += 1
                        p['surfaces'].append({'id': f'UUID-{self.n}', 'ref': f'surface:{self.n}'})
                        return ok(f'OK surface:{self.n}')
            return subprocess.CompletedProcess(a, 1, '', 'Error: no such pane')
        if a[0] == 'new-workspace':
            return ok('OK workspace:99')
        if a[0] == 'close-surface':
            for w in self.wss():
                for p in w['panes']:
                    p['surfaces'] = [x for x in p['surfaces'] if opt('--surface') not in (x['id'], x['ref'])]
            return ok('OK')
        return subprocess.CompletedProcess(a, 1, '', 'unknown')

    def _replace(self, w, pref, new):
        def walk(n):
            if not isinstance(n, dict):
                return n
            if isinstance(n.get('pane'), dict) and n['pane'].get('ref') == pref:
                return new
            if 'children' in n:
                n['children'] = [walk(c) for c in n['children']]
            return n
        w['layout'] = walk(w['layout'])

    def verbs(self, verb):
        return [c for c in self.calls if c[0] == verb]


class Tile(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.sd = os.path.join(self.tmp, '.nightlane', 'state')
        os.makedirs(os.path.join(self.sd, 'supervisor'))
        self.repo_a = os.path.join(self.tmp, 'repoA'); self.repo_b = os.path.join(self.tmp, 'repoB')
        env = {'HOME': self.tmp, 'NIGHTLANE_STATE_DIR': self.sd, 'NIGHTLANE_CMUX_GROUP': 'off',
               'CMUX_SURFACE_ID': 'UUID-MGR'}
        p = mock.patch.dict(os.environ, env); p.start(); self.addCleanup(p.stop)
        for k in ('NIGHTLANE_CMUX_LAYOUT', 'NIGHTLANE_CMUX_MAX_PANES', 'CMUX_BUNDLED_CLI_PATH'):
            os.environ.pop(k, None)
        for target, val in ((core, ('STATE_DIR', self.sd)), (cmux_split, ('TREE_WAIT', 0))):
            p = mock.patch.object(target, *val); p.start(); self.addCleanup(p.stop)
        # the project of a folder is its first two path parts under tmp (repoA/x → repoA); no git calls
        proj = lambda d: os.path.join(self.tmp, os.path.relpath(os.path.realpath(d), self.tmp).split(os.sep)[0])  # noqa
        p = mock.patch.object(cmux_group, 'project_of', proj); p.start(); self.addCleanup(p.stop)
        self.here = self.repo_a
        p = mock.patch.object(cmux_tile, '_here_cwd', lambda: self.here); p.start(); self.addCleanup(p.stop)

    def manager(self, surface='UUID-MGR', repo=None, sd=None):
        q = {'manager_surface': surface, 'handoff': os.path.join(repo or self.repo_a, 'docs', 'PLAN.md')}
        _w(os.path.join(sd or self.sd, 'supervisor', 'queue.json'), json.dumps(q))

    def fake(self, *extra):
        ws = ws_node('workspace:1', 'UUID-WS1', [pane(1, 'MGR')], leaf(1))
        self.cm = FakeCmux([ws, *extra])
        self.b = CmuxBackend(); self.b.run = self.cm.run
        return self.cm

    def open(self, repo=None, name='lane'):
        return self.b.new_tab(cwd=os.path.join(repo or self.repo_a, 'wt'), command='claude go', name=name)

    def split(self, i):
        c = self.cm.verbs('new-split')[i]
        return c[1], c[c.index('--surface') + 1], c[c.index('--workspace') + 1]

    # ---- geometry
    def test_rects_of_a_real_tree(self):
        with open(FIXTURE) as f:
            tree = json.load(f)
        ws = tree['windows'][0]['workspaces'][0]
        r = cmux_tile.rects(ws['layout'])
        self.assertEqual(len(r), 6)  # 3 panes, each by id and ref
        sizes = sorted({tuple(round(x, 3) for x in v) for v in r.values()})
        self.assertEqual(sizes, [(0.4, 1.0), (0.8, 1.0)])

    def test_real_tree_thin_columns_next_lane_splits_down(self):
        with open(FIXTURE) as f:
            tree = json.load(f)
        ws = tree['windows'][0]['workspaces'][0]
        mgr, l1, l2 = ws['panes']
        d = {'lanes': {l1['surfaces'][0]['id']: {'n': 1}, l2['surfaces'][0]['id']: {'n': 2}}, 'panes': {}}
        how, p, direction = cmux_tile.pick(ws, mgr, d)
        self.assertEqual((how, p['ref'], direction), ('split', l2['ref'], 'down'))

    # ---- AC
    def test_first_lane_splits_the_manager_right(self):
        self.fake(); self.manager()
        s = self.open()
        self.assertEqual(s, 'surface:101')
        self.assertEqual(self.split(0), ('right', 'UUID-MGR', 'workspace:1'))
        c = self.cm.verbs('new-split')[0]
        self.assertEqual(c[c.index('--command') + 1], f"cd {shlex.quote(self.repo_a + '/wt')} && claude go")
        self.assertEqual(self.cm.verbs('new-workspace'), [])
        rec = cmux_split.lane('surface:101')
        self.assertEqual((rec['layout'], rec['workspace'], rec['key']), ('tile', 'workspace:1', 'nightlane:lane'))
        self.assertEqual(cmux_split.lane('UUID-101'), rec)

    def test_second_lane_splits_the_lane_pane_down_third_goes_right(self):
        self.fake(); self.manager()
        self.open(name='one'); self.open(name='two'); self.open(name='three')
        self.assertEqual(self.split(1)[:2], ('down', 'UUID-101'))  # tall 0.8x1 lane pane; the manager stays whole
        self.assertEqual(self.split(2)[0], 'right')  # 0.8x0.5 panes are wide
        self.assertEqual(self.cm.verbs('new-surface'), [])

    def test_never_thinner_and_thinner_columns(self):
        self.fake(); self.manager()
        for i in range(6):
            self.open(name=f'l{i}')
        ws = self.cm.wss()[0]
        r = cmux_tile.rects(ws['layout'])
        mgr = r['pane:1']
        self.assertAlmostEqual(mgr[0], 0.8)  # the manager keeps its left half
        lanes = [v for k, v in r.items() if k.startswith('pane:') and k != 'pane:1']
        self.assertEqual(len(lanes), 6)
        smallest = min(w for w, h in lanes)
        self.assertGreaterEqual(smallest, 0.2)  # 6 lanes in a 0.8-wide half: a grid, no 0.8/2^5 sliver

    def test_seventh_lane_with_cap_six_stacks_into_the_pane_with_fewest_tabs(self):
        self.fake(); self.manager()
        for i in range(6):
            self.open(name=f'l{i}')
        ws = self.cm.wss()[0]
        lane_panes = [p for p in ws['panes'] if p['ref'] != 'pane:1']
        lane_panes[0]['surfaces'].append({'id': 'UUID-X', 'ref': 'surface:900'})  # this one holds 2 tabs
        self.open(name='seventh')
        self.assertEqual(len(self.cm.verbs('new-split')), 6)
        ns = self.cm.verbs('new-surface')
        self.assertEqual(len(ns), 1)
        self.assertEqual(ns[0][ns[0].index('--pane') + 1], lane_panes[1]['ref'])
        self.assertEqual(ns[0][ns[0].index('--workspace') + 1], 'workspace:1')

    def test_cap_from_the_env(self):
        os.environ['NIGHTLANE_CMUX_MAX_PANES'] = '2'
        self.fake(); self.manager()
        self.open(); self.open(); self.open()
        self.assertEqual(len(self.cm.verbs('new-split')), 2)
        self.assertEqual(len(self.cm.verbs('new-surface')), 1)
        os.environ['NIGHTLANE_CMUX_MAX_PANES'] = 'many'
        self.assertEqual(cmux_tile.max_panes(), 6)

    def test_lane_for_repo_b_from_repo_a_manager_goes_to_b_manager_workspace(self):
        b_ws = ws_node('workspace:2', 'UUID-WS2', [pane(2, 'MGRB')], leaf(2))
        self.fake(b_ws); self.manager()
        other = os.path.join(self.tmp, '.nightlane-b', 'state')
        os.makedirs(os.path.join(other, 'supervisor'))
        self.manager('UUID-MGRB', self.repo_b, other)  # repo B's manager, registered in another nightlane home
        self.open(repo=self.repo_b)
        self.assertEqual(self.split(0), ('right', 'UUID-MGRB', 'workspace:2'))

    def test_lane_for_repo_b_without_a_manager_gets_its_own_workspace(self):
        self.fake(); self.manager()
        self.assertEqual(self.open(repo=self.repo_b), 'workspace:99')
        self.assertEqual(self.cm.verbs('new-split'), [])

    def test_no_manager_the_starting_tab_of_the_same_repo_anchors(self):
        self.fake()
        self.open()
        self.assertEqual(self.split(0), ('right', 'UUID-MGR', 'workspace:1'))

    def test_no_manager_and_the_starting_tab_in_another_repo_own_workspace(self):
        self.fake(); self.here = self.repo_b
        self.assertEqual(self.open(), 'workspace:99')

    def test_started_outside_cmux_still_tiles_next_to_the_manager(self):
        os.environ.pop('CMUX_SURFACE_ID')
        self.fake(); self.manager()
        self.open()
        self.assertEqual(self.split(0)[:2], ('right', 'UUID-MGR'))

    def test_owner_panes_in_the_manager_workspace_are_never_split(self):
        self.fake(); self.manager()
        ws = self.cm.wss()[0]
        ws['panes'].append(pane(50, 'CHAT'))
        ws['layout'] = {'direction': 'horizontal', 'split': 0.3, 'children': [leaf(1), leaf(50)]}  # chat is biggest
        self.open(); self.open()
        self.assertNotIn('UUID-CHAT', [self.split(i)[1] for i in range(2)])

    def test_closing_a_tiled_lane_closes_only_its_tab(self):
        self.fake(); self.manager()
        s = self.open()
        self.b.close_tab(s, 'workspace:1')
        self.assertEqual([c[:3] for c in self.cm.calls if c[0].startswith('close')],
                         [['close-surface', '--surface', s]])
        self.assertIsNone(cmux_split.lane(s))

    # ---- modes
    def test_layout_values(self):
        for v, want in ((None, 'tile'), ('tile', 'tile'), ('stack', 'stack'), ('split', 'stack'),
                        ('workspace', 'workspace'), ('off', 'workspace'), ('weird', 'tile')):
            with mock.patch.dict(os.environ, {'NIGHTLANE_CMUX_LAYOUT': v or ''}):
                self.assertEqual(cmux_split.layout(), want, v)

    def test_stack_mode_unchanged(self):
        os.environ['NIGHTLANE_CMUX_LAYOUT'] = 'stack'
        self.fake(); self.manager()
        self.open(); self.open()
        self.assertEqual(len(self.cm.verbs('new-split')), 1)
        self.assertEqual(len(self.cm.verbs('new-surface')), 1)

    def test_workspace_mode_unchanged(self):
        os.environ['NIGHTLANE_CMUX_LAYOUT'] = 'workspace'
        self.fake(); self.manager()
        self.assertEqual(self.open(), 'workspace:99')
        self.assertEqual(self.cm.verbs('new-split'), [])

    def test_a_split_refused_opens_its_own_workspace(self):
        self.fake(); self.manager()
        self.cm.wss()[0]['panes'][0]['surfaces'][0]['id'] = 'UUID-GONE'  # the tree lies: the split is refused
        self.cm.wss()[0]['panes'][0]['selected_surface_id'] = 'UUID-NOPE'
        self.assertEqual(self.open(), 'workspace:99')


if __name__ == '__main__':
    unittest.main()
