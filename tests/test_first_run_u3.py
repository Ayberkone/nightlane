"""fix-first-run U3: a goal that was never filled in never runs.

A newcomer ran `init` and then `run` on the goal it wrote, untouched: the lane would have worked all night on
"# <Goal title>" / "U1 First unit.". `run` (also with --dry-run) and `plancheck.check` now refuse a goal that still
has the template's placeholders, in one line naming the first one and its file:line. `--dry-run` prints every
warning a real run would (no permission mode, untracked goal file); it only skips the actions. `init` fills in the
two slots it knows (`<repo>`, `<branch>`) itself.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, re, shutil, subprocess, sys, tempfile, unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, ROOT)
from nightlane import plancheck  # noqa: E402

TEMPLATE = os.path.join(ROOT, 'nightlane', 'templates', 'goal-template.md')
FILLED = """# Fix the parser

Goal: the parser test passes.

Verify-all: `python3 -m unittest discover -s tests`

## HARD RULES
- Work only in `toy` on branch `nightlane/fix`. Commit once per unit: `feat: U<n> <summary>`.
- Decide, don't ask: write one line Decided: <choice> (why; to undo: <how>).

## Units

- [ ] U1 Reproduce the bug with a failing test in `tests/test_parser.py` (names `nightlane/<slug>`)
  - verify: `python3 -m unittest tests.test_parser`
  - AC: the test fails for the right reason
- [ ] U2 Fix it after:U1
  - verify: run Verify-all

<!-- PROGRESS block format:
### <YYYY-MM-DD HH:MM> cycle N — U<n>
-->
"""


def git(cwd, *args):
    subprocess.run(['git', '-C', cwd, *args], check=True, capture_output=True, text=True)


class Detect(unittest.TestCase):
    def test_raw_template_names_title_first(self):
        with open(TEMPLATE) as f:
            hit = plancheck.placeholder(f.read())
        self.assertEqual(hit, (1, '# <Goal title>'))

    def test_filled_goal_passes(self):
        # rule text (`U<n>`, <choice>), backtick spans and the PROGRESS comment are not slots
        self.assertIsNone(plancheck.placeholder(FILLED))

    def test_each_slot_kind(self):
        cases = (
            (FILLED.replace('# Fix the parser', '# <Goal title>'), 1, '# <Goal title>'),
            (FILLED.replace('the parser test passes.', '<one paragraph>.'), 3, '<one paragraph>'),
            (FILLED.replace('`toy`', '`<repo>`'), 8, '<repo>'),
            (FILLED.replace('`nightlane/fix`', '`<branch>`'), 8, '<branch>'),
            (FILLED.replace('the test fails for the right reason', '<acceptance criteria>'), 15,
             '<acceptance criteria>'),
            (FILLED.replace('U2 Fix it after:U1', 'U2 First unit.'), 16, 'U2 First unit.'),
            (FILLED.replace('U2 Fix it after:U1', 'U2 [P] Independent unit after:U1'), 16,
             'U2 [P] Independent unit after:U1'),
        )
        for text, line, slot in cases:
            with self.subTest(slot=slot):
                self.assertEqual(plancheck.placeholder(text), (line, slot))

    def test_message_names_file_and_line(self):
        msg = plancheck.placeholder_text('/x/goal.md', (1, '# <Goal title>'))
        self.assertIn('/x/goal.md:1', msg)
        self.assertIn('# <Goal title>', msg)
        self.assertEqual(len(msg.splitlines()), 1)

    def test_check_stops_on_placeholder(self):
        text = FILLED.replace('the test fails for the right reason', '<acceptance criteria>')
        c = plancheck.check(text, ROOT, run=False)
        self.assertIsNotNone(c.stop)
        self.assertIn('<acceptance criteria>', c.stop)


class Newcomer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.proj = os.path.join(self.tmp, 'toy')
        os.makedirs(self.proj)
        git(self.proj, 'init', '-q', '-b', 'main')
        git(self.proj, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'init')
        home = os.path.join(self.tmp, 'home')
        os.makedirs(home)
        self.env = dict(os.environ, HOME=home, PYTHONPATH=ROOT, NIGHTLANE_NO_NOTIFY='1',
                        NIGHTLANE_STATE_DIR=os.path.join(self.tmp, 'state'),
                        NIGHTLANE_DASHBOARD_DIR=os.path.join(self.tmp, 'dash'))
        for k in ('NIGHTLANE_GOAL_DIR', 'NIGHTLANE_PROTECTED_BRANCHES', 'NIGHTLANE_CONFIG', 'TMUX', 'HERDR_SESSION',
                  'CMUX_WORKSPACE_ID', 'CMUX_SOCKET_PATH', 'NIGHTLANE_BACKEND'):
            self.env.pop(k, None)

    def nl(self, *args):
        return subprocess.run([sys.executable, '-m', 'nightlane', *args], capture_output=True, text=True,
                              env=self.env, cwd=self.proj, timeout=120)

    def goal_from_init(self):
        r = self.nl('init')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rel = os.path.join('.claude', 'plans', 'active', 'NIGHTLANE-main.md')
        return rel, os.path.join(self.proj, rel)

    def test_init_fills_repo_and_branch(self):
        _rel, goal = self.goal_from_init()
        with open(goal) as f:
            text = f.read()
        self.assertIn('Work only in `toy` on branch `nightlane/', text)
        self.assertNotIn('<repo>', text)
        self.assertNotIn('<branch>', text)

    def test_untouched_goal_refused_also_in_dry_run(self):
        rel, _goal = self.goal_from_init()
        for extra in ((), ('--dry-run',)):
            with self.subTest(extra=extra):
                r = self.nl('run', rel, '--worktree', '--backend', 'headless', '--permission-mode', 'auto', *extra)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn(f'{rel}:1', r.stdout)
                self.assertIn('# <Goal title>', r.stdout)
                self.assertNotIn('worktree:', r.stdout)  # refused before anything is set up

    def test_dry_run_prints_the_warnings_a_real_run_would(self):
        git(self.proj, 'switch', '-q', '-c', 'work')
        goal = os.path.join(self.proj, 'goal.md')
        with open(goal, 'w') as f:
            f.write(FILLED)
        r = self.nl('run', 'goal.md', '--backend', 'headless', '--dry-run', '--no-baseline')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('no --permission-mode', r.stdout)
        self.assertIn('the goal file is not committed yet', r.stdout)
        self.assertRegex(r.stdout, re.compile(r'^dry run: nothing started', re.M))


if __name__ == '__main__':
    unittest.main()
