"""fix-gate-sharper U2 (W105): the drift flag. Per ticked unit, the files its commit touches that the unit's text
(title, body, `files:` and `verify:` lines) never names, and a diff larger than 3x the lane's median unit diff, come
back as `drift:` lines in the report. A flag only: drift never rejects a tick."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, shutil, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import report, rules  # noqa: E402


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)


def unit(title, *body):
    return {'id': title.split()[0], 'title': title, 'body_lines': list(body)}


class Outside(unittest.TestCase):
    def test_named_paths_basenames_dirs_and_tests(self):
        u = unit('U2 drift flag in rules.py/report.py', '- files: nightlane/i18n.py, docs/reference/',
                 '- verify: `python3 -m unittest tests.test_gate_u2`')
        files = ['nightlane/rules.py', 'nightlane/report.py', 'nightlane/i18n.py', 'docs/reference/config.md',
                 'tests/test_gate_u2.py', 'tests/test_rules.py', 'GOAL.md', 'GOAL-PROGRESS.md', 'CHANGELOG.md']
        self.assertEqual(rules.outside_unit(u, files, 'GOAL.md'), [])

    def test_unnamed_files_are_listed(self):
        u = unit('U2 drift flag in rules.py', '- verify: `python3 -m unittest tests.test_gate_u2`')
        out = rules.outside_unit(u, ['nightlane/rules.py', 'nightlane/core.py', 'web/app.js', 'docs/x.md'], 'G.md')
        self.assertEqual(out, ['nightlane/core.py', 'web/app.js', 'docs/x.md'])

    def test_a_word_is_not_a_directory(self):
        u = unit('U3 update the docs')
        self.assertEqual(rules.outside_unit(u, ['docs/a.md'], 'G.md'), ['docs/a.md'])


class Size(unittest.TestCase):
    def test_flags_only_over_three_times_the_median_and_a_floor(self):
        self.assertIsNone(rules.size_drift(290, [100, 100, 120]))
        self.assertIn('3.5', rules.size_drift(350, [100, 100, 120]))
        self.assertIsNone(rules.size_drift(40, [5, 6, 7]))  # tiny diffs: below the floor, not drift
        self.assertIsNone(rules.size_drift(900, [100]))      # one other unit is not a median


class Lane(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp(prefix='nl-gate-u2-')
        self.addCleanup(shutil.rmtree, self.repo, True)
        git(self.repo, 'init', '-q', '-b', 'main')
        git(self.repo, 'config', 'user.email', 't@example.com')
        git(self.repo, 'config', 'user.name', 't')
        self.goal = os.path.join(self.repo, 'GOAL.md')
        write(self.goal, '# g\n')
        write(os.path.join(self.repo, 'a.py'), 'x = 1\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', 'start')
        self.start = git(self.repo, 'rev-parse', 'HEAD')

    def commit(self, files, msg):
        for rel, text in files.items():
            write(os.path.join(self.repo, rel), text)
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', msg)
        return git(self.repo, 'rev-parse', 'HEAD')

    def test_drift_lines_name_files_and_size(self):
        lines = lambda n, p: ''.join(f'{p}{i} = {i}\n' for i in range(n))  # noqa: E731
        s1 = self.commit({'a.py': lines(100, 'a')}, 'feat: U1 a')
        s2 = self.commit({'b.py': lines(110, 'b')}, 'feat: U2 b')
        s3 = self.commit({'c.py': lines(500, 'c'), 'secret/keys.py': 'k = 1\n'}, 'feat: U3 c')
        units = [unit(f'U1 a.py done: {s1}'), unit(f'U2 b.py done: {s2}'), unit(f'U3 c.py done: {s3}')]
        for u, s in zip(units, (s1, s2, s3)):
            u.update(done=True, sha=s)
        out = rules.drift(self.repo, units[2], s3, 'GOAL.md', units, self.start)
        self.assertEqual(len(out), 2, out)
        self.assertEqual(out[0], 'touched 1 file outside the unit: secret/keys.py')
        self.assertIn("the lane's median unit diff", out[1])
        self.assertEqual(rules.drift(self.repo, units[0], s1, 'GOAL.md', units, self.start), [])

    def test_check_cycle_rows_carry_drift_and_never_reject(self):
        sha = self.commit({'a.py': 'x = 2\n', 'other.py': 'y = 1\n'}, 'feat: U1 a\n\nno-test: a fixture')
        write(self.goal, f'# g\n\n## Units\n\n- [x] U1 change a.py done: {sha}\n')
        res = rules.check_cycle(self.goal, self.repo, set(), since=self.start)
        self.assertEqual(res[0]['drift'], ['touched 1 file outside the unit: other.py'])
        self.assertNotIn('drift', [c[1] for c in res[0]['checks']])
        self.assertEqual(rules.drift_events(res[0]), ['U1 drift: touched 1 file outside the unit: other.py'])


class Report(unittest.TestCase):
    def test_unit_rows_print_drift_lines(self):
        w = report.WORDS['en']
        r = {'claimed': {'units': [{'id': 'U1', 'title': 'U1 x', 'status': 'CLAIMED', 'sha': None, 'commit': None,
                                    'rules': ['U1 passed — commit ok',
                                              'U1 drift: touched 9 files outside the unit: a, b, c and 6 more']}]},
             'goal': '/g/G.md', 'verified': {'git': True}}
        rows = report.unit_rows(r, w)
        self.assertIn('      drift: touched 9 files outside the unit: a, b, c and 6 more', rows)
        self.assertIn('      rules: U1 passed — commit ok', rows)
        self.assertIn('drift', report.WORDS['tr']['r_drift'])


if __name__ == '__main__':
    unittest.main()
