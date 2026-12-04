"""launch-check U1: docs/launch/launch-check.md has the stranger-install table: every command the posts and the
README quick start name, what the posts expect, what the PyPI 3.1.0 printed, and OK or FIX for each."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHECK = os.path.join(ROOT, 'docs', 'launch', 'launch-check.md')
# the commands the posts and the README quick start name; each must have its own row
COMMANDS = ['pip install nightlane==3.1.0', 'nightlane --help', 'nightlane demo', 'nightlane verify GOAL.md',
            '--run-verify --at-commit', '--json', 'python3 -m nightlane.gha', 'nightlane init', 'nightlane doctor',
            'nightlane accept', 'nightlane reject', '--dry-run']


def u1_rows():
    with open(CHECK, encoding='utf-8') as f:
        text = f.read()
    section = text.split('## U1', 1)[1].split('\n## ', 1)[0]
    rows = [ln for ln in section.splitlines() if ln.startswith('| ') and not ln.startswith('|---')]
    return rows[0], rows[1:]


class StrangerInstallTable(unittest.TestCase):
    def test_the_header_has_the_four_columns(self):
        header, _ = u1_rows()
        cells = [c.strip() for c in header.strip('|').split('|')]
        self.assertEqual(cells, ['Command', "Expected (the posts' words)", 'What 3.1.0 printed', 'OK/FIX'])

    def test_every_named_command_has_a_row(self):
        _, rows = u1_rows()
        for cmd in COMMANDS:
            self.assertTrue(any(cmd in r.split(' | ')[0] for r in rows), cmd)

    def test_every_row_is_ok_or_fix_and_says_what_was_printed(self):
        _, rows = u1_rows()
        for r in rows:
            cells = [c.strip() for c in r.strip().strip('|').split(' | ')]
            self.assertEqual(len(cells), 4, r)
            self.assertRegex(cells[3], r'^(OK|FIX)\b', r)
            self.assertTrue(cells[2], r)

    def test_it_is_the_pypi_release_in_a_throwaway_home(self):
        with open(CHECK, encoding='utf-8') as f:
            text = f.read()
        self.assertIn('nightlane==3.1.0', text)
        self.assertIn('temp `HOME`', text)
        self.assertIsNone(re.search(r'/Users/|/home/\w|/private/', text))


if __name__ == '__main__':
    unittest.main()
