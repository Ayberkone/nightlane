"""W76: a headless lane says what it is doing right now. While the runner checks a cycle's ticks (Verify-all takes
minutes) `nightlane status` printed only `running at cycle 1/25 · 1/7 proven` and looked stuck. The runner now keeps
`doing` (what + since) on the lane record; `status` prints `doing: … since HH:MM (N min)`, `status --all` puts the
short form in the lane's row. A finished or paused lane never shows a stale `doing`."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401
import contextlib, io, json, os, subprocess, sys, unittest
from unittest import mock

from test_headless import Base, WORK, ROOT  # noqa: E402
from nightlane import core, headless  # noqa: E402

CORE = os.path.join(ROOT, 'nightlane', 'core.py')


class Doing(Base):
    def status(self, *args, sid=None):
        env = dict(os.environ, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_LANE=sid or headless.lane_id(self.goal))
        r = subprocess.run([sys.executable, CORE, 'status', *args], capture_output=True, text=True, env=env)
        return r.stdout + r.stderr

    def test_check_phase_is_on_the_record_and_in_both_status_views(self):
        seen = {}
        real = core.check_ticks

        def spy(st, sid):
            if 'during' not in seen:
                seen['record'] = (core.load(sid) or {}).get('doing')
                seen['during'] = self.status()
                seen['all'] = self.status('--all')
            return real(st, sid)
        self.steps(dict(WORK, next='U2'), dict(WORK, result='done\nNIGHTLANE: DONE'))
        with mock.patch.object(core, 'check_ticks', spy):
            rc, out, st = self.run_lane('--max-cycles', '2')
        self.assertIn('during', seen, out)  # the checks ran at all
        self.assertIn('checking', seen['record']['what'])
        self.assertRegex(seen['during'], r'doing: checking cycle 1 \((?:picked|all) tests\) since \d\d:\d\d \(\d+ min\)')
        row = [l for l in seen['all'].splitlines() if 'NIGHTLANE-demo.md' in l][0]
        self.assertRegex(row, r'checking ticks since \d\d:\d\d')
        # finished: nothing stale
        self.assertNotIn('doing:', self.status())
        self.assertNotIn('checking ticks', self.status('--all'))

    def test_agent_phase_is_on_the_record(self):
        seen = []
        real = headless.Runner.call

        def spy(runner, st, prompt, resume=None, guard=True):
            if guard:
                seen.append((core.load(runner.s) or {}).get('doing'))
            return real(runner, st, prompt, resume=resume, guard=guard)
        self.steps(dict(WORK, result='done\nNIGHTLANE: DONE'))
        with mock.patch.object(headless.Runner, 'call', spy):
            self.run_lane()
        self.assertTrue(seen)
        self.assertIn('agent working on cycle 1', seen[0]['what'])
        self.assertEqual(seen[0]['short'], 'agent at work')

    def test_paused_lane_hides_doing(self):
        sid = 'p1'
        core.save({'status': 'paused', 'goal': self.goal, 'cycle': 2, 'max_cycles': 9,
                   'doing': {'what': 'agent working on cycle 2', 'short': 'agent at work',
                             'since': core.now().isoformat(timespec='seconds')}}, sid)
        self.assertNotIn('doing:', self.status(sid=sid))
        self.assertNotIn('agent at work', self.status('--all', sid=sid))

    def test_doing_text(self):
        t0 = (core.now() - core.dt.timedelta(minutes=6)).isoformat(timespec='seconds')
        st = {'status': 'running', 'doing': {'what': 'x y', 'short': 'x', 'since': t0}}
        self.assertRegex(core.doing_text(st), r'^x y since \d\d:\d\d \(6 min\)$')
        self.assertRegex(core.doing_text(st, short=True), r'^x since \d\d:\d\d$')
        self.assertEqual(core.doing_text({'status': 'finished', 'doing': st['doing']}), '')
        self.assertEqual(core.doing_text({'status': 'running'}), '')
        self.assertEqual(core.doing_text({'status': 'running', 'doing': 'junk'}), '')


if __name__ == '__main__':
    unittest.main()
