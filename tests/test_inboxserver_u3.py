"""fix-inbox-server U3 (W138): /status.json is fast on a big state.

On a real 60-lane state dir one model build took ~5.7 s and every request paid it. While builds are quick the server
still builds a fresh model per request; once a build is slow, a request gets the last built model at once and one
background rebuild starts (never two at a time, REBUILD_GAP s apart at least; a write skips the gap)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import http.client, json, os, sys, threading, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from nightlane import dashboard_serve as ds  # noqa: E402
import test_inbox_u6 as u6  # noqa: E402


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Cache(unittest.TestCase):
    """ModelCache with a fake clock and a background starter that only collects the functions."""

    def setUp(self):
        self.clock, self.pending, self.builds = Clock(), [], 0
        self.took = 6.0
        self.broken = False

        def build():
            self.builds += 1
            self.clock.now += self.took
            if self.broken:
                raise OSError('lane file vanished')
            return {'n': self.builds}
        self.cache = ds.ModelCache(build, clock=self.clock, start=self.pending.append, slow=1.0, gap=5.0)

    def run_pending(self):
        fns, self.pending[:] = list(self.pending), []
        for fn in fns:
            fn()

    def test_quick_builds_are_fresh_on_every_request(self):
        self.took = 0.1
        self.assertEqual([self.cache.get()['n'] for _ in range(3)], [1, 2, 3])
        self.assertEqual(self.pending, [])

    def test_slow_build_serves_the_last_model_and_starts_one_rebuild(self):
        self.assertEqual(self.cache.get(), {'n': 1})  # nothing built yet: this one request waits
        self.clock.now += 10
        self.assertEqual(self.cache.get(), {'n': 1})  # at once, the rebuild runs in the background
        self.assertEqual(len(self.pending), 1)
        for _ in range(20):  # a rebuild is running: every request is served at once, no second rebuild
            self.clock.now += 10
            self.assertEqual(self.cache.get(), {'n': 1})
        self.assertEqual(len(self.pending), 1)
        self.assertEqual(self.builds, 1)
        self.run_pending()
        self.assertEqual(self.cache.get(), {'n': 2})  # within the gap of the end of that build: no new rebuild
        self.assertEqual(self.pending, [])

    def test_no_rebuild_within_the_gap_after_the_last_one_ended(self):
        self.cache.get()
        self.clock.now += 10
        self.cache.get()
        self.took = 0.0  # the rebuild finishes without the clock moving: the gap is still running
        self.run_pending()
        self.took = 6.0
        self.cache.slow = True
        self.clock.now += 4.9
        self.cache.get()
        self.assertEqual(self.pending, [])
        self.clock.now += 0.2
        self.cache.get()
        self.assertEqual(len(self.pending), 1)

    def test_a_write_starts_a_rebuild_without_the_gap(self):
        self.cache.get()
        self.clock.now += 10
        self.cache.get()
        self.run_pending()
        self.cache.invalidate()
        self.assertEqual(self.cache.get(), {'n': 2})
        self.assertEqual(len(self.pending), 1)

    def test_a_failed_rebuild_keeps_the_last_model(self):
        self.cache.get()
        self.clock.now += 10
        self.cache.get()
        self.broken = True
        with mock.patch('sys.stderr'):
            self.run_pending()
        self.assertFalse(self.cache.running)
        self.assertEqual(self.cache.get(), {'n': 1})

    def test_a_quick_rebuild_makes_requests_fresh_again(self):
        self.cache.get()
        self.clock.now += 10
        self.cache.get()
        self.took = 0.1
        self.run_pending()
        self.assertFalse(self.cache.slow)
        self.assertEqual(self.cache.get(), {'n': 3})

    def test_the_first_request_waits_for_the_warm_build_instead_of_building_again(self):
        self.cache.warm()
        self.assertEqual(len(self.pending), 1)
        got = []
        t = threading.Thread(target=lambda: got.append(self.cache.get()))
        t.start()
        self.run_pending()
        t.join(10)
        self.assertEqual(got, [{'n': 1}])
        self.assertEqual(self.builds, 1)


class Server(u6.State):
    """A real loopback server whose second model build blocks until the test releases it."""

    def setUp(self):
        super().setUp()
        self.release, self.rebuilt, self.calls = threading.Event(), threading.Event(), []

        def build(*a, **kw):
            self.calls.append(1)
            if len(self.calls) > 1:
                self.release.wait(30)
                self.rebuilt.set()
            return {'build': len(self.calls)}
        p = mock.patch('nightlane.dashboard_data.build', build)
        p.start()
        self.addCleanup(p.stop)
        self.srv = ds.make_server('127.0.0.1', 0, '', self.state, quiet=True)
        self.srv.cache.slow_after = 0.0  # every build counts as slow (no wall clock: the second one never ends alone)
        self.srv.cache.gap = 0.0
        self.port = self.srv.server_address[1]
        t = threading.Thread(target=self.srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(self._stop, t)

    def _stop(self, t):
        self.release.set()
        self.srv.shutdown()
        self.srv.server_close()
        t.join(5)

    def get(self, path):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            c.request('GET', path, headers={'Host': f'127.0.0.1:{self.port}'})
            r = c.getresponse()
            return r.status, r.read()
        finally:
            c.close()

    def test_status_json_never_waits_for_a_running_rebuild(self):
        st, body = self.get('/status.json')
        self.assertEqual((st, json.loads(body)), (200, {'build': 1}))
        for _ in range(5):  # the rebuild blocks; old code built per request and timed out here
            st, body = self.get('/status.json')
            self.assertEqual((st, json.loads(body)), (200, {'build': 1}))
        self.assertEqual(len(self.calls), 2)  # one rebuild, not one per request
        self.release.set()
        self.assertTrue(self.rebuilt.wait(10))
        for _ in range(100):  # the rebuild thread stores the model right after it returns
            if not self.srv.cache.running:
                break
            threading.Event().wait(0.05)
        st, body = self.get('/status.json')
        self.assertEqual(json.loads(body)['build'], 2)

    def test_ping_still_answers_during_a_rebuild(self):
        self.get('/status.json')
        self.get('/status.json')
        st, body = self.get('/ping')
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(body)['nightlane'], 'dashboard')

    def test_each_server_has_its_own_cache(self):
        other = ds.make_server('127.0.0.1', 0, '', self.state, quiet=True)
        self.addCleanup(other.server_close)
        self.assertIsNot(other.cache, self.srv.cache)


if __name__ == '__main__':
    unittest.main()


import test_supervisor_version_u1 as sv  # noqa: E402
from nightlane import supervisor  # noqa: E402


class EnsureLogHandle(sv.Base):
    """U3's Verify-all was rejected once: `supervisor.ensure` gave Popen `open(LOG, 'a')` and never closed it, so a
    ResourceWarning landed in another test's captured stderr. The handle must be closed once the child has its copy."""

    def test_ensure_closes_its_log_handle_after_starting_the_supervisor(self):
        with mock.patch.object(supervisor, 'running_pid', return_value=None), \
                mock.patch.object(supervisor, 'live', return_value=True), \
                mock.patch.object(supervisor.subprocess, 'Popen') as popen, \
                mock.patch.dict(os.environ, NIGHTLANE_SUP_NO_DAEMON=''):
            self.assertEqual(supervisor.ensure(), 0)
        popen.assert_called_once()
        log = popen.call_args[1]['stdout']
        self.assertEqual(log.name, supervisor.LOG)
        self.assertTrue(log.closed)
