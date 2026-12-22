"""Heal step 2 (split-off of stacked lanes) and
_adopt_lone (a lone lane counts as a tile) act only in nightlane-owned workspaces — one holding a registered manager,
or one nightlane opened for a lane. A helper chat or any other owner workspace is never re-tiled."""
import json, os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _w  # noqa: E402
from nightlane.backends import cmux_split, cmux_tile  # noqa: E402
import test_tile_not_stack as u2  # noqa: E402
import test_tile_self_heal as u5  # noqa: E402

STACK = {'direction': 'horizontal', 'split': 0.5, 'children': [u2.leaf(1), u2.leaf(3)]}
HELPER = {'direction': 'horizontal', 'split': 0.5, 'children': [u2.leaf(7), u2.leaf(8)]}


class U5(u5.Heal):
    def __getattribute__(self, name):  # the inherited self-heal tests run in their own module
        if name.startswith('test_') and name not in type(self).__dict__:
            return lambda: None
        return super().__getattribute__(name)

    def helper_world(self):
        """workspace:1 = the manager's; workspace:9 = the owner's helper chat, where two lanes were tiled from
        (rule 2: the starting tab's workspace) and stacked in one pane next to the chat."""
        helper = u2.ws_node('workspace:9', 'UUID-WS9', [u2.pane(7, 'HELP'), u2.pane(8, 'h1', 'h2')], HELPER)
        self.world([u2.pane(1, 'MGR')], u2.leaf(1), helper)

    def lanes_in(self, ws, *names, layout=None):
        d = cmux_split.load()
        for n in names:
            rec = {'key': f'nightlane:{n}', 'ids': [f'UUID-{n}', f'surface:{n}'], 'workspace': ws,
                   'cwd': os.path.join(self.repo_a, 'wt')}
            if layout:
                rec['layout'] = layout
            for i in rec['ids']:
                d['lanes'][i] = rec
        cmux_split.save(d)

    # ---- owned workspaces
    def test_the_managers_workspace_is_owned(self):
        self.helper_world()
        owned = cmux_tile.owned_workspaces(self.cm.tree, cmux_split.load())
        self.assertIn('workspace:1', owned)
        self.assertNotIn('workspace:9', owned)
        self.assertNotIn('workspace:2', owned)

    def test_a_workspace_nightlane_opened_for_a_lane_is_owned(self):
        self.helper_world()
        _w(os.path.join(self.sd, 'UUID-solo.json'),
           json.dumps({'goal': 'g.md', 'status': 'running', 'launcher': 'run', 'workspace': 'UUID-WS9'}))
        self.assertIn('workspace:9', cmux_tile.owned_workspaces(self.cm.tree, cmux_split.load()))

    def test_a_lane_tiled_into_a_chat_does_not_make_the_chat_owned(self):
        self.helper_world()
        self.lanes_in('workspace:9', 'h1')
        # nightlane start in the tiled tab records the workspace it runs in: the chat's
        _w(os.path.join(self.sd, 'UUID-h1.json'),
           json.dumps({'goal': 'g.md', 'status': 'running', 'launcher': 'run', 'workspace': 'UUID-WS9'}))
        self.assertNotIn('workspace:9', cmux_tile.owned_workspaces(self.cm.tree, cmux_split.load()))

    def test_a_lane_started_from_an_owner_chat_does_not_make_it_owned(self):
        self.helper_world()
        _w(os.path.join(self.sd, 'UUID-x.json'),
           json.dumps({'goal': 'g.md', 'status': 'running', 'workspace': 'UUID-WS9'}))  # no launcher: owner's chat
        self.assertNotIn('workspace:9', cmux_tile.owned_workspaces(self.cm.tree, cmux_split.load()))

    def test_a_lane_moved_to_its_own_workspace_makes_it_owned(self):
        self.helper_world()
        self.lanes_in('workspace:9', 'h1', layout='own')
        self.assertIn('workspace:9', cmux_tile.owned_workspaces(self.cm.tree, cmux_split.load()))

    # ---- heal step 2
    def test_stacked_lanes_in_a_helper_chat_workspace_are_not_split_off(self):
        self.helper_world()
        self.lanes_in('workspace:9', 'h1', 'h2', layout='tile')
        self.assertEqual(self.heal(), [])
        self.assertEqual(self.cm.moved(), [])
        self.assertEqual(self.heal(retry=True), [])  # `nightlane tabs tile` neither
        self.assertEqual(self.heal(dry_run=True), [])

    def test_stacked_lanes_in_the_managers_workspace_still_split_off(self):
        self.world([u2.pane(1, 'MGR'), u2.pane(3, 'a', 'b')], STACK)
        self.lanes('a', 'b')
        self.assertEqual([(m['name'], m['kind']) for m in self.heal()], [('b', 'pane')])

    def test_both_at_once_only_the_owned_workspace_heals(self):
        helper = u2.ws_node('workspace:9', 'UUID-WS9', [u2.pane(7, 'HELP'), u2.pane(8, 'h1', 'h2')], HELPER)
        self.world([u2.pane(1, 'MGR'), u2.pane(3, 'a', 'b')], STACK, helper)
        self.lanes('a', 'b')
        self.lanes_in('workspace:9', 'h1', 'h2', layout='tile')
        self.assertEqual([m['name'] for m in self.heal()], ['b'])
        self.assertEqual(self.cm.moved(), ['surface:b'])

    def test_stacked_lanes_in_a_workspace_nightlane_opened_split_off(self):
        self.helper_world()
        self.lanes_in('workspace:9', 'h1', 'h2', layout='tile')
        _w(os.path.join(self.sd, 'UUID-solo.json'),
           json.dumps({'goal': 'g.md', 'status': 'running', 'launcher': 'run', 'workspace': 'workspace:9'}))
        self.assertEqual([m['name'] for m in self.heal()], ['h2'])

    # ---- _adopt_lone
    def test_a_lone_stacked_lane_in_a_helper_chat_is_not_adopted(self):
        self.helper_world()
        self.cm.wss()[-1]['panes'][1]['surfaces'].pop()  # h2 gone: h1 alone in its pane next to the chat
        self.lanes_in('workspace:9', 'h1')  # stack record, no layout
        self.assertEqual(self.heal(), [])
        self.assertIsNone(cmux_split.lane('UUID-h1').get('layout'))

    def test_a_lone_stacked_lane_in_the_managers_workspace_is_still_adopted(self):
        self.world([u2.pane(1, 'MGR'), u2.pane(3, 'a')], STACK)
        self.lanes('a')
        self.heal()
        self.assertEqual(cmux_split.lane('UUID-a').get('layout'), 'tile')


if __name__ == '__main__':
    unittest.main()
