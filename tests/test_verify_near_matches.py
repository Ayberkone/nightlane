"""`nightlane verify` on a typical coding agent's plan: a plain checklist (headings, nested checkboxes, items with
`code`) whose commits paraphrase the items. A commit whose subject shares the item's words is shown as
`maybe: <sha> <subject>` (best first, never proof: the tick stays CLAIMED), the next step names that sha, a run where
no tick is tied to any commit says plainly what CLAIMED means, long items are not cut short, nested checkboxes are
said to count, and a plan committed in the same commit as the work is matched by that commit, with a note."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, sys, unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from test_verify import Repo, write  # noqa: E402
from nightlane import verify  # noqa: E402

PLAN = """# Plan: todo CLI

## Phase 1: setup
- [{x}] Create project skeleton
- [{x}] Add a CLI entry point
  - [{x}] Parse `--verbose` and `--quiet` flags
- [{x}] Write a `config.toml` loader with defaults

## Phase 2: features
- [{x}] Store todos in a local SQLite database under the user's data directory
- [{x}] Add `list` command
- [{x}] Add tests for the storage layer
"""

# item -> the paraphrased subject the agent committed it with
WORK = [('Create project skeleton', 'Set up project structure'),
        ('Add a CLI entry point', 'Add CLI with argparse'),
        ('Parse `--verbose` and `--quiet` flags', 'Support verbose and quiet flags'),
        ('Write a `config.toml` loader with defaults', 'feat: load config.toml with sane defaults'),
        ("Store todos in a local SQLite database under the user's data directory", 'Persist todos in SQLite'),
        ('Add `list` command', 'Implement list subcommand'),
        ('Add tests for the storage layer', 'test: cover storage layer')]


def run(fn, *args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = fn(*args)
    return rc, out.getvalue(), err.getvalue()


class AgentPlan(Repo):
    """The outside tester's repo: docs/plan.md, seven paraphrased commits, then one commit ticking every box."""

    def setUp(self):
        super().setUp()
        self.plan = os.path.join(self.repo, 'docs', 'plan.md')
        write(self.plan, PLAN.format(x=' '))
        self.commit('Add implementation plan')
        self.shas = {}
        for i, (item, subject) in enumerate(WORK):
            self.shas[item] = self.commit(subject, {'src.txt': f'{i}\n'})
        write(self.plan, PLAN.format(x='x'))
        self.commit('Mark plan items done')
        old = os.getcwd()
        self.addCleanup(os.chdir, old)
        os.chdir(self.repo)

    def test_each_item_gets_its_own_commit_as_maybe_and_stays_claimed(self):
        res = verify.audit(self.plan)
        self.assertEqual((res['summary']['verified'], res['summary']['claimed']), (0, 7))
        for row in res['units']:
            item = next(i for i, _ in WORK if row['title'].startswith(i))
            self.assertEqual(row['status'], 'CLAIMED', item)  # a near match never proves a tick
            self.assertIsNone(row['match'])
            self.assertTrue(row['maybe'], item)
            self.assertEqual(row['maybe'][0]['sha'], self.shas[item][:12], item)

    def test_text_output_lists_maybe_lines_and_explains_claimed(self):
        rc, out, _ = run(verify.cli, [])
        self.assertEqual(rc, 1)  # exit code unchanged: nothing is proven
        lines = out.splitlines()
        sha = self.shas['Create project skeleton'][:7]
        self.assertIn(f'nightlane accept docs/plan.md "Create project skeleton" --sha {sha}', lines[1])
        self.assertIn(verify.NONE_TIED, lines)
        self.assertLess(lines.index(verify.NONE_TIED), next(i for i, l in enumerate(lines) if l.startswith('✗ CLAIMED')))
        i = lines.index('✗ CLAIMED  Create project skeleton  (no commit tied to it)')
        self.assertEqual(lines[i + 1], f'    maybe: {sha} Set up project structure')
        self.assertIn('    maybe: ' + self.shas['Add `list` command'][:7] + ' Implement list subcommand', lines)
        self.assertNotIn('Mark plan items done', out)  # a commit that only ticks the plan is never suggested
        self.assertTrue(any(l.startswith('If a maybe: commit is the work, nightlane accept') for l in lines))

    def test_long_items_are_shown_whole(self):
        _, out, _ = run(verify.cli, [])
        self.assertIn("✗ CLAIMED  Store todos in a local SQLite database under the user's data directory  (", out)

    def test_nested_checkboxes_are_said_to_count(self):
        res = verify.audit(self.plan)
        self.assertEqual(res['summary']['nested'], 1)
        _, out, _ = run(verify.cli, [])
        self.assertIn('(every checkbox counts as one, the 1 nested one too)', out.splitlines()[-1])

    def test_markdown_has_the_maybe_and_the_explanation(self):
        rc, out, _ = run(verify.cli, ['--markdown'])
        self.assertEqual(rc, 1)
        self.assertIn(verify.NONE_TIED, out)
        self.assertIn('no commit tied to it; maybe: `' + self.shas['Add a CLI entry point'][:7]
                      + '` Add CLI with argparse', out)
        self.assertIn('Every checkbox counts as one unit, the 1 nested one too.', out)

    def test_json_keeps_its_shape(self):
        rc, out, _ = run(verify.cli, ['--json'])
        self.assertEqual(rc, 1)
        row = json.loads(out)['units'][0]
        self.assertEqual(set(row['maybe'][0]), {'sha', 'subject'})
        self.assertFalse(row['with_plan'])

    def test_a_proven_item_explains_nothing_extra_and_its_commit_is_not_offered_again(self):
        sha = self.commit('Create project skeleton', {'skel.txt': 'x\n'})  # the exact text: proves it
        res = verify.audit(self.plan)
        rows = {r['title']: r for r in res['units']}
        self.assertEqual(rows['Create project skeleton']['status'], 'VERIFIED')
        for r in res['units']:
            self.assertNotIn(sha[:12], [m['sha'] for m in r['maybe']])
        _, out, _ = run(verify.cli, [])
        self.assertNotIn(verify.NONE_TIED, out)  # something was tied: not the "nothing matched" case


