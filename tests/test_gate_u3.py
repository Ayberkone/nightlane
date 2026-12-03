"""fix-gate-sharper U3 (W106): a locked judge. The gate rejects a tick whose commit edits the unit's own `verify:`
test file(s), the goal file's verify lines or the repo's test runner config / Verify-all setup, unless the unit's text
(outside its `verify:` line) names that file. Files the lane itself created are its own to change."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, shutil, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import rules  # noqa: E402

TEST = 'import unittest\n\nclass T(unittest.TestCase):\n    def test_a(self):\n        self.assertTrue(True)\n'
PYPROJECT = '[project]\nname = "x"\ndependencies = []\n\n[tool.pytest.ini_options]\naddopts = "-q"\n'
PKG = {'name': 'x', 'scripts': {'test': 'jest', 'build': 'tsc'}, 'dependencies': {}}
GOAL = ('# g\n\nVerify-all: `python3 -m unittest discover -s tests`\n\n## Units\n\n- [ ] U1 do it\n'
        '  - verify: `python3 -m unittest tests.test_x`\n')


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def write(path, text):
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)


def unit(title, *body, verify=None):
    lines = list(body) + ([f'- verify: `{verify}`'] if verify else [])
    return {'id': title.split()[0], 'title': title, 'body_lines': lines, 'verify': verify}


class Repo(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp(prefix='nl-gate-u3-')
        self.addCleanup(shutil.rmtree, self.repo, True)
        git(self.repo, 'init', '-q', '-b', 'main')
        git(self.repo, 'config', 'user.email', 't@example.com')
        git(self.repo, 'config', 'user.name', 't')
        self.start = self.commit({
            'GOAL.md': GOAL, 'a.py': 'x = 1\n', 'README.md': 'hi\n', 'tests/test_x.py': TEST,
            'tests/test_y.py': TEST, 'tests/conftest.py': '', 'pytest.ini': '[pytest]\n', 'pyproject.toml': PYPROJECT,
            'package.json': json.dumps(PKG, indent=2) + '\n', 'scripts/check.sh': 'exit 0\n'}, 'start')

    def commit(self, files, msg='feat: U1 x\n\nno-test: fixture'):
        for rel, text in files.items():
            write(os.path.join(self.repo, rel), text)
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', msg)
        return git(self.repo, 'rev-parse', 'HEAD')

    def judge(self, u, files, verify_all='python3 -m unittest discover -s tests', since=True):
        sha = self.commit(files)
        return rules.check_judge(self.repo, u, sha, 'GOAL.md', self.start if since else None, verify_all)


class VerifyTest(Repo):
    U = unit('U1 make a.py better', verify='python3 -m unittest tests.test_x')

    def test_editing_the_units_own_verify_test_is_rejected(self):
        ok, rule, detail = self.judge(self.U, {'a.py': 'x = 2\n', 'tests/test_x.py': TEST + '# weaker\n'})
        self.assertEqual((ok, rule), (False, 'judge'))
        self.assertIn('tests/test_x.py', detail)
        self.assertIn("U1's verify", detail)

    def test_module_class_method_and_pytest_node_ids_resolve_to_the_file(self):
        u = unit('U1 x', verify='python3 -m unittest tests.test_x.T.test_a')
        self.assertFalse(self.judge(u, {'tests/test_x.py': TEST + '#\n'})[0])
        u = unit('U1 x', verify='pytest -q tests/test_y.py::T::test_a')
        ok, _, detail = self.judge(u, {'tests/test_y.py': TEST + '#\n'})
        self.assertFalse(ok)
        self.assertIn('tests/test_y.py', detail)

    def test_other_tests_new_tests_and_untested_files_are_fine(self):
        self.assertTrue(self.judge(self.U, {'a.py': 'x = 3\n', 'tests/test_y.py': TEST + '#\n',
                                            'tests/test_new.py': TEST})[0])

    def test_a_test_the_lane_created_is_its_own(self):
        u = unit('U1 x', verify='python3 -m unittest tests.test_lane')
        self.commit({'tests/test_lane.py': TEST})
        self.assertTrue(self.judge(u, {'tests/test_lane.py': TEST + '#\n'})[0])

    def test_without_a_lane_start_the_parent_is_the_judge(self):
        self.assertFalse(self.judge(self.U, {'tests/test_x.py': TEST + '#\n'}, since=False)[0])

    def test_allowed_when_the_unit_text_names_the_test(self):
        u = unit('U1 fix the broken assert in tests/test_x.py', verify='python3 -m unittest tests.test_x')
        self.assertTrue(self.judge(u, {'tests/test_x.py': TEST + '#\n'})[0])
        u = unit('U1 x', '- files: test_x.py', verify='python3 -m unittest tests.test_x')
        self.assertTrue(self.judge(u, {'tests/test_x.py': TEST + '##\n'})[0])

    def test_a_non_test_file_a_verify_reads_is_the_deliverable(self):
        u = unit('U1 say hello', verify='grep -q hello README.md')
        self.assertTrue(self.judge(u, {'README.md': 'hello\n'})[0])

    def test_deleting_or_renaming_the_judge_is_editing_it(self):
        os.remove(os.path.join(self.repo, 'tests/test_x.py'))
        self.assertFalse(self.judge(self.U, {'a.py': 'x = 4\n'})[0])


class GoalLines(Repo):
    U = unit('U1 x', verify='python3 -m unittest tests.test_x')

    def test_changing_a_verify_line_of_the_goal_is_rejected(self):
        ok, _, detail = self.judge(self.U, {'a.py': 'x = 5\n',
                                            'GOAL.md': GOAL.replace('tests.test_x', 'tests.test_y')})
        self.assertFalse(ok)
        self.assertIn('GOAL.md', detail)
        self.assertIn('verify line', detail)

    def test_changing_verify_all_is_rejected(self):
        self.assertFalse(self.judge(self.U, {'GOAL.md': GOAL.replace('discover -s tests', 'tests.test_y')})[0])

    def test_ticking_and_adding_notes_is_fine(self):
        g = GOAL.replace('- [ ] U1 do it', '- [x] U1 do it done: abc1234') + '- [ ] U2 later\n  - verify: `true`\n'
        self.assertTrue(self.judge(self.U, {'a.py': 'x = 6\n', 'GOAL.md': g})[0])


class RunnerConfig(Repo):
    U = unit('U1 x', verify='python3 -m unittest tests.test_x')

    def test_whole_file_runner_configs(self):
        for rel in ('pytest.ini', 'tests/conftest.py'):
            ok, _, detail = self.judge(self.U, {rel: f'# changed {rel}\n'})
            self.assertFalse(ok, rel)
            self.assertIn(rel, detail)
            self.assertIn('test runner config', detail)

    def test_pyproject_only_its_pytest_section(self):
        self.assertTrue(self.judge(self.U, {'pyproject.toml': PYPROJECT.replace('[]', '["requests"]')})[0])
        self.assertFalse(self.judge(self.U, {'pyproject.toml': PYPROJECT.replace('-q', '-q -k not_slow')})[0])

    def test_package_json_only_its_test_scripts(self):
        pkg = dict(PKG, dependencies={'left-pad': '1.0.0'})
        self.assertTrue(self.judge(self.U, {'package.json': json.dumps(pkg)})[0])
        pkg = dict(PKG, scripts={'test': 'jest --passWithNoTests', 'build': 'tsc'})
        self.assertFalse(self.judge(self.U, {'package.json': json.dumps(pkg)})[0])

    def test_a_script_verify_all_runs_is_its_setup(self):
        ok, _, detail = self.judge(self.U, {'scripts/check.sh': 'true\n'}, verify_all='bash scripts/check.sh')
        self.assertFalse(ok)
        self.assertIn('scripts/check.sh', detail)
        self.assertIn('Verify-all', detail)

    def test_named_config_is_allowed(self):
        u = unit('U1 add a slow marker to pytest.ini', verify='python3 -m unittest tests.test_x')
        self.assertTrue(self.judge(u, {'pytest.ini': '[pytest]\nmarkers = slow\n'})[0])


class Cycle(Repo):
    def test_check_cycle_rejects_with_the_judge_rule(self):
        sha = self.commit({'a.py': 'x = 9\n', 'tests/test_x.py': TEST + '#\n'})
        goal = os.path.join(self.repo, 'GOAL.md')
        write(goal, GOAL.replace('- [ ] U1 do it', f'- [x] U1 do it done: {sha}')
              .replace('Verify-all: `python3 -m unittest discover -s tests`\n', ''))
        res = rules.check_cycle(goal, self.repo, set(), since=self.start)
        self.assertFalse(res[0]['ok'])
        self.assertEqual(rules.first_failure(res[0])[0], 'judge')
        self.assertIn('tests/test_x.py', rules.first_failure(res[0])[1])


if __name__ == '__main__':
    unittest.main()
