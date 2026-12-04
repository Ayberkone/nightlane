"""fix-accept R1 (W149 review): the reference says what `nightlane accept` really does — `done:` after the title,
a BLOCKED(nightlane) line becoming ACCEPTED(owner), and the commit on a lane branch (or the one-line command)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, re, unittest

from nightlane import settle  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(rel):
    with open(os.path.join(ROOT, rel), encoding='utf-8') as f:
        return f.read()


def accept_section():
    text = read('docs/reference/cli.md')
    m = re.search(r'^## Settle a claimed unit\n(.*?)(?=^## )', text, re.M | re.S)
    assert m, 'cli.md lost its "Settle a claimed unit" section'
    return m.group(1)


class AcceptDocs(unittest.TestCase):
    def test_no_longer_says_done_is_added_to_the_unit_line(self):
        self.assertNotIn('is added to the unit line', accept_section())
        self.assertIn("after the title's last line", accept_section())

    def test_blocked_line_becomes_accepted_owner(self):
        sec = accept_section()
        self.assertIn('BLOCKED(nightlane)', sec)
        self.assertIn('ACCEPTED(owner) <sha>: checked by the owner; the rejections above are settled', sec)
        self.assertIn('stay as history', sec)

    def test_the_settled_text_matches_the_code(self):
        src = read('nightlane/settle.py')
        self.assertIn('checked by the owner; the rejections above are settled', src)

    def test_says_accept_may_commit_on_a_lane_branch(self):
        sec = accept_section()
        self.assertIn('settle: U<n> accepted at <sha> (nightlane accept)', sec)
        self.assertIn(settle.LANE_PREFIX, sec)
        self.assertIn('the goal file needs a commit (<why>)', sec)

    def test_the_commit_message_matches_the_code(self):
        src = read('nightlane/settle.py')
        self.assertIn("msg = f'settle: {uid} accepted at {short} (nightlane accept)'", src)
        self.assertIn("the goal file needs a commit ({why})", src)

    def test_goal_file_reference_points_blocked_units_at_accept(self):
        text = read('docs/reference/goal-file.md')
        line = next(l for l in text.splitlines() if l.startswith('- `BLOCKED(nightlane)'))
        self.assertIn('nightlane accept', line)
        self.assertIn('cli.md#settle-a-claimed-unit', line)


if __name__ == '__main__':
    unittest.main()
