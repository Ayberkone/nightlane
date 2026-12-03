"""realrepo U4 (W66): plan quality on real repos.

(a) Verify-all is the check the repo documents (CLAUDE.md / AGENTS.md / CONTRIBUTING.md, `test:changed`, `make
check`) when its docs leave the full suite to CI; (b) new tests go where the repo keeps its tests (the planning prompt
says so; a plan that puts one elsewhere gets a note); (c) a `verify:` that only greps / test -f / cats is replaced by the
unit's test command; (d) a unit that only writes tests comes before the change it pins. Fixture repos and a fake
planning agent; never a real claude, never npm."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, shutil, subprocess, sys, tempfile, unittest  # noqa: E402
from types import SimpleNamespace  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import goalfile, oneshot, plan, plancheck  # noqa: E402

CLAUDE_MD = """# Backend

## Commands
```bash
npm run dev          # ts-node + nodemon
npm run build        # compile to dist/ (must pass before done)
npm run test:changed # Jest, impacted tests only (--changedSince=origin/production) — the default
npm test             # Jest full (parallel, 30s timeout) — CI's job; locally only for cross-cutting diffs
npm run lint
```
"""


def git(cwd, *args):
    subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True)


def write(root, rel, text=''):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)


def which(prog):
    return '/bin/' + prog


def passes(cmd, **kw):
    return subprocess.CompletedProcess(cmd, 0, '', '')


def goal(verify_all, units):
    """units: (title, verify, files, after) → a plan as an agent writes it."""
    lines = ['# Fix generateSlug', '', 'Goal: fix it.', '', f'Verify-all: `{verify_all}` (exit 0)', '',
             '## HARD RULES', '- Work only in `repo`. Never push.', '', '## Units', '']
    for i, (t, v, files, after) in enumerate(units, 1):
        lines += [f'- [ ] U{i} {t}' + (f' after:{after}' if after else ''), f'  - verify: `{v}`',
                  f'  - files: {files}', '  - AC: works']
    n = len(units) + 1
    lines += [f'- [ ] U{n} {plancheck.REVIEW_TITLE} after:' + ','.join(f'U{i}' for i in range(1, n)),
              f'  - verify: `{verify_all}`', '']
    return '\n'.join(lines + ['<!-- PROGRESS block format -->', ''])


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='nl-u4-')
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def jest_repo(self, claude_md=CLAUDE_MD):
        r = os.path.join(self.tmp, 'be')
        write(r, 'package.json', json.dumps({'scripts': {'test': 'jest', 'test:changed': 'jest --changedSince=main',
                                                         'build': 'tsc'}, 'devDependencies': {'jest': '^29'}}))
        if claude_md:
            write(r, 'CLAUDE.md', claude_md)
        write(r, 'src/utils/slugify.ts', 'export const generateSlug = (s: string) => s;\n')
        for n in ('auth', 'cart', 'order', 'stock', 'mail'):
            write(r, f'tests/unit/{n}.test.ts', 'test("x", () => {});\n')
        write(r, 'tests/api/user.test.ts', 'test("x", () => {});\n')
        write(r, 'tests/api/cart.test.ts', 'test("x", () => {});\n')
        write(r, 'src/models/__tests__/m.test.ts', 'test("x", () => {});\n')
        write(r, 'tests/helpers/db.ts', '')
        git(r, 'init', '-q')
        git(r, 'add', '-A')
        git(r, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'init')
        return r

    def py_repo(self):
        r = os.path.join(self.tmp, 'py')
        write(r, 'pyproject.toml', '[tool.pytest.ini_options]\naddopts = "-q"\n')
        write(r, 'greet.py', 'def greet():\n    return "hi"\n')
        write(r, 'tests/test_core.py', '')
        write(r, 'tests/conftest.py', '')
        return r


class DocumentedCheck(Fixture):
    def test_claude_md_default_over_the_full_suite(self):
        r = self.jest_repo()
        doc = plan.documented_check(r)
        self.assertEqual(doc['cmd'], 'npm run test:changed')
        self.assertIn('CLAUDE.md', doc['why'])
        self.assertIn('npm test', doc['full'])
        self.assertEqual(plan.repo_verify(r), 'npm run test:changed')

    def test_plan_cli_template_uses_it(self):
        r = self.jest_repo()
        out = io.StringIO()
        rc = plan.cli(['fix generateSlug', '--repo', r, '--stdout'], out=out)
        self.assertEqual(rc, 0)
        self.assertIn('Verify-all: `npm run test:changed`', out.getvalue())

    def test_ci_prose_and_a_quick_script(self):
        r = self.jest_repo(claude_md='# X\n\nThe full `npm test` run is CI\'s job; run less locally.\n')
        self.assertEqual(plan.documented_check(r)['cmd'], 'npm run test:changed')

    def test_makefile_check(self):
        r = self.py_repo()
        write(r, 'CONTRIBUTING.md', 'Leave the full `make test` to CI. Locally, run the quick check.\n')
        write(r, 'Makefile', 'check:\n\tpytest -x tests/test_core.py\ntest:\n\tpytest\n')
        self.assertEqual(plan.documented_check(r)['cmd'], 'make check')

    def test_no_docs_or_no_ci_statement_keeps_the_guess(self):
        r = self.jest_repo(claude_md=None)
        self.assertIsNone(plan.documented_check(r))
        self.assertEqual(plan.repo_verify(r), 'npm test')
        r2 = self.py_repo()
        write(r2, 'CLAUDE.md', '```\npytest -x  # the default\n```\n')  # a default, but nothing is left to CI
        self.assertIsNone(plan.documented_check(r2))
        self.assertEqual(plan.repo_verify(r2), 'python3 -m pytest')

    def test_plan_check_replaces_the_full_suite(self):
        r = self.jest_repo()
        text = goal('npm run build && npm test', [
            ('Pin the current generateSlug behaviour with tests', 'npx jest tests/unit/utils/slugify.test.ts',
             'tests/unit/utils/slugify.test.ts', None),
            ('Fix generateSlug circumflex letters', 'npm test', 'src/utils/slugify.ts', 'U1')])
        c = plancheck.check(text, r, which=which, runner=passes, source='claude')
        self.assertIsNone(c.stop)
        self.assertIn('Verify-all: `npm run build && npm run test:changed`', c.text)
        self.assertNotIn('npm test', c.text)
        self.assertTrue(any('leaves to CI' in ln and 'CLAUDE.md' in ln for ln in c.lines), c.lines)


class TestPlace(Fixture):
    def test_homes_jest_and_python(self):
        homes = plan.test_homes(self.jest_repo())
        self.assertEqual(homes[0], ('tests/unit/', 5))
        self.assertIn(('__tests__/ next to the code', 1), homes)
        self.assertNotIn('tests/helpers/', dict(homes))
        self.assertEqual(plan.test_homes(self.py_repo()), [('tests/', 1)])

    def test_prompt_says_where_tests_go_and_the_check(self):
        r = self.jest_repo()
        seen = []

        def fake_agent(name, idea, skeleton, repo, issue=None):
            seen.append(idea)
            return goal('npm run test:changed', [('Fix it', 'npx jest tests/unit/slugify.test.ts',
                                                  'tests/unit/slugify.test.ts src/utils/slugify.ts', None)]), None

        task = SimpleNamespace(kind='text', source='fix generateSlug circumflex letters')
        text, source = oneshot.agent_plan(task, 'template', r, ask_agent=fake_agent)
        self.assertEqual(source, 'claude')
        self.assertIn('new tests go where this repo keeps its tests: tests/unit/ (5 files), tests/api/ (2 files);',
                      seen[0])
        self.assertIn('Verify-all is `npm run test:changed`', seen[0])
        self.assertIn('never only grep', seen[0])
        self.assertIn('comes after (or together with) the unit that writes its test', seen[0])

    def test_a_new_test_elsewhere_gets_a_note(self):
        r = self.jest_repo()
        text = goal('npm run test:changed', [
            ('Fix generateSlug with a test', 'npx jest src/utils/__tests__/slugify.test.ts',
             'src/utils/slugify.ts, src/utils/__tests__/slugify.test.ts', None)])
        c = plancheck.check(text, r, which=which, runner=passes, source='claude')
        self.assertIn('note: U1 puts a new test in src/utils/__tests__/slugify.test.ts; this repo keeps its tests in '
                      'tests/unit/ (5 files)', c.lines)
        ok = goal('npm run test:changed', [('Fix generateSlug with a test', 'npx jest tests/unit/slugify.test.ts',
                                             'src/utils/slugify.ts, tests/unit/slugify.test.ts', None)])
        c = plancheck.check(ok, r, which=which, runner=passes, source='claude')
        self.assertFalse([ln for ln in c.lines if 'puts a new test' in ln], c.lines)


class GrepIsNotATest(Fixture):
    def test_read_only(self):
        for cmd in ('grep -q circumflex src/utils/slugify.ts', 'test -f tests/unit/a.test.ts && grep -q x a',
                    '! grep -rn TODO src | wc -l', 'cat README.md | grep -q usage', '[ -f x ]'):
            self.assertTrue(plancheck.read_only(cmd), cmd)
        for cmd in ('npx jest a.test.ts', 'grep -q x a && npm test', 'python3 -m pytest', plan.UNKNOWN_VERIFY):
            self.assertFalse(plancheck.read_only(cmd), cmd)

    def test_jest_grep_verify_uses_the_units_test_file(self):
        r = self.jest_repo()
        text = goal('npm run test:changed', [
            ('Pin generateSlug with tests', 'test -f tests/unit/slugify.test.ts', 'tests/unit/slugify.test.ts', None),
            ('Fix generateSlug circumflex letters', 'grep -q "â" src/utils/slugify.ts', 'src/utils/slugify.ts', 'U1'),
            ('Docs: JSDoc for generateSlug', 'grep -q "circumflex" src/utils/slugify.ts', 'src/utils/slugify.ts',
             'U2')])
        c = plancheck.check(text, r, which=which, runner=passes, source='claude')
        self.assertIsNone(c.stop)
        units = {u['id']: u for u in goalfile.parse_goal_text(c.text)['units']}
        self.assertEqual(units['U1']['verify'], 'npx jest tests/unit/slugify.test.ts')
        self.assertEqual(units['U2']['verify'], 'npx jest tests/unit/slugify.test.ts')  # its test comes from U1
        self.assertEqual(units['U3']['verify'], 'npm run test:changed')  # no test file anywhere near: Verify-all
        self.assertTrue(any(ln.startswith("fixed: U1's verify `test -f") and 'not a test' in ln for ln in c.lines))

    def test_python_grep_verify(self):
        r = self.py_repo()
        text = goal('python3 -m pytest', [
            ('Add greet(name)', 'test -f tests/test_greet.py && grep -q "def greet(name" greet.py',
             'greet.py, tests/test_greet.py', None)])
        c = plancheck.check(text, r, which=which, runner=passes, source='claude')
        self.assertEqual(goalfile.parse_goal_text(c.text)['units'][0]['verify'], 'python3 -m pytest tests/test_greet.py')
        r2 = self.py_repo()
        text = goal('python3 -m unittest discover -s tests', [
            ('Add greet(name)', 'grep -q greet greet.py', 'greet.py tests/test_greet.py', None)])
        c = plancheck.check(text, r2, which=which, runner=passes, source='claude')
        self.assertEqual(goalfile.parse_goal_text(c.text)['units'][0]['verify'], 'python3 -m unittest tests.test_greet')

    def test_no_test_command_at_all_stops(self):
        r = self.py_repo()
        text = goal('grep -q greet greet.py', [('Add greet(name)', 'grep -q greet greet.py', 'greet.py', None)])
        c = plancheck.check(text, r, which=which, runner=passes, source='claude')
        self.assertIn('only reads files', c.stop or '')
        self.assertIn('no test command to use instead', c.stop)


class TestsFirst(Fixture):
    def test_pin_after_the_fix_is_moved_before_it(self):
        r = self.jest_repo()
        text = goal('npm run test:changed', [
            ('Fix generateSlug circumflex letters', 'npx jest tests/unit/slugify.test.ts', 'src/utils/slugify.ts',
             None),
            ('Docs: README for slugs', 'npm run test:changed', 'README.md', 'U1'),
            ('Pin the current generateSlug behaviour with tests', 'npx jest tests/unit/slugify.test.ts',
             'tests/unit/slugify.test.ts', 'U1')])
        c = plancheck.check(text, r, which=which, runner=passes, source='claude')
        self.assertIsNone(c.stop)
        self.assertIn('fixed: U3 (its tests) now comes before U1, the change it pins: tests first', c.lines)
        g = goalfile.parse_goal_text(c.text)
        order = [u['id'] for u in g['units']]
        self.assertLess(order.index('U3'), order.index('U1'))
        units = {u['id']: u for u in g['units']}
        self.assertEqual(units['U3']['after'], [])
        self.assertEqual(units['U1']['after'], ['U3'])
        self.assertEqual(plan.validate(c.text), [])

    def test_by_title_identifier_without_shared_file_names(self):
        r = self.jest_repo()
        text = goal('npm run test:changed', [
            ('Fix `generateSlug` for circumflex letters', 'npx jest tests/unit/a.test.ts', 'src/utils/slug.ts', None),
            ('Add tests for `generateSlug`', 'npx jest tests/unit/b.test.ts', 'tests/unit/b.test.ts', 'U1')])
        c = plancheck.check(text, r, which=which, runner=passes, source='claude')
        self.assertIn('fixed: U2 (its tests) now comes before U1, the change it pins: tests first', c.lines)

    def test_already_tests_first_or_unrelated_is_left_alone(self):
        r = self.jest_repo()
        good = goal('npm run test:changed', [
            ('Pin generateSlug with tests', 'npx jest tests/unit/slugify.test.ts', 'tests/unit/slugify.test.ts', None),
            ('Fix generateSlug', 'npx jest tests/unit/slugify.test.ts', 'src/utils/slugify.ts', 'U1')])
        c = plancheck.check(good, r, which=which, runner=passes, source='claude')
        self.assertFalse([ln for ln in c.lines if 'tests first' in ln], c.lines)
        unrelated = goal('npm run test:changed', [
            ('Fix generateSlug', 'npx jest tests/unit/slugify.test.ts', 'src/utils/slugify.ts', None),
            ('Add tests for the cart total', 'npx jest tests/unit/cart.test.ts', 'tests/unit/cart.test.ts', 'U1')])
        c = plancheck.check(unrelated, r, which=which, runner=passes, source='claude')
        self.assertFalse([ln for ln in c.lines if 'tests first' in ln], c.lines)
        self.assertEqual({u['id']: u['after'] for u in goalfile.parse_goal_text(c.text)['units']}['U2'], ['U1'])


if __name__ == '__main__':
    unittest.main()
