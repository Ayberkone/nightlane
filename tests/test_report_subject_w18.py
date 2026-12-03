"""W18 in the shared proof: a tick without `done: <sha>` is proven when exactly one of the lane's commits has a
subject that starts with its id, so the report, the PR body and the dashboard agree with `nightlane verify`."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt, json, os, shutil, subprocess, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, HERE)
from nightlane import dashboard_data as dd  # noqa: E402
from nightlane import report  # noqa: E402
from _fsutil import _w, _wj  # noqa: E402


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True).stdout.strip()


def iso(t):
    return dt.datetime.fromtimestamp(t).isoformat(timespec='seconds')


def goal(*units):
    return {'units': [dict(id=i, title=t, done=True, sha=s) for i, t, s in units], 'done': len(units)}


class Proof(unittest.TestCase):
    def test_one_subject_match_proves_a_tick_without_sha(self):
        rows = [{'sha': 'a' * 40, 'subject': 'feat: U1 final check'}, {'sha': 'b' * 40, 'subject': 'docs: progress'}]
        pf = report.proof({'start_units': 0}, goal(('U1', 'final check', None)), rows)
        self.assertEqual((pf['proven'], pf['unproven']), (['U1'], []))
        self.assertEqual(pf['matched'], {'U1': 'a' * 40})

    def test_two_matches_or_none_stay_unproven(self):
        rows = [{'sha': 'a' * 40, 'subject': 'feat: U1 one'}, {'sha': 'b' * 40, 'subject': 'fix: U1 two'}]
        st = {'start_units': 0}
        self.assertEqual(report.proof(st, goal(('U1', 'x', None)), rows)['unproven'], ['U1'])
        self.assertEqual(report.proof(st, goal(('U2', 'x', None)), rows)['unproven'], ['U2'])

    def test_a_wrong_sha_is_not_rescued_by_the_subject(self):
        rows = [{'sha': 'a' * 40, 'subject': 'feat: U1 x'}]
        pf = report.proof({'start_units': 0}, goal(('U1', 'x', 'deadbee')), rows)
        self.assertEqual(pf['unproven'], ['U1'])


class Lane(unittest.TestCase):
    """A finished lane: U1 ticked without a sha (its commit's subject is `U1 final check`), U2 ticked with a sha
    git has never seen."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state'); os.makedirs(self.state)
        self.now = time.time()
        repo = os.path.join(self.tmp, 'repo'); os.makedirs(repo)
        git(repo, 'init', '-q'); git(repo, 'config', 'user.email', 't@t'); git(repo, 'config', 'user.name', 't')
        git(repo, 'config', 'commit.gpgsign', 'false')
        _w(os.path.join(repo, 'a'), 'a\n'); git(repo, 'add', '.'); git(repo, 'commit', '-qm', 'base')
        start = git(repo, 'rev-parse', 'HEAD')
        _w(os.path.join(repo, 'b'), 'b\n'); git(repo, 'add', '.'); git(repo, 'commit', '-qm', 'feat: U1 final check')
        self.sha1 = git(repo, 'rev-parse', 'HEAD')
        goal = os.path.join(repo, 'NIGHTLANE-g.md')
        _w(goal, '- [x] U1 a\n- [x] U2 b done: deadbee\n')
        prog = os.path.join(repo, 'NIGHTLANE-g-PROGRESS.md')
        _w(prog, '### x cycle 2 — U2\nResult: done.\n**Next:** nothing left\n')
        self.st = {'status': 'finished', 'goal': goal, 'progress': prog, 'repo': repo, 'start_sha': start,
                   'start_units': 0, 'cycle': 2, 'max_cycles': 6, 'started': iso(self.now - 600),
                   'finished_at': iso(self.now - 60), 'finished_reason': 'model reported DONE'}
        _wj(os.path.join(self.state, 'L1.json'), self.st)

    def test_dashboard_proves_it_and_only_u2_is_claimed(self):
        lane = dd.build(self.state, at=self.now)['lanes'][0]
        self.assertEqual((lane['proven'], lane['claimed']), (['U1'], ['U2']))

    def test_report_row_shows_the_matched_commit(self):
        r = report.lane_report('L1', self.st)
        u1 = next(u for u in r['claimed']['units'] if u['id'] == 'U1')
        self.assertEqual(u1['status'], 'VERIFIED')
        self.assertEqual(u1['commit'], {'sha': self.sha1, 'subject': 'feat: U1 final check'})


if __name__ == '__main__':
    unittest.main()
