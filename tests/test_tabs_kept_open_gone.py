"""A kept-open finished tab that is no longer there stops being listed as "stays open".

The evidence, 6 Dec: `nightlane status --all` listed five finished tabs as "stays open: someone typed in it after
it finished"; none of them existed any more (closed by hand, or lost in the 1 Dec cmux crash). The kept paths never
asked the backend whether the tab was there, so the lines stayed forever. Now a kept tab the backend says is gone is
marked closed (asked at most once per CLOSE_GRACE); a tab the backend cannot see either way stays listed. Fake clock;
fake backend."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import unittest  # noqa: E402

import test_tabs_finished_close_themselves as tu  # noqa: E402  module import: its test classes must not run twice
from nightlane import supervisor  # noqa: E402

Q = {'manager_surface': 'MGR'}


class GoneTabsAreForgotten(tu.Base):
    def test_typed_in_tab_that_is_gone_is_closed(self):
        self.b.tabs = {'MGR'}
        st = self.tab_lane(human_at=tu.T0 + 100)
        m = self.mem(st, close_kept='someone typed in it after it finished')
        self.assertFalse(supervisor.close_finished('A', st, m, Q, tu.T0 + 600))
        self.assertEqual(m.get('closed'), st['finished_at'])
        self.assertNotIn('close_kept', m)
        self.assertIn('is already gone', self.log())
        self.assertEqual(self.closes(), [])

    def test_blocked_tab_that_is_gone_is_closed(self):
        self.b.tabs = {'MGR'}
        st = self.tab_lane(finished_reason='needs you: U2: which port?')
        m = self.mem(st)
        supervisor.close_finished('A', st, m, Q, tu.T0 + 600)
        self.assertEqual(m.get('closed'), st['finished_at'])
        self.assertNotIn('stays open', self.log())

    def test_a_live_kept_tab_stays_listed(self):
        st = self.tab_lane(human_at=tu.T0 + 100)
        m = self.mem(st)
        supervisor.close_finished('A', st, m, Q, tu.T0 + 600)
        self.assertNotIn('closed', m)
        self.assertIn('stays open: someone typed in it after it finished', self.log())

    def test_unknown_backend_answer_is_not_gone(self):
        self.b.tabs = None
        st = self.tab_lane(human_at=tu.T0 + 100)
        m = self.mem(st)
        supervisor.close_finished('A', st, m, Q, tu.T0 + 600)
        self.assertNotIn('closed', m)

    def test_asks_the_backend_at_most_once_per_grace(self):
        asked = []
        self.b.tab_exists = lambda s: asked.append(s) or True
        st = self.tab_lane(human_at=tu.T0 + 100)
        m = self.mem(st)
        for t in range(0, int(tu.GRACE), 60):
            supervisor.close_finished('A', st, m, Q, tu.T0 + 600 + t)
        self.assertEqual(len(asked), 1)
        supervisor.close_finished('A', st, m, Q, tu.T0 + 600 + tu.GRACE)
        self.assertEqual(len(asked), 2)


if __name__ == '__main__':
    unittest.main()
