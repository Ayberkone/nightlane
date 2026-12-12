"""11 Dec 19:21: `ensure` started a supervisor on the new code; it beats only after its first (minutes-long) tick,
so the heartbeat still named its predecessor's old code. `doctor` said "older code than is installed", and the next
`ensure` killed the fresh supervisor 4 s after it came up. A heartbeat of another process than the lock holder says
nothing about the running code, and a new supervisor claims the heartbeat at once."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, unittest
from unittest import mock

import test_supervisor_version as base  # noqa: E402
from nightlane import supervisor  # noqa: E402


class FreshSupervisorIsNotKilled(base.Base):
    def predecessor_beat(self, pid):
        with mock.patch.object(supervisor, 'code_fingerprint', return_value='old'), \
                mock.patch.object(supervisor.os, 'getpid', return_value=pid):
            supervisor.write_heartbeat(self.now - 30, [])

    def test_a_heartbeat_of_another_process_than_the_lock_holder_is_not_old_code(self):
        self.predecessor_beat(111)
        with mock.patch.object(supervisor, 'code_fingerprint', return_value='new'), \
                mock.patch.object(supervisor, 'running_pid', return_value=222):
            self.assertIsNone(supervisor.old_code())
            self.assertIsNone(supervisor.old_code(222))
            self.assertTrue(supervisor.old_code(111))  # the holder's own beat still warns

    def test_ensure_leaves_a_fresh_supervisor_that_has_not_beaten_yet(self):
        self.predecessor_beat(111)
        with mock.patch.dict(os.environ, {'NIGHTLANE_SUP_NO_DAEMON': ''}), \
                mock.patch.object(supervisor, 'code_fingerprint', return_value='new'), \
                mock.patch.object(supervisor, 'running_pid', return_value=222), \
                mock.patch.object(supervisor, 'stop_old') as stop:
            self.assertEqual(supervisor.ensure(), 0)
        stop.assert_not_called()

    def test_ensure_still_replaces_a_holder_running_old_code(self):
        self.predecessor_beat(222)
        pids = iter([222, None])
        with mock.patch.dict(os.environ, {'NIGHTLANE_SUP_NO_DAEMON': ''}), \
                mock.patch.object(supervisor, 'code_fingerprint', return_value='new'), \
                mock.patch.object(supervisor, 'running_pid', side_effect=lambda: next(pids, None)), \
                mock.patch.object(supervisor, 'stop_old') as stop, \
                mock.patch.object(supervisor, 'live', return_value=False), \
                mock.patch.object(supervisor, 'manager_alive', return_value=False):
            supervisor.ensure()
        stop.assert_called_once_with(222)

    def test_a_new_supervisor_claims_the_heartbeat_at_start_and_keeps_the_lanes(self):
        with mock.patch.object(supervisor, 'code_fingerprint', return_value='old'), \
                mock.patch.object(supervisor.os, 'getpid', return_value=111):
            supervisor.write_heartbeat(self.now - 30, [('L', {'status': 'running'})])
        supervisor._STARTED = None  # a new process: its own start
        with mock.patch.object(supervisor, 'code_fingerprint', return_value='new'):
            supervisor.claim_heartbeat(supervisor.started_code())
        hb = supervisor.jload(supervisor.HEARTBEAT, {})
        self.assertEqual((hb['pid'], hb['code']), (os.getpid(), 'new'))
        self.assertEqual(hb['lanes'], {'L': 'running'})
        with mock.patch.object(supervisor, 'code_fingerprint', return_value='new'), \
                mock.patch.object(supervisor, 'running_pid', return_value=os.getpid()):
            self.assertIsNone(supervisor.old_code())

    def test_the_loop_claims_the_heartbeat_before_its_first_tick(self):
        order = []
        with mock.patch.object(supervisor, 'claim_heartbeat', side_effect=lambda c: order.append('claim')), \
                mock.patch.object(supervisor, 'tick', side_effect=lambda: order.append('tick') or 1 / 0), \
                mock.patch.object(supervisor, 'report_error', side_effect=SystemExit), \
                mock.patch.object(supervisor, 'new_code_due', return_value=False):
            os.makedirs(supervisor.SUP_DIR, exist_ok=True)
            with open(supervisor.PID, 'a+') as f, self.assertRaises(SystemExit):
                supervisor._loop(f)
        self.assertEqual(order, ['claim', 'tick'])


if __name__ == '__main__':
    unittest.main()
