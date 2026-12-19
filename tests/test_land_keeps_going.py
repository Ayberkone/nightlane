"""A land in progress counts as work, and a plan note never fails it.

(1) 18 Dec: the supervisor nudged a manager "nothing has run for 376 min" while two `nightlane land` checks were
running for its repo. The idle-manager nudge counted a lane's reply, a resume, nightlane's own checks and a busy
command, but not a running land, which holds (or waits for) a machine-wide test slot whose ticket names the landed
branch. A land holding or waiting for a slot now keeps its lane's repo busy and `supervisor status` names it; a land
that ended long ago (its ticket left by a dead pid) does not.

(2) `nightlane land` failed with "<base> moved during the check" after a 15–25 min suite when the base had moved only
by a manager's plan note: the land had to be typed again and the suite ran again. A base moved only by commits that
touch no file the merge changes is now merged into the checked merge, with one line saying so; a move touching a file
the lane changes still refuses as before.

Fake clock, fake tabs, slot tickets and git repos in temp dirs; no real tab, no sleep, no land of a real repo."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, subprocess, unittest
from unittest import mock

import test_land_merge as lm  # noqa: E402  module import: its test classes must not run twice
import test_supervisor_busy_means_working as bm  # noqa: E402
from nightlane import slots, supervisor  # noqa: E402

T0, iso = bm.T0, bm.h1.iso
git, write = lm.git, lm.write
CMD = 'python3 -m unittest discover -s tests'


class Clock:
    """slots' clock, fixed at the supervisor's fake time, so a ticket's `since` is as old as the test says."""

    def __init__(self, now):
        self.now = now

    def time(self):
        return self.now

    def time_ns(self):
        self.now += 1e-6  # ticket names stay in order
        return int(self.now * 1e9)

    def monotonic(self):
        return self.now

    def sleep(self, s):
        raise AssertionError('slots slept in a test')


class Stop(Exception):
    pass


def dead_pid():
    p = subprocess.Popen(['true'])
    p.wait()
    return p.pid


class LandKeepsRepoBusy(bm.Base):
    """(1) a land of a lane of this repo, holding or waiting for a test slot, is work for the idle-manager nudge."""

    def setUp(self):
        super().setUp()
        self.slots = os.path.join(self.tmp, 'slots')
        os.makedirs(self.slots)
        for p in (mock.patch.dict(os.environ, NIGHTLANE_SUITE_SLOTS_DIR=self.slots, NIGHTLANE_SUITE_SLOTS='1'),
                  mock.patch.object(slots, 'time', Clock(T0))):
            p.start(); self.addCleanup(p.stop)
        # lane A finished an hour ago; the manager is landing its branch now
        self.lanes = [('A', {'status': 'finished', 'goal': os.path.join(self.tmp, 'NIGHTLANE-a.md'),
                             'branch': 'nightlane/a', 'finished_at': iso(T0 - 3600)})]

    def slot(self, label, **kv):
        return slots.Slot(label, say=lambda m: None, n=1, cwd=self.tmp, **kv)

    def land_slot(self, **kv):  # as land.land takes it: the landed branch and the lane id it found
        return self.slot(f'land nightlane/a: {CMD}', branch='nightlane/a', **kv)

    def line(self):
        lines = supervisor.nudge_lines(self.mem, self.now)
        self.assertEqual(len(lines), 1, lines)
        return lines[0]

    def test_a_land_holding_a_test_slot_keeps_the_repo_busy_18_dec(self):
        with self.land_slot(lane='A'):
            self.run_for(T0, 40, self.lanes)
            self.assertEqual(self.wakes, [])
            self.assertIn('busy: land nightlane/a (checking)', self.line())

    def test_a_land_that_names_only_its_branch_keeps_the_repo_busy(self):
        with self.land_slot(lane=''):
            self.run_for(T0, 40, self.lanes)
        self.assertEqual(self.wakes, [])

    def test_a_land_waiting_for_a_test_slot_keeps_the_repo_busy(self):
        seen = []

        def look(_poll):  # the land's wait loop: look once, then leave it
            self.run_for(T0, 40, self.lanes)
            seen.append(self.line())
            raise Stop

        with self.slot('lane B: Verify-all', lane='B'):  # another lane's suite holds the only slot
            with self.assertRaises(Stop):
                with self.land_slot(lane='', sleep=look):
                    self.fail('the land got a slot that another run holds')
        self.assertEqual(self.wakes, [])
        self.assertIn('busy: land nightlane/a (waiting for a test slot)', seen[0])

    def test_another_lanes_suite_is_no_land_of_this_repo(self):
        with self.slot('lane B: Verify-all', lane='B'):  # B is no lane of this manager
            self.run_for(T0, 25, self.lanes)
        self.assertEqual(len(self.wakes), 1, self.wakes)

    def test_a_land_that_ended_long_ago_does_not_keep_the_repo_busy(self):
        gone = dead_pid()
        rec = {'pid': gone, 'label': f'land nightlane/a: {CMD}', 'since': T0 - 7200, 'lane': 'A', 'cwd': self.tmp,
               'branch': 'nightlane/a', 'kind': 'land'}
        for name in ('slot-0.lock', f'wait-{(T0 - 7200) * 10**9:020d}-{gone}.json'):
            with open(os.path.join(self.slots, name), 'w') as f:
                json.dump(rec, f)
        self.run_for(T0, 25, self.lanes)
        self.assertEqual(len(self.wakes), 1, self.wakes)
        self.assertIn('nothing working for', self.line())


