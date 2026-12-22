"""12 Dec (carpistir): a lane's turn died on a proxy error three times in one evening. The StopFailure hook only logged
it, the tab sat idle while the lane stayed "running", and the supervisor waited its 50-min SILENT timer each time; the
last time the owner had to type "continue" himself, and the "running" lane kept the manager from being nudged.
A failed turn is now resumed after STALL_GRACE once the lane's network path answers."""
import json, os, socket, sys, time, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (the sandbox, before nightlane)
import test_nightlane_supervisor as _h  # noqa: E402  (its harness, not its tests)


class FailedTurn(unittest.TestCase):
    for _n in ('setUp', 'mkgoal', 'screen', 'sup', 'ap', 'st', 'patch', 'calls', 'lane_log', 'suplog', 'start'):
        locals()[_n] = getattr(_h.Supervisor, _n)
    def fail_turn(self):
        self.start()
        self.patch(cycle_started=time.time() - 600)
        r = self.ap('hook-stopfail', stdin=json.dumps({'error': 'server_error', 'last_assistant_message':
                    "API Error: Couldn't connect through your proxy (ERR_PROXY_TUNNEL)"}))
        self.assertEqual(r.returncode, 0, r.stderr)

    def listener(self):
        srv = socket.socket(); srv.bind(('127.0.0.1', 0)); srv.listen(4); self.addCleanup(srv.close)
        return srv.getsockname()[1]

    def test_the_hook_records_the_failed_turn(self):
        self.fail_turn()
        f = self.st()['stopfail']
        self.assertEqual(f['error'], 'server_error')
        self.assertEqual(f['cycle_started'], self.st()['cycle_started'])

    def test_a_failed_turn_is_resumed_without_the_long_silence_once_the_api_answers(self):
        self.fail_turn(); self.patch(net={'proxy': f'socks5://127.0.0.1:{self.listener()}'})
        self.sup('tick')
        self.assertIn('RESUME by command', self.lane_log())

    def test_a_failed_turn_waits_while_the_api_is_still_unreachable(self):
        self.fail_turn()
        s = socket.socket(); s.bind(('127.0.0.1', 0)); dead = s.getsockname()[1]; s.close()
        self.patch(net={'proxy': f'http://127.0.0.1:{dead}'})
        self.sup('tick'); self.sup('tick')
        self.assertNotIn('RESUME', self.lane_log())
        self.assertEqual(self.suplog().count('its turn ended on an API error'), 1)

    def test_a_prompt_after_the_failure_clears_it(self):
        self.fail_turn()
        self.patch(cycle_started=time.time() - 10)  # the resume prompt landed: a new reply runs
        self.sup('tick')
        self.assertNotIn('RESUME', self.lane_log())



if __name__ == '__main__':
    unittest.main()
