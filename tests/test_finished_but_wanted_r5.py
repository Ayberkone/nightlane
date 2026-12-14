"""R5 (finished-but-wanted review): when a working lane's deadline moves, its keep-awake moves with it.

keep_awake runs caffeinate for "seconds until the deadline" and ran only at start, resume, unpause and recover. A
deadline moved by sleep (U2a), a dead reply (U2b), an API retry streak or a typed CONTINUE revive (U2c) kept the old
caffeinate, so the Mac could idle-sleep through the time the lane just got back. Fake state, a fake Popen (nothing is
started), no agent, no tab, no sleep."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import datetime as dt, io, json, os, sys, time, unittest
from unittest import mock

import test_finished_but_wanted_u2c as u2c  # noqa: E402  its Base (state sandbox, goal, cli helpers)
from nightlane import core, supervisor as sup  # noqa: E402

REAL_KEEP_AWAKE = core.keep_awake


class AwakeFollowsDeadline(u2c.Base):
    def setUp(self):
        super().setUp()
        self.argvs, self.killed = [], []
        env = {k: v for k, v in os.environ.items() if k not in ('NIGHTLANE_NO_CAFFEINATE', 'NIGHTLANE_DRY_SPAWN')}
        for p in (mock.patch.object(core, 'keep_awake', REAL_KEEP_AWAKE),
                  mock.patch.object(core, 'awake_argv', lambda secs: ['awake', str(secs)]),
                  mock.patch.object(core.subprocess, 'Popen', self.popen),
                  mock.patch.object(core.os, 'kill', lambda pid, sig: self.killed.append(pid)),
                  mock.patch.dict(os.environ, env, clear=True)):
            p.start()
            self.addCleanup(p.stop)

    def popen(self, argv, **kw):
        self.argvs.append(argv)
        return mock.Mock(pid=4000 + len(self.argvs))

    def awake_secs(self):
        self.assertTrue(self.argvs, 'no caffeinate started')
        return int(self.argvs[-1][1])

    def left(self):
        return (self.deadline() - dt.datetime.now()).total_seconds()

    def test_a_dead_reply_ending_restarts_caffeinate_for_the_new_deadline(self):
        since = int(time.time() - 90 * 60)
        self.put(u2c.GOAL_OPEN, past=False, caffeinate_pid=3999,
                 stopfail={'error': 'server_error', 'ts': since, 'n': 3, 'since': since, 'slept': 0})
        with mock.patch.object(sys, 'stdin', io.StringIO(json.dumps({'tool_name': 'Bash'}))), \
                mock.patch.object(sys, 'stdout', io.StringIO()):
            core.cli(['hook-tool'])
        self.assertAlmostEqual(self.awake_secs(), self.left(), delta=120)
        self.assertGreater(self.awake_secs(), 2 * 3600)
        self.assertIn(3999, self.killed)  # the old one, set for the old deadline, is stopped
        self.assertEqual(core.load('LANE')['caffeinate_pid'], 4001)

    def test_a_sleep_gap_restarts_caffeinate(self):
        st = self.put(u2c.GOAL_OPEN, past=False)
        sup.slept_deadline('LANE', st, 2 * 3600, time.time())
        self.assertAlmostEqual(self.awake_secs(), self.left(), delta=120)
        self.assertEqual(core.load('LANE').get('caffeinate_pid'), 4001)

    def test_a_typed_continue_revive_restarts_caffeinate(self):
        self.put(u2c.GOAL_OPEN, window=6 * 3600)
        self.prompt('NIGHTLANE: CONTINUE')
        self.assertAlmostEqual(self.awake_secs(), 6 * 3600, delta=120)
        self.assertEqual(core.load('LANE').get('caffeinate_pid'), 4001)

    def test_a_paused_lane_gets_it_at_unpause_not_now(self):
        st = self.put(u2c.GOAL_OPEN, past=False, status='paused')
        core.shift_deadline(st, 3600)
        self.assertEqual(self.argvs, [])


if __name__ == '__main__':
    unittest.main()
