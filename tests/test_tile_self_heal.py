"""Self-heal — stacked lanes split off while a pane slot is free, a lane in another project's
manager workspace moves to its own project's, `nightlane tabs tile` does it on demand. Lane surfaces only."""
import io, json, os, subprocess, sys, unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _w  # noqa: E402
from nightlane import supervisor, tabs  # noqa: E402
from nightlane.backends import cmux_split, cmux_tile  # noqa: E402
import test_tile_not_stack as u2  # noqa: E402

ok = lambda a, out='OK': subprocess.CompletedProcess(a, 0, out, '')  # noqa: E731


class HealCmux(u2.FakeCmux):
    """FakeCmux that also answers `split-off`, `move-surface` and `move-tab-to-new-workspace`."""
    refuse = ()

    def _take(self, s):
        for w in self.wss():
            for p in w['panes']:
                for x in p['surfaces']:
                    if s in (x['id'], x['ref']):
                        p['surfaces'].remove(x)
                        return w, p, x
        return None

    def run(self, *a, timeout=None):
        a = list(a)
        opt = lambda k: a[a.index(k) + 1] if k in a else None  # noqa: E731
        if a[0] not in ('split-off', 'move-surface', 'move-tab-to-new-workspace'):
            return super().run(*a, timeout=timeout)
        self.calls.append(a)
        if a[0] in self.refuse:
            return subprocess.CompletedProcess(a, 1, '', 'Error: refused')
        hit = self._take(opt('--surface'))
        if not hit:
            return subprocess.CompletedProcess(a, 1, '', 'Error: no such surface')
        w, p, x = hit
        if a[0] == 'split-off':
            self.n += 1
            n = self.n
            x['pane_ref'] = f'pane:{n}'
            w['panes'].append({'id': f'UUID-P{n}', 'ref': f'pane:{n}', 'surfaces': [x]})
            d = 'horizontal' if a[3] in ('left', 'right') else 'vertical'
            self._replace(w, p['ref'], {'direction': d, 'split': 0.5,
                                        'children': [u2.leaf(p['ref'].split(':')[1]), u2.leaf(n)]})
            return ok(a)
        if a[0] == 'move-surface':
            for tw in self.wss():
                for tp in tw['panes']:
                    if opt('--pane') in (tp['id'], tp['ref']):
                        tp['surfaces'].append(x)
                        return ok(a)
            return subprocess.CompletedProcess(a, 1, '', 'Error: no such pane')
        self.n += 1
        self.wss().append(u2.ws_node(f'workspace:{self.n}', f'UUID-WS{self.n}',
                                     [{'id': f'UUID-P{self.n}', 'ref': f'pane:{self.n}', 'surfaces': [x]}],
                                     u2.leaf(self.n)))
        return ok(a, f'OK workspace:{self.n}')

    def where(self, sid):
        for w in self.wss():
            for p in w['panes']:
                if any(sid in (x['id'], x['ref']) for x in p['surfaces']):
                    return w['ref'], p['ref']

    def moved(self):
        return [c[c.index('--surface') + 1] for c in self.calls
                if c[0] in ('split-off', 'move-surface', 'move-tab-to-new-workspace')]


