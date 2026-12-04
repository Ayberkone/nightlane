"""Manager fix after supervisor3 (30 Nov 21:50): a unit whose `verify:` is `run Verify-all` was re-run with the 300 s
unit timeout and rejected on a ~7 min suite. The Verify-all check already runs that command with the long timeout,
so the unit's verify is not run twice; with no baseline (Verify-all check skipped) it runs once, with the long timeout."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import unittest  # noqa: E402
from unittest import mock  # noqa: E402

import test_gate_tick_check as u1  # noqa: E402
from nightlane import rules  # noqa: E402


def goal_text(done_sha=None):
    tick = f'- [x] U1 Make a.txt good. done: {done_sha}' if done_sha else '- [ ] U1 Make a.txt good.'
    return f'# g\n\nVerify-all: `{u1.VERIFY_ALL}`\n\n## Units\n\n{tick}\n  - verify: run Verify-all\n- [ ] U2 Later.\n'


class VerifyAllUnit(u1.Base):
    def setUp(self):
        super().setUp()
        u1.write(self.goal, goal_text())
        u1.git(self.repo, 'commit', '-qam', 'goal')
        self.start = u1.git(self.repo, 'rev-parse', 'HEAD')
        self.before = rules.ticked(self.goal)
        self.tick_sha = self.commit({'a.txt': 'good\n'})
        u1.write(self.goal, goal_text(self.tick_sha))

    def test_with_a_baseline_the_unit_verify_is_not_run_a_second_time(self):
        real = rules.verify.run_verify
        with mock.patch.object(rules.verify, 'run_verify', side_effect=real) as rv:
            res = self.check()
        self.assertTrue(res[0]['ok'], res)
        self.assertFalse([c for c in rv.call_args_list if c.args and c.args[0] == u1.VERIFY_ALL], rv.call_args_list)
        detail = [c[2] for c in res[0]['checks'] if c[1] == 'verify'][0]
        self.assertIn('Verify-all', detail)

    def test_without_a_baseline_it_runs_once_with_the_long_timeout(self):
        real = rules.verify.run_verify
        with mock.patch.object(rules.verify, 'run_verify', side_effect=real) as rv, \
                mock.patch.object(rules._baseline, 'timeout_secs', return_value=1200):
            res = self.check(None)
        self.assertTrue(res[0]['ok'], res)
        calls = [c for c in rv.call_args_list if c.args and c.args[0] == u1.VERIFY_ALL]
        self.assertEqual(len(calls), 1, rv.call_args_list)
        self.assertEqual(calls[0].args[2], 1200)


if __name__ == '__main__':
    unittest.main()
