"""A resumed lane's own earlier commits are its own. Each `nightlane run` recorded its own start (`start_sha`), and
the tick checks called every commit at or before it "older than the lane". When a finished lane was run again on its
branch, a unit ticked with the lane's own run-1 commit was rejected twice and BLOCKED (status-fast R5, 22 Dec: e7e13b6
"older than the lane (it started at 08df017)", where 08df017 was the manager's goal edit before the second run).

A new run that goes on with an earlier run's work (same goal, repo and branch, not landed, started at an ancestor)
now keeps that run's start as `lane_since` / `lane_started`, and the gate counts from it. Any other earlier record
(another branch, a landed lane, an unrelated history) carries nothing."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, os, shutil, subprocess, sys, tempfile, unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')))
from nightlane import core, goalfile, headless, rules, supervisor, verify  # noqa: E402

BRANCH = 'nightlane/x'
STARTED = '2026-12-22T10:00:00'


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)


def goal_text(u1=''):
    return (f'# x\n\nVerify-all: `true`\n\n## Units\n\n- [{"x" if u1 else " "}] U1 Make a.{u1}\n'
            f'- [ ] U2 Make b.\n')


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='nl-since-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.state)
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(self.repo)
        git(self.repo, 'init', '-q', '-b', 'main')
        git(self.repo, 'config', 'user.email', 't@example.invalid')
        git(self.repo, 'config', 'user.name', 'T')
        git(self.repo, 'config', 'commit.gpgsign', 'false')
        write(os.path.join(self.repo, 'README'), 'x\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'base')
        self.base = git(self.repo, 'rev-parse', 'HEAD')
        git(self.repo, 'checkout', '-qb', BRANCH)
        self.goal = os.path.join(self.repo, 'NIGHTLANE-x.md')
        self.commit({self.goal: goal_text()}, 'goal: x')
        self.first = git(self.repo, 'rev-parse', 'HEAD')  # run 1 starts here
        self.own = self.commit({os.path.join(self.repo, 'pkg', 'a.py'): 'A = 1\n'}, 'fix: U1 make a')
        self.resume = self.commit({self.goal: goal_text() + '\nManager: go on.\n'}, 'goal: manager note')
        p = mock.patch.object(core, 'STATE_DIR', self.state)
        p.start()
        self.addCleanup(p.stop)

    def commit(self, files, msg):
        for path, text in files.items():
            write(path, text)
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', msg)
        return git(self.repo, 'rev-parse', 'HEAD')

    def prev(self, **kw):
        st = {'status': 'finished', 'goal': self.goal, 'repo': self.repo, 'branch': BRANCH, 'start_sha': self.first,
              'head_sha': self.own, 'started': STARTED, 'cycle': 3}
        st.update(kw)
        return st

    def new(self, **kw):
        st = {'status': 'running', 'goal': self.goal, 'repo': self.repo, 'branch': BRANCH, 'start_sha': self.resume,
              'started': '2026-12-22T19:05:00', 'cycle': 1}
        st.update(kw)
        return st

    def unit(self, sha):
        write(self.goal, goal_text(f' done: {sha[:8]}'))
        return goalfile.parse_goal_text(goal_text(f' done: {sha[:8]}'))['units'][0]


class GateCountsFromTheFirstStart(Base):
    def test_the_resumed_runs_own_start_called_its_commit_older(self):
        # what status-fast R5 met: the second run's own start makes the run-1 commit "older than the lane"
        ok, rule, detail = rules.check_commit(self.repo, self.unit(self.own), 'NIGHTLANE-x.md', self.resume)
        self.assertFalse(ok)
        self.assertIn('older than the lane', detail)

    def test_a_resumed_run_keeps_the_first_start_and_its_commit_passes(self):
        st = self.new()
        self.assertEqual(core.carry_lane_start(st, self.prev()), self.first)
        self.assertEqual((st['lane_since'], st['lane_started']), (self.first, STARTED))
        self.assertEqual(core.gate_since(st), self.first)
        ok, rule, detail = rules.check_commit(self.repo, self.unit(self.own), 'NIGHTLANE-x.md', core.gate_since(st))
        self.assertTrue(ok, detail)
        self.assertEqual(detail, f'commit {self.own[:7]} changes 1 file')  # its own, not "already done before"

    def test_a_third_run_keeps_the_first_runs_start(self):
        st = self.new()
        core.carry_lane_start(st, self.prev(start_sha=self.own, head_sha=self.resume, lane_since=self.first,
                                            lane_started=STARTED, started='2026-12-22T15:00:00'))
        self.assertEqual((st['lane_since'], st['lane_started']), (self.first, STARTED))

    def test_a_commit_from_before_the_first_start_is_still_older(self):
        st = self.new()
        core.carry_lane_start(st, self.prev())
        ok, _, detail = rules.check_commit(self.repo, self.unit(self.base), 'NIGHTLANE-x.md', core.gate_since(st))
        self.assertFalse(ok)
        self.assertEqual(detail, f'commit {self.base[:7]} is older than the lane (it started at {self.first[:7]})')

    def test_check_ticks_hands_the_gate_the_first_start(self):
        self.unit(self.own)
        st = self.new(ticked_before=[], lane_since=self.first, lane_started=STARTED, surface='lane')
        with mock.patch.object(rules, 'check_cycle', return_value=[]) as cc:
            core.check_ticks(st, 'lane')
        args, kw = cc.call_args
        self.assertEqual(args[3], self.first)
        self.assertEqual(kw['since_ts'], core.iso_epoch(STARTED))

    def test_a_run_with_nothing_carried_counts_from_its_own_start(self):
        self.unit(self.own)
        st = self.new(ticked_before=[], surface='lane')
        with mock.patch.object(rules, 'check_cycle', return_value=[]) as cc:
            core.check_ticks(st, 'lane')
        args, kw = cc.call_args
        self.assertEqual(args[3], self.resume)
        self.assertEqual(kw['since_ts'], core.iso_epoch('2026-12-22T19:05:00'))


class NothingElseCarries(Base):
    def assertNoCarry(self, prev, **new):
        st = self.new(**new)
        self.assertIsNone(core.carry_lane_start(st, prev))
        self.assertNotIn('lane_since', st)
        self.assertNotIn('lane_started', st)
        self.assertEqual(core.gate_since(st), st['start_sha'])

    def test_no_earlier_record(self):
        self.assertNoCarry(None)

    def test_a_landed_lane(self):
        self.assertNoCarry(self.prev(landed={'sha': 'a' * 40}))

    def test_a_live_lane(self):
        for status in core.LIVE:
            self.assertNoCarry(self.prev(status=status))

    def test_another_branch_goal_or_repo(self):
        self.assertNoCarry(self.prev(branch='nightlane/y'))
        self.assertNoCarry(self.prev(goal=os.path.join(self.repo, 'NIGHTLANE-y.md')))
        self.assertNoCarry(self.prev(repo=self.tmp))

    def test_a_start_outside_this_history(self):
        git(self.repo, 'checkout', '-qb', 'other', self.base)
        elsewhere = self.commit({os.path.join(self.repo, 'b.py'): 'B = 1\n'}, 'other work')
        git(self.repo, 'checkout', '-q', BRANCH)
        self.assertNoCarry(self.prev(start_sha=elsewhere))
        self.assertNoCarry(self.prev(start_sha='f' * 40))  # a sha git does not know
        self.assertNoCarry(self.prev(start_sha='abc1234'))  # not a full sha

    def test_a_branch_made_again_from_the_base(self):
        # the earlier run never landed; its branch was deleted and made again from the base: its head is not here
        gone = self.commit({os.path.join(self.repo, 'pkg', 'gone.py'): 'G = 1\n'}, 'fix: U2 on the old branch')
        git(self.repo, 'branch', '-qm', BRANCH, 'old')
        git(self.repo, 'checkout', '-qb', BRANCH, self.base)
        self.commit({self.goal: goal_text()}, 'goal: x again')
        now = git(self.repo, 'rev-parse', 'HEAD')
        self.assertNoCarry(self.prev(start_sha=self.base, head_sha=gone), start_sha=now)
        self.assertNoCarry(self.prev(start_sha=self.base, head_sha='nope'), start_sha=now)  # a head that is no sha

    def test_an_older_record_without_a_head_still_carries(self):
        st = self.new()
        prev = self.prev()
        del prev['head_sha']
        self.assertEqual(core.carry_lane_start(st, prev), self.first)

    def test_the_same_start(self):
        self.assertNoCarry(self.prev(start_sha=self.resume))

    def test_a_new_run_with_no_branch(self):
        self.assertNoCarry(self.prev(), branch=None)


class BothStartPathsCarry(Base):
    def test_headless_start(self):
        sid = headless.lane_id(self.goal)
        core.save(dict(self.prev(), surface=sid), sid)
        runner = mock.Mock()
        runner.run.return_value = 0
        out = io.StringIO()
        with mock.patch.object(headless, 'runner_for', return_value=runner), \
                mock.patch.object(core, 'keep_awake'), mock.patch('sys.stdin', io.StringIO()):
            rc = headless.cli([self.goal, '--cwd', self.repo, '--no-baseline', '--agent-cmd', 'true'], out)
        self.assertEqual(rc, 0, out.getvalue())
        st = core.load(sid)
        self.assertEqual((st['start_sha'], st['lane_since'], st['lane_started']), (self.resume, self.first, STARTED))
        with open(os.path.join(self.state, f'{sid}.log')) as f:
            self.assertIn(f'the lane started at {self.first[:12]} in an earlier run on this branch', f.read())

    def test_tab_start(self):
        core.save(dict(self.prev(), surface='tab-old'), 'tab-old')
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.repo)
        out = io.StringIO()
        with mock.patch.dict(os.environ, {'NIGHTLANE_LANE': 'tab-new', 'NIGHTLANE_NO_CAFFEINATE': '1',
                                          'HOME': self.tmp}), \
                mock.patch.object(supervisor, 'ensure'), redirect_stdout(out), redirect_stderr(io.StringIO()):
            rc = core.cli(['start', self.goal, '--for', '1h', '--no-baseline'])
        self.assertEqual(rc, 0, out.getvalue())
        st = core.load('tab-new')
        self.assertEqual((st['start_sha'], st['lane_since'], st['lane_started']), (self.resume, self.first, STARTED))


class TheAuditUsesTheFirstStart(unittest.TestCase):
    def test_lane_refs_start_is_the_first_runs(self):
        a, c = 'a' * 40, 'c' * 40
        self.assertEqual(verify.lane_refs({'lane_since': a, 'start_sha': c})[0], a)
        self.assertEqual(verify.lane_refs({'start_sha': c})[0], c)


if __name__ == '__main__':
    unittest.main()