class Heal(u2.Tile):
    def world(self, ws1_panes, layout1, *extra):
        ws1 = u2.ws_node('workspace:1', 'UUID-WS1', ws1_panes, layout1)
        chats = u2.ws_node('workspace:2', 'UUID-WS2', [u2.pane(2, 'CHAT', 'SHELL')], u2.leaf(2))  # the owner's
        self.cm = HealCmux([ws1, chats, *extra])
        from nightlane.backends.cmux import CmuxBackend
        self.b = CmuxBackend(); self.b.run = self.cm.run
        self.manager()
        return self.cm

    def lanes(self, *names, repo=None, layout=None):
        d = cmux_split.load()
        for n in names:
            rec = {'key': f'nightlane:{n}', 'ids': [f'UUID-{n}', f'surface:{n}'], 'workspace': 'workspace:1',
                   'cwd': os.path.join(repo or self.repo_a, 'wt')}
            if layout:
                rec['layout'] = layout
            for i in rec['ids']:
                d['lanes'][i] = rec
        cmux_split.save(d)

    def heal(self, **kw):
        return cmux_tile.heal(self.b, **kw)

    # ---- stacked lanes split off
    def test_todays_stacked_lanes_split_off_one_pane_each(self):
        lay = {'direction': 'horizontal', 'split': 0.5, 'children': [u2.leaf(1), u2.leaf(3)]}
        self.world([u2.pane(1, 'MGR'), u2.pane(3, 'a', 'b', 'c')], lay)
        self.lanes('a', 'b', 'c')  # "split, then stack" records
        moves = self.heal()
        self.assertEqual([(m['name'], m['kind'], m['ok']) for m in moves], [('b', 'pane', True), ('c', 'pane', True)])
        panes = {self.cm.where(f'UUID-{n}')[1] for n in 'abc'}
        self.assertEqual(len(panes), 3)
        self.assertEqual(self.cm.where('UUID-MGR'), ('workspace:1', 'pane:1'))
        self.assertEqual(cmux_split.lane('UUID-b')['layout'], 'tile')  # now a tile: title + combined bar
        self.assertEqual(self.heal(), [])  # nothing left to do

    def test_split_direction_follows_the_pane_shape(self):
        lay = {'direction': 'horizontal', 'split': 0.5, 'children': [u2.leaf(1), u2.leaf(3)]}
        self.world([u2.pane(1, 'MGR'), u2.pane(3, 'a', 'b', 'c')], lay)
        self.lanes('a', 'b', 'c')
        self.heal()
        dirs = [c[3] for c in self.cm.verbs('split-off')]
        self.assertEqual(dirs, ['down', 'right'])  # 0.8×1 pane is tall → down; each half 0.8×0.5 is wide → right

    def test_cap_leaves_the_rest_stacked(self):
        lay = {'direction': 'horizontal', 'split': 0.5, 'children': [u2.leaf(1), u2.leaf(3)]}
        self.world([u2.pane(1, 'MGR'), u2.pane(3, 'a', 'b', 'c')], lay)
        self.lanes('a', 'b', 'c')
        self.assertEqual(len(self.heal(cap=2)), 1)
        self.assertEqual(self.heal(cap=2), [])

    def test_a_lane_stacked_on_the_manager_pane_splits_off(self):
        self.world([u2.pane(1, 'MGR', 'a')], u2.leaf(1))
        self.lanes('a', layout='tile')
        self.assertEqual([m['kind'] for m in self.heal()], ['pane'])
        self.assertNotEqual(self.cm.where('UUID-a')[1], 'pane:1')
        self.assertEqual(self.cm.moved(), ['surface:a'])

    def test_a_lane_alone_in_its_pane_is_left_alone(self):
        lay = {'direction': 'horizontal', 'split': 0.5, 'children': [u2.leaf(1), u2.leaf(3)]}
        self.world([u2.pane(1, 'MGR'), u2.pane(3, 'a')], lay)
        self.lanes('a', layout='tile')
        self.assertEqual(self.heal(), [])
        self.assertEqual(self.cm.moved(), [])

    def test_finished_lanes_are_not_moved(self):
        lay = {'direction': 'horizontal', 'split': 0.5, 'children': [u2.leaf(1), u2.leaf(3)]}
        self.world([u2.pane(1, 'MGR'), u2.pane(3, 'a', 'b')], lay)
        self.lanes('a', 'b')
        _w(os.path.join(self.sd, 'UUID-b.json'), json.dumps({'status': 'done'}))
        self.assertEqual(self.heal(), [])

    # ---- the wrong project's manager workspace
    def test_a_lane_of_another_project_moves_to_its_managers_workspace(self):
        ws3 = u2.ws_node('workspace:3', 'UUID-WS3', [u2.pane(9, 'MGRB')], u2.leaf(9))
        self.world([u2.pane(1, 'MGR', 'mailtester-4')], u2.leaf(1), ws3)
        other = os.path.join(self.tmp, 'homeB', '.nightlane-b', 'state')  # the B project's own nightlane home
        os.makedirs(os.path.join(other, 'supervisor'))
        self.manager('UUID-MGRB', self.repo_b, other)
        self.lanes('mailtester-4', repo=self.repo_b, layout='tile')
        with mock.patch.object(cmux_tile, '_queues', lambda: [
                {'manager_surface': 'UUID-MGR', 'handoff': os.path.join(self.repo_a, 'docs', 'P.md')},
                {'manager_surface': 'UUID-MGRB', 'handoff': os.path.join(self.repo_b, 'docs', 'P.md')}]):
            moves = self.heal()
        self.assertEqual([(m['name'], m['kind'], m['ok']) for m in moves], [('mailtester-4', 'project', True)])
        ws, p = self.cm.where('UUID-mailtester-4')
        self.assertEqual(ws, 'workspace:3')
        self.assertNotEqual(p, 'pane:9')  # its own pane next to B's manager, not stacked on it
        self.assertEqual(self.cm.where('UUID-MGRB'), ('workspace:3', 'pane:9'))
        self.assertEqual(cmux_split.lane('UUID-mailtester-4')['workspace'], 'workspace:3')

    def test_without_a_manager_for_its_project_it_gets_its_own_workspace(self):
        self.world([u2.pane(1, 'MGR', 'mailtester-4')], u2.leaf(1))
        self.lanes('mailtester-4', repo=self.repo_b, layout='tile')
        moves = self.heal()
        self.assertEqual([m['kind'] for m in moves], ['own'])
        self.assertNotIn(self.cm.where('UUID-mailtester-4')[0], ('workspace:1', 'workspace:2'))
        self.assertEqual(cmux_split.lane('UUID-mailtester-4')['layout'], 'own')
        self.assertEqual(self.heal(), [])

    def test_only_lane_surfaces_are_ever_moved(self):
        """The owner's chats, the manager and another project's tabs nightlane did not open stay put."""
        lay = {'direction': 'horizontal', 'split': 0.5, 'children': [u2.leaf(1), u2.leaf(3)]}
        ws4 = u2.ws_node('workspace:4', 'UUID-WS4', [u2.pane(4, 'OTHERPROJ', 'OTHERCHAT')], u2.leaf(4))
        self.world([u2.pane(1, 'MGR', 'OWNERCHAT'), u2.pane(3, 'a', 'b', 'SHELL2')], lay, ws4)
        self.lanes('a', 'b')
        self.lanes('x', repo=self.repo_b)  # a lane record whose tab is gone: nothing to move
        self.heal()
        moved = set(self.cm.moved())
        self.assertTrue(moved)
        self.assertLessEqual(moved, {'surface:a', 'surface:b'})
        for s, where in (('UUID-MGR', 'pane:1'), ('UUID-OWNERCHAT', 'pane:1'), ('UUID-SHELL2', 'pane:3'),
                         ('UUID-CHAT', 'pane:2'), ('UUID-SHELL', 'pane:2'), ('UUID-OTHERPROJ', 'pane:4'),
                         ('UUID-OTHERCHAT', 'pane:4')):
            self.assertEqual(self.cm.where(s)[1], where, s)

    # ---- refused moves, layouts
    def test_a_refused_move_is_tried_once_then_again_only_on_demand(self):
        self.world([u2.pane(1, 'MGR', 'a')], u2.leaf(1))
        self.lanes('a', layout='tile')
        self.cm.refuse = ('split-off',)
        self.assertEqual([m['ok'] for m in self.heal()], [False])
        self.assertEqual(self.heal(), [])
        self.assertEqual([m['ok'] for m in self.heal(retry=True)], [False])

    def test_stack_and_workspace_layouts_never_heal(self):
        self.world([u2.pane(1, 'MGR', 'a')], u2.leaf(1))
        self.lanes('a')
        for v in ('stack', 'workspace'):
            os.environ['NIGHTLANE_CMUX_LAYOUT'] = v
            self.assertEqual(self.heal(), [])
        self.assertEqual(self.cm.calls, [])

    # ---- nightlane tabs tile
    def tile_out(self):
        f = io.StringIO()
        with redirect_stdout(f):
            rc = tabs.tile(self.b)
        return rc, f.getvalue()

    def test_tabs_tile_prints_one_line_per_move(self):
        lay = {'direction': 'horizontal', 'split': 0.5, 'children': [u2.leaf(1), u2.leaf(3)]}
        self.world([u2.pane(1, 'MGR'), u2.pane(3, 'mailtester-3', 'mailtester-4')], lay)
        self.lanes('mailtester-3', 'mailtester-4')
        rc, out = self.tile_out()
        self.assertEqual((rc, out), (0, 'moved mailtester-4 into its own pane\n'))
        rc, out = self.tile_out()
        self.assertEqual(rc, 0)
        self.assertIn('Nothing to tile', out)

    def test_tabs_tile_refused_and_parser(self):
        self.world([u2.pane(1, 'MGR', 'a')], u2.leaf(1))
        self.lanes('a', layout='tile')
        self.cm.refuse = ('split-off',)
        rc, out = self.tile_out()
        self.assertEqual(rc, 1)
        self.assertIn('could not move a', out)
        with mock.patch('nightlane.backends.cmux.CmuxBackend', return_value=self.b), redirect_stdout(io.StringIO()):
            self.assertEqual(tabs.cli(['tile']), 1)
            with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                tabs.cli(['tile', 'x'])

    def test_tabs_tile_without_cmux(self):
        self.world([u2.pane(1, 'MGR')], u2.leaf(1))
        self.b.run = lambda *a, **k: subprocess.CompletedProcess(a, 1, '', 'no cmux')
        rc, out = self.tile_out()
        self.assertEqual(rc, 1)
        self.assertIn('cmux is not reachable', out)

    # ---- the supervisor tick: one tree read, skipped when nothing changed
    def test_tick_heals_then_skips_an_unchanged_layout(self):
        lay = {'direction': 'horizontal', 'split': 0.5, 'children': [u2.leaf(1), u2.leaf(3)]}
        self.world([u2.pane(1, 'MGR'), u2.pane(3, 'a', 'b')], lay)
        self.lanes('a', 'b', layout='tile')
        lanes = [('UUID-a', {'status': 'running'}), ('UUID-b', {'status': 'running'})]
        mem = {}
        with mock.patch.object(supervisor, 'bk', return_value=self.b), mock.patch.object(supervisor, 'slog') as log:
            supervisor.tend_lane_tabs(lanes, mem)
            self.assertEqual(len(self.cm.verbs('split-off')), 1)
            self.assertEqual(len([c for c in log.call_args_list if 'tile: moved b' in c[0][0]]), 1)
            supervisor.tend_lane_tabs(lanes, mem)  # changed panes → looks once more, finds nothing
            self.assertIn('sig', mem['~tiles'])
            with mock.patch.object(cmux_tile, 'heal') as h:
                supervisor.tend_lane_tabs(lanes, mem)
            h.assert_not_called()
        self.assertEqual(len(self.cm.verbs('split-off')), 1)


for _n in dir(u2.Tile):  # Heal borrows Tile's sandbox only; U2's own tests run in test_tile_not_stack
    if _n.startswith('test_') and _n not in Heal.__dict__:
        setattr(Heal, _n, None)


if __name__ == '__main__':
    unittest.main()
