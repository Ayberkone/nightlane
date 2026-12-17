"""A file the unit's body names counts for the judge (s66). goalfile._annotate dropped `body_lines`, so a parsed unit
carried only its title: a `files:` line under a unit was never seen by rules.check_judge (nor by the drift flag),
while the gate's own tests built units by hand with `body_lines` and passed. nightlane's own notes under a unit
(REJECTED(nightlane) names the very judge file it rejected, `reviewed by nightlane`, …) never count."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, shutil, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import goalfile, rules  # noqa: E402

TEST = 'import unittest\n\nclass T(unittest.TestCase):\n    def test_a(self):\n        self.assertTrue(True)\n'
HEAD = '# g\n\nVerify-all: `python3 -m unittest discover -s tests`\n\n## Units\n\n'


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def write(path, text):
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)


class BodyNames(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp(prefix='nl-body-names-')
        self.addCleanup(shutil.rmtree, self.repo, True)
        git(self.repo, 'init', '-q', '-b', 'main')
        git(self.repo, 'config', 'user.email', 't@example.com')
        git(self.repo, 'config', 'user.name', 't')
        git(self.repo, 'config', 'commit.gpgsign', 'false')

    def commit(self, files, msg):
        for rel, text in files.items():
            write(os.path.join(self.repo, rel), text)
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', msg)
        return git(self.repo, 'rev-parse', 'HEAD')

    def judge(self, body):
        """The goal's U1 (verify: tests.test_x) with `body` under it, parsed as the gate parses it; its commit edits
        tests/test_x.py, U1's own verify test."""
        goal = HEAD + '- [ ] U1 make a.py better\n' + ''.join(f'  {b}\n' for b in body) + \
            '  - verify: `python3 -m unittest tests.test_x`\n'
        start = self.commit({'GOAL.md': goal, 'a.py': 'x = 1\n', 'tests/test_x.py': TEST}, 'start')
        sha = self.commit({'a.py': 'x = 2\n', 'tests/test_x.py': TEST + '# changed\n'}, 'feat: U1 x\n\nno-test: fixture')
        u = goalfile.parse_goal_text(goal)['units'][0]
        return rules.check_judge(self.repo, u, sha, 'GOAL.md', start, 'python3 -m unittest discover -s tests')

    def test_a_parsed_unit_keeps_its_body(self):
        u = goalfile.parse_goal_text(HEAD + '- [ ] U1 x\n  - files: tests/test_x.py\n  - verify: `true`\n')['units'][0]
        self.assertEqual(u['body_lines'], ['- files: tests/test_x.py', '- verify: `true`'])

    def test_a_files_line_under_the_unit_allows_its_judge_file(self):
        ok, rule, detail = self.judge(['- files: tests/test_x.py'])
        self.assertTrue(ok, detail)

    def test_without_the_files_line_the_judge_file_is_locked(self):
        ok, rule, detail = self.judge([])
        self.assertEqual((ok, rule), (False, 'judge'))
        self.assertIn('tests/test_x.py', detail)

    def test_nightlanes_own_notes_never_name_a_file(self):
        for note in ('- REJECTED(nightlane): judge: commit abc1234 edits what judges the tick: tests/test_x.py — 2026-12-16',
                     '- BLOCKED(nightlane): rejected twice: tests/test_x.py',
                     '- reviewed by nightlane: round 1, clean (tests/test_x.py) — 2026-12-16',
                     '- closed by nightlane: final run at abc1234 (tests/test_x.py)',
                     '- rejected 2026-12-16 by the owner: tests/test_x.py'):
            with self.subTest(note=note):
                shutil.rmtree(os.path.join(self.repo, '.git'))
                git(self.repo, 'init', '-q', '-b', 'main')
                git(self.repo, 'config', 'user.email', 't@example.com')
                git(self.repo, 'config', 'user.name', 't')
                git(self.repo, 'config', 'commit.gpgsign', 'false')
                ok, rule, detail = self.judge([note])
                self.assertEqual((ok, rule), (False, 'judge'), note)

    def test_the_drift_flag_reads_the_body_too(self):
        u = goalfile.parse_goal_text(HEAD + '- [ ] U1 x\n  - files: nightlane/thing.py\n')['units'][0]
        self.assertIn('nightlane/thing.py', rules._named(u)[0])


if __name__ == '__main__':
    unittest.main()
