"""Easy-verify R1 (review round 1): only a known conventional-commit type is stripped before text matching. Any
other `Word:` prefix is part of the subject, so `Revert: Add a --json flag` or `WIP: Add a --json flag` never proves
the tick `Add a --json flag` (never fooled); `feat(cli): …`, `fix!: …`, `docs: …` still match as before."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from test_verify import Repo, write  # noqa: E402
from nightlane import verify  # noqa: E402


class Normalise(unittest.TestCase):
    def test_only_known_types_are_stripped(self):
        n = verify.normalise_subject
        for s in ('feat: Add a --json flag', 'Fix(cli)!: add a --json flag', 'docs: add a --json flag',
                  'chore(deps): add a --json flag', 'refactor: add a --json flag', 'test: add a --json flag'):
            self.assertEqual(n(s), 'add a --json flag', s)
        for s in ('Revert: Add a --json flag', 'revert: add a --json flag', 'WIP: Add a --json flag',
                  'Undo: Add a --json flag', 'Broken: add a --json flag', 'Draft(cli): add a --json flag'):
            self.assertNotEqual(n(s), 'add a --json flag', s)

    def test_item_side_keeps_its_word_too(self):
        n = verify.normalise_subject
        self.assertNotEqual(n('Revert: Add a --json flag'), n('Add a --json flag'))
        self.assertEqual(n('Revert: Add a --json flag'), n('revert: add a --json flag.'))


class NeverFooled(Repo):
    def setUp(self):
        super().setUp()
        self.plan = os.path.join(self.repo, 'PLAN.md')
        write(self.plan, '# plan\n- [ ] Add a --json flag\n')
        self.commit('add plan')

    def status(self, title):
        res = verify.audit(self.plan)
        return {r['title']: r for r in res['units']}[title]

    def test_a_revert_commit_does_not_prove_the_tick_it_reverts(self):
        sha = self.commit('Revert: Add a --json flag', {'cli.py': '\n'})
        write(self.plan, '# plan\n- [x] Add a --json flag\n')
        row = self.status('Add a --json flag')
        self.assertEqual(row['status'], 'CLAIMED')
        self.assertNotEqual(row.get('match'), 'text')
        self.assertEqual(row['maybe'][0]['sha'], sha[:12])  # shown as a near match, never proof

    def test_a_wip_commit_does_not_prove_it(self):
        self.commit('WIP: Add a --json flag', {'cli.py': 'half\n'})
        write(self.plan, '# plan\n- [x] Add a --json flag\n')
        self.assertEqual(self.status('Add a --json flag')['status'], 'CLAIMED')

    def test_a_conventional_type_still_proves_it(self):
        self.commit('fix(cli): Add a --json flag', {'cli.py': 'json\n'})
        write(self.plan, '# plan\n- [x] Add a --json flag\n')
        self.assertEqual(self.status('Add a --json flag')['status'], 'VERIFIED')

    def test_an_item_with_its_own_word_prefix_matches_the_same_subject(self):
        self.commit('Docs page: write the intro', {'d.md': 'x\n'})
        write(self.plan, '# plan\n- [x] Docs page: write the intro\n')
        self.assertEqual(self.status('Docs page: write the intro')['status'], 'VERIFIED')


if __name__ == '__main__':
    unittest.main()
