"""`Decided:` / `Result:` / `**Next:**` lines that hard-wrap onto unindented lines are read whole, so the report
never prints a decision or the last result cut mid-sentence ("… sh works", "… core.py (`status --all` appends")."""
import os
import tempfile
import unittest

import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: F401  (sandbox before nightlane)
from nightlane import decide, goalfile, report

PROGRESS = """# Nightlane progress — G.md

### 2026-12-01 01:05 cycle 1 — U1
Result: W63 done. `nightlane run` writes the full launch line to a script
and types only `exec sh '<script>'`.
Evidence: Ran 7 tests, OK.
Verify-all: passed (Ran 1750 tests, OK).
Decided: typed line is `exec sh '<script>'` (exec keeps the old behaviour; sh works
from zsh/bash/fish; to undo: `launch_line` in run.py).
Decided: touched core.py (`status --all` appends
`run.failed_start_rows()`) and i18n.py.
- Decided: a bulleted one that wraps
  onto an indented line (why: style; to undo: nothing).
Learned: the manager added notes.
**Next:** U2 — W64 dependencies in the worktree (CoW clone of node_modules/.venv/vendor; one helper for the lane
worktree, the baseline's temp worktree and rules.Checkout).

### 2026-12-01 02:20 cycle 2 — U2
Result: second result line one
second result line two.
Decided: one line only (why: x; to undo: y).
- next bullet that is not part of it
"""


class Wrapped(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix='-PROGRESS.md')
        with os.fdopen(fd, 'w') as f:
            f.write(PROGRESS)
        self.addCleanup(os.remove, self.path)

    def test_decided_lines_are_whole(self):
        ds = decide.decided(self.path)
        choices = [d['choice'] for d in ds]
        self.assertIn("typed line is `exec sh '<script>'`", choices[0])
        self.assertEqual(ds[0]['undo'], '`launch_line` in run.py')
        self.assertIn('sh works from zsh/bash/fish', ds[0]['why'])
        self.assertEqual(choices[1], 'touched core.py (`status --all` appends `run.failed_start_rows()`) and i18n.py')
        self.assertEqual(choices[2], 'a bulleted one that wraps onto an indented line')
        self.assertEqual(choices[3], 'one line only')
        self.assertEqual(len(ds), 4)  # Learned:/bullets/headings are not swallowed into a decision

    def test_result_and_next_are_whole(self):
        p = goalfile.parse_progress_text(PROGRESS)
        self.assertEqual(p['entries'][0]['result'],
                         "W63 done. `nightlane run` writes the full launch line to a script and types only "
                         "`exec sh '<script>'`.")
        self.assertNotIn('Evidence', p['entries'][0]['result'])
        self.assertTrue(p['entries'][0]['next'].endswith('the baseline\'s temp worktree and rules.Checkout).'))
        self.assertEqual(p['entries'][1]['result'], 'second result line one second result line two.')
        r, _ = report.full_last(self.path)
        self.assertEqual(r, 'second result line one second result line two.')

    def test_long_choice_is_cut_at_a_word(self):
        long = 'Decided: ' + ' '.join(['word'] * 120) + ' (why: w; to undo: u).\n'
        fd, path = tempfile.mkstemp(suffix='-PROGRESS.md')
        with os.fdopen(fd, 'w') as f:
            f.write('### 2026-12-01 cycle 1 — U1\n' + long)
        self.addCleanup(os.remove, path)
        c = decide.decided(path)[0]['choice']
        self.assertLessEqual(len(c), decide.CHOICE_MAX)
        self.assertTrue(c.endswith('word…'), c[-20:])


if __name__ == '__main__':
    unittest.main()
