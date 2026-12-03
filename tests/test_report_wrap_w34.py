"""W34: the report never cuts an owner question mid-sentence. A question prints whole, wrapped to the width with
continuation lines indented under it; "last result" is cut at a word boundary and ends with "…"; --pr-body and
--json carry the full text."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, HERE)
from nightlane import report  # noqa: E402
import test_report as base  # noqa: E402

WORDS = ('Should nightlane remove that stale worktree folder after the lane merges, or keep it around so the '
         'owner can look at the files one more time before deleting them by hand later today ')
QUESTION = (WORDS * 2)[:300].strip() + ' END-OF-QUESTION?'
RESULT = (WORDS * 2)[:300].strip() + ' END-OF-RESULT'


class LongTexts(base.ReportModel):
    def lane_r(self):
        self.lane('Q', f'- [x] U1 a done: abcdef1\n- [ ] U2 b\n  - BLOCKED(owner): {QUESTION} — since 2026-11-30\n',
                  f'### x cycle 1 — U1\nResult: {RESULT}\n')
        return self.build()['Q']

    def test_question_prints_whole_and_wrapped(self):
        r = self.lane_r()
        self.assertEqual(r['questions'], [f'U2: {QUESTION}'])
        for lang in ('en', 'tr'):
            text = report.render([r], lang, self.now, width=80)
            lines = text.splitlines()
            start = next(i for i, ln in enumerate(lines) if ln.startswith('   - U2: '))
            block = [lines[start]]
            for ln in lines[start + 1:]:
                if not ln.startswith('     ') or ln.startswith('     -'):
                    break
                block.append(ln)
            self.assertGreater(len(block), 2)
            self.assertTrue(all(len(ln) <= 80 for ln in block), block)
            self.assertEqual(' '.join(ln.strip() for ln in block), f'- U2: {QUESTION}')

    def test_last_result_cut_at_a_word_with_ellipsis(self):
        r = self.lane_r()
        text = report.render([r], 'en', self.now, width=80)
        line = next(ln for ln in text.splitlines() if 'last result:' in ln)
        shown = line.split('last result: ', 1)[1]
        self.assertTrue(shown.endswith('…'), shown)
        self.assertNotIn('END-OF-RESULT', shown)
        self.assertTrue(RESULT.startswith(shown[:-1]), shown)
        self.assertEqual(RESULT[len(shown) - 1], ' ', 'cut must fall on a word boundary')

    def test_pr_body_and_json_keep_full_text(self):
        r = self.lane_r()
        body = report.render_pr_body([r], self.now)
        self.assertIn(QUESTION, body)
        self.assertIn(RESULT, body)
        data = json.loads(json.dumps([r]))
        self.assertEqual(data[0]['questions'], [f'U2: {QUESTION}'])
        self.assertEqual(data[0]['claimed']['result'], RESULT)

    def test_default_width_from_terminal(self):
        r = self.lane_r()
        old = os.environ.get('COLUMNS')
        os.environ['COLUMNS'] = '60'
        try:
            text = report.render([r], 'en', self.now)
        finally:
            if old is None:
                os.environ.pop('COLUMNS')
            else:
                os.environ['COLUMNS'] = old
        self.assertIn('END-OF-QUESTION?', text)
        q = [ln for ln in text.splitlines() if ln.startswith('   - U2') or ln.startswith('     ')]
        self.assertTrue(all(len(ln) <= 60 for ln in q), q)


if __name__ == '__main__':
    unittest.main()