def commit_in_base(repo, files, runs):
    """A check.py that passes and, while it runs, commits `files` ({rel: text}) in the base checkout: the
    manager's commit landing on the base mid-check. Each run adds a line to `runs`."""
    lines = ['import os, subprocess, sys', f'open({runs!r}, "a").write("run\\n")']
    for rel, text in files.items():
        path = os.path.join(repo, rel)
        lines += [f'os.makedirs({os.path.dirname(path)!r}, exist_ok=True)',
                  f'open({path!r}, "w").write({text!r})',
                  f'subprocess.run(["git", "-C", {repo!r}, "add", {rel!r}], check=True)',
                  f'subprocess.run(["git", "-C", {repo!r}, "commit", "-qm", "plan: " + {rel!r}], check=True)']
    return '\n'.join(lines + ['sys.exit(0)']) + '\n'


class BaseMovedDuringCheck(lm.LandCase):
    """(2) a base moved only by commits outside the merge is merged in; a move touching a merged file still refuses."""

    def setUp(self):
        super().setUp()
        write(os.path.join(self.repo, 'docs', 'private', 'PLAN.md'), '# plan\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'plan')
        self.runs = os.path.join(self.tmp, 'runs')

    def lane_committing(self, files, touch=()):
        wt = self.lane()
        write(os.path.join(wt, 'check.py'), commit_in_base(self.repo, files, self.runs))
        for rel in touch:
            write(os.path.join(wt, rel), 'lane change\n')
        git(wt, 'add', '-A')
        git(wt, 'commit', '-qm', 'feat: U2 check commits in the base')
        return wt

    def nruns(self):
        with open(self.runs) as f:
            return len(f.read().splitlines())

    def test_a_plan_note_committed_mid_check_is_merged_in_without_a_new_check(self):
        self.lane_committing({'docs/private/PLAN.md': '# plan\n- a hand-off\n'})
        old = self.sha('base')
        rc, out = self.land('nightlane/demo')
        self.assertEqual(rc, 0, out)
        self.assertIn('✓ landed nightlane/demo into base', out)
        self.assertIn('base moved by 1 commit touching only docs/private/PLAN.md; merged it in without a new check',
                      out)
        self.assertNotIn('moved during the check', out)
        self.assertEqual(self.nruns(), 1)  # the suite ran once
        subjects = git(self.repo, 'log', '--format=%s', f'{old}..base').splitlines()
        self.assertIn('plan: docs/private/PLAN.md', subjects)  # the manager's commit is kept
        self.assertTrue(any(x.startswith('Merge nightlane/demo: U1 demo thing') for x in subjects), subjects)
        plan = git(self.repo, 'log', '-1', '--format=%H', '--grep', 'plan: docs/private', 'base')
        self.assertEqual(git(self.repo, 'log', '-1', '--format=%P', 'base').split()[0], plan)  # rebuilt on the move
        self.assertTrue(os.path.exists(os.path.join(self.repo, 'demo.txt')))  # the checkout moved too
        with open(os.path.join(self.repo, 'docs', 'private', 'PLAN.md')) as f:
            self.assertIn('a hand-off', f.read())
        self.assertEqual(git(self.repo, 'status', '--porcelain', '--untracked-files=no'), '')
        self.assertEqual(self.temp_worktrees(), [])

    def test_two_unrelated_commits_say_how_many(self):
        self.lane_committing({'docs/private/PLAN.md': '# plan\n- a hand-off\n',
                              'NIGHTLANE-other.md': '# another lane\n'})
        rc, out = self.land('nightlane/demo')
        self.assertEqual(rc, 0, out)
        self.assertIn('base moved by 2 commits touching only', out)
        self.assertIn('merged them in without a new check', out)
        self.assertEqual(self.nruns(), 1)

    def test_a_move_touching_a_file_the_lane_changes_still_refuses(self):
        self.lane_committing({'README': 'manager edit\n'}, touch=('README',))
        rc, out = self.land('nightlane/demo')
        self.assertEqual(rc, 1, out)
        self.assertIn('base moved during the check', out)
        self.assertIn('nightlane land nightlane/demo', out)
        self.assertEqual(git(self.repo, 'log', '-1', '--format=%s', 'base'), 'plan: README')  # only its own commit
        self.assertFalse(os.path.exists(os.path.join(self.repo, 'demo.txt')))

    def test_one_shared_file_among_unrelated_commits_still_refuses(self):
        self.lane_committing({'docs/private/PLAN.md': '# plan\n- a hand-off\n', 'README': 'manager edit\n'},
                             touch=('README',))
        rc, out = self.land('nightlane/demo')
        self.assertEqual(rc, 1, out)
        self.assertIn('base moved during the check', out)
        self.assertNotIn('merged it in', out)
        self.assertFalse(os.path.exists(os.path.join(self.repo, 'demo.txt')))

    def test_a_base_no_checkout_has_moves_by_update_ref(self):
        # the base is checked out nowhere: the plan commit lands on it by plumbing, the land moves it by update-ref
        git(self.repo, 'checkout', '-q', '-b', 'elsewhere')
        script = '\n'.join([
            'import subprocess, sys',
            f'open({self.runs!r}, "a").write("run\\n")',
            'g = lambda *a, **k: subprocess.run(["git", "-C", %r, *a], check=True, text=True,' % self.repo,
            '                                   capture_output=True, **k).stdout.strip()',
            'blob = g("hash-object", "-w", "--stdin", input="# plan\\n- a hand-off\\n")',
            'g("read-tree", "base")',
            'g("update-index", "--cacheinfo", "100644,%s,docs/private/PLAN.md" % blob)',
            'tree = g("write-tree")',
            'g("read-tree", "HEAD")',
            'c = g("commit-tree", tree, "-p", "base", "-m", "plan: docs/private/PLAN.md")',
            'g("update-ref", "refs/heads/base", c)',
            'sys.exit(0)']) + '\n'
        wt = self.lane()
        write(os.path.join(wt, 'check.py'), script)
        git(wt, 'add', '-A')
        git(wt, 'commit', '-qm', 'feat: U2 check commits in the base')
        rc, out = self.land('nightlane/demo')
        self.assertEqual(rc, 0, out)
        self.assertIn('base moved by 1 commit touching only docs/private/PLAN.md; merged it in', out)
        self.assertEqual(self.nruns(), 1)
        self.assertIn('a hand-off', git(self.repo, 'show', 'base:docs/private/PLAN.md'))
        self.assertEqual(git(self.repo, 'show', 'base:demo.txt'), 'work')


if __name__ == '__main__':
    unittest.main()
