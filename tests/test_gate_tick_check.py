"""When a cycle ticks a unit, nightlane itself checks the tick: the `done:` commit exists and changes more
than the goal/progress files, the unit's `verify:` passes at that commit, and Verify-all has no new failures against
the lane's baseline."""
import os
import subprocess
import sys
import tempfile
import shutil
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (clean NIGHTLANE_* env)
from nightlane import rules  # noqa: E402

PY = sys.executable
VERIFY_ALL = f"{PY} -m unittest discover -s t -p 'test_*.py'"
UNIT_VERIFY = f'{PY} -c "import sys; sys.exit(0 if open(\'a.txt\').read().strip() == \'good\' else 1)"'
TEST_OK = 'import unittest\n\nclass A(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n'
TEST_BAD = 'import unittest\n\nclass B(unittest.TestCase):\n    def test_bad(self):\n        self.assertEqual(1, 2)\n'
CLEAN = {'status': 'done', 'exit': 0, 'failed': [], 'cmd': VERIFY_ALL}


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)


def goal_text(done_sha=None):
    tick = f'- [x] U1 Make a.txt good. done: {done_sha}' if done_sha else '- [ ] U1 Make a.txt good.'
    return (f'# g\n\nVerify-all: `{VERIFY_ALL}`\n\n## Units\n\n{tick}\n  - verify: `{UNIT_VERIFY}`\n'
            f'- [ ] U2 Later.\n')


class Base(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp(prefix='nl-rules-u1-')
        self.addCleanup(shutil.rmtree, self.repo, True)
        git(self.repo, 'init', '-q', '-b', 'main')
        git(self.repo, 'config', 'user.email', 't@example.com')
        git(self.repo, 'config', 'user.name', 't')
        self.goal = os.path.join(self.repo, 'GOAL.md')
        self.progress = os.path.join(self.repo, 'GOAL-PROGRESS.md')
        write(self.goal, goal_text())
        write(self.progress, '# progress\n')
        write(os.path.join(self.repo, 'a.txt'), 'bad\n')
        write(os.path.join(self.repo, 't', 'test_a.py'), TEST_OK)
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', 'start')
        self.start = git(self.repo, 'rev-parse', 'HEAD')
        self.before = rules.ticked(self.goal)

    def commit(self, files, msg='feat: U1 work'):
        for rel, text in files.items():
            write(os.path.join(self.repo, rel), text)
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', msg)
        return git(self.repo, 'rev-parse', 'HEAD')

    def tick(self, sha):
        write(self.goal, goal_text(sha))

    def check(self, baseline=CLEAN):
        return rules.check_cycle(self.goal, self.repo, self.before, since=self.start, baseline=baseline)

    def failed(self, res):
        self.assertEqual(len(res), 1, res)
        return [(c[1], c[2]) for c in res[0]['checks'] if not c[0]]


class GoodTick(Base):
    def test_a_good_tick_passes_every_check(self):
        self.tick(self.commit({'a.txt': 'good\n'}))
        res = self.check()
        self.assertEqual(res[0]['unit'], 'U1')
        self.assertTrue(res[0]['ok'], res)
        self.assertEqual([c[1] for c in res[0]['checks']],
                         ['commit', 'judge', 'tests', 'kept-tests', 'lint', 'secrets', 'deps', 'verify', 'verify-all'])

    def test_nothing_newly_ticked_checks_nothing(self):
        self.assertEqual(self.check(), [])

    def test_a_tick_without_sha_is_matched_by_its_commit_subject(self):
        self.commit({'a.txt': 'good\n'})
        write(self.goal, _fsutil._r(self.goal).replace('- [ ] U1', '- [x] U1'))
        self.assertTrue(self.check()[0]['ok'])

    def test_a_failure_that_was_there_before_the_lane_is_not_new(self):
        self.tick(self.commit({'a.txt': 'good\n', 't/test_b.py': TEST_BAD}))
        old = {'status': 'done', 'exit': 1, 'failed': ['test_b.B.test_bad'], 'cmd': VERIFY_ALL}
        self.assertTrue(self.check(old)[0]['ok'])

    def test_no_finished_baseline_skips_the_verify_all_check_quietly(self):
        self.tick(self.commit({'a.txt': 'good\n', 't/test_b.py': TEST_BAD}))
        for b in (None, {'status': 'running'}, {'status': 'timeout'}):
            res = self.check(b)
            self.assertTrue(res[0]['ok'], (b, res))
            self.assertIn('no baseline', [c for c in res[0]['checks'] if c[1] == 'verify-all'][0][2])


class BadTick(Base):
    def test_no_commit_fails(self):
        write(self.goal, goal_text('deadbee1'))
        self.assertEqual(self.failed(self.check()),
                         [('commit', 'U1 is ticked with done: deadbee1, but no such commit exists')])

    def test_no_sha_and_no_matching_commit_fails(self):
        write(self.goal, goal_text().replace('- [ ] U1', '- [x] U1'))
        self.assertEqual(self.failed(self.check()),
                         [('commit', 'U1 is ticked without a `done: <sha>` and no commit since the lane started '
                                     'starts with U1')])

    def test_a_commit_that_only_changes_the_goal_files_fails(self):
        write(self.goal, goal_text().replace('Later.', 'Later!'))
        sha = self.commit({'GOAL-PROGRESS.md': '# progress\nwork\n'})
        self.tick(sha)
        fails = self.failed(self.check())
        self.assertEqual(fails[0], ('commit', f'commit {sha[:7]} only changes the goal and progress files'))

    def test_a_commit_from_before_the_lane_fails(self):
        self.tick(self.start)
        self.assertEqual(self.failed(self.check())[0],
                         ('commit', f'commit {self.start[:7]} is older than the lane (it started at {self.start[:7]})'))

    def test_a_red_verify_fails(self):
        sha = self.commit({'b.txt': 'x\n'})
        self.tick(sha)
        fails = self.failed(self.check())
        self.assertEqual(len(fails), 1)
        self.assertEqual(fails[0][0], 'verify')
        self.assertTrue(fails[0][1].startswith(f'U1\'s verify command fails at {sha[:7]} (exit 1)'), fails)

    def test_verify_runs_at_the_commit_not_on_the_working_tree(self):
        sha = self.commit({'b.txt': 'x\n'})
        write(os.path.join(self.repo, 'a.txt'), 'good\n')  # uncommitted: must not count
        self.tick(sha)
        self.assertEqual(self.failed(self.check())[0][0], 'verify')

    def test_a_new_verify_all_failure_fails(self):
        self.tick(self.commit({'a.txt': 'good\n', 't/test_b.py': TEST_BAD}))
        fails = self.failed(self.check())
        self.assertEqual(fails, [('verify-all', 'Verify-all has a new failure: test_b.B.test_bad')])

    def test_a_new_failure_without_readable_ids_fails_when_the_baseline_was_green(self):
        self.tick(self.commit({'a.txt': 'good\n', 't/test_c.py': 'import os\nos._exit(3)\n'}))
        fails = self.failed(self.check())
        self.assertEqual(fails[0][0], 'verify-all')
        self.assertIn('passed before the lane started', fails[0][1])

    def test_every_detail_is_one_line(self):
        sha = self.commit({'b.txt': 'x\n', 't/test_b.py': TEST_BAD})
        self.tick(sha)
        for ok, rule, detail in self.check()[0]['checks']:
            self.assertNotIn('\n', detail)


if __name__ == '__main__':
    unittest.main()
