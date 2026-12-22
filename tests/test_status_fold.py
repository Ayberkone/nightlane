"""`nightlane status --all` shows live lanes first, then only the last few finished ones; the rest fold into one
`(+N older finished lanes: nightlane status --all --old)` line. A finished lane whose goal file has gone (worktree
removed after landing) shows the unit count it had when it finished, not `units ?`.
"""
import os, subprocess, sys, tempfile, time, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _w, _wj  # noqa: E402

CORE = os.path.join(os.path.dirname(__file__), '..', 'nightlane', 'core.py')
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))


class StatusFold(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.state = os.path.join(self.tmp, 'state'); os.makedirs(self.state)
        self.env = dict(os.environ, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_NO_NOTIFY='1')
        self.env.pop('CMUX_SURFACE_ID', None)
        self.now = time.time()

    def lane(self, sid, status, age_min, **kw):
        f = os.path.join(self.state, f'{sid}.json')
        _wj(f, dict({'status': status, 'goal': f'/gone/NIGHTLANE-{sid}.md', 'cycle': 2, 'max_cycles': 9}, **kw))
        _w(f[:-5] + '.log', 'x\n')
        for p in (f, f[:-5] + '.log'):
            os.utime(p, (self.now - age_min * 60, self.now - age_min * 60))

    def run_(self, *args):
        r = subprocess.run([sys.executable, CORE, *args], capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def test_live_first_last_five_finished_rest_folded(self):
        for n in range(8):  # f0 is the newest finished lane, f7 the oldest
            self.lane(f'f{n}', 'finished', 10 + n * 60, finished_reason='model reported DONE')
        self.lane('live', 'running', 500)  # older than most finished lanes, still listed first
        out = self.run_('status', '--all')
        lines = out.strip().splitlines()
        self.assertIn('NIGHTLANE-live.md', lines[0], out)
        for n in range(5):
            self.assertIn(f'NIGHTLANE-f{n}.md', out)
        self.assertIn('NIGHTLANE-f0.md', lines[1], out)  # newest finished first
        for n in (5, 6, 7):
            self.assertNotIn(f'NIGHTLANE-f{n}.md', out)
        self.assertIn('+3 older finished lanes: nightlane status --all --old', out)
        old = self.run_('status', '--all', '--old')
        for n in range(8):
            self.assertIn(f'NIGHTLANE-f{n}.md', old)
        self.assertNotIn('older finished', old)

    def test_held_lanes_are_never_folded(self):
        for n in range(6):
            self.lane(f'f{n}', 'finished', 10 + n)
        self.lane('held', 'blocked', 5000)
        out = self.run_('status', '--all')
        self.assertIn('NIGHTLANE-held.md', out.splitlines()[0])

    def test_gone_goal_uses_units_saved_at_finish(self):
        self.lane('saved', 'finished', 10, units=[3, 1, 4])
        self.lane('bare', 'finished', 11)
        out = self.run_('status', '--all')
        self.assertIn('3/4 proven · 1 claimed', out)
        self.assertNotIn('units ?', out)
        self.assertIn('goal file gone', out)

    def test_finish_saves_the_unit_count(self):
        from nightlane import core
        repo = os.path.join(self.tmp, 'repo'); os.makedirs(repo)
        goal = os.path.join(repo, 'NIGHTLANE-g.md')
        _w(goal, '# g\n\n- [ ] U1 a\n- [ ] U2 b\n')
        old = core.units_proof
        try:
            core.units_proof = lambda g, st=None: (1, 0, 2) if g == goal else None
            st = {'goal': goal}
            core.save_units(st)
        finally:
            core.units_proof = old
        self.assertEqual(st['units'], [1, 0, 2])


if __name__ == '__main__':
    unittest.main()
