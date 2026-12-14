"""R2 (finished-but-wanted review): the same dead minutes move the deadline once.

A proxy outage that comes and goes leaves a StopFailure run open (core `stopfail.since`, kept across resumes) while a
resumed reply sits in Claude Code's API retry loop (the supervisor's turnlog streak). Both used to count the overlap:
the streak at its end, and clear_attention again from `stopfail.since`. Fake state, injected clock, no agent, no sleep."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import io, json, sys, time, unittest
from unittest import mock

import test_finished_but_wanted_u2b as u2b  # noqa: E402  its Base (state sandbox, deadline helpers)
from nightlane import core, supervisor as sup  # noqa: E402


class DeadTimeCountedOnce(u2b.Base):
    def setUp(self):
        super().setUp()
        self.T = float(int(time.time()))

    def tick(self, at, retrying_since, mem):
        st = core.load('LANE')
        tl = {'queued': 0, 'retrying_since': retrying_since, 'retries': 5 if retrying_since else 0}
        with mock.patch.object(sup.turnlog, 'read', return_value=tl):
            sup.retry_deadline([('LANE', st)], mem, at)

    def tool(self):
        with mock.patch.object(sys, 'stdin', io.StringIO(json.dumps({'tool_name': 'Bash'}))), \
                mock.patch.object(sys, 'stdout', io.StringIO()):
            core.cli(['hook-tool'])

    def sf(self, since):
        return {'error': 'server_error', 'raw': 'ERR_PROXY_TUNNEL', 'ts': int(since), 'n': 2, 'since': int(since),
                'slept': 0}

    def test_a_streak_inside_an_open_stopfail_run_is_counted_once(self):
        T = self.T
        self.put(stopfail=self.sf(T - 60 * 60))  # dead since an hour ago
        mem = {}
        self.tick(T - 120, T - 30 * 60, mem)     # the resumed reply retried for the last 30 min
        self.tick(T - 60, None, mem)             # streak over
        self.tool()                              # real work: the StopFailure run ends now
        self.assertAlmostEqual(self.moved(), 60 * 60, delta=90)  # one hour dead, not 1 h + the streak

    def test_a_streak_ending_after_the_stopfail_run_was_cleared_adds_nothing_more(self):
        T = self.T
        self.put(stopfail=self.sf(T - 60 * 60))
        mem = {}
        self.tick(T - 120, T - 30 * 60, mem)
        self.tool()                              # clear_attention counts the whole hour first
        self.tick(T, None, mem)                  # then the supervisor sees the streak end
        self.assertAlmostEqual(self.moved(), 60 * 60, delta=90)

    def test_the_part_of_a_streak_before_the_stopfail_run_still_counts(self):
        T = self.T
        mem = {}
        self.put()
        self.tick(T - 50 * 60, T - 80 * 60, mem)   # retrying since 80 min ago, no StopFailure yet
        st = core.load('LANE')
        st['stopfail'] = self.sf(T - 40 * 60)      # then a failure ended the reply 40 min ago
        core.save(st, 'LANE')
        self.tick(T - 20 * 60, T - 80 * 60, mem)   # a resumed reply retries again, inside the run
        self.tick(T - 10 * 60, None, mem)
        self.tool()
        self.assertAlmostEqual(self.moved(), 80 * 60, delta=90)  # 80 min dead in all, each minute once

    def test_a_streak_without_a_stopfail_run_counts_whole(self):
        T = self.T
        self.put()
        mem = {}
        self.tick(T - 60, T - 30 * 60, mem)
        self.tick(T, None, mem)
        self.assertAlmostEqual(self.moved(), 29 * 60, delta=2)  # counted to the last retrying tick


if __name__ == '__main__':
    unittest.main()
