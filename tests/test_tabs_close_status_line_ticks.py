"""10 Dec: two finished feat247 tabs stayed open past their 10-min close grace. The supervisor hashed the whole
screen, status line included (`Opus 5.5 · ctx 8% · 7d 55%`); the weekly-usage figure rises while ANY lane works, so
every rise restarted the "unchanged" timer of every idle finished tab on the same tick."""
import os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
from nightlane import supervisor  # noqa: E402
import test_tabs_close_after_summary_gaveup as gv  # noqa: E402

RULE = '─' * 40


def tab(body, footer):
    return f'⏺ {body}\n\n{RULE}\n❯\xa0\n{RULE}\n  {footer}\n  ⏵⏵ auto mode on (shift+tab to cycle)\n'


class ScreenHash(unittest.TestCase):
    def test_status_line_counters_do_not_count_as_a_change(self):
        self.assertEqual(supervisor.screen_hash(tab('All done.', 'Opus 5.5 · ctx 8% · 7d 55%')),
                         supervisor.screen_hash(tab('All done.', 'Opus 5.5 · ctx 9% · 7d 56%')))

    def test_text_above_the_prompt_still_counts(self):
        self.assertNotEqual(supervisor.screen_hash(tab('Run 55 done.', 'ctx 8%')),
                            supervisor.screen_hash(tab('Run 56 done.', 'ctx 8%')))

    def test_a_draft_in_the_prompt_still_counts(self):
        a = tab('All done.', 'ctx 8%')
        self.assertNotEqual(supervisor.screen_hash(a), supervisor.screen_hash(a.replace('❯\xa0', '❯ yes 2')))

    def test_screen_without_a_prompt_hashes_whole(self):
        self.assertNotEqual(supervisor.screen_hash('working 1%'), supervisor.screen_hash('working 2%'))


class TickingStatusLineStillCloses(unittest.TestCase):
    G = gv.GaveUpSummaryTabCloses
    setUp, start, humanize = G.setUp, G.start, G.humanize
    mkgoal, screen, sup, ap, st, patch, calls, suplog, finish = (
        G.mkgoal, G.screen, G.sup, G.ap, G.st, G.patch, G.calls, G.suplog, G.finish)

    def test_rising_weekly_usage_does_not_hold_the_close(self):
        self.humanize(tab('All units done.', 'Opus 5.5 · ctx 8% · 7d 55%'))
        self.sup('tick'); self.assertNotIn('close-surface', self.calls())
        self.screen('LANE', tab('All units done.', 'Opus 5.5 · ctx 8% · 7d 56%'))  # another lane used quota
        self.sup('tick')
        self.assertEqual(self.calls().count('close-surface --surface LANE --force'), 1)


if __name__ == '__main__':
    unittest.main()
