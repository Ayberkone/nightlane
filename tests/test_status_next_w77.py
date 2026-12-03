"""W77: `status`'s `next:` was cut mid-word with an open paren: `next: U2 — W64 dependencies in the worktree
(CoW clone of node_modules/.venv/vendor; one helper for the lane` — the progress file's `**Next:**` bullet wraps onto
indented lines and only the first line was read. The parser now joins the wrapped lines; status shows the text whole,
or, when long, cut at a word with `…` and never ending inside an open paren."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401
import os, tempfile, unittest

from nightlane import core, goalfile  # noqa: E402

WRAPPED = """# progress

### 2026-12-01 01:06 — cycle 1 — U1
- did W63
- **Next:** U2 — W64 dependencies in the worktree
  (CoW clone of node_modules/.venv/vendor; one helper for the lane and the
  manager), then U3.
  - a sub-bullet that is not part of it
- **Result:** fine
"""


class NextText(unittest.TestCase):
    def test_wrapped_next_line_is_read_whole(self):
        nxt = goalfile.parse_progress_text(WRAPPED)['next']
        self.assertEqual(nxt, 'U2 — W64 dependencies in the worktree (CoW clone of node_modules/.venv/vendor; one '
                              'helper for the lane and the manager), then U3.')
        self.assertEqual(goalfile.parse_progress_text(WRAPPED)['entries'][-1]['next'], nxt)

    def test_progress_next_through_core(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, 'p.md')
        with open(p, 'w') as f:
            f.write(WRAPPED)
        self.assertTrue(core.progress_next(p).endswith('the manager), then U3.'))

    def test_short_text_is_untouched(self):
        self.assertEqual(core.short_next('U3 — next thing'), 'U3 — next thing')

    def test_long_text_cut_at_a_word_with_a_mark_and_no_open_paren(self):
        s = 'U2 — W64 dependencies in the worktree (CoW clone of node_modules/.venv/vendor; one helper for the lane ' \
            'and the manager and the supervisor and everything else that wants it)'
        out = core.short_next(s, 80)
        self.assertTrue(out.endswith('…'), out)
        self.assertLessEqual(len(out), 81)
        body = out[:-1].rstrip()
        self.assertIn(body.split()[-1], s.split())  # ends on a whole word
        self.assertEqual(body.count('('), body.count(')'), out)  # never stops inside an open paren
        self.assertTrue(body.startswith('U2 — W64 dependencies in the worktree'))


if __name__ == '__main__':
    unittest.main()
