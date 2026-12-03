"""fix-gate-sharper U5 (W108): the review checklist. The fresh-review prompt names the weak spots agents are known for
(auth/tenant checks, docs out of step with code, off-by-one, injection/XSS, unchecked errors), and a mechanical hint
says when a code file changed whose doc (a README or docs/ page that names it) did not."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, shutil, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import i18n, report, review, rules  # noqa: E402


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)


class Repo(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        git(self.d, 'init', '-q', '-b', 'main')
        git(self.d, 'config', 'user.email', 't@t')
        git(self.d, 'config', 'user.name', 't')
        write(os.path.join(self.d, 'app/billing.py'), 'def charge():\n    return 1\n')
        write(os.path.join(self.d, 'app/auth.py'), 'def login():\n    return 1\n')
        write(os.path.join(self.d, 'app/util.py'), 'X = 1\n')
        write(os.path.join(self.d, 'docs/billing.md'), '# Billing\n\n`app/billing.py` charges the card.\n')
        write(os.path.join(self.d, 'README.md'), '# App\n\nLogin lives in the app.auth module.\n')
        write(os.path.join(self.d, 'CHANGELOG.md'), '- app/util.py added\n')
        git(self.d, 'add', '-A')
        git(self.d, 'commit', '-qm', 'base')
        self.base = git(self.d, 'rev-parse', 'HEAD')

    def commit(self, files):
        for p, t in files.items():
            write(os.path.join(self.d, p), t)
        git(self.d, 'add', '-A')
        git(self.d, 'commit', '-qm', 'work')
        return git(self.d, 'diff', '--name-only', f'{self.base}..HEAD').splitlines()


class DocLag(Repo):
    def test_code_changed_doc_did_not(self):
        files = self.commit({'app/billing.py': 'def charge():\n    return 2\n',
                             'app/auth.py': 'def login():\n    return 2\n',
                             'app/util.py': 'X = 2\n'})
        lag = rules.doc_lag(self.d, files)
        self.assertEqual(lag, [('app/auth.py', ['README.md']), ('app/billing.py', ['docs/billing.md'])])

    def test_doc_changed_too_is_quiet(self):
        files = self.commit({'app/billing.py': 'def charge():\n    return 2\n',
                             'docs/billing.md': '# Billing\n\n`app/billing.py` charges twice.\n'})
        self.assertEqual(rules.doc_lag(self.d, files), [])

    def test_tests_changelog_and_unnamed_code_are_quiet(self):
        files = self.commit({'app/util.py': 'X = 2\n', 'tests/test_billing.py': 'def test_a():\n    assert 1\n'})
        self.assertEqual(rules.doc_lag(self.d, files), [])

    def test_which_files_are_docs(self):
        for p in ('README.md', 'pkg/README.rst', 'docs/guide.md', 'doc/x.txt'):
            self.assertTrue(rules.is_doc_file(p), p)
        for p in ('CHANGELOG.md', 'notes.md', 'docs/private/plan.md', 'docs/x-PROGRESS.md', 'docs/lanes/G.md',
                  '.claude/plans/docs/a.md', 'docs/app.py'):
            self.assertFalse(rules.is_doc_file(p), p)

    def test_no_repo_or_files(self):
        self.assertEqual(rules.doc_lag(None, ['a.py']), [])
        self.assertEqual(rules.doc_lag(self.d, None), [])

    def test_report_line_en_tr_and_pr(self):
        r = {'doc_lag': [('app/billing.py', ['docs/billing.md']), ('app/auth.py', ['README.md'])]}
        en = '\n'.join(report.doc_lag_lines(r, report.WORDS['en'], 100))
        self.assertIn('docs?', en)
        self.assertIn('app/billing.py changed; docs/billing.md names it and did not', en)
        tr = '\n'.join(report.doc_lag_lines(r, report.WORDS['tr'], 100))
        self.assertIn('app/billing.py', tr)
        self.assertNotEqual(en, tr)
        md = '\n'.join(report.pr_result_tail(dict(r, outcome=None)))
        self.assertIn('docs/billing.md', md)
        self.assertEqual(report.doc_lag_lines({}, report.WORDS['en'], 100), [])

    def test_many_lags_are_cut(self):
        r = {'doc_lag': [(f'a{i}.py', ['README.md']) for i in range(7)]}
        lines = report.doc_lag_lines(r, report.WORDS['en'], 200)
        self.assertEqual(len(lines), report.DOC_LAG_SHOWN + 1)
        self.assertIn('+4', lines[-1])


class Prompt(Repo):
    def st(self):
        goal = os.path.join(self.d, 'GOAL.md')
        write(goal, '# G\n\n## Units\n\n- [x] U1 billing\n  - done: abc\n')
        return {'repo': self.d, 'goal': goal, 'start_sha': self.base}

    def test_checklist_names_the_weak_spots(self):
        p = review.prompt(self.st())
        for words in ('auth', 'tenant', 'docs', 'off-by-one', 'injection', 'XSS', 'unchecked error'):
            self.assertIn(words, p)

    def test_prompt_lists_docs_that_may_lag(self):
        self.commit({'app/billing.py': 'def charge():\n    return 2\n'})
        p = review.prompt(self.st())
        self.assertIn('app/billing.py changed; docs/billing.md names it and did not', p)

    def test_no_lag_no_section(self):
        self.commit({'app/util.py': 'X = 3\n'})
        self.assertNotIn('names it and did not', review.prompt(self.st()))


if __name__ == '__main__':
    unittest.main()
