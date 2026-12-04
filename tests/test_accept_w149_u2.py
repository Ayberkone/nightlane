"""fix-accept U2 (W149): the gate's untick restores the unit line exactly, and accept commits the goal file.

The owner's report: the untick left ", tests ccde4df." on U5's line (only `done: <sha>` was cut from the lane's
`done: ccde4df, tests ccde4df.`), and accept left the goal file changed and uncommitted without saying so."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, os, shutil, subprocess, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout

from nightlane import goalfile, rules, settle  # noqa: E402

TODAY = '2026-12-03'
FAIL = [{'unit': 'U5', 'ok': False, 'checks': [(False, 'tests', 'broke')]}]


def git(repo, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.com', GIT_COMMITTER_NAME='t',
               GIT_COMMITTER_EMAIL='t@example.com')
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True,
                          env=env).stdout.strip()


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def write(path, text):
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)


def rejected(sha):
    return f'  - REJECTED(nightlane): tests: broke (at {sha}) — {TODAY}\n'


class StripDone(unittest.TestCase):
    def test_the_whole_note_goes(self):
        for text, want in [
            ('- [x] U5 Title. done: ccde4df, tests ccde4df.', '- [x] U5 Title.'),
            ('- [x] U5 Title. done: `ccde4df`', '- [x] U5 Title.'),
            ('U5 Title. done: abc1234; verify: def5678.', 'U5 Title.'),
            ('U5 Title (done: abc1234).', 'U5 Title.'),
            ('U5 Title. already done: abc1234', 'U5 Title.'),
            ('U5 Title. done: abc1234 — after: U4', 'U5 Title. — after: U4'),
            ('U5 Title (after: U4)', 'U5 Title (after: U4)'),
        ]:
            self.assertEqual(goalfile.strip_done(text), want, text)


class UntickRoundTrip(unittest.TestCase):
    """A unit line ticked the way a lane or `accept` ticks it, then unticked by the gate, is the line it was."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='nl-w149-u2-')
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.goal = os.path.join(self.dir, 'G.md')

    def roundtrip(self, open_unit, ticked_unit, sha='ccde4df'):
        head, tail = '# g\n\n## Units\n\n- [x] U4 Fourth. done: 1111111\n', '- [ ] U6 Sixth.\n\n## Notes\n'
        write(self.goal, head + ticked_unit + tail)
        self.assertEqual(rules.apply(self.goal, FAIL, TODAY)[0]['action'], 'rejected')
        body = open_unit.rstrip('\n') + '\n' + rejected(sha)
        self.assertEqual(read(self.goal), head + body + tail)

    def test_the_reported_lane_tick(self):
        self.roundtrip('- [ ] U5 Fifth thing, tests and all.\n  - verify: `true`\n',
                       '- [x] U5 Fifth thing, tests and all. done: ccde4df, tests ccde4df.\n  - verify: `true`\n')

    def test_text_after_the_title_on_its_line(self):
        self.roundtrip('- [ ] U5 Fifth (after: U4). Plain words.\n',
                       '- [x] U5 Fifth (after: U4). Plain words. done: `ccde4df`\n')

    def test_a_wrapped_title_with_the_note_on_its_last_line(self):
        self.roundtrip('- [ ] U5 The fifth thing, whose title is long enough that it wraps\n'
                       '  onto a second line. after: U4\n  - verify: `true`\n',
                       '- [x] U5 The fifth thing, whose title is long enough that it wraps\n'
                       '  onto a second line. after: U4 done: ccde4df, tests ccde4df.\n  - verify: `true`\n')

    def test_a_note_on_its_own_bullet_goes_with_its_bullet(self):
        self.roundtrip('- [ ] U5 Fifth.\n  - verify: `true`\n',
                       '- [x] U5 Fifth.\n  - verify: `true`\n  - done: ccde4df, tests ccde4df.\n')

    def test_accept_then_untick_gives_the_line_back(self):
        repo = os.path.join(self.dir, 'r')
        os.makedirs(repo)
        git(repo, 'init', '-q')
        git(repo, 'config', 'commit.gpgsign', 'false')
        git(repo, 'config', 'core.hooksPath', os.devnull)
        write(os.path.join(repo, 'a.txt'), 'a\n')
        git(repo, 'add', '-A')
        git(repo, 'commit', '-qm', 'feat: U5 fifth')
        sha = git(repo, 'rev-parse', '--short=7', 'HEAD')
        self.goal = os.path.join(repo, 'G.md')
        unit = '- [ ] U5 The fifth thing, whose title\n  wraps (after: U4).\n  - verify: `true`\n'
        write(self.goal, '# g\n\n' + unit)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(settle.accept(self.goal, 'U5', sha, today=TODAY), 0)
        self.assertIn(f'  wraps (after: U4). done: {sha}\n', read(self.goal))
        rules.apply(self.goal, FAIL, TODAY)
        self.assertEqual(read(self.goal), '# g\n\n' + unit + rejected(sha))


