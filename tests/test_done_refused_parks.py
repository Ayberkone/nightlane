"""11 Dec 20:04–20:13: a lane whose open units waited on staff traffic and a 23 Dec date gate said DONE (parked) eight
cycles in a row, about 30 s apart. Each was refused ("DONE refused — U4, U5, U9 still open") without the agent being
told why, its progress commits kept the no-progress check quiet, and the lane ran out its cycle budget.

Now: `BLOCKED(wait): <until …>` marks a unit that waits on a date or an outside event (not workable, not a question),
a lane with only such units left ends `parked: waiting on …`; a refused DONE is explained in the next prompt; and a
second refused DONE in a row with nothing new ticked ends the lane as `stopped: …`, never as DONE."""
import datetime, glob, os, re, subprocess, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _w  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from nightlane import core, decide, goalfile, review  # noqa: E402

UNITS = ('- [x] U1 a done: abc1234\n'
         '- [ ] U4 ship it and check staff traffic next cycle\n'
         '- [ ] U5 flip (date-gated, not before 2026-12-23)\n'
         '- [ ] U9 finish books\n')


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True).stdout.strip()


class Base(unittest.TestCase):
    def setUp(self):
        self.repo = os.path.realpath(tempfile.mkdtemp())
        git(self.repo, 'init', '-q')
        git(self.repo, 'config', 'user.email', 't@example.invalid'); git(self.repo, 'config', 'user.name', 'T')
        git(self.repo, 'commit', '-q', '--allow-empty', '-m', 'base')
        self.goal = os.path.join(self.repo, 'NIGHTLANE-x.md')
        for name in ('event', 'log'):
            p = mock.patch.object(core, name, side_effect=lambda *a, **k: None)
            p.start()
            self.addCleanup(p.stop)

    def st(self, units=UNITS, **extra):
        _w(self.goal, f'# goal\n\n## Units\n\n{units}')
        return dict({'goal': self.goal, 'repo': self.repo, 'cycle': 5, 'max_cycles': 12, 'status': 'running',
                     'progress': self.goal[:-3] + '-PROGRESS.md', 'no_review': True}, **extra)


class WaitMarker(Base):
    WAITING = ('- [x] U1 a done: abc1234\n'
               '- [ ] U4 ship it and check staff traffic next cycle\n'
               '  - BLOCKED(wait): first staff admin traffic\n'
               '- [ ] U5 flip\n'
               '  - BLOCKED(wait): until 2026-12-23 (date gate)\n'
               '- [ ] U9 finish books\n'
               '  - BLOCKED(dep:U5)\n')

    def setUp(self):
        super().setUp()
        # a dated wait stops blocking on its day: judge U5's 23 Dec gate on the day of the report (11 Dec), not on
        # the real clock, or these tests fail from 23 Dec on with no code change
        p = mock.patch.object(goalfile, 'today', lambda: datetime.date(2026, 12, 11))
        p.start()
        self.addCleanup(p.stop)

    def test_the_date_gate_opens_on_its_day(self):
        self.st(self.WAITING)
        with mock.patch.object(goalfile, 'today', lambda: datetime.date(2026, 12, 23)):
            g = goalfile.parse_goal(self.goal)
        self.assertEqual(g['actionable'], 2)  # U5 is workable again, so U9 (dep on U5) is open work too
        self.assertEqual([w['id'] for w in g['waits']], ['U4'])

    def test_a_waiting_unit_is_not_workable_and_not_a_question(self):
        self.st(self.WAITING)
        g = goalfile.parse_goal(self.goal)
        self.assertEqual(g['actionable'], 0)
        self.assertEqual(g['owner_questions'], [])
        self.assertEqual([w['id'] for w in g['waits']], ['U4', 'U5'])
        self.assertEqual(review.open_units(self.goal), [])

    def test_only_waiting_units_left_ends_the_lane_parked(self):
        self.st(self.WAITING)
        why = decide.waiting_end(self.goal)
        self.assertTrue(why.startswith('parked: waiting on U4: first staff admin traffic'), why)
        self.assertIn('(+1 more)', why)
        self.assertNotIn('needs you', why)

    def test_an_owner_question_still_comes_first(self):
        self.st(self.WAITING + '- [ ] U6 pick\n  - BLOCKED(owner): A or B? — since 2026-12-11\n')
        self.assertTrue(decide.waiting_end(self.goal).startswith('needs you: U6: A or B?'))

    def test_the_marker_inside_backticks_is_prose(self):
        self.st('- [ ] U1 explain `- BLOCKED(wait): x` in the docs\n  - write `BLOCKED(wait): x` here\n')
        self.assertEqual(goalfile.parse_goal(self.goal)['actionable'], 1)


