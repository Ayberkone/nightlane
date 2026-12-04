"""Easy-verify U1: `nightlane verify` with no goal argument finds the plan itself (repo root, then docs/):
.claude/plans/active/NIGHTLANE-*.md (all), PLAN.md, TODO.md, TASKS.md, ROADMAP.md, then any *plan*.md with a
checkbox. None found: one line naming what it looked for, rc 2."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, sys, unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from test_verify import Repo, write  # noqa: E402
from nightlane import verify  # noqa: E402


class FindsThePlan(Repo):
    def setUp(self):
        super().setUp()
        os.remove(self.goal)  # the base fixture's docs/GOAL.md is not a name U1 looks for
        self.commit('drop the fixture goal')
        old = os.getcwd()
        self.addCleanup(os.chdir, old)
        os.chdir(self.repo)

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = verify.cli(list(args))
        return rc, out.getvalue(), err.getvalue()

    def add(self, rel, text='# plan\n- [ ] a thing\n'):
        write(os.path.join(self.repo, rel), text)
        self.commit(f'add {rel}')

    def test_plan_md_in_the_root_is_checked_and_said_first(self):
        self.add('PLAN.md')
        rc, out, err = self.run_cli()
        self.assertNotEqual(rc, 2, err)
        self.assertEqual(out.splitlines()[0], 'checking PLAN.md (found it; pass a file to choose another)')

    def test_names_are_tried_in_order(self):
        for name in ('ROADMAP.md', 'TASKS.md', 'TODO.md'):
            self.add(name)
        self.assertEqual(verify.find_plans(self.repo), [os.path.join(self.repo, 'TODO.md')])
        self.add('PLAN.md')
        self.assertEqual(verify.find_plans(self.repo), [os.path.join(self.repo, 'PLAN.md')])

    def test_root_before_docs(self):
        self.add('docs/PLAN.md')
        self.assertEqual(verify.find_plans(self.repo), [os.path.join(self.repo, 'docs', 'PLAN.md')])
        self.add('PLAN.md')
        self.assertEqual(verify.find_plans(self.repo), [os.path.join(self.repo, 'PLAN.md')])

    def test_docs_roadmap_found_and_named_with_its_folder(self):
        self.add('docs/ROADMAP.md')
        rc, out, err = self.run_cli()
        self.assertEqual(out.splitlines()[0], 'checking docs/ROADMAP.md (found it; pass a file to choose another)')

    def test_nightlane_goal_files_come_first_and_all_of_them(self):
        self.add('PLAN.md')
        self.add('.claude/plans/active/NIGHTLANE-a.md', '# a\n- [ ] U1 a\n')
        self.add('.claude/plans/active/NIGHTLANE-b.md', '# b\n- [ ] U1 b\n')
        self.add('.claude/plans/active/NIGHTLANE-a-PROGRESS.md', '# progress\n')
        active = os.path.join(self.repo, '.claude', 'plans', 'active')
        self.assertEqual(verify.find_plans(self.repo),
                         [os.path.join(active, 'NIGHTLANE-a.md'), os.path.join(active, 'NIGHTLANE-b.md')])
        rc, out, err = self.run_cli()
        self.assertEqual(out.splitlines()[0],
                         'checking 2 goal files in .claude/plans/active (found them; pass a file to choose another)')
        self.assertIn('2 goal files:', out)

    def test_any_plan_named_file_with_a_checkbox(self):
        self.add('docs/release-plan.md', '# no boxes here\njust text\n')
        self.assertEqual(verify.find_plans(self.repo), [])
        self.add('docs/Migration-Plan.md', '# m\n* [x] moved the db\n')
        self.assertEqual(verify.find_plans(self.repo), [os.path.join(self.repo, 'docs', 'Migration-Plan.md')])

    def test_lowercase_plan_md_counts(self):
        self.add('plan.md')
        found = verify.find_plans(self.repo)
        self.assertEqual([os.path.basename(p).lower() for p in found], ['plan.md'])

    def test_nothing_found_says_what_it_looked_for_rc_2(self):
        rc, out, err = self.run_cli()
        self.assertEqual(rc, 2)
        self.assertEqual(out, '')
        lines = err.strip().splitlines()
        self.assertEqual(len(lines), 1, err)
        for word in ('PLAN.md', 'TODO.md', 'TASKS.md', 'ROADMAP.md', 'NIGHTLANE-*.md', '*plan*.md',
                     'nightlane verify <file.md>'):
            self.assertIn(word, lines[0])

    def test_json_alone_finds_the_plan_and_keeps_stdout_pure_json(self):
        self.add('PLAN.md')
        rc, out, err = self.run_cli('--json')
        self.assertEqual(json.loads(out)['goal'], os.path.join(self.repo, 'PLAN.md'))
        self.assertIn('checking PLAN.md', err)

    def test_repo_option_is_where_it_looks(self):
        self.add('PLAN.md')
        os.chdir(self.tmp)  # outside any repo
        rc, out, err = self.run_cli('--repo', self.repo)
        self.assertEqual(out.splitlines()[0], 'checking PLAN.md (found it; pass a file to choose another)')

    def test_from_a_subfolder_it_looks_in_the_repo_root(self):
        self.add('PLAN.md')
        os.makedirs(os.path.join(self.repo, 'src'))
        os.chdir(os.path.join(self.repo, 'src'))
        rc, out, err = self.run_cli()
        self.assertTrue(out.startswith('checking PLAN.md'), out + err)

    def test_outside_a_repo_looks_in_the_current_folder(self):
        os.chdir(self.tmp)
        rc, out, err = self.run_cli()
        self.assertEqual(rc, 2)
        self.assertIn('nightlane verify <file.md>', err)

    def test_help_still_prints_usage_rc_0(self):
        rc, out, err = self.run_cli('--help')
        self.assertEqual(rc, 0)
        self.assertIn('usage: nightlane verify', out)

    def test_a_given_file_needs_no_search(self):
        self.add('PLAN.md')
        self.add('notes.md', '# n\n- [ ] U1 n\n')
        rc, out, err = self.run_cli('notes.md')
        self.assertNotIn('checking PLAN.md', out)


class Turkish(unittest.TestCase):
    def test_strings_exist_in_both_languages(self):
        from nightlane import i18n
        for key in ('verify.found_one', 'verify.found_many', 'verify.found_none'):
            self.assertIn(key, i18n.STRINGS['en'])
            self.assertIn(key, i18n.STRINGS['tr'])


if __name__ == '__main__':
    unittest.main()
