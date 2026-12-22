"""Each repo's manager is found by its own registration (8 Dec: a top-level `handoff` kept from one repo's manager
named a second repo's manager workspace and group after the first repo); every registered manager's workspace is tended,
not only the one registered last; `supervisor manager --help` prints the usage instead of registering "--help"."""
import io, json, os, sys, unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401
from nightlane import supervisor  # noqa: E402
from nightlane.backends import cmux_group, cmux_home, cmux_tile  # noqa: E402
import test_manager_one_per_project as m1  # noqa: E402

A, B = m1.A, m1.B
STALE = {'manager_surface': 'TB', 'handoff': A + '/docs/PLAN.md',
         'managers': {A: {'surface': 'TA', 'handoff': A + '/docs/PLAN.md'}, B: {'surface': 'TB', 'handoff': None}}}


class Project(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(cmux_group, 'project_of', side_effect=m1.proj)
        p.start()
        self.addCleanup(p.stop)

    def test_registered_repo_beats_a_stale_top_level_handoff(self):
        self.assertEqual(cmux_home.manager_project(STALE), B)

    def test_a_registration_from_before_per_repo_managers_still_uses_its_handoff(self):
        self.assertEqual(cmux_home.manager_project({'manager_surface': 'T', 'handoff': A + '/docs/PLAN.md'}), A)

    def test_every_repo_has_its_view(self):
        got = [(v['manager_surface'], cmux_home.manager_project(v), v['handoff']) for v in cmux_home.views(STALE)]
        self.assertEqual(got, [('TA', A, A + '/docs/PLAN.md'), ('TB', B, None)])

    def test_go_and_tiling_see_every_manager(self):
        with mock.patch.object(cmux_tile, '_queues', return_value=[STALE]):
            self.assertEqual(cmux_tile.managers(), [('TA', A), ('TB', B)])

    def test_tend_home_tends_each_manager(self):
        seen = []
        with mock.patch.object(supervisor, '_tend_one_home', side_effect=lambda v, lanes: seen.append(
                cmux_home.manager_project(v)) or []), mock.patch.object(cmux_home, 'enabled', return_value=True):
            supervisor.tend_home(STALE, [])
        self.assertEqual(seen, [A, B])


class Register(m1.Sandbox):
    def cli(self, args):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = supervisor.set_manager_cli(args)
        return rc, out.getvalue().strip()

    def test_another_repos_handoff_is_not_kept_at_the_top(self):
        with open(self.queue, 'w') as f:
            json.dump({'manager_surface': 'TA', 'handoff': A + '/docs/PLAN.md',
                       'managers': {A: {'surface': 'TA', 'handoff': A + '/docs/PLAN.md'}}}, f)
        with mock.patch('os.getcwd', return_value=B):
            self.assertEqual(self.cli(['TB'])[0], 0)
        q = self.q()
        self.assertNotIn('handoff', q)
        self.assertEqual(q['managers'][A], {'surface': 'TA', 'handoff': A + '/docs/PLAN.md'})
        self.assertEqual(q['managers'][B], {'surface': 'TB', 'handoff': None})

    def test_registering_again_keeps_the_repos_own_file(self):
        with open(self.queue, 'w') as f:
            json.dump({'manager_surface': 'TB', 'managers': {A: {'surface': 'TA', 'handoff': A + '/docs/PLAN.md'},
                                                            B: {'surface': 'TB', 'handoff': None}}}, f)
        self.assertEqual(self.cli(['TA'])[0], 0)  # cwd is in A
        q = self.q()
        self.assertEqual((q['handoff'], q['managers'][A]['handoff']), (A + '/docs/PLAN.md', A + '/docs/PLAN.md'))

    def test_help_prints_the_usage_and_registers_nothing(self):
        for flag, rc in (('--help', 0), ('-h', 0), ('--bogus', 2)):
            got, out = self.cli([flag])
            self.assertEqual(got, rc)
            self.assertIn('usage: nightlane supervisor manager <tab>', out)
        self.assertFalse(os.path.exists(self.queue))


if __name__ == '__main__':
    unittest.main()
