"""R4 (finished-but-wanted review): a revive past the deadline gets its fresh window, not the outage on top.

Cases #16/#17: a lane died on a proxy error (StopFailure run open since the evening), the owner revived it the next
morning past its deadline. fresh_window gave now + window; then the first tool use ended the StopFailure run and
clear_attention added the whole 9 h outage again. Fake state and goal, no agent, no tab, no sleep."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import datetime as dt, io, json, sys, time, unittest
from unittest import mock

import test_finished_but_wanted_u2c as u2c  # noqa: E402  its Base (state sandbox, goal, cli helpers)
from nightlane import core, supervisor as sup  # noqa: E402


class FreshWindowNotPlusOutage(u2c.Base):
    def sf(self, hours_ago):
        since = int(time.time() - hours_ago * 3600)
        return {'error': 'server_error', 'raw': 'ERR_PROXY_TUNNEL', 'ts': since, 'n': 5, 'since': since, 'slept': 0}

    def tool(self):
        with mock.patch.object(sys, 'stdin', io.StringIO(json.dumps({'tool_name': 'Bash'}))), \
                mock.patch.object(sys, 'stdout', io.StringIO()):
            core.cli(['hook-tool'])

    def test_resume_then_a_tool_use_gives_now_plus_window(self):
        self.put(u2c.GOAL_OPEN, status='stalled', window=6 * 3600, stopfail=self.sf(9))
        self.cli('resume')
        self.tool()
        self.assertNotIn('stopfail', core.load('LANE'))
        self.assertAlmostEqual((self.deadline() - self.now).total_seconds(), 6 * 3600, delta=120)

    def test_unpause_then_a_tool_use_gives_now_plus_window(self):
        self.put(u2c.GOAL_OPEN, status='paused', owner_took=1, paused_from='running', window=6 * 3600,
                 stopfail=self.sf(8))
        self.cli('unpause')
        self.tool()
        self.assertAlmostEqual((self.deadline() - self.now).total_seconds(), 6 * 3600, delta=120)

    def test_dead_time_after_the_revive_still_counts(self):
        self.put(u2c.GOAL_OPEN, status='stalled', window=6 * 3600, stopfail=self.sf(9))
        self.cli('resume')
        st = core.load('LANE')
        st['stopfail']['since'] -= 30 * 60  # the revived reply then sat dead 30 min
        core.save(st, 'LANE')
        self.tool()
        self.assertAlmostEqual((self.deadline() - self.now).total_seconds(), 6.5 * 3600, delta=120)

    def test_a_retry_streak_counts_only_from_the_revive(self):
        self.put(u2c.GOAL_OPEN, status='stalled', window=6 * 3600)
        self.cli('resume')
        T = float(int(time.time()))
        mem = {}
        for at, since in ((T, T - 3 * 3600), (T + 600, None)):  # a streak seen since 3 h ago ends 10 min after
            tl = {'queued': 0, 'retrying_since': since, 'retries': 5 if since else 0}
            with mock.patch.object(sup.turnlog, 'read', return_value=tl):
                sup.retry_deadline([('LANE', core.load('LANE'))], mem, at)
        self.assertLess((self.deadline() - self.now).total_seconds(), 6 * 3600 + 15 * 60)


if __name__ == '__main__':
    unittest.main()
