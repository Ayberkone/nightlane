"""Managers are registered per repo.

Two repos share one state dir. `supervisor manager <tab> <handoff file>` records the repo of the hand-off file (else
of the cwd); each repo keeps its own manager. A lane's repo is its base repo (a worktree resolves to its main
checkout). An old single registration without a repo keeps working: its repo comes from the hand-off file's path.
Everything runs in subprocesses with a temp HOME, a temp state dir and a fake cmux."""
import json, os, stat, subprocess, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _rj, _w, _wj  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAKE_CMUX = '''#!/bin/sh
if [ "$1" = tree ]; then cat "$FAKE_DIR/tree" 2>/dev/null; exit 0; fi
exit 0
'''
PY = ('import json, sys; from nightlane import supervisor as s; q = s.jload(s.QUEUE, {}); '
      'print(json.dumps({"managers": s.managers(q), "home": [s.lane_home(json.loads(a)) for a in sys.argv[1:]]}))')


def git(*args, cwd):
    subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True,
                   env=dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t', GIT_COMMITTER_NAME='t',
                            GIT_COMMITTER_EMAIL='t@t'))


class ManagersPerRepo(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.fake = os.path.join(self.tmp, 'fake'); os.makedirs(self.fake)
        exe = os.path.join(self.fake, 'cmux'); _w(exe, FAKE_CMUX); os.chmod(exe, os.stat(exe).st_mode | stat.S_IEXEC)
        _w(os.path.join(self.fake, 'tree'), json.dumps({'windows': [{'workspaces': [{'surfaces': [
            {'id': i} for i in ('TA', 'TB', 'TC')]}]}]}))
        self.state = os.path.join(self.tmp, 'state'); os.makedirs(os.path.join(self.state, 'supervisor'))
        self.env = dict(os.environ, HOME=self.tmp, NIGHTLANE_STATE_DIR=self.state,
                        NIGHTLANE_DASHBOARD_DIR=os.path.join(self.tmp, 'dash'), CMUX_BUNDLED_CLI_PATH=exe,
                        FAKE_DIR=self.fake, NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_SUP_NO_DAEMON='1',
                        NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_LANG='en', PYTHONPATH=ROOT, NIGHTLANE_BACKEND='cmux')
        for k in ('CMUX_SURFACE_ID', 'TMUX', 'TMUX_PANE', 'HERDR_ENV', 'HERDR_PANE_ID', 'NIGHTLANE_LANE'):
            self.env.pop(k, None)
        self.queue = os.path.join(self.state, 'supervisor', 'queue.json')
        self.a, self.b = os.path.join(self.tmp, 'repo-a'), os.path.join(self.tmp, 'repo-b')
        for r in (self.a, self.b):
            os.makedirs(os.path.join(r, 'docs'))
            git('init', '-q', '-b', 'main', cwd=r)
            _w(os.path.join(r, 'docs', 'PLAN.md'), '# plan\n')
            git('add', '-A', cwd=r)
            git('commit', '-qm', 'init', cwd=r)
        self.wt = os.path.join(self.tmp, 'wt-b')
        git('worktree', 'add', '-q', '-b', 'lane', self.wt, cwd=self.b)

    def sup(self, *args, cwd=None):
        r = subprocess.run([sys.executable, '-m', 'nightlane', 'supervisor', *args], capture_output=True, text=True,
                           env=self.env, cwd=cwd or self.tmp, stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout + r.stderr

    def look(self, *lanes):
        r = subprocess.run([sys.executable, '-c', PY, *[json.dumps(x) for x in lanes]], capture_output=True,
                           text=True, env=self.env, cwd=self.tmp)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_two_repos_each_keep_their_own_manager(self):
        pa, pb = os.path.join(self.a, 'docs', 'PLAN.md'), os.path.join(self.b, 'docs', 'PLAN.md')
        self.assertEqual(self.sup('manager', 'TA', pa)[0], 0)
        rc, out = self.sup('manager', 'TB', pb)
        self.assertEqual(rc, 0, out)
        self.assertNotIn('TA', out)  # B's manager does not replace A's
        m = self.look()['managers']
        self.assertEqual(m, {self.a: {'surface': 'TA', 'handoff': pa}, self.b: {'surface': 'TB', 'handoff': pb}})

    def test_a_handoff_file_in_a_worktree_counts_for_its_main_checkout(self):
        pw = os.path.join(self.wt, 'docs', 'PLAN.md')
        self.assertEqual(self.sup('manager', 'TB', pw)[0], 0)
        self.assertEqual(self.look()['managers'], {self.b: {'surface': 'TB', 'handoff': pw}})

    def test_without_a_handoff_file_the_repo_is_the_cwd(self):
        self.assertEqual(self.sup('manager', 'TA', cwd=os.path.join(self.a, 'docs'))[0], 0)
        self.assertEqual(self.look()['managers'], {self.a: {'surface': 'TA', 'handoff': None}})

    def test_a_tab_moved_to_another_repo_leaves_the_first(self):
        self.sup('manager', 'TA', os.path.join(self.a, 'docs', 'PLAN.md'))
        self.sup('manager', 'TA', os.path.join(self.b, 'docs', 'PLAN.md'), '--yes')
        self.assertEqual(list(self.look()['managers']), [self.b])

    def test_the_same_repo_gets_a_new_manager(self):
        pa = os.path.join(self.a, 'docs', 'PLAN.md')
        self.sup('manager', 'TA', pa)
        rc, out = self.sup('manager', 'TC', pa, '--yes')
        self.assertEqual(rc, 0, out)
        self.assertIn('TA', out)  # the change is said
        self.assertEqual(self.look()['managers'], {self.a: {'surface': 'TC', 'handoff': pa}})

    def test_an_old_single_registration_takes_its_repo_from_the_handoff_path(self):
        pa = os.path.join(self.a, 'docs', 'PLAN.md')
        _wj(self.queue, {'manager_surface': 'TA', 'handoff': pa})
        self.assertEqual(self.look()['managers'], {self.a: {'surface': 'TA', 'handoff': pa}})
        # registering B's manager keeps A's
        self.sup('manager', 'TB', os.path.join(self.b, 'docs', 'PLAN.md'))
        self.assertEqual(sorted(self.look()['managers']), sorted([self.a, self.b]))
        self.assertEqual(self.look()['managers'][self.a]['surface'], 'TA')

    def test_an_old_registration_without_handoff_or_project_has_no_repo(self):
        _wj(self.queue, {'manager_surface': 'TA'})
        self.assertEqual(self.look()['managers'], {})

    def test_a_lanes_repo_is_its_base_repo(self):
        home = self.look({'repo': self.wt, 'worktree': self.wt, 'goal': os.path.join(self.wt, 'g.md')},
                         {'repo': self.a, 'goal': os.path.join(self.a, 'g.md')},
                         {'goal': os.path.join(self.b, 'docs', 'g.md')})['home']
        self.assertEqual(home, [self.b, self.a, self.b])

    def test_status_lists_each_manager_with_its_repo(self):
        self.sup('manager', 'TA', os.path.join(self.a, 'docs', 'PLAN.md'))
        self.sup('manager', 'TB', os.path.join(self.b, 'docs', 'PLAN.md'))
        rc, out = self.sup('status')
        self.assertEqual(rc, 0, out)
        self.assertIn(f'manager TA · repo {self.a} · handoff', out)
        self.assertIn(f'manager TB · repo {self.b} · handoff', out)
        self.assertEqual(_rj(self.queue)['managers'][self.b]['surface'], 'TB')


if __name__ == '__main__':
    unittest.main()
