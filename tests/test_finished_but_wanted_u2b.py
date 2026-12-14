"""U2b (finished-but-wanted): time a lane's reply sat dead on an API error goes back on its deadline.

Real cases (1, 16, 17, 19): proxy outages of 1-9 h left a lane's reply dead while its wall-clock deadline ran out;
revived by the owner, it ran one cycle and finished "deadline reached" with units open. Two ways a reply sits dead:
a StopFailure run (core `stopfail.since`, cleared by the first real work after it) and Claude Code's API retry loop
(turnlog streak, seen by the supervisor). Fake state, injected clock, no agent, no sleep."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import datetime as dt, io, json, os, shutil, sys, tempfile, time, unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, ROOT)
from nightlane import core, supervisor as sup  # noqa: E402

DEADLINE = '2099-01-01T00:00:00'


class Base(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.state, True)
        sd = os.path.join(self.state, 'supervisor')
        for obj, name, val in ((core, 'STATE_DIR', self.state), (sup, 'SUP_DIR', sd),
                               (sup, 'LOG', os.path.join(sd, 'log')), (sup, 'MEM', os.path.join(sd, 'mem.json'))):
            p = mock.patch.object(obj, name, val)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ, {'CMUX_SURFACE_ID': 'LANE', 'NIGHTLANE_STATE_DIR': self.state})
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(core, 'notify')
        p.start()
        self.addCleanup(p.stop)

    def put(self, **kv):
        st = {'status': 'running', 'goal': '/r/NIGHTLANE-a.md', 'cycle': 1, 'deadline': DEADLINE}
        st.update(kv)
        core.save(st, 'LANE')
        return st

    def moved(self):
        return (dt.datetime.fromisoformat(core.load('LANE')['deadline'])
                - dt.datetime.fromisoformat(DEADLINE)).total_seconds()

    def lane_log(self):
        out = ''
        for root, _, files in os.walk(self.state):
            for f in files:
                if f.endswith('.log') or f == 'LANE.log':
                    with open(os.path.join(root, f), errors='replace') as fh:
                        out += fh.read()
        return out


class StopFailMovesDeadline(Base):
    def tool(self):
        with mock.patch.object(sys, 'stdin', io.StringIO(json.dumps({'tool_name': 'Bash'}))), \
                mock.patch.object(sys, 'stdout', io.StringIO()):
            core.cli(['hook-tool'])

    def sf(self, mins, slept=0):
        now = int(time.time())
        return {'error': 'server_error', 'raw': 'ERR_PROXY_TUNNEL', 'ts': now, 'n': 2, 'since': now - mins * 60,
                'slept': slept}

    def test_ninety_dead_minutes_move_the_deadline_ninety_minutes(self):
        self.put(stopfail=self.sf(90))
        self.tool()
        self.assertNotIn('stopfail', core.load('LANE'))
        self.assertAlmostEqual(self.moved(), 90 * 60, delta=30)
        self.assertRegex(self.lane_log(), r'deadline moved to \d\d:\d\d \((89|90) min lost to server_error\)')

    def test_a_zero_minute_failure_leaves_the_deadline_alone(self):
        self.put(stopfail=self.sf(0))
        self.tool()
        self.assertEqual(self.moved(), 0)
        self.assertNotIn('deadline moved', self.lane_log())

    def test_time_the_mac_slept_is_not_counted_twice(self):
        self.put(stopfail=self.sf(90, slept=90 * 60))  # slept_deadline already moved the deadline for it
        self.tool()
        self.assertEqual(self.moved(), 0)

    def test_a_new_failure_keeps_the_slept_count(self):
        self.put(stopfail=self.sf(90, slept=600))
        core.hook_stopfail({'error': 'server_error', 'last_assistant_message': 'ERR_PROXY_TUNNEL'})
        self.assertEqual(core.load('LANE')['stopfail']['slept'], 600)


class RetryStreakMovesDeadline(Base):
    T = 1_800_000_000.0

    def tick(self, at, retrying_since, mem, slept=False):
        st = core.load('LANE')
        tl = {'queued': 0, 'retrying_since': retrying_since, 'retries': 5 if retrying_since else 0}
        with mock.patch.object(sup.turnlog, 'read', return_value=tl):
            sup.retry_deadline([('LANE', st)], mem, at, slept=slept)

    def test_a_retry_streak_moves_the_deadline_by_its_length_when_it_ends(self):
        self.put()
        mem = {}
        self.tick(self.T, self.T - 30 * 60, mem)
        self.tick(self.T + 60, self.T - 30 * 60, mem)
        self.assertEqual(self.moved(), 0)  # nothing moves while it still retries
        self.tick(self.T + 120, None, mem)
        self.assertAlmostEqual(self.moved(), 31 * 60, delta=1)
        self.assertIn('min lost to API retries', self.lane_log())
        self.assertNotIn('retry_dl', mem.get('LANE', {}))

    def test_a_sleep_tick_inside_the_streak_adds_nothing(self):
        self.put()
        mem = {}
        self.tick(self.T, self.T - 5 * 60, mem)
        self.tick(self.T + 7200, self.T - 5 * 60, mem, slept=True)
        self.tick(self.T + 7260, None, mem)
        self.assertAlmostEqual(self.moved(), 5 * 60, delta=1)

    def test_no_streak_no_move(self):
        self.put()
        mem = {}
        self.tick(self.T, None, mem)
        self.tick(self.T + 60, None, mem)
        self.assertEqual(self.moved(), 0)


if __name__ == '__main__':
    unittest.main()
