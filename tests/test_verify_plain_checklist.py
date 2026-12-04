"""A plain checklist item (no `U<n>` id) is matched by its text. Exactly one commit after the plan's
first commit whose normalised subject equals the normalised item text proves it (`matched by commit subject`); a
subject that only contains the text (or the reverse, 12+ chars) is shown as `maybe: <sha> <subject>` and stays
CLAIMED; two exact matches stay CLAIMED and say so. The next step never names `U<n>` for a file without ids, and
accept/reject take the item text (a unique prefix) as well as an id."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, sys, unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from test_verify import Repo, write  # noqa: E402
from nightlane import settle, verify  # noqa: E402


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def run(fn, *args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = fn(*args)
    return rc, out.getvalue(), err.getvalue()


class Normalise(unittest.TestCase):
    def test_case_backticks_prefix_period(self):
        n = verify.normalise_subject
        self.assertEqual(n('Add a `--json` flag.'), 'add a --json flag')
        self.assertEqual(n('feat(cli): add a --json flag'), 'add a --json flag')
        self.assertEqual(n('fix!: Add a --json flag'), 'add a --json flag')
        self.assertEqual(n('  **Add a --json flag**  '), 'add a --json flag')
        self.assertEqual(n('Add a --json flag done: abc1234'), 'add a --json flag')
        self.assertNotEqual(n('Add a --json flag'), n('Add a --yaml flag'))


class PlainChecklist(Repo):
    def setUp(self):
        super().setUp()
        self.plan = os.path.join(self.repo, 'PLAN.md')
        write(self.plan, '# plan\n- [ ] Add a --json flag\n- [ ] Write the docs page\n')
        self.plan_sha = self.commit('add plan')
        old = os.getcwd()
        self.addCleanup(os.chdir, old)
        os.chdir(self.repo)  # so the next-step line names `PLAN.md`, as a stranger in their repo sees it

    def tick(self, *items):
        write(self.plan, '# plan\n' + ''.join(f'- [x] {t}\n' for t in items))

    def audit(self, **kw):
        return verify.audit(self.plan, **kw)

    def rows(self, res):
        return {r['title']: r for r in res['units']}

    def test_the_goal_repro(self):
        sha = self.commit('Add a --json flag', {'cli.py': 'json\n'})
        self.tick('Add a --json flag', 'Write the docs page')
        res = self.audit()
        rows = self.rows(res)
        self.assertEqual(rows['Add a --json flag']['status'], 'VERIFIED')
        self.assertEqual(rows['Add a --json flag']['note'], 'matched by commit subject')
        self.assertEqual(rows['Add a --json flag']['commit']['sha'], sha[:12])
        self.assertEqual(rows['Write the docs page']['status'], 'CLAIMED')
        self.assertEqual((res['summary']['verified'], res['summary']['claimed']), (1, 1))
        rc, out, _ = run(verify.cli, [self.plan])
        self.assertEqual(rc, 1)
        first = out.splitlines()[0]
        self.assertIn('1/2 ticks proven by git, 1 only claimed', first)
        self.assertNotIn('U<n>', out)
        self.assertIn('nightlane accept PLAN.md "Write the docs page" --sha <sha>', first)

    def test_normalised_subject_still_matches(self):
        self.commit('feat(cli): add a `--json` flag.', {'cli.py': 'json\n'})
        self.tick('Add a --json flag')
        self.assertEqual(self.rows(self.audit())['Add a --json flag']['status'], 'VERIFIED')

    def test_a_containing_subject_is_only_maybe(self):
        sha = self.commit('Add a --json flag and a --yaml flag', {'cli.py': 'json\n'})
        self.tick('Add a --json flag')
        row = self.rows(self.audit())['Add a --json flag']
        self.assertEqual(row['status'], 'CLAIMED')
        self.assertIn(f'maybe: {sha[:7]} Add a --json flag and a --yaml flag', row['reason'])
        self.assertEqual(row['maybe'][0]['sha'], sha[:12])
        rc, out, _ = run(verify.cli, [self.plan])
        self.assertIn(f'nightlane accept PLAN.md "Add a --json flag" --sha {sha[:7]}', out.splitlines()[0])

    def test_reverse_containment_needs_twelve_chars(self):
        # 'add docs' is 8 chars: too short for the containment rule (the word-overlap pass may still suggest it as
        # `maybe:`, which never proves the tick; tests/test_verify_near_matches.py covers that)
        self.assertEqual(verify.text_match('Add docs to the readme page', [{'sha': 'a' * 40, 'subject': 'Add docs'}]),
                         ([], []))
        self.commit('Add docs', {'d.md': 'x\n'})
        self.tick('Add docs to the readme page')
        row = self.rows(self.audit())['Add docs to the readme page']
        self.assertEqual(row['status'], 'CLAIMED')
        sha = self.commit('Write the docs page', {'d.md': 'y\n'})
        self.tick('Write the docs page for the cli')
        row = self.rows(self.audit())['Write the docs page for the cli']
        self.assertEqual(row['status'], 'CLAIMED')
        self.assertEqual(row['maybe'][0]['sha'], sha[:12])

    def test_two_exact_matches_stay_claimed(self):
        a = self.commit('Add a --json flag', {'cli.py': '1\n'})
        b = self.commit('add a --json flag', {'cli.py': '2\n'})
        self.tick('Add a --json flag')
        row = self.rows(self.audit())['Add a --json flag']
        self.assertEqual(row['status'], 'CLAIMED')
        self.assertIn('2 commits have this subject:', row['reason'])
        self.assertIn(a[:7], row['reason'])
        self.assertIn(b[:7], row['reason'])

    def test_a_commit_before_the_plan_never_counts(self):
        self.commit('Add a --json flag', {'cli.py': 'json\n'})  # same subject, but before TODO.md existed
        todo = os.path.join(self.repo, 'TODO.md')
        write(todo, '# todo\n- [ ] Add a --json flag\n')
        self.commit('add todo')
        write(todo, '# todo\n- [x] Add a --json flag\n')
        row = verify.audit(todo)['units'][0]
        self.assertEqual(row['status'], 'CLAIMED')
        self.assertFalse(row['maybe'])

    def test_empty_commit_with_the_text_is_flagged(self):
        self.commit('Add a --json flag')  # --allow-empty in the fixture
        self.tick('Add a --json flag')
        row = self.rows(self.audit())['Add a --json flag']
        self.assertIn('empty commit (touches no files)', row['flags'])
        self.assertTrue(row['suspicious'])

    def test_a_unit_with_an_id_is_not_matched_by_text(self):
        write(self.plan, '# plan\n- [ ] U1 Add a --json flag\n')
        self.commit('plan with ids')
        self.commit('Add a --json flag', {'cli.py': 'json\n'})
        write(self.plan, '# plan\n- [x] U1 Add a --json flag\n')
        row = self.rows(self.audit())['U1 Add a --json flag']
        self.assertEqual(row['status'], 'CLAIMED')
        rc, out, _ = run(verify.cli, [self.plan])
        self.assertIn('nightlane accept PLAN.md U1 --sha <sha>', out.splitlines()[0])

    def test_json_says_text(self):
        self.commit('Add a --json flag', {'cli.py': 'json\n'})
        self.tick('Add a --json flag')
        rc, out, _ = run(verify.cli, [self.plan, '--json'])
        row = json.loads(out)['units'][0]
        self.assertEqual(row['matched'], 'text')
        self.assertEqual(row['status'], 'VERIFIED')


class AcceptRejectByText(PlainChecklist):
    def test_accept_by_unique_prefix(self):
        sha = self.commit('Write the docs page now', {'d.md': 'x\n'})
        self.tick('Add a --json flag', 'Write the docs page')
        write(self.plan, '# plan\n- [ ] Add a --json flag\n- [x] Write the docs page\n')
        rc, out, err = run(settle.cli, 'accept', [self.plan, 'write the docs', '--sha', sha[:7]])
        self.assertEqual(rc, 0, err)
        text = read(self.plan)
        self.assertIn(f'- [x] Write the docs page done: {sha[:7]}', text)
        self.assertIn('- [ ] Add a --json flag\n', text)
        self.assertIn('"Write the docs page" accepted', out)
        self.assertIn('VERIFIED', out)

    def test_reject_by_text(self):
        self.tick('Add a --json flag', 'Write the docs page')
        rc, out, err = run(settle.cli, 'reject', [self.plan, 'Add a --json flag'])
        self.assertEqual(rc, 0, err)
        text = read(self.plan)
        self.assertIn('- [ ] Add a --json flag\n', text)
        self.assertIn('rejected', text)
        self.assertIn('- [x] Write the docs page', text)

    def test_ambiguous_prefix_is_refused(self):
        self.tick('Add a --json flag', 'Add a --yaml flag')
        rc, out, err = run(settle.cli, 'reject', [self.plan, 'Add a'])
        self.assertEqual(rc, 2)
        self.assertIn('2 items start with', err)
        self.assertIn('nothing changed', err)

    def test_unknown_text_is_refused(self):
        self.tick('Add a --json flag')
        rc, out, err = run(settle.cli, 'reject', [self.plan, 'Remove everything'])
        self.assertEqual(rc, 2)
        self.assertIn('no item starts with', err)

    def test_an_id_still_works(self):
        write(self.plan, '# plan\n- [x] U1 Add a --json flag\n')
        rc, out, err = run(settle.cli, 'reject', [self.plan, 'U1'])
        self.assertEqual(rc, 0, err)
        self.assertIn('U1 rejected', out)


if __name__ == '__main__':
    unittest.main()
