"""Review fixes for tiled lanes. (1) A tab `run` adopts as manager has no hand-off file; its project is saved
when it becomes the manager, so the manager workspace name, `nightlane go`, the live description, one manager per project and tiling into "its
project's workspace" work for it too. (2) After heal
moves a lane, its pill, log lines and the combined bar follow the lane to the workspace in its record, never the
workspace saved in its state at start (which may be another project's)."""
import json, os, subprocess, sys, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401
from nightlane import supervisor  # noqa: E402
from nightlane.backends import cmux, cmux_home, cmux_split, cmux_tile  # noqa: E402
import test_manager_one_per_project as u8  # noqa: E402
import test_tile_self_heal as u5  # noqa: E402

A = u8.A


class AdoptedManagerHasAProject(u8.Sandbox):
    def test_adopted_tab_saves_its_project(self):
        out = supervisor.adopt_manager(env={'CMUX_SURFACE_ID': 'HERE'})
        self.assertTrue(out)
        q = self.q()
        self.assertEqual(q['manager_surface'], 'HERE')
        self.assertNotIn('handoff', q)
        self.assertEqual(q['manager_project'], A)
        self.assertEqual(cmux_home.manager_project(q), A)

    def test_handoff_still_wins(self):
        q = {'manager_surface': 'X', 'handoff': u8.B + '/docs/PLAN.md', 'manager_project': A}
        self.assertEqual(cmux_home.manager_project(q), u8.B)

    def test_no_project_known_is_none(self):
        self.assertIsNone(cmux_home.manager_project({'manager_surface': 'X'}))

    def test_managers_lists_an_adopted_manager(self):
        with mock.patch.object(cmux_tile, '_queues', return_value=[{'manager_surface': 'M', 'manager_project': A}]):
            self.assertEqual(cmux_tile.managers(), [('M', A)])

    def test_second_tab_of_an_adopted_managers_project_is_told(self):
        with open(self.queue, 'w') as f:
            json.dump({'manager_surface': 'OLD', 'manager_project': A}, f)
        out = supervisor.adopt_manager(env={'CMUX_SURFACE_ID': 'HERE'})
        self.assertIn('The manager of alpha is tab OLD', out)


class Rec(cmux.CmuxBackend):
    def __init__(self):
        self.calls = []

    def run(self, *a, timeout=None):
        self.calls.append(list(a))
        return subprocess.CompletedProcess(a, 0, '', '')

    def ws_of(self, verb):
        return [c[c.index('--workspace') + 1] for c in self.calls if c[0] == verb]


class PillFollowsTheLane(unittest.TestCase):
    def lane(self, rec):
        p = mock.patch.object(cmux_split, 'lane', return_value=rec)
        p.start()
        self.addCleanup(p.stop)
        q = mock.patch.object(cmux_tile, 'note_units', return_value=(0.5, '1 lane · 4/8 units'))
        q.start()
        self.addCleanup(q.stop)

    def test_moved_tile_paints_where_its_record_says(self):
        self.lane({'key': 'nightlane-x', 'layout': 'tile', 'workspace': 'workspace:9', 'moved': True})
        b = Rec()
        b.set_status('workspace:1', 'running · x · U 4/8', progress=0.5, label='4/8 units', target='surface:5')
        b.log_line('workspace:1', 'x: hi', target='surface:5')
        b.clear_status('workspace:1', target='surface:5')
        self.assertEqual(b.ws_of('set-status'), ['workspace:9'])
        self.assertEqual(set(b.ws_of('set-progress')), {'workspace:9'})
        self.assertEqual(b.ws_of('log'), ['workspace:9'])
        self.assertEqual(b.ws_of('clear-status'), ['workspace:9'])

    def test_a_lane_never_moved_keeps_the_saved_workspace(self):
        self.lane({'key': 'nightlane-x', 'layout': 'tile', 'workspace': 'workspace:9'})
        b = Rec()
        b.set_status('workspace:1', 'running', target='surface:5')
        self.assertEqual(b.ws_of('set-status'), ['workspace:1'])

    def test_no_record_keeps_the_saved_workspace(self):
        self.lane(None)
        b = Rec()
        b.set_status('workspace:1', 'running', target='surface:5')
        b.log_line('workspace:1', 'hi', target='surface:5')
        self.assertEqual(b.ws_of('set-status'), ['workspace:1'])
        self.assertEqual(b.ws_of('log'), ['workspace:1'])

    def test_record_without_workspace_keeps_the_saved_one(self):
        self.lane({'key': 'nightlane-x', 'layout': 'own', 'workspace': None, 'moved': True})
        b = Rec()
        b.set_status('workspace:1', 'running', target='surface:5')
        self.assertEqual(b.ws_of('set-status'), ['workspace:1'])



class HealMarksMoved(u5.Heal):
    """The u5 heal world; only the tests below run here (the inherited ones run in test_tile_self_heal)."""

    def test_a_project_move_marks_the_record_moved(self):
        u5.Heal.test_a_lane_of_another_project_moves_to_its_managers_workspace(self)
        self.assertTrue(cmux_split.lane('UUID-mailtester-4').get('moved'))

    def test_an_own_workspace_move_marks_the_record_moved(self):
        u5.Heal.test_without_a_manager_for_its_project_it_gets_its_own_workspace(self)
        self.assertTrue(cmux_split.lane('UUID-mailtester-4').get('moved'))

    def test_a_split_inside_the_same_workspace_is_not_a_move(self):
        u5.Heal.test_a_lane_stacked_on_the_manager_pane_splits_off(self)
        self.assertFalse(cmux_split.lane('UUID-a').get('moved'))


for _n in [n for n in dir(u5.Heal) if n.startswith('test_')]:
    setattr(HealMarksMoved, _n, None)


if __name__ == '__main__':
    unittest.main()
