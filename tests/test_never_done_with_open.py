"""A lane never ends DONE with a unit open (11 Dec: 32 of 66 finished lanes read "N-1/N done").

The agent saying DONE with work open is refused and the lane goes on; it can still end on its limits or after
cycles without progress, but never as DONE. The plan's own "Review: …" / "Final check: …" unit, when its check is
nothing but Verify-all, is closed by nightlane itself right before DONE: its final full run and its review are
the proof, and the goal says so on the unit."""
import os, subprocess, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _r, _w  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from nightlane import core, review  # noqa: E402

VA = 'python3 -m unittest discover -s tests'


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True).stdout.strip()


class NeverDoneWithOpen(unittest.TestCase):
    def setUp(self):
        self.repo = os.path.realpath(tempfile.mkdtemp())
        git(self.repo, 'init', '-q')
        git(self.repo, 'config', 'user.email', 't@example.invalid'); git(self.repo, 'config', 'user.name', 'T')
        git(self.repo, 'commit', '-q', '--allow-empty', '-m', 'base')
        self.head = git(self.repo, 'rev-parse', 'HEAD')
        self.goal = os.path.join(self.repo, 'NIGHTLANE-x.md')
        self.events = []
        for name, fn in (('event', lambda st, s, kind, detail: self.events.append((kind, detail))),
                         ('log', lambda *a, **k: None)):
            p = mock.patch.object(core, name, side_effect=fn)
            p.start()
            self.addCleanup(p.stop)

    def st(self, units, **extra):
        _w(self.goal, f'# goal\n\nVerify-all: `{VA}`\n\n## Units\n\n{units}')
        return dict({'goal': self.goal, 'repo': self.repo, 'cycle': 4, 'status': 'running',
                     'review': {'rounds': [{'round': 1}], 'done': True, 'open': []}}, **extra)

    def test_done_with_a_work_unit_open_is_refused(self):
        st = self.st('- [x] U1 a done: abc1234\n- [ ] U2 b\n  - verify: `true`\n- [ ] U3 Final check: Verify-all passes\n'
                     f'  - verify: `{VA}`\n')
        self.assertEqual(review.hold_done(st, 'lane', 'DONE'), 'CONTINUE')
        self.assertTrue(any('said DONE with U2 open' in d for _, d in self.events), self.events)

    def test_a_final_check_unit_is_closed_by_nightlane_with_its_proof(self):
        st = self.st('- [x] U1 a done: abc1234\n- [ ] U2 Final check: Verify-all passes, the diff self-reviewed\n'
                     f'  - verify: `{VA}`\n')
        self.assertEqual(review.hold_done(st, 'lane', 'DONE'), 'DONE')
        with mock.patch.dict(os.environ, {'NIGHTLANE_LANE_REVIEW': 'on'}):
            self.assertEqual(review.close_stand_ins(st, 'lane'), ['U2'])
        text = _r(self.goal)
        self.assertIn(f'- [x] U2 Final check: Verify-all passes, the diff self-reviewed done: {self.head[:7]}\n'
                      f'  - verify: `{VA}`\n'
                      f'  - closed by nightlane: the whole Verify-all passed at {self.head[:7]}; review: 1 round, '
                      'every finding fixed and ticked', text)
        self.assertNotIn('- [ ]', text)
        self.assertIn('U2', st['ticked_before'])

    def test_a_final_check_with_a_check_of_its_own_is_the_agents_to_do(self):
        st = self.st('- [x] U1 a done: abc1234\n- [ ] U2 Final check: write docs/x.md\n  - verify: `python3 tools/docs_check.py`\n')
        self.assertEqual(review.hold_done(st, 'lane', 'DONE'), 'CONTINUE')
        self.assertEqual(review.close_stand_ins(st, 'lane'), [])

    def test_an_open_review_finding_blocks_done(self):
        st = self.st('- [x] U1 a done: abc1234\n- [ ] R1 Review finding: x (a.py:1)\n')
        self.assertEqual(review.hold_done(st, 'lane', 'DONE'), 'CONTINUE')
        st = self.st('- [x] U1 a done: abc1234\n', review={'rounds': [{'round': 2}], 'done': True,
                                                         'open': [{'where': 'a.py:1', 'what': 'x'}]})
        self.assertEqual(review.hold_done(st, 'lane', 'DONE'), 'CONTINUE')

    def test_units_that_wait_on_the_owner_do_not_hold_done(self):
        # decide.end_of_cycle ends such a lane with "needs you"; hold_done does not loop on it
        st = self.st('- [x] U1 a done: abc1234\n- [ ] U2 b\n  - BLOCKED(owner): which name? — since 2026-12-11\n')
        self.assertEqual(review.open_units(self.goal), [])

    def test_with_review_off_the_unit_says_so(self):
        st = self.st('- [x] U1 a done: abc1234\n- [ ] U2 Review: self-review the diff\n', no_review=True)
        self.assertEqual(review.close_stand_ins(st, 'lane'), ['U2'])
        self.assertIn('review off', _r(self.goal))

    def test_continue_is_left_alone(self):
        st = self.st('- [ ] U1 a\n')
        self.assertEqual(review.hold_done(st, 'lane', 'CONTINUE'), 'CONTINUE')


if __name__ == '__main__':
    unittest.main()
