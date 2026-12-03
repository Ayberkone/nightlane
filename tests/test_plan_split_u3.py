"""wave6 U3: `nightlane plan "<idea>"` without --agent writes a goal that runs — the idea split into small steps,
every step's verify: able to pass, and the test command guessed from the repo (pytest, npm, go, cargo, make)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, subprocess, sys, tempfile, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from nightlane import goalfile, plan  # noqa: E402


def write(path, text=''):
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)


class Split(unittest.TestCase):
    def test_steps_are_split_on_then_semicolon_and_a_new_verb(self):
        self.assertEqual(
            plan.split_idea('add a --json flag to the export command and a --csv flag, then document both in the '
                            'README'),
            ['add a --json flag to the export command and a --csv flag', 'document both in the README'])
        self.assertEqual(plan.split_idea('Fix the login crash; add a retry to the sync job.'),
                         ['Fix the login crash', 'add a retry to the sync job'])
        self.assertEqual(plan.split_idea('add a --json flag to export, show a progress bar and fix the exit code'),
                         ['add a --json flag to export', 'show a progress bar', 'fix the exit code'])

    def test_one_step_stays_one(self):
        for idea in ('search and replace in the editor', 'add a --json flag to export',
                     'write a function that takes a key and a value', 'copy and paste the text'):
            with self.subTest(idea=idea):
                self.assertEqual(plan.split_idea(idea), [idea])

    def test_at_most_eight_steps(self):
        idea = '; '.join(f'add flag {i}' for i in range(12))
        self.assertEqual(len(plan.split_idea(idea)), 8)


class Template(unittest.TestCase):
    def test_every_unit_can_pass_its_verify(self):
        """A unit whose verify runs the suite must not ask for a failing test: it could never be proven."""
        for idea in ('add a --json flag to export', 'fix the crash; add a retry, then document it'):
            with self.subTest(idea=idea):
                text = plan.render(idea, 'make test')
                self.assertEqual(plan.validate(text), [])
                self.assertNotIn('failing test', text.split('## Units')[1].split('<!--')[0])

    def test_each_step_is_its_own_unit(self):
        text = plan.render('fix the login crash; add a retry to the sync job, then document both in the README',
                           'npm test')
        g = goalfile.parse_goal_text(text)
        titles = [u['title'] for u in g['units']]
        self.assertEqual(len(titles), 4)  # 3 steps + final check; a step already covers the docs
        self.assertIn('Fix the login crash', titles[0])
        self.assertIn('Add a retry to the sync job', titles[1])
        self.assertIn('Document both in the README', titles[2])
        # W20: `;` does not order, `then` does: U3 waits for both
        self.assertEqual([u['after'] for u in g['units']], [[], [], ['U1', 'U2'], ['U1', 'U2', 'U3']])
        self.assertEqual(g['ready'], ['U1', 'U2'])

    def test_steps_without_docs_get_a_docs_unit(self):
        g = goalfile.parse_goal_text(plan.render('fix the crash; add a retry', 'go test ./...'))
        self.assertEqual(len(g['units']), 4)
        self.assertIn('Docs', g['units'][2]['title'])

    def test_one_step_idea_names_the_idea_in_its_first_unit(self):
        g = goalfile.parse_goal_text(plan.render('add a --json flag to export', 'make test'))
        self.assertEqual([u['id'] for u in g['units']], ['U1', 'U2', 'U3', 'U4'])
        self.assertIn('Add a --json flag to export', g['units'][0]['title'])
        self.assertEqual(g['units'][3]['after'], ['U2', 'U3'])


class FixtureRepos(unittest.TestCase):
    """`nightlane plan "…" --stdout` in a fixture repo of each kind: the guessed command lands on every unit."""
    CASES = [
        ('pytest via conftest', {'conftest.py': '', 'tests/test_a.py': ''}, 'python3 -m pytest'),
        ('pytest via requirements', {'requirements-dev.txt': 'pytest>=7\n', 'tests/test_a.py': ''},
         'python3 -m pytest'),
        ('pytest via pyproject deps', {'pyproject.toml': '[project.optional-dependencies]\ndev = ["pytest"]\n'},
         'python3 -m pytest'),
        ('unittest', {'pyproject.toml': '', 'tests/test_a.py': ''}, 'python3 -m unittest discover -s tests'),
        ('npm', {'package.json': json.dumps({'scripts': {'test': 'jest'}})}, 'npm test'),
        ('pnpm', {'package.json': json.dumps({'scripts': {'test': 'vitest'}}), 'pnpm-lock.yaml': ''}, 'pnpm test'),
        ('yarn', {'package.json': json.dumps({'scripts': {'test': 'jest'}}), 'yarn.lock': ''}, 'yarn test'),
        ('npm init placeholder is no test',
         {'package.json': json.dumps({'scripts': {'test': 'echo "Error: no test specified" && exit 1'}})},
         plan.UNKNOWN_VERIFY),
        ('go', {'go.mod': 'module x\n'}, 'go test ./...'),
        ('cargo', {'Cargo.toml': '[package]\n'}, 'cargo test'),
        ('make', {'Makefile': 'test:\n\ttrue\n'}, 'make test'),
    ]

    def test_plan_in_each_kind_of_repo(self):
        for name, files, want in self.CASES:
            with self.subTest(name), tempfile.TemporaryDirectory() as d:
                subprocess.run(['git', 'init', '-q', d], check=True)
                for p, text in files.items():
                    write(os.path.join(d, p), text)
                out = io.StringIO()
                with mock.patch.dict(os.environ, {'NIGHTLANE_CONFIG': os.devnull}):
                    rc = plan.cli(['--repo', d, 'add a --json flag to export, then document it', '--stdout'],
                                  out=out)
                self.assertEqual(rc, 0)
                text = out.getvalue()
                self.assertEqual(plan.validate(text), [])
                g = goalfile.parse_goal_text(text)
                self.assertGreaterEqual(len(g['units']), 3)
                self.assertTrue(all(u['verify'] == want for u in g['units']), [u['verify'] for u in g['units']])
                self.assertIn(f'Verify-all: `{want}`', text)


if __name__ == '__main__':
    unittest.main()
