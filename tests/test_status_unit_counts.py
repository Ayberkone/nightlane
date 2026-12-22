"""`nightlane status` / `status --all` count units proven / claimed / total, not cycles alone.

proven = a ticked unit whose `done: <sha>` git knows (the same rule as `nightlane verify`).
"""
import os, re, subprocess, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _w, _wj  # noqa: E402

CORE = os.path.join(os.path.dirname(__file__), '..', 'nightlane', 'core.py')


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True).stdout.strip()


class StatusUnits(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.state = os.path.join(self.tmp, 'state'); os.makedirs(self.state)
        self.repo = os.path.join(self.tmp, 'repo'); os.makedirs(self.repo)
        git(self.repo, 'init', '-q')
        git(self.repo, 'config', 'user.email', 't@example.com'); git(self.repo, 'config', 'user.name', 't')
        git(self.repo, 'config', 'commit.gpgsign', 'false')
        self.goal = os.path.join(self.repo, 'NIGHTLANE-x.md')
        _w(self.goal, '# goal\n\n- [ ] U1 a\n- [ ] U2 b\n- [ ] U3 c\n')
        git(self.repo, 'add', '.'); git(self.repo, 'commit', '-qm', 'goal')
        shas = []
        for n in (1, 2):
            _w(os.path.join(self.repo, f'f{n}.txt'), str(n))
            git(self.repo, 'add', '.'); git(self.repo, 'commit', '-qm', f'U{n}')
            shas.append(git(self.repo, 'rev-parse', '--short', 'HEAD'))
        # U3 is ticked with a sha git has never seen: claimed, not proven
        _w(self.goal, f'# goal\n\n- [x] U1 a done: {shas[0]}\n- [x] U2 b done: {shas[1]}\n- [x] U3 c done: deadbee1\n')
        _wj(os.path.join(self.state, 'SURF-U2.json'),
            {'status': 'running', 'goal': self.goal, 'progress': self.goal[:-3] + '-PROGRESS.md',
             'cycle': 3, 'max_cycles': 3})
        self.env = dict(os.environ, NIGHTLANE_STATE_DIR=self.state, CMUX_SURFACE_ID='SURF-U2',
                        NIGHTLANE_NO_NOTIFY='1')

    def run_(self, *args):
        r = subprocess.run([sys.executable, CORE, *args], capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def assert_units(self, out):
        self.assertIn('2/3 proven · 1 claimed', out)
        # the cycle count may stay as a detail, but never a bare 3/3 that reads as "all done"
        self.assertIsNone(re.search(r'(?<!cycle )\b3/3\b', out), out)

    def test_status_all_shows_proven_claimed_total(self):
        out = self.run_('status', '--all')
        self.assert_units(out)
        self.assertIn('cycle 3/3', out)
        self.assertIn('NIGHTLANE-x.md', out)

    def test_status_one_lane_shows_proven_claimed_total(self):
        out = self.run_('status')
        self.assert_units(out)
        self.assertIn('running', out)

    def test_status_json_keeps_the_raw_state(self):
        import json
        st = json.loads(self.run_('status', '--json'))
        self.assertEqual(st['cycle'], 3)

    def test_all_proven_has_no_claimed_part(self):
        sha = git(self.repo, 'rev-parse', '--short', 'HEAD')
        _w(self.goal, f'# goal\n\n- [x] U1 a done: {sha}\n- [ ] U2 b\n- [ ] U3 c\n')
        out = self.run_('status', '--all')
        self.assertIn('1/3 proven', out)
        self.assertNotIn('claimed', out)

    def test_goal_outside_git_proves_nothing(self):
        goal = os.path.join(self.tmp, 'loose.md')
        _w(goal, '# g\n\n- [x] U1 a done: abc1234\n- [ ] U2 b\n')
        _wj(os.path.join(self.state, 'SURF-U2.json'), {'status': 'running', 'goal': goal, 'cycle': 1, 'max_cycles': 9})
        self.assertIn('0/2 proven · 1 claimed', self.run_('status', '--all'))

    def test_unreadable_goal_still_lists_the_lane(self):
        _wj(os.path.join(self.state, 'SURF-U2.json'),
            {'status': 'finished', 'goal': os.path.join(self.tmp, 'gone.md'), 'cycle': 2, 'max_cycles': 9})
        out = self.run_('status', '--all')
        self.assertIn('gone.md', out)
        self.assertIn('finished', out)


if __name__ == '__main__':
    unittest.main()
