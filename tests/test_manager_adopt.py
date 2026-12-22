"""The tab that starts a lane becomes the manager when there is none (or the named one is gone).

`supervisor.adopt_manager` is run in a subprocess with a temp state dir and a fake cmux whose `tree` lists the
tabs that exist; `nightlane run --dry-run` shows the line and changes nothing."""
import json, os, stat, subprocess, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _rj, _w, _wj  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAKE_CMUX = '''#!/bin/sh
echo "$@" >> "$FAKE_DIR/calls"
if [ "$1" = tree ]; then cat "$FAKE_DIR/tree" 2>/dev/null; exit 0; fi
exit 0
'''
ADOPT = ('import sys; from nightlane import supervisor as s; '
         'r = s.adopt_manager(lane=sys.argv[1] or None, dry=sys.argv[2] == "1"); print(r or "-")')


class AdoptManager(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.fake = os.path.join(self.tmp, 'fake'); os.makedirs(self.fake)
        exe = os.path.join(self.fake, 'cmux'); _w(exe, FAKE_CMUX); os.chmod(exe, os.stat(exe).st_mode | stat.S_IEXEC)
        self.state = os.path.join(self.tmp, 'state'); os.makedirs(os.path.join(self.state, 'supervisor'))
        self.env = dict(os.environ, HOME=self.tmp, NIGHTLANE_STATE_DIR=self.state,
                        NIGHTLANE_DASHBOARD_DIR=os.path.join(self.tmp, 'dash'), CMUX_BUNDLED_CLI_PATH=exe,
                        FAKE_DIR=self.fake, NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_SUP_NO_DAEMON='1',
                        NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_LANG='en', PYTHONPATH=ROOT)
        for k in ('CMUX_SURFACE_ID', 'TMUX', 'TMUX_PANE', 'HERDR_ENV', 'HERDR_PANE_ID', 'NIGHTLANE_LANE',
                  'NIGHTLANE_BACKEND'):
            self.env.pop(k, None)
        self.queue = os.path.join(self.state, 'supervisor', 'queue.json')

    def tabs(self, *ids):
        _w(os.path.join(self.fake, 'tree'), json.dumps({'windows': [{'workspaces': [{'surfaces': [
            {'id': i} for i in ids]}]}]}))

    def adopt(self, tab='HERE', lane='', dry=False, cwd=None):
        env = dict(self.env)
        if tab:
            env['CMUX_SURFACE_ID'] = tab
        r = subprocess.run([sys.executable, '-c', ADOPT, lane, '1' if dry else '0'], capture_output=True, text=True,
                           env=env, cwd=cwd or self.tmp)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def q(self):
        return _rj(self.queue) if os.path.exists(self.queue) else {}

    def test_unset_manager_is_set_to_this_tab_with_one_line(self):
        out = self.adopt()
        self.assertEqual(out, 'This tab is now the manager: finished lanes report here (handoff file: '
                              f'{os.path.join(self.state, "handoff.md")}).')
        self.assertEqual(self.q()['manager_surface'], 'HERE')
        self.assertEqual(self.q()['tabs']['HERE']['backend'], 'cmux')

    def test_a_manager_tab_that_is_gone_is_replaced(self):
        _wj(self.queue, {'manager_surface': 'OLD', 'handoff': os.path.join(self.tmp, 'mine.md')})
        self.tabs('HERE', 'OTHER')
        out = self.adopt()
        self.assertIn('This tab is now the manager', out)
        self.assertIn(os.path.join(self.tmp, 'mine.md'), out)  # the manager's own handoff file stays
        self.assertEqual(self.q()['manager_surface'], 'HERE')

    def test_a_gone_managers_handoff_file_from_another_repo_is_not_inherited(self):
        # The old manager's handoff file lives in another repo (its private plan); a lane started here must not
        # report into it: the new manager gets the state dir's handoff.md.
        other = os.path.join(self.tmp, 'otherrepo'); os.makedirs(other)
        here = os.path.join(self.tmp, 'thisrepo'); os.makedirs(here)
        _wj(self.queue, {'manager_surface': 'OLD', 'handoff': os.path.join(other, 'PLAN.md')})
        self.tabs('HERE')
        out = self.adopt(cwd=here)
        self.assertEqual(out, 'This tab is now the manager: finished lanes report here (handoff file: '
                              f'{os.path.join(self.state, "handoff.md")}).')
        self.assertNotIn('handoff', self.q())
        self.assertEqual(self.q()['manager_surface'], 'HERE')

    def test_a_dry_run_does_not_name_another_repos_handoff_file(self):
        other = os.path.join(self.tmp, 'otherrepo'); os.makedirs(other)
        here = os.path.join(self.tmp, 'thisrepo'); os.makedirs(here)
        _wj(self.queue, {'manager_surface': 'OLD', 'handoff': os.path.join(other, 'PLAN.md')})
        self.tabs('HERE')
        out = self.adopt(cwd=here, dry=True)
        self.assertIn(os.path.join(self.state, 'handoff.md'), out)
        self.assertEqual(self.q()['handoff'], os.path.join(other, 'PLAN.md'))  # dry: nothing changed

    def test_a_live_manager_is_kept_and_nothing_is_printed(self):
        _wj(self.queue, {'manager_surface': 'OLD'})
        self.tabs('HERE', 'OLD')
        self.assertEqual(self.adopt(), '-')
        self.assertEqual(self.q()['manager_surface'], 'OLD')

    def test_a_manager_whose_tab_cannot_be_checked_is_kept(self):
        _wj(self.queue, {'manager_surface': 'OLD'})  # no tree → the backend cannot say → keep it
        self.assertEqual(self.adopt(), '-')
        self.assertEqual(self.q()['manager_surface'], 'OLD')

    def test_no_tab_id_changes_nothing(self):
        self.assertEqual(self.adopt(tab=None), '-')
        self.assertNotIn('manager_surface', self.q())

    def test_a_tab_that_is_itself_a_lane_is_never_the_manager(self):
        self.assertEqual(self.adopt(lane='HERE'), '-')  # `start`: this tab becomes the lane
        _wj(os.path.join(self.state, 'HERE.json'), {'status': 'running', 'goal': '/x/NIGHTLANE-a.md'})
        self.assertEqual(self.adopt(), '-')
        self.assertNotIn('manager_surface', self.q())

    def test_already_the_manager_prints_nothing(self):
        _wj(self.queue, {'manager_surface': 'HERE'})
        self.assertEqual(self.adopt(), '-')

    def test_dry_run_says_so_and_changes_nothing(self):
        self.assertTrue(self.adopt(dry=True).startswith('This tab would become the manager'))
        self.assertNotIn('manager_surface', self.q())

    def test_supervisor_manager_still_wins(self):
        self.adopt()
        r = subprocess.run([sys.executable, '-m', 'nightlane', 'supervisor', 'manager', 'CHOSEN'],
                           capture_output=True, text=True, env=self.env, cwd=self.tmp)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.q()['manager_surface'], 'CHOSEN')

    def test_run_dry_run_prints_the_line(self):
        goal = os.path.join(self.tmp, 'NIGHTLANE-demo.md'); _w(goal, '# demo\n\n- [ ] U1 a\n')
        # A dry run names the hand-over only when a manager is registered (here: one that is gone)
        # or another lane of the repo is live; a quiet first run says nothing about managers
        _wj(self.queue, {'manager_surface': 'OLD'})
        self.tabs('HERE')
        env = dict(self.env, CMUX_SURFACE_ID='HERE')
        r = subprocess.run([sys.executable, '-m', 'nightlane', 'run', goal, '--dry-run', '--allow-protected'],
                           capture_output=True, text=True, env=env, cwd=self.tmp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('This tab would become the manager: finished lanes report here', r.stdout)
        self.assertEqual(self.q()['manager_surface'], 'OLD')  # dry: nothing changed


if __name__ == '__main__':
    unittest.main()
