"""fix-gate-sharper U4 (W107): lessons across nights. At finish and land, the `Learned:` lines of the lane's progress
file are merged (deduped, newest first, at most 40 lines) into `.nightlane/LESSONS.md` in the repo's main checkout,
kept out of git with an info/exclude line; the cycle prompts tell the agent to read it first when it exists."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, shutil, subprocess, sys, tempfile, types, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import core, lessons, run  # noqa: E402

PROGRESS = """# Nightlane progress

### 2026-12-01 22:40 cycle 1 — U1
Result: did U1
Learned: tests pass mock.Mock() as namespaces.
Learned: the nudge test fails at base.

### 2026-12-01 23:20 cycle 2 — U2
Result: did U2
Learned: none
Learned: COLUMNS leaks into the gate's Verify-all.
"""


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)


class Parse(unittest.TestCase):
    def test_newest_entry_first_empty_ones_skipped(self):
        self.assertEqual(lessons.learned(PROGRESS), [
            "COLUMNS leaks into the gate's Verify-all.",
            'tests pass mock.Mock() as namespaces.', 'the nudge test fails at base.'])

    def test_merge_dedupes_and_caps(self):
        got = lessons.merge(['New one', 'Old  `one`'], ['old one.', 'older'], cap=40)
        self.assertEqual(got, ['New one', 'Old  `one`', 'older'])
        self.assertEqual(len(lessons.merge([f'n{i}' for i in range(30)], [f'o{i}' for i in range(30)])), 40)
        self.assertEqual(lessons.merge(['a'], [f'o{i}' for i in range(50)])[:2], ['a', 'o0'])


class Repo(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(self.repo)
        git(self.repo, 'init', '-q', '-b', 'main')
        git(self.repo, 'config', 'user.email', 't@t')
        git(self.repo, 'config', 'user.name', 't')
        write(os.path.join(self.repo, 'a.txt'), 'a\n')
        git(self.repo, 'add', '.')
        git(self.repo, 'commit', '-qm', 'init')
        self.wt = os.path.join(self.tmp, 'wt')
        git(self.repo, 'worktree', 'add', '-q', '-b', 'nightlane/x', self.wt)
        self.progress = os.path.join(self.wt, '.claude', 'plans', 'NIGHTLANE-x-PROGRESS.md')
        write(self.progress, PROGRESS)
        self.lessons = os.path.join(self.repo, '.nightlane', 'LESSONS.md')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_promote_from_a_worktree_goes_to_the_main_checkout(self):
        p, n = lessons.promote(self.progress, self.wt)
        self.assertEqual(p, self.lessons)
        self.assertEqual(n, 3)
        with open(p) as f:
            text = f.read()
        self.assertEqual(lessons.existing(text)[0], "COLUMNS leaks into the gate's Verify-all.")
        self.assertFalse(os.path.exists(os.path.join(self.wt, '.nightlane', 'LESSONS.md')))
        # kept out of git, in the shared info/exclude
        self.assertEqual(git(self.repo, 'status', '--porcelain'), '')
        self.assertEqual(git(self.repo, 'check-ignore', '.nightlane/LESSONS.md'), '.nightlane/LESSONS.md')

    def test_second_lane_newest_first_and_idempotent(self):
        lessons.promote(self.progress, self.wt)
        other = os.path.join(self.tmp, 'other-PROGRESS.md')
        write(other, '### x\nLearned: a brand new gotcha\nLearned: the nudge test fails at base\n')
        _, n = lessons.promote(other, self.repo)
        self.assertEqual(n, 1)
        with open(self.lessons) as f:
            got = lessons.existing(f.read())
        self.assertEqual(got[0], 'a brand new gotcha')
        self.assertEqual(len(got), 4)
        self.assertEqual(lessons.promote(other, self.repo), (self.lessons, 0))
        with open(self.lessons) as f:
            self.assertEqual(lessons.existing(f.read()), got)

    def test_tracked_file_gets_no_exclude_line(self):
        write(self.lessons, lessons.HEADER + '- committed lesson\n')
        git(self.repo, 'add', '.nightlane/LESSONS.md')
        git(self.repo, 'commit', '-qm', 'lessons')
        lessons.promote(self.progress, self.wt)
        ex = os.path.join(self.repo, '.git', 'info', 'exclude')
        text = ''
        if os.path.exists(ex):
            with open(ex) as f:
                text = f.read()
        self.assertNotIn('LESSONS', text)
        with open(self.lessons) as f:
            self.assertIn('committed lesson', f.read())

    def test_no_learned_lines_writes_nothing(self):
        write(self.progress, '### x\nResult: ok\n')
        self.assertEqual(lessons.promote(self.progress, self.wt), (None, 0))
        self.assertFalse(os.path.exists(self.lessons))
        self.assertEqual(lessons.promote(os.path.join(self.tmp, 'missing.md'), self.wt), (None, 0))

    def test_prompts_name_the_file_only_when_it_has_lessons(self):
        goal = os.path.join(self.wt, '.claude', 'plans', 'NIGHTLANE-x.md')
        write(goal, '# g\n')
        st = {'cycle': 2, 'max_cycles': 5, 'goal': goal, 'progress': self.progress, 'repo': self.wt}
        a = types.SimpleNamespace(allow_push=False)
        self.assertNotIn('LESSONS', core.resume_prompt(st))
        lessons.promote(self.progress, self.wt)
        line = f'Read {self.lessons} first'
        self.assertIn(line, core.resume_prompt(st))
        self.assertLess(core.resume_prompt(st).index(line), core.resume_prompt(st).index('do the NEXT ONE unit'))
        orig = run.lane_args
        run.lane_args = lambda _a: []
        try:
            self.assertIn(line, run.first_prompt(a, goal, 'cmux', 'nightlane'))
        finally:
            run.lane_args = orig

    def test_finish_promotes(self):
        st = {'cycle': 3, 'max_cycles': 5, 'goal': os.path.join(self.wt, 'g.md'), 'progress': self.progress,
              'repo': self.wt, 'status': 'running'}
        from unittest import mock
        with mock.patch.object(core, 'notify'), mock.patch.object(core, 'save'), \
                mock.patch.object(core, 'save_units'), mock.patch.object(core, 'event'), \
                mock.patch.object(core, 'finish_head', return_value=''), \
                mock.patch.object(core, 'finish_pr', return_value=''), \
                mock.patch('nightlane.handoff.write', return_value=False):
            core.finish(st, 'test', 'goal met')
        self.assertTrue(os.path.isfile(self.lessons))


if __name__ == '__main__':
    unittest.main()
