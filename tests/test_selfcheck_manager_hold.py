"""selfcheck's why for an owner-nudge into a manager tab names what really held the tab: unsent text in its prompt that
held its wakes, and the Mac asleep just before.

The evidence, 17 Dec 18:47: the owner typed "internet is back, continue" into a manager tab. The view said only
"manager not woken in the hour before". The supervisor log said more: a dim prompt suggestion had held the manager's
wakes since 16:22 ("unsent text in its prompt (…) — nothing is typed over it"), and the Mac had slept most of the
hour, waking 14 s before the owner typed. Fake transcripts, state and supervisor log in a temp dir."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import json, os, sys, unittest  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, ROOT)
from nightlane import selfcheck  # noqa: E402
import test_selfcheck_owner_nudge as nudge  # noqa: E402  (a module import: its test classes do not run twice)

HOLD = 'manager tab {tab}: unsent text in its prompt ("{text}") — nothing is typed over it; wakes wait until it is sent or cleared'
GONE = 'manager tab {tab}: the unsent text is gone (draft "{text}" since 16:22); 2 lane events go in now'
SLEPT = 'slept {n} s — quiet timers shifted, no resumes this tick'


class Hold(nudge.Base):
    sup, view = nudge.View.sup, nudge.View.view

    def test_unsent_text_holding_the_wakes_is_named_from_when_it_began(self):
        first = 60 + 145 * 60
        self.sup((first, HOLD.format(tab='M-APP', text='lanes looking idle again?')),
                 (60 + 68 * 60, HOLD.format(tab='M-APP', text='lanes looking idle again?')),  # logged again after a nap
                 (60 + 39 * 60, HOLD.format(tab='M-APP', text='lanes looking idle again?')))
        self.turn('manager', 'internet is back, continue')
        v = self.view()
        self.assertIn(f'manager wakes held since {selfcheck._hhmm(self.now - first)} by unsent text in its prompt '
                      f'("lanes looking idle again?")', v)

    def test_a_hold_that_ended_before_the_nudge_is_not_named(self):
        self.sup((60 + 3 * 3600, HOLD.format(tab='M-APP', text='keep the default')),
                 (60 + 2 * 3600, GONE.format(tab='M-APP', text='keep the default')))
        self.turn('manager', 'continue')
        self.assertNotIn('held since', self.view())

    def test_a_hold_that_ends_only_after_the_nudge_was_on_at_the_nudge(self):
        self.sup((60 + 600, HOLD.format(tab='M-APP', text='x')), (30, GONE.format(tab='M-APP', text='x')))
        self.turn('manager', 'continue')
        self.assertIn('manager wakes held since', self.view())

    def test_the_mac_asleep_before_the_nudge_is_named(self):
        self.sup((60 + 14 + 2292 + 60, SLEPT.format(n=1702)),  # ended 39 min before: 21 min of it in the hour
                 (60 + 14, SLEPT.format(n=2292)))
        self.turn('manager', 'internet is back, continue')
        v = self.view()
        woke = selfcheck._hhmm(self.now - 60 - 14)
        self.assertIn(f'the Mac slept 59 min of the hour before, woke {woke}, the nudge came 14 s after', v)
        self.assertIn('manager not woken in the hour before', v)

    def test_no_nap_no_hold_reads_as_before(self):
        self.sup((60 + 20 * 60, 'manager woken: 2 lanes have news'))
        self.turn('manager', 'why idle?')
        v = self.view()
        self.assertNotIn('slept', v)
        self.assertNotIn('held since', v)
        self.assertIn('manager last woken 20 min before', v)


class HoldManyManagers(Hold):
    def setUp(self):
        super().setUp()
        self.other = os.path.join(self.tmp, 'other')
        os.makedirs(self.other, exist_ok=True)
        with open(os.path.join(self.state, 'supervisor', 'queue.json'), 'w') as f:
            json.dump({'manager_surface': 'M-OTHER',
                       'managers': {self.repo: {'surface': 'M-APP', 'handoff': None},
                                    self.other: {'surface': 'M-OTHER', 'handoff': None}}}, f)

    def test_no_nap_no_hold_reads_as_before(self):
        # with several managers a wake is this one's only when it names this repo (ManyManagers)
        self.sup((60 + 20 * 60, f'manager woken: nothing has run in {self.repo} for 40 min. Start the next lane'))
        self.turn('manager', 'why idle?')
        v = self.view()
        self.assertNotIn('slept', v)
        self.assertNotIn('held since', v)
        self.assertIn('manager last woken 20 min before', v)

    def test_the_other_managers_unsent_text_is_not_blamed_on_this_one(self):
        self.sup((60 + 600, HOLD.format(tab='M-OTHER', text='close the old tabs')))
        self.turn('manager', 'continue')
        self.assertNotIn('held since', self.view())


if __name__ == '__main__':
    unittest.main()
