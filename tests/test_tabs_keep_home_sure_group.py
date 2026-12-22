"""keep_home renames, pins or re-orders
the manager's group only when it is surely this project's — the group already has the manager workspace first, or
every member workspace is one nightlane places in this project. Unsure (a workspace it cannot place, or another
project's) → the group is left alone and the supervisor logs one line (not one per tick)."""
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401
from nightlane import supervisor  # noqa: E402
from nightlane.backends import cmux_home, cmux_tile  # noqa: E402
import test_tile_manager_workspace as u6  # noqa: E402

PROJ, OTHER = u6.PROJ, '/work/other'
Q = u6.Q


def proj_of(p):
    return PROJ if p.startswith(PROJ) else OTHER if p.startswith(OTHER) else p


def tree():
    return [u6.ws('workspace:1', 'shopapp ★ talk here', 'all quiet', 'surface:1'),
            u6.ws('workspace:2', 'lane · fix-a', None, 'surface:2'),
            u6.ws('workspace:3', 'my notes', None, 'surface:3')]


class Base(u6.Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(cmux_tile, 'managers', return_value=[])
        p.start()
        self.addCleanup(p.stop)

    def keep(self, groups, lanes=()):
        b = u6.Fake(tree(), groups)
        return cmux_home.keep_home(b, Q, 0, 0, lanes=lanes, project_of=proj_of), b


class Sure(Base):
    def test_anchor_is_manager_owner_group_renamed_and_pinned(self):
        # owner-made group (owner's own notes workspace in it) but the manager is already its first: sure
        g = [u6.group('workspace_group:1', 'my stuff', 'workspace:1', ['workspace:1', 'workspace:3'], pinned=False)]
        done, b = self.keep(g)
        self.assertEqual(done, ['group-name', 'group-pin'])

    def test_every_member_this_projects(self):
        g = [u6.group('workspace_group:1', 'shopapp', 'workspace:2', ['workspace:2', 'workspace:1'], pinned=False)]
        lanes = [('surface:2', {'repo': PROJ + '-wt', 'status': 'running'})]
        done, b = self.keep(g, lanes)
        self.assertEqual(done, ['group-first', 'group-name', 'group-pin'])

    def test_lane_workspace_recorded_by_state(self):
        # the lane tab is gone, but its state says nightlane opened workspace:2 for it
        g = [u6.group('workspace_group:1', 'shopapp', 'workspace:2', ['workspace:2', 'workspace:1'])]
        lanes = [('UUID-gone', {'repo': PROJ, 'workspace': 'UUID-workspace:2', 'status': 'finished'})]
        done, _ = self.keep(g, lanes)
        self.assertEqual(done, ['group-first', 'group-name'])

    def test_loose_manager_joins_sure_group(self):
        g = [u6.group('workspace_group:4', 'shopapp', 'workspace:2', ['workspace:2'])]
        done, b = self.keep(g, [('surface:2', {'cwd': PROJ})])
        self.assertEqual(done, ['group-join', 'group-first', 'group-name'])

    def test_other_manager_of_same_project_counts(self):
        g = [u6.group('workspace_group:1', 'shopapp', 'workspace:3', ['workspace:3', 'workspace:1'])]
        with mock.patch.object(cmux_tile, 'managers', return_value=[('surface:3', PROJ)]):
            done, _ = self.keep(g)
        self.assertEqual(done, ['group-first', 'group-name'])


class Unsure(Base):
    def assertLeft(self, done, b, words):
        self.assertEqual(len(done), 1)
        self.assertTrue(done[0].startswith('group-left: '), done)
        self.assertIn(words, done[0])
        self.assertEqual([c for c in b.changes() if c[0] == 'workspace-group'], [])

    def test_unknown_member_left_alone(self):
        g = [u6.group('workspace_group:1', 'shopapp', 'workspace:3', ['workspace:3', 'workspace:1'], pinned=False)]
        done, b = self.keep(g)
        self.assertLeft(done, b, 'cannot place')

    def test_mixed_projects_left_alone(self):
        g = [u6.group('workspace_group:1', 'work', 'workspace:2', ['workspace:2', 'workspace:1'], pinned=False)]
        done, b = self.keep(g, [('surface:2', {'repo': OTHER + '-wt'})])
        self.assertLeft(done, b, 'other')

    def test_member_with_both_projects_is_mixed(self):
        g = [u6.group('workspace_group:1', 'shopapp', 'workspace:2', ['workspace:2', 'workspace:1'])]
        lanes = [('surface:2', {'repo': PROJ}), ('UUID-x', {'repo': OTHER, 'workspace': 'workspace:2'})]
        done, b = self.keep(g, lanes)
        self.assertLeft(done, b, 'other')

    def test_loose_manager_does_not_join_unsure_group(self):
        g = [u6.group('workspace_group:4', 'shopapp', 'workspace:3', ['workspace:3'])]
        done, b = self.keep(g)
        self.assertLeft(done, b, 'cannot place')
        self.assertFalse(any(c[:2] == ['workspace-group', 'create'] for c in b.changes()))  # no second group

    def test_workspace_name_still_kept(self):
        g = [u6.group('workspace_group:1', 'shopapp', 'workspace:3', ['workspace:3', 'workspace:1'])]
        t = tree()
        t[0]['title'] = 'drifted'
        b = u6.Fake(t, g)
        done = cmux_home.keep_home(b, Q, 0, 0, project_of=proj_of)
        self.assertEqual(done[0], 'name')
        self.assertTrue(done[1].startswith('group-left'))


class Log(Base):
    def test_one_line_not_one_per_tick(self):
        supervisor._GROUP_LEFT.clear()
        g = [u6.group('workspace_group:1', 'shopapp', 'workspace:3', ['workspace:3', 'workspace:1'])]
        b = u6.Fake(tree(), g)
        with mock.patch.object(supervisor, 'bk', return_value=b), mock.patch.object(supervisor, 'slog') as log, \
                mock.patch.object(supervisor, '_project', side_effect=proj_of):
            for _ in range(3):
                supervisor.tend_home(Q, [])
        log.assert_called_once()
        self.assertIn("not sure it is this project's", log.call_args[0][0])
        self.assertIn('cannot place', log.call_args[0][0])
        self.assertNotIn('put back', log.call_args[0][0])

    def test_said_again_after_it_was_fixed(self):
        supervisor._GROUP_LEFT.clear()
        bad = [u6.group('workspace_group:1', 'shopapp ★', 'workspace:3', ['workspace:3', 'workspace:1'])]
        good = [u6.group('workspace_group:1', 'shopapp ★', 'workspace:1', ['workspace:1', 'workspace:3'])]
        with mock.patch.object(supervisor, 'slog') as log, \
                mock.patch.object(supervisor, '_project', side_effect=proj_of):
            for g in (bad, good, bad):
                with mock.patch.object(supervisor, 'bk', return_value=u6.Fake(tree(), g)):
                    supervisor.tend_home(Q, [])
        self.assertEqual(log.call_count, 2)

    def test_tick_passes_lanes(self):
        supervisor._GROUP_LEFT.clear()
        g = [u6.group('workspace_group:1', 'shopapp', 'workspace:2', ['workspace:2', 'workspace:1'])]
        b = u6.Fake(tree(), g)
        lanes = [('surface:2', {'repo': PROJ + '-wt', 'status': 'finished', 'goal': '/nope.md'})]
        with mock.patch.object(supervisor, 'bk', return_value=b), mock.patch.object(supervisor, 'slog') as log, \
                mock.patch.object(supervisor, '_project', side_effect=proj_of):
            done = supervisor.tend_home(Q, lanes)
        self.assertEqual(done, ['group-first', 'group-name'])
        self.assertIn('group-first', log.call_args[0][0])


if __name__ == '__main__':
    unittest.main()
