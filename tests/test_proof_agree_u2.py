"""W145 U2: a landed lane keeps the proof it had at landing, on every screen. Once `nightlane land` has recorded a
lane as landed, its ticks never drop from VERIFIED to CLAIMED because the branch was deleted, the worktree removed
or the commits squashed. A lane that has not landed keeps the strict rule: what git cannot show is CLAIMED."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, '..')
sys.path.insert(0, ROOT)
from nightlane import core  # noqa: E402
from nightlane import dashboard_data as dd  # noqa: E402
from nightlane import handoff  # noqa: E402
from nightlane import land  # noqa: E402
from nightlane import report  # noqa: E402
from nightlane import verify  # noqa: E402
from _fsutil import _rj, _w, _wj  # noqa: E402

NOW = 1796290000  # a fixed "now": no test here reads the clock
ALL = {'U1': 'VERIFIED', 'U2': 'VERIFIED', 'U3': 'VERIFIED'}
NONE = {'U1': 'CLAIMED', 'U2': 'CLAIMED', 'U3': 'CLAIMED'}
GIT_ENV = {'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t',
           'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1', 'NIGHTLANE_LANG': 'en'}


def iso(t):
    return dt.datetime.fromtimestamp(t).isoformat(timespec='seconds')


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True,
                          env=dict(os.environ, **GIT_ENV)).stdout.strip()


def commit(repo, name, subject):
    _w(os.path.join(repo, name), name + '\n')
    git(repo, 'add', name)
    git(repo, 'commit', '-qm', subject)
    return git(repo, 'rev-parse', 'HEAD')


class Scene(unittest.TestCase):
    """One lane on its own branch: U1 and U2 ticked with `done: <sha>`, U3 proven by its commit subject. The goal
    and progress files live outside the repo (as after `nightlane land` archived them)."""

    def setUp(self):
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        self.tmp = os.path.realpath(base)
        self.state = os.path.join(self.tmp, 'state')
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(self.state)
        os.makedirs(self.repo)
        old_env = {k: os.environ.get(k) for k in GIT_ENV}
        os.environ.update(GIT_ENV)
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in old_env.items()])
        old_state = core.STATE_DIR
        core.STATE_DIR = self.state
        self.addCleanup(setattr, core, 'STATE_DIR', old_state)
        git(self.repo, 'init', '-q', '-b', 'main')
        self.start = commit(self.repo, 'README', 'first')
        git(self.repo, 'checkout', '-qb', 'nightlane/x')
        u1 = commit(self.repo, 'u1', 'feat: U1 the first thing')
        u2 = commit(self.repo, 'u2', 'feat: U2 the second thing')
        commit(self.repo, 'u3', 'feat: U3 the third thing')
        self.head = git(self.repo, 'rev-parse', 'HEAD')
        git(self.repo, 'checkout', '-q', 'main')
        os.makedirs(os.path.join(self.state, 'landed', 'repo'))
        self.goal = os.path.join(self.state, 'landed', 'repo', 'NIGHTLANE-x.md')
        _w(self.goal, f'# x\n\n- [x] U1 thing 1 done: {u1[:8]}\n- [x] U2 thing 2 done: {u2[:8]}\n- [x] U3 thing 3\n')
        prog = os.path.join(self.state, 'landed', 'repo', 'NIGHTLANE-x-PROGRESS.md')
        _w(prog, f'### {iso(NOW - 100)} cycle 1 — U1\nResult: did things.\n')
        self.st = {'status': 'finished', 'goal': self.goal, 'progress': prog, 'repo': self.repo,
                   'branch': 'nightlane/x', 'start_sha': self.start, 'head_sha': self.head, 'start_units': 0,
                   'cycle': 1, 'max_cycles': 4, 'started': iso(NOW - 3600), 'heartbeat': NOW - 5,
                   'finished_at': iso(NOW - 60), 'finished_reason': 'model reported DONE', 'units': [3, 0, 3]}

    # ---- what happens to a lane's commits after it is done

    def squash(self):
        """The lane lands as one new commit on main; its branch and its own commits are gone from git."""
        git(self.repo, 'checkout', '-q', 'main')
        git(self.repo, 'merge', '-q', '--squash', 'nightlane/x')
        git(self.repo, 'commit', '-qm', 'the lane, squashed')
        git(self.repo, 'branch', '-qD', 'nightlane/x')
        git(self.repo, 'reflog', 'expire', '--expire=now', '--all')
        git(self.repo, 'gc', '-q', '--prune=now')
        return git(self.repo, 'rev-parse', 'HEAD')

    def merge(self):
        """The lane lands by a merge commit; its branch is deleted and the checkout sits on another branch."""
        git(self.repo, 'merge', '-q', '--no-ff', '-m', 'Merge nightlane/x', 'nightlane/x')
        sha = git(self.repo, 'rev-parse', 'HEAD')
        git(self.repo, 'branch', '-qD', 'nightlane/x')
        git(self.repo, 'checkout', '-q', '-b', 'elsewhere', self.start)
        return sha

    def save(self):
        _wj(os.path.join(self.state, 'LANE.json'), self.st)

    # ---- the screens, each as {unit: VERIFIED/CLAIMED}

    def screens(self):
        self.save()
        st, out = self.st, {}
        root = core.lane_repo(st, self.goal)
        if root:
            out['verify'] = {r['id']: r['status'] for r in verify.audit(self.goal, root, st=st)['units']}
        r = report.lane_report('LANE', dict(st), self.state)
        out['report'] = {u['id']: u['status'] for u in r['claimed']['units']}
        text = '\n'.join(report.unit_rows(r, report.WORDS['en']))
        out['report text'] = {u: {'✓': 'VERIFIED', '✗': 'CLAIMED'}[m]
                              for m, u in re.findall(r'^  ([✓✗]) (U\d) ', text, flags=re.M)}
        self.assertEqual(dict(re.findall(r'^  [✓✗] (U\d) (VERIFIED|CLAIMED)', text, flags=re.M)), out['report text'])
        lane = dd.build(self.state, at=NOW)['lanes'][0]
        out['board'] = {u['id']: u['status'] for u in lane['run_units']}
        self.board_claimed = lane['claimed']
        self.status = core.units_proof(self.goal, st)
        self.handoff = handoff.block('LANE', dict(st))
        self.report_text = text
        return out

    def agree(self, want):
        got = self.screens()
        for screen, answer in got.items():
            self.assertEqual(answer, want, screen)
        ok = sum(v == 'VERIFIED' for v in want.values())
        self.assertEqual(self.status, (ok, 3 - ok, 3), 'status --all')
        self.assertEqual(sorted(self.board_claimed), sorted(u for u, v in want.items() if v == 'CLAIMED'))
        self.assertIn(f'- Units: {ok} of 3 units ticked this run proven by git', self.handoff)
        return got

    # ---- landed lanes: the proof stands as it was at landing

    def test_a_squashed_landed_lane_stays_verified_on_every_screen(self):
        sha = self.squash()
        self.st['landed'] = {'into': 'main', 'sha': sha, 'repo': self.repo, 'at': iso(NOW - 30)}
        got = self.agree(ALL)
        self.assertIn('verify', got)
        rows = verify.audit(self.goal, self.repo, st=self.st)['units']
        self.assertEqual({r['note'] for r in rows}, {f'proven when the lane landed at {sha[:7]}'})
        self.assertIn(f'landed at {sha[:7]}', self.report_text)

    def test_a_landed_lane_whose_repo_is_gone_stays_verified(self):
        """An older record: no `landed.repo`, the worktree it ran in removed. No git is left to ask."""
        self.st.update(repo=os.path.join(self.tmp, 'gone'), worktree=os.path.join(self.tmp, 'gone'),
                       landed={'into': 'main', 'sha': 'a6ac1b226257', 'at': iso(NOW - 30)})
        got = self.agree(ALL)
        self.assertNotIn('verify', got)  # verify needs a repo; the other screens answer from the landing record
        self.assertIn('✓ U1 VERIFIED', self.report_text)
        self.assertIn('landed at a6ac1b2', self.report_text)

    def test_a_merged_lane_stays_verified_after_its_branch_is_deleted(self):
        """The record's short landed sha is enough: the lane's commits are in the history of the landing commit,
        whatever branch the checkout is on now and although the lane's own branch is gone."""
        sha = self.merge()
        del self.st['head_sha'], self.st['units']
        self.st['landed'] = {'into': 'main', 'sha': sha[:12], 'repo': self.repo, 'at': iso(NOW - 30)}
        self.agree(ALL)
        rows = verify.audit(self.goal, self.repo, st=self.st)['units']
        self.assertEqual([r['reason'] for r in rows], [None] * 3)
        self.assertIsNotNone(rows[0]['commit'])  # git itself still proves it: no landing note needed
        self.assertNotIn('landed at', rows[0]['note'] or '')

    def test_land_keeps_the_proof_it_saw(self):
        """`nightlane land` asks verify before the branch goes and keeps the answer on the record."""
        self.save()
        lane = {'branch': 'nightlane/x', 'lane': 'LANE', 'goal': self.goal}
        git(self.repo, 'checkout', '-q', 'nightlane/x')  # the lane's own checkout, as while it ran
        proven = land.proof_at_landing(lane)
        self.assertEqual(proven, {'LANE': ['U1', 'U2', 'U3']})
        sha = self.squash()
        land.record_landed(lane, 'main', sha, self.state, [], self.repo, proven)
        self.st = _rj(os.path.join(self.state, 'LANE.json'))
        self.assertEqual(self.st['landed']['proven'], ['U1', 'U2', 'U3'])
        self.agree(ALL)

    def test_only_what_was_proven_at_landing_is_kept(self):
        """A tick that was only claimed when the lane landed stays CLAIMED: the kept list decides, per unit."""
        sha = self.squash()
        self.st['landed'] = {'into': 'main', 'sha': sha, 'repo': self.repo, 'at': iso(NOW - 30),
                             'proven': ['U1', 'U3']}
        self.agree({'U1': 'VERIFIED', 'U2': 'CLAIMED', 'U3': 'VERIFIED'})

    def test_an_older_landed_record_with_a_claimed_unit_proves_nothing_by_itself(self):
        """Without the kept list an older record only vouches for a lane that finished with nothing claimed."""
        sha = self.squash()
        self.st.update(units=[2, 1, 3], landed={'into': 'main', 'sha': sha, 'repo': self.repo})
        self.agree(NONE)

    def test_a_tick_added_after_landing_is_not_covered(self):
        sha = self.squash()
        self.st.update(units=[2, 0, 2], landed={'into': 'main', 'sha': sha, 'repo': self.repo})
        self.agree(NONE)

    # ---- a lane that has not landed keeps the strict rule

    def test_an_unlanded_lane_whose_commits_are_gone_is_claimed_everywhere(self):
        self.squash()
        got = self.agree(NONE)
        self.assertIn('verify', got)
        self.assertIn('✗ U1 CLAIMED', self.report_text)

    def test_an_unlanded_lane_on_its_own_branch_is_verified_everywhere(self):
        git(self.repo, 'checkout', '-q', 'nightlane/x')
        self.agree(ALL)

    def test_landed_proven_is_empty_for_a_lane_that_has_not_landed(self):
        self.assertEqual(verify.landed_proven(self.st, ['U1', 'U2', 'U3']), set())
        self.assertEqual(verify.landed_proven(None, ['U1']), set())
        self.assertIsNone(verify.landed_sha({'landed': {'into': 'main', 'sha': 'not a sha'}}))


if __name__ == '__main__':
    unittest.main()