class RefusedDone(Base):
    def test_a_refused_done_is_explained_in_the_next_prompt(self):
        st = self.st()
        self.assertEqual(review.hold_done(st, 'lane', 'DONE'), 'CONTINUE')
        self.assertEqual(st['done_refused']['units'], ['U4', 'U5', 'U9'])
        self.assertIsNone(review.refused_end(st))
        p = core.resume_prompt(st)
        self.assertIn('nightlane refused your last `NIGHTLANE: DONE`: U4, U5, U9 are still open', p)
        self.assertIn('BLOCKED(wait)', p)

    def test_a_second_refused_done_with_nothing_new_ticked_ends_the_lane_never_as_done(self):
        st = self.st()
        review.hold_done(st, 'lane', 'DONE')
        st['cycle'] += 1
        self.assertEqual(review.hold_done(st, 'lane', 'DONE'), 'CONTINUE')
        why = review.refused_end(st)
        self.assertEqual(why, 'stopped: the agent said DONE 2 cycles in a row with U4, U5, U9 open')

    def test_a_unit_ticked_between_or_a_continue_starts_the_count_again(self):
        st = self.st()
        review.hold_done(st, 'lane', 'DONE')
        _w(self.goal, f"# goal\n\n## Units\n\n{UNITS.replace('- [ ] U4', '- [x] U4')}")
        review.hold_done(st, 'lane', 'DONE')
        self.assertEqual(st['done_refused']['count'], 1)
        self.assertIsNone(review.refused_end(st))
        review.hold_done(st, 'lane', 'CONTINUE')
        self.assertNotIn('done_refused', st)
        self.assertNotIn('refused', core.resume_prompt(st))

    def test_end_cycle_stops_the_lane_on_the_second_refusal(self):
        st = self.st()
        finished = []
        with mock.patch.object(core, 'finish', side_effect=lambda st_, s, why, **k: finished.append(why)), \
                mock.patch.object(core, 'save'), mock.patch.object(core, 'spawn_next_cycle'), \
                mock.patch.object(core, 'budget_left', return_value=None), \
                mock.patch.object(decide, 'end_of_cycle', return_value=None):
            core.end_cycle(st, 'lane', 'DONE', 1)
            self.assertEqual(finished, [])
            core.end_cycle(st, 'lane', 'DONE', 1)
        self.assertEqual(finished, ['stopped: the agent said DONE 2 cycles in a row with U4, U5, U9 open'])


class DatedWaitsInTests(unittest.TestCase):
    def test_a_test_with_a_dated_wait_pins_the_day(self):
        """A dated wait stops blocking on its day, so a test that writes one with a fixed date must pin
        goalfile.today; else it passes today and fails once the real clock reaches the date."""
        here = os.path.dirname(os.path.abspath(__file__))
        loose = []
        for path in sorted(glob.glob(os.path.join(here, 'test_*.py'))):
            with open(path, encoding='utf-8') as f:
                text = f.read()
            dated = [m.group(0) for m in re.finditer(r'BLOCKED\(wait\)[^\n\'"]*', text)
                     if goalfile.WAIT_DATE_RE.search(m.group(0))]
            if dated and "goalfile, 'today'" not in text:
                loose.append(f'{os.path.basename(path)}: {dated[0]}')
        self.assertEqual(loose, [])


if __name__ == '__main__':
    unittest.main()
