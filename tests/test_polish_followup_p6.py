"""wave6-polish follow-up (owner's two Asks): verify's text speaks plain English plurals ("1 unit still open", not
"1 unit(s)"), and accept warns, but still accepts, when the sha already proves another unit. `--json` unchanged."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, HERE)
from nightlane import verify  # noqa: E402
import test_settle_w11 as base  # noqa: E402


class Followup(base.Settle):
    def setUp(self):
        super().setUp()
        old = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, old)

    def test_plural_helper(self):
        self.assertEqual(verify.plural(0, 'unit'), '0 units')
        self.assertEqual(verify.plural(1, 'unit'), '1 unit')
        self.assertEqual(verify.plural(2, 'tick'), '2 ticks')

    def test_verify_text_has_no_bracket_plurals(self):
        _, out, _ = self.run_cli('verify', self.goal)
        self.assertNotIn('(s)', out, out)
        self.assertIn('1 unit still open', out, out)

    def test_verify_headline_singular_after_settling(self):
        self.run_cli('accept', self.goal, 'U2', '--sha', self.u1[:10])
        self.run_cli('accept', self.goal, 'U3', '--sha', self.u3[:10])
        _, out, _ = self.run_cli('verify', self.goal)
        self.assertIn('1 unit still open — next: nightlane run GOAL.md', out.splitlines()[0])

    def test_verify_json_unchanged(self):
        _, out, _ = self.run_cli('verify', self.goal, '--json')
        self.assertEqual(json.loads(out)['summary']['open'], 1)

    def test_accept_warns_when_sha_already_proves_another_unit(self):
        rc, out, err = self.run_cli('accept', self.goal, 'U3', '--sha', self.u1[:10])
        self.assertEqual(rc, 0, err)
        self.assertIn('U3 accepted', out)
        self.assertIn(f'note: {self.u1[:7]} is also the commit for U1; check it really does U3 too.', out)
        self.assertEqual(self.status('U3'), 'VERIFIED')

    def test_accept_with_its_own_sha_has_no_warning(self):
        rc, out, _ = self.run_cli('accept', self.goal, 'U3', '--sha', self.u3[:10])
        self.assertEqual(rc, 0)
        self.assertNotIn('also the commit', out)


for _n in dir(base.Settle):  # only the tests above run here, not the inherited W11 ones a second time
    if _n.startswith('test_') and _n not in Followup.__dict__:
        setattr(Followup, _n, None)

if __name__ == '__main__':
    unittest.main()
