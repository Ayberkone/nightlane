"""W145 R2: the reference page defines VERIFIED and CLAIMED with the rule the code has now — a goal a lane ran
gets the lane's own answer (another branch's sha is CLAIMED) and a landed lane keeps the proof it had at landing."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import inspect, os, unittest  # noqa: E401

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))


def verify_section():
    with open(os.path.join(ROOT, 'docs', 'reference', 'cli.md'), encoding='utf-8') as f:
        text = f.read()
    return text.split('\n## Verify\n', 1)[1].split('\n## ', 1)[0]


def block(start):
    for para in verify_section().split('\n\n'):
        if para.startswith(start):
            return para
    raise AssertionError(f'{start!r} not found in the Verify section of docs/reference/cli.md')


def table_row(status):
    for line in verify_section().splitlines():
        if line.startswith(f'| `{status}` |'):
            return line
    raise AssertionError(f'no {status} row in the Verify table')


class ProofDoc(unittest.TestCase):
    def test_what_verified_proves_names_the_landed_case(self):
        p = block('**What VERIFIED proves')
        self.assertIn('real commit in the repo', p)
        self.assertIn('git no longer has to hold the commit', p)
        self.assertIn('`nightlane land` landed keeps the ticks git proved at landing', p)

    def test_the_lane_rule_has_its_own_paragraph(self):
        p = block("**A goal a lane ran gets the lane's own, stricter answer.**")
        self.assertIn("neither in `HEAD`'s history nor in the lane's own history", p)
        self.assertIn('its branch, the head it finished on, the commit it landed at', p)
        self.assertIn("nightlane's state dir", p)
        self.assertIn('`landed.proven`', p)
        self.assertIn('VERIFIED can name a commit git no longer has', p)
        self.assertIn('A lane that has not landed gets no such help', p)
        self.assertIn('A goal no lane ran is judged by git alone', p)
        self.assertIn('finished with nothing claimed and no tick was added since', p)

    def test_the_table_rows_give_the_new_rule(self):
        claimed, verified = table_row('CLAIMED'), table_row('VERIFIED')
        self.assertIn("for a goal a lane ran, a sha that is neither in `HEAD`'s history nor in the lane's own",
                      claimed)
        self.assertIn('unless the tick was proven when the lane landed', claimed)
        self.assertIn('stays VERIFIED when it was proven as the lane landed', verified)

    def test_the_flag_line_no_longer_says_off_head_is_always_verified(self):
        p = block('Flags (shown as')
        self.assertIn("for a goal a lane ran, such a commit is CLAIMED unless it is in the lane's own history", p)

    def test_the_quoted_words_are_the_ones_the_code_prints(self):
        from nightlane import verify
        src = inspect.getsource(verify.audit)
        p = block("**A goal a lane ran")
        self.assertIn('`<sha> is on another branch`', p)
        self.assertIn('is on another branch: not in HEAD', src)
        self.assertIn('`proven when the lane landed at <sha>`', p)
        self.assertIn('proven when the lane landed at ', src)
        self.assertIn("lane['landed'].get('proven')", inspect.getsource(verify.landed_proven))
        self.assertIn('landed_sha(lane)', inspect.getsource(verify.lane_refs))  # the landing commit is a tip


if __name__ == '__main__':
    unittest.main()