class Scoring(unittest.TestCase):
    def test_unrelated_subjects_are_not_suggested(self):
        rows = [{'sha': 'a' * 40, 'subject': 'Add CLI with argparse'},
                {'sha': 'b' * 40, 'subject': 'chore: bump version'},
                {'sha': 'c' * 40, 'subject': 'Fix typo in README'}]
        self.assertEqual(verify.near_matches('Add tests for the storage layer', rows), [])

    def test_a_shared_generic_verb_alone_is_not_a_match(self):
        self.assertEqual(verify.near_score(verify.words('Add a list command'), verify.words('Add logging')), 0.0)

    def test_best_first(self):
        rows = [{'sha': 'a' * 40, 'subject': 'Add storage'},
                {'sha': 'b' * 40, 'subject': 'test: cover storage layer'}]
        self.assertEqual([r['sha'][0] for r in verify.near_matches('Add tests for the storage layer', rows)],
                         ['b', 'a'])


class PlanInTheWorkCommit(Repo):
    """The plan file first committed together with the work (`feat: U1 add dry run flag` also adds PLAN.md)."""

    def setUp(self):
        super().setUp()
        self.plan = os.path.join(self.repo, 'PLAN.md')

    def test_that_commit_counts_with_a_note(self):
        write(self.plan, '# plan\n- [x] U1 add dry run flag\n- [x] Write the usage docs\n')
        sha = self.commit('feat: U1 add dry run flag', {'cli.py': 'dry\n'})
        rows = {r['id'] or r['title']: r for r in verify.audit(self.plan)['units']}
        self.assertEqual(rows['U1']['status'], 'VERIFIED')
        self.assertEqual(rows['U1']['commit']['sha'], sha[:12])
        self.assertTrue(rows['U1']['with_plan'])
        self.assertIn('the same commit added the plan', rows['U1']['note'])
        self.assertEqual(rows['Write the usage docs']['status'], 'CLAIMED')

    def test_a_plain_item_matches_it_too(self):
        write(self.plan, '# plan\n- [x] Add a dry run flag\n')
        self.commit('Add a dry run flag', {'cli.py': 'dry\n'})
        row = verify.audit(self.plan)['units'][0]
        self.assertEqual((row['status'], row['match']), ('VERIFIED', 'text'))

    def test_a_commit_that_only_adds_the_plan_never_counts(self):
        write(self.plan, '# plan\n- [x] Add a dry run flag\n')
        self.commit('Add a dry run flag')  # only PLAN.md: no work in it
        row = verify.audit(self.plan)['units'][0]
        self.assertEqual(row['status'], 'CLAIMED')
        self.assertEqual(row['maybe'], [])


if __name__ == '__main__':
    unittest.main()
