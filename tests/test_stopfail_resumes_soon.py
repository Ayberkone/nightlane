"""12 Dec: a lane's proxy refused the API tunnel three times in one evening (ERR_PROXY_TUNNEL). Each failure ended
the reply and left the tab idle; the StopFailure hook only logged it, so the lane sat until the supervisor's 50-min
silence check every time, and the owner finally typed "continue" by hand: 3 h lost. Now a failed reply is marked
(`stopfail`), the supervisor resumes it after the short grace with a backoff capped at 10 min, says so once at 2
failures in a row, and stops (with the error named, not "draft or dialog?") only after MAX_RESUMES failures with no
work in between. A tool use clears the mark. Fake screens, injected clock."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, shutil, sys, tempfile, unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, ROOT)
from nightlane import backends, core, supervisor as sup  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

T0 = 1_800_000_000.0
MIN = 60
PROMPT = '╭──────────────╮\n│ >            │\n╰──────────────╯\n  ? for shortcuts\n'
TUNNEL = ("API Error: Couldn't connect through your proxy (ERR_PROXY_TUNNEL) — the proxy refused the tunnel: "
          "check its credentials and that it allows this host")


class Hook(unittest.TestCase):
    """core: the StopFailure hook marks the failure; a tool use clears it, a prompt alone does not."""
    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.state, True)
        for name, val in (('STATE_DIR', self.state),):
            p = mock.patch.object(core, name, val)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ, {'CMUX_SURFACE_ID': 'LANE', 'NIGHTLANE_STATE_DIR': self.state})
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(core, 'notify')
        p.start()
        self.addCleanup(p.stop)
        st = {'status': 'running', 'goal': '/r/NIGHTLANE-a.md', 'cycle': 1, 'deadline': '2099-01-01T00:00:00'}
        core.save(st, 'LANE')

    def fail(self):
        core.hook_stopfail({'error': 'server_error', 'last_assistant_message': TUNNEL})
        return core.load('LANE').get('stopfail')

    def run_hook(self, cmd, payload):
        with mock.patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))), \
                mock.patch.object(sys, 'stdout', io.StringIO()):
            core.cli([cmd])

    def test_failures_in_a_row_count_and_work_clears_them(self):
        a = self.fail()
        self.assertEqual((a['n'], a['error']), (1, 'server_error'))
        self.assertIn('ERR_PROXY_TUNNEL', a['raw'])
        self.run_hook('hook-prompt', {'prompt': 'resume'})  # the resume prompt alone is no work done
        b = self.fail()
        self.assertEqual(b['n'], 2)
        self.assertEqual(b['since'], a['since'])
        self.run_hook('hook-tool', {'tool_name': 'Bash'})
        self.assertNotIn('stopfail', core.load('LANE'))
        self.assertEqual(self.fail()['n'], 1)

    def test_billing_still_blocks_and_rate_limit_still_waits(self):
        core.hook_stopfail({'error': 'billing_error', 'last_assistant_message': 'credit balance is too low'})
        st = core.load('LANE')
        self.assertEqual(st['status'], 'blocked')
        self.assertNotIn('stopfail', st)


class Supervisor(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.state, True)
        sd = os.path.join(self.state, 'supervisor')
        for obj, name, val in ((sup.ap, 'STATE_DIR', self.state), (sup, 'SUP_DIR', sd), (sup, 'LOG', os.path.join(sd, 'log')),
                               (sup, 'MEM', os.path.join(sd, 'mem.json')), (sup, 'QUEUE', os.path.join(sd, 'queue.json')),
                               (sup, 'QUAR_MAX', 99)):
            p = mock.patch.object(obj, name, val)
            p.start()
            self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {'NIGHTLANE_LONG_TURN_MIN': ''})
        env.start()
        self.addCleanup(env.stop)
        self.fake = FakeBackend(ready={'LANE': 'idle'})
        backends.use(self.fake)
        self.addCleanup(backends.use, None)
        self.resumed, self.notified = [], []
        p = mock.patch.object(sup, 'run_resume', side_effect=lambda *a: self.resumed.append(a))
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(sup.ap, 'notify', side_effect=lambda *a, **k: self.notified.append(a[0]))
        p.start()
        self.addCleanup(p.stop)
        self.net = ('ok', 'api.anthropic.com:443 answers')
        p = mock.patch.object(sup.netcheck, 'probe', side_effect=lambda *a, **k: self.net)
        p.start()
        self.addCleanup(p.stop)
        self.m = {}

    def tick(self, mins, stopfail=None, quiet_since=None):
        st = {'status': 'running', 'goal': '/r/NIGHTLANE-a.md', 'cycle': 1, 'cycle_started': T0,
              'heartbeat': int(T0), 'deadline': '2099-01-01T00:00:00'}
        if stopfail:
            st['stopfail'] = stopfail
        with open(os.path.join(self.state, 'LANE.json'), 'w') as f:
            json.dump(st, f)
        self.fake.screens['LANE'] = PROMPT
        at = T0 + mins * MIN
        with mock.patch.object(sup, 'last_activity', return_value=quiet_since if quiet_since is not None else T0), \
                mock.patch.object(sup, 'gone_or_unreadable', return_value=False):
            sup.act('LANE', st, self.m, {}, at)

    def log(self):
        if not os.path.exists(sup.LOG):
            return ''
        with open(sup.LOG) as f:
            return f.read()

    def sf(self, n, since=T0):
        return {'error': 'server_error', 'raw': TUNNEL, 'ts': int(T0), 'n': n, 'since': int(since), 'cycle_started': T0}

    def test_a_failed_reply_is_resumed_in_minutes_not_after_the_silence_check(self):
        self.tick(1, self.sf(1))
        self.assertEqual(self.resumed, [])  # inside the short grace
        self.tick(3, self.sf(1))
        self.assertEqual(len(self.resumed), 1)
        self.assertIn('after reply failure 1: server_error', self.resumed[0][2])
        self.assertLessEqual(self.m['next_resume'] - (T0 + 3 * MIN), sup.STOPFAIL_CAP)
        self.assertEqual(self.notified, [])  # one failure is no news

    def test_without_a_failure_the_silence_check_decides_as_before(self):
        self.tick(3)
        self.assertEqual(self.resumed, [])

    def test_two_in_a_row_are_told_once_naming_the_error(self):
        self.tick(3, self.sf(2))
        self.tick(30, self.sf(3))
        said = [x for x in self.notified if 'failed' in x]
        self.assertEqual(len(said), 1)
        self.assertIn('ERR_PROXY_TUNNEL', said[0])

    def test_the_real_evening_three_failures_with_work_between_all_resume(self):
        # each failure came after an hour of work (the mark was cleared), so each is failure 1 again — the cycle's
        # resume count must not use up MAX_RESUMES and leave the lane for the owner
        self.m.update(resumes={'1': sup.MAX_RESUMES})
        for k, mins in enumerate((40, 103, 215)):
            self.tick(mins + 3, self.sf(1, T0 + mins * MIN), quiet_since=T0 + mins * MIN)
            self.assertEqual(len(self.resumed), k + 1)
        self.assertNotIn('draft or dialog', self.log())

    def test_a_hard_outage_stops_after_max_failures_naming_the_error(self):
        self.tick(3, self.sf(sup.MAX_RESUMES))
        self.assertEqual(self.resumed, [])
        self.assertIn('ERR_PROXY_TUNNEL', self.log())
        self.assertIn('nightlane resume', self.log())
        self.assertNotIn('draft or dialog', self.log())

    def test_no_resume_while_the_api_is_still_unreachable_then_one_when_it_answers(self):
        self.net = ('proxy_upstream', '127.0.0.1:18080 → api.anthropic.com: timed out')
        self.tick(3, self.sf(1))
        self.tick(5, self.sf(1))
        self.assertEqual(self.resumed, [])
        self.assertEqual(self.log().count('still unreachable'), 1)  # said once, not every tick
        self.assertEqual(self.notified, [])  # not yet: a short outage is no news
        self.tick(12, self.sf(1))
        self.assertEqual(len([x for x in self.notified if 'proxy_upstream' in x]), 1)
        self.net = ('ok', 'answers')
        self.tick(13, self.sf(1))
        self.assertEqual(len(self.resumed), 1)


if __name__ == '__main__':
    unittest.main()
