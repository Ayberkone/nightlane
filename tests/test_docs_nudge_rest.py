"""The docs say how an idle manager is nudged and when it rests, as the supervisor does it today.

Review round 1 of the nudge-rest lane, 13 Dec: docs/reference/cli.md still said a manager that does nothing is asked
again after 30, 60 minutes, then every 2 hours, and that only a "nothing can start" reply rests it. Since then two
nudges in a row that changed nothing rest it too, and `supervisor status` prints a resting reason the page never
explained. The status line quoted on the page is the one nudge_lines renders."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import datetime as dt, os, unittest

from nightlane import supervisor  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))


def read(rel):
    with open(os.path.join(ROOT, rel), encoding='utf-8') as f:
        return f.read()


def nudge_paragraph():
    """The cli.md paragraph about the idle-manager nudge."""
    paras = [p for p in read('docs/reference/cli.md').split('\n\n') if "tells that repo's manager to start" in p]
    assert len(paras) == 1, paras
    return paras[0]


class CliPageNamesTheFruitlessRest(unittest.TestCase):

    def test_it_says_nudges_are_judged_by_what_followed_not_by_words(self):
        p = nudge_paragraph()
        self.assertIn('judged by what it led to, not by the words of the reply', p)
        self.assertIn(f'After {supervisor.FRUITLESS_REST} such nudges in a row the manager rests', p)
        self.assertIn('plan-only commits do not count', p)

    def test_it_names_every_lift_and_the_rest_knob(self):
        p = nudge_paragraph()
        for lift in ('a lane of its repo works or ends', 'a code commit lands',
                     'the owner decides a suggestion for the project', 'else after 4 hours',
                     '`NIGHTLANE_SUP_MGR_REST`', '`nightlane suggest approve|skip`'):
            self.assertIn(lift, p)

    def test_it_keeps_the_phrase_rule_and_the_no_git_fallback(self):
        p = nudge_paragraph()
        self.assertIn('"nothing can start" still rests it after one nudge', p)
        self.assertIn('also lifts when a plan file changes', p)
        self.assertIn('not a git repo keeps the plain backoff', p)

    def test_the_quoted_status_line_is_the_one_the_supervisor_prints(self):
        due = dt.datetime(2026, 12, 13, 17, 40).timestamp()
        row = {'since': due - 3600, 'last': due - 600, 'due': due, 'rest': 'fruitless', 'repo': '/r'}
        line = supervisor.nudge_lines({'~mgrstat': {'mgr': row}}, due - 60)[0]
        shown = line[line.index('next 17:40'):]
        self.assertIn(shown, nudge_paragraph())
        phrase = supervisor.nudge_lines({'~mgrstat': {'mgr': dict(row, rest=True)}}, due - 60)[0]
        self.assertIn(phrase[phrase.index('(resting'):], nudge_paragraph())


def config_row(knob):
    """The configuration.md table row of one knob."""
    rows = [r for r in read('docs/reference/configuration.md').splitlines() if r.startswith(f'| `{knob}`')]
    assert len(rows) == 1, rows
    return rows[0]


class ConfigTableNamesTheFruitlessRest(unittest.TestCase):
    """Review round 1, R2: the MGR_REST row described only the "nothing can start" rest, lifted by a lane end or a
    plan-file change, though the knob now also times the rest after nudges that changed nothing."""

    def test_the_rest_row_names_the_fruitless_rest_and_every_lift(self):
        r = config_row('NIGHTLANE_SUP_MGR_REST')
        self.assertIn(f'A manager rests after {supervisor.FRUITLESS_REST} nudges in a row that changed nothing', r)
        self.assertIn('whatever words it answered with', r)
        self.assertIn('plan-only commits do not count', r)
        for lift in ('a lane of the repo works or ends', 'a code commit lands',
                     'the owner decides a suggestion for the project', '"nothing can start" still rests it',
                     'also lifts when a file under the repo'):
            self.assertIn(lift, r)
        self.assertIn(f'`{supervisor.MGR_REST}`'.replace('.0`', '`'), r)

    def test_the_nudge_cap_row_says_the_backoff_gives_way_to_the_rest(self):
        r = config_row('NIGHTLANE_SUP_MGR_NUDGE_CAP')
        self.assertIn(f'{supervisor.FRUITLESS_REST} nudges in a row that changed nothing rest the manager instead', r)
        self.assertIn('not a git repo keeps this plain backoff', r)


if __name__ == '__main__':
    unittest.main()