class RejectLeavesNoFragment(unittest.TestCase):
    def test_reject_drops_the_whole_note(self):
        d = tempfile.mkdtemp(prefix='nl-w149-u2-')
        self.addCleanup(shutil.rmtree, d, True)
        goal = os.path.join(d, 'G.md')
        write(goal, '# g\n\n- [x] U5 Fifth. done: ccde4df, tests ccde4df.\n')
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(settle.reject(goal, 'U5', 'no', today=TODAY), 0)
        self.assertEqual(read(goal), f'# g\n\n- [ ] U5 Fifth.\n  - rejected {TODAY}: no\n')
        self.assertIn('its sha ccde4df dropped', out.getvalue())


GOAL = """# goal

## Units

- [ ] U5 Fifth thing.
  - verify: `true`
""" + '  - REJECTED(nightlane): tests: broke (at {sha}) — 2026-12-03\n' * 2 + \
    '  - BLOCKED(nightlane): rejected twice, see above\n'


class AcceptCommits(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(os.path.join(self.repo, 'plans'))
        git(self.repo, 'init', '-q', '-b', 'main')
        git(self.repo, 'config', 'commit.gpgsign', 'false')
        git(self.repo, 'config', 'core.hooksPath', os.devnull)
        git(self.repo, 'config', 'user.name', 't')
        git(self.repo, 'config', 'user.email', 't@example.com')
        self.goal = os.path.join(self.repo, 'plans', 'G.md')
        write(self.goal, GOAL.format(sha='0000000'))
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'goal')
        write(os.path.join(self.repo, 'a.txt'), 'a\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'feat: U5 fifth')
        self.sha = git(self.repo, 'rev-parse', '--short=7', 'HEAD')

    def accept(self):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            self.assertEqual(settle.accept(self.goal, 'U5', self.sha, today=TODAY), 0)
        return out.getvalue()

    def dirty(self):
        return git(self.repo, 'status', '--porcelain')

    def test_on_a_clean_lane_branch_the_goal_file_is_committed(self):
        git(self.repo, 'checkout', '-qb', 'nightlane/fix')
        out = self.accept()
        self.assertEqual(self.dirty(), '')
        subject = git(self.repo, 'log', '-1', '--format=%s')
        self.assertEqual(subject, f'settle: U5 accepted at {self.sha} (nightlane accept)')
        self.assertFalse(subject.startswith('U'))  # never a unit commit
        self.assertEqual(git(self.repo, 'show', '--name-only', '--format=', 'HEAD'), 'plans/G.md')
        self.assertIn(f'committed the goal file on nightlane/fix: ', out)
        self.assertIn('ACCEPTED(owner)', read(self.goal))

    def test_not_a_lane_branch_gives_the_command(self):
        out = self.accept()
        self.assertEqual(self.dirty(), 'M plans/G.md')  # git() strips the leading blank
        line = next(ln for ln in out.splitlines() if 'needs a commit' in ln)
        self.assertIn('main is not a lane branch', line)
        self.assertIn("commit -m 'settle: U5 accepted at", line)
        self.assertTrue(line.rstrip().endswith('-- plans/G.md'))

    def test_other_changes_in_the_tree_are_never_committed(self):
        git(self.repo, 'checkout', '-qb', 'nightlane/fix')
        write(os.path.join(self.repo, 'a.txt'), 'changed\n')
        out = self.accept()
        self.assertIn('1 other changed file in the tree', out)
        self.assertEqual(sorted(self.dirty().split()), ['M', 'M', 'a.txt', 'plans/G.md'])
        self.assertEqual(git(self.repo, 'log', '-1', '--format=%s'), 'feat: U5 fifth')

    def test_nothing_changed_nothing_said(self):
        git(self.repo, 'checkout', '-qb', 'nightlane/fix')
        self.accept()
        out = self.accept()  # the second accept changes no byte
        self.assertIn('VERIFIED', out)
        self.assertNotIn('the goal file', out)
        self.assertEqual(self.dirty(), '')


if __name__ == '__main__':
    unittest.main()
