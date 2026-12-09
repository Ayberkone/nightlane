"""A tick written `item (done: <sha>)` or `item (commit <sha>)` shows as `item` in the verify rows and the
Markdown table: the note goes with its brackets, never leaving `item ()`. Other brackets stay."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import unittest

from nightlane import verify  # noqa: E402


class Short(unittest.TestCase):
    def test_done_note_in_brackets(self):
        self.assertEqual(verify._short('add a subtract function (done: e7c1de4)', 60), 'add a subtract function')

    def test_commit_note_in_brackets(self):
        self.assertEqual(verify._short('fix the parser (commit abc1234)', 60), 'fix the parser')

    def test_square_brackets(self):
        self.assertEqual(verify._short('fix the parser [done: abc1234]', 60), 'fix the parser')

    def test_plain_done_note(self):
        self.assertEqual(verify._short('U1 Title. done: a43ee02', 60), 'U1 Title')

    def test_other_brackets_kept(self):
        self.assertEqual(verify._short('tidy the docs (README only)', 60), 'tidy the docs (README only)')


if __name__ == '__main__':
    unittest.main()
