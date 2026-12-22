"""`nightlane tabs tile --dry-run` and `tabs close --dry-run` change nothing;
`tabs tile` says "Nothing to tile" when every lane has its pane; a lane left alone in the old stack pane counts as
tiled (record layout 'tile' → `name · d/t` title + combined bar)."""
import copy, io, os, sys, unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _w  # noqa: E402,F401
from nightlane import tabs  # noqa: E402
from nightlane.backends import cmux_split  # noqa: E402
import test_tile_not_stack as u2  # noqa: E402
import test_tile_self_heal as u5  # noqa: E402

MOVES = ('split-off', 'move-surface', 'move-tab-to-new-workspace', 'rename-tab', 'close-surface',
         'close-workspace')
STACK = {'direction': 'horizontal', 'split': 0.5, 'children': [u2.leaf(1), u2.leaf(3)]}


class U11(u5.Heal):
    # the inherited U2/U5 tests run in their own modules
    def __getattribute__(self, name):
        if name.startswith('test_') and name not in type(self).__dict__:
            return lambda: None
        return super().__getattribute__(name)

    def run_cli(self, *argv):
        f = io.StringIO()
        with mock.patch('nightlane.backends.cmux.CmuxBackend', return_value=self.b), redirect_stdout(f):
            rc = tabs.cli(list(argv))
        return rc, f.getvalue()

    def changing(self):
        return [c for c in self.cm.calls if c[0] in MOVES]

    def four_stacked(self):
        self.world([u2.pane(1, 'MGR'), u2.pane(3, 'fix-a', 'fix-b', 'fix-c', 'fix-gate-sharper')], STACK)
        self.lanes('fix-a', 'fix-b', 'fix-c', 'fix-gate-sharper')  # split-then-stack records: no layout

    # ---- --dry-run
    def test_tile_dry_run_prints_would_move_and_changes_nothing(self):
        self.four_stacked()
        before_tree = copy.deepcopy(self.cm.wss())
        before_recs = copy.deepcopy(cmux_split.load())
        rc, out = self.run_cli('tile', '--dry-run')
        self.assertEqual(rc, 0)
        self.assertEqual(out.splitlines(), ['would move fix-b into its own pane', 'would move fix-c into its own pane',
                                            'would move fix-gate-sharper into its own pane',
                                            'Dry run: nothing was changed.'])
        self.assertEqual(self.changing(), [])
        self.assertEqual(self.cm.wss(), before_tree)
        self.assertEqual(cmux_split.load(), before_recs)

    def test_tile_dry_run_names_the_same_moves_the_real_run_makes(self):
        self.four_stacked()
        _, dry = self.run_cli('tile', '--dry-run')
        _, real = self.run_cli('tile')
        self.assertEqual([ln.replace('would move', 'moved') for ln in dry.splitlines()[:-1]], real.splitlines())

    def test_tile_dry_run_project_move_changes_nothing(self):
        from nightlane.backends import cmux_tile
        ws3 = u2.ws_node('workspace:3', 'UUID-WS3', [u2.pane(9, 'MGRB')], u2.leaf(9))
        self.world([u2.pane(1, 'MGR', 'mailtester-4')], u2.leaf(1), ws3)
        self.lanes('mailtester-4', repo=self.repo_b, layout='tile')
        before = copy.deepcopy(cmux_split.load())
        with mock.patch.object(cmux_tile, '_queues', lambda: [
                {'manager_surface': 'UUID-MGR', 'handoff': os.path.join(self.repo_a, 'docs', 'P.md')},
                {'manager_surface': 'UUID-MGRB', 'handoff': os.path.join(self.repo_b, 'docs', 'P.md')}]):
            rc, out = self.run_cli('tile', '--dry-run')
        self.assertEqual(out.splitlines()[0], "would move mailtester-4 into its project's manager workspace")
        self.assertEqual(rc, 0)
        self.assertEqual(self.changing(), [])
        self.assertEqual(self.cm.where('UUID-mailtester-4'), ('workspace:1', 'pane:1'))
        self.assertEqual(cmux_split.load(), before)

    def test_tile_dry_run_own_workspace_move_changes_nothing(self):
        self.world([u2.pane(1, 'MGR', 'mailtester-4')], u2.leaf(1))
        self.lanes('mailtester-4', repo=self.repo_b, layout='tile')
        rc, out = self.run_cli('tile', '--dry-run')
        self.assertEqual(out.splitlines()[0],
                         'would move mailtester-4 into a workspace of its own (its project has no manager tab)')
        self.assertEqual(self.changing(), [])
        self.assertEqual(cmux_split.lane('UUID-mailtester-4')['layout'], 'tile')

    def test_tile_dry_run_with_nothing_to_do(self):
        self.world([u2.pane(1, 'MGR'), u2.pane(3, 'a')], STACK)
        self.lanes('a', layout='tile')
        rc, out = self.run_cli('tile', '--dry-run')
        self.assertEqual((rc, out.splitlines()),
                         (0, ["Nothing to tile: every lane already has its own pane in its project's workspace."]))

    def test_close_dry_run_closes_nothing_and_never_asks(self):
        self.world([u2.pane(1, 'MGR'), u2.pane(3, 'a')], STACK)
        which = [{'surface': 'UUID-a', 'surface_ref': 'surface:a', 'workspace': 'workspace:1', 'title': 'a',
                  'role': tabs.LANE_FINISHED, 'action': tabs.CAN_CLOSE, 'why': 'lane g is done'}]
        ask = mock.Mock(side_effect=AssertionError('asked'))
        for names in ((), ('a',)):
            f = io.StringIO()
            with redirect_stdout(f):
                rc = tabs.close(self.b, which, names, ask=ask, dry_run=True)
            self.assertEqual(rc, 0)
            self.assertIn('Dry run: nothing was changed.', f.getvalue())
            if names:
                self.assertIn('would close a', f.getvalue())
        self.assertEqual(self.changing(), [])
        ask.assert_not_called()

    def test_parser_takes_dry_run_for_tile_and_close(self):
        for argv in (['tile', '--dry-run'], ['close', '--dry-run'], ['close', 'x', '--dry-run']):
            self.assertTrue(tabs.parser().parse_args(argv).dry_run)

    # ---- nothing to tile
    def test_nothing_to_tile_when_every_lane_has_its_pane(self):
        lay = {'direction': 'horizontal', 'split': 0.5,
               'children': [u2.leaf(1), {'direction': 'vertical', 'split': 0.5, 'children': [u2.leaf(3), u2.leaf(4)]}]}
        self.world([u2.pane(1, 'MGR'), u2.pane(3, 'a'), u2.pane(4, 'b')], lay)
        self.lanes('a', 'b', layout='tile')
        rc, out = self.run_cli('tile')
        self.assertEqual(rc, 0)
        self.assertIn('Nothing to tile', out)
        self.assertEqual([c for c in self.changing() if c[0] != 'rename-tab'], [])

    # ---- the lane left in the old stack pane is a tile too
    def test_lane_left_alone_in_the_stack_pane_counts_as_tiled(self):
        self.four_stacked()
        rc, _ = self.run_cli('tile')
        self.assertEqual(rc, 0)
        d = cmux_split.load()
        for n in ('fix-a', 'fix-b', 'fix-c', 'fix-gate-sharper'):
            self.assertEqual(d['lanes'][f'UUID-{n}'].get('layout'), 'tile', n)
        # fix-a stayed in pane:3, alone: it gets its name as title now (units on its next paint)
        renamed = {c[c.index('--surface') + 1]: c[-1] for c in self.cm.verbs('rename-tab')}
        self.assertEqual(renamed.get('surface:fix-a'), 'fix-a')

    def test_lone_lane_joins_the_combined_bar(self):
        from nightlane.backends import cmux_tile
        self.four_stacked()
        self.run_cli('tile')
        cmux_tile.note_units('UUID-fix-b', (3, 8))
        bar = cmux_tile.note_units('UUID-fix-a', (2, 4))
        self.assertEqual(bar[1], '2 lanes · 5/12 units')

    def test_a_lane_still_sharing_its_pane_is_not_adopted(self):
        self.four_stacked()
        cmux_tile_heal = __import__('nightlane.backends.cmux_tile', fromlist=['heal']).heal
        cmux_tile_heal(self.b, cap=2)  # only one split allowed: fix-a, fix-c, fix-gate-sharper stay stacked
        d = cmux_split.load()
        self.assertEqual(d['lanes']['UUID-fix-b'].get('layout'), 'tile')
        for n in ('fix-a', 'fix-c', 'fix-gate-sharper'):
            self.assertIsNone(d['lanes'][f'UUID-{n}'].get('layout'), n)

    def test_a_lone_lane_in_a_one_pane_workspace_is_not_adopted(self):
        own = u2.ws_node('workspace:7', 'UUID-WS7', [u2.pane(7, 'solo')], u2.leaf(7))
        self.world([u2.pane(1, 'MGR')], u2.leaf(1), own)
        self.lanes('solo')
        cmux_split_load = cmux_split.load
        __import__('nightlane.backends.cmux_tile', fromlist=['heal']).heal(self.b)
        self.assertIsNone(cmux_split_load()['lanes']['UUID-solo'].get('layout'))


if __name__ == '__main__':
    unittest.main()
