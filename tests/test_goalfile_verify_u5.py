"""Wave 6 proof U5: what counts as a unit's `verify:` command.

Found by the final check: `verify --run-verify --at-commit` on this lane's own goal file ran a sentence of prose
("`verify:` at its own commit. Make that ...") as a shell command, and the goal template's own
`- verify: run Verify-all` ran as `run Verify-all` (command not found)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from nightlane import goalfile as gf  # noqa: E402


def unit(text, uid='U1'):
    return next(u for u in gf.parse_goal_text(text)['units'] if u['id'] == uid)


class VerifyLine(unittest.TestCase):
    def test_backticked_mention_in_prose_is_not_a_command(self):
        g = ("# G\nVerify-all: `make test`\n\n## Units\n"
             "- [ ] U1 Docs. `--run-verify` re-runs each unit's `verify:` at its own commit (see docs).\n"
             "  - verify: `python3 -m unittest t`\n")
        self.assertEqual(unit(g)['verify'], 'python3 -m unittest t')

    def test_only_a_prose_mention_means_no_command(self):
        g = "# G\n\n## Units\n- [ ] U1 Explain what each `verify:` line does (two sentences).\n"
        self.assertIsNone(unit(g)['verify'])

    def test_run_verify_all_uses_the_verify_all_command(self):
        g = ("# G\nVerify-all: `python3 -m unittest discover -s tests` (exit 0, and no test count lower than before)\n"
             "\n## Units\n- [ ] U1 A.\n  - verify: run Verify-all\n- [ ] U2 B.\n  - verify: `Verify-all`\n")
        self.assertEqual(unit(g)['verify'], 'python3 -m unittest discover -s tests')
        self.assertEqual(unit(g, 'U2')['verify'], 'python3 -m unittest discover -s tests')

    def test_run_verify_all_without_a_verify_all_line_stays_as_written(self):
        g = "# G\n\n## Units\n- [ ] U1 A.\n  - verify: run Verify-all\n"
        self.assertEqual(unit(g)['verify'], 'run Verify-all')

    def test_plain_commands_unchanged(self):
        g = ("# G\nVerify-all: `make test`\n\n## Units\n- [ ] U1 A. verify: `make lint`\n"
             "- [ ] U2 B.\n  - verify: python3 -m unittest discover -s tests -p 'test_*verify*.py'\n")
        self.assertEqual(unit(g)['verify'], 'make lint')
        self.assertEqual(unit(g, 'U2')['verify'], "python3 -m unittest discover -s tests -p 'test_*verify*.py'")

    def test_template_units_get_a_runnable_command(self):
        here = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
        for p in ('nightlane/templates/goal-template.md', 'examples/goal-template.md'):
            with open(os.path.join(here, p), encoding='utf-8') as f:
                g = gf.parse_goal_text(f.read())
            for u in g['units']:
                if u['verify']:
                    self.assertNotIn('Verify-all', u['verify'], (p, u['id']))


if __name__ == '__main__':
    unittest.main()
