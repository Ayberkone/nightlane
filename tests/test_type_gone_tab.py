"""A spawn script (the typer) stops when its tab is gone, instead of pasting into a closed surface for minutes.

30 Nov 19:10: two finished lanes' tabs were closed (`cmux close-surface --force`) and their summary/stall-paste loops
kept retrying into the gone surface until killed by hand. `core.py type` now exits 4 when the paste is refused AND the
backend says the tab no longer exists; the spawn script treats 4 as "done" (exit 0, no stall, no give-up alert).
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import os, subprocess, sys, tempfile, time, unittest  # noqa: E402
from unittest import mock  # noqa: E402

from nightlane import backends, core  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402
from _fsutil import _r, _w  # noqa: E402


class TypeGoneTab(unittest.TestCase):
    def tearDown(self):
        backends.use(None)

    def _type(self, f, *argv):
        backends.use(f)
        with mock.patch.object(core, 'load', return_value=None), mock.patch.object(core, 'type_refused', return_value=None):
            return core.type_cmd(['fake', 'S1', *argv])

    def test_refused_paste_into_a_gone_tab_is_4(self):
        self.assertEqual(self._type(FakeBackend(tabs=set(), refuse={'paste'}), 'paste', 'go on'), 4)
        self.assertEqual(self._type(FakeBackend(tabs=set(), refuse={'send_text'}), 'clear'), 4)

    def test_refused_paste_into_a_live_or_unknown_tab_stays_1(self):
        self.assertEqual(self._type(FakeBackend(tabs={'S1'}, refuse={'paste'}), 'paste', 'go on'), 1)
        self.assertEqual(self._type(FakeBackend(tabs=None, refuse={'paste'}), 'paste', 'go on'), 1)

    def test_a_typed_paste_never_asks_whether_the_tab_exists(self):
        f = FakeBackend(tabs=set())
        self.assertEqual(self._type(f, 'paste', 'go on'), 0)


class SpawnScriptStops(unittest.TestCase):
    """The real spawn script, run by sh against a stub hook: `type` → 4 ends it at once, quietly."""

    def test_script_exits_on_4_without_stall_or_giveup(self):
        tmp = tempfile.mkdtemp(); calls = os.path.join(tmp, 'calls'); hk = os.path.join(tmp, 'hk.py')
        _w(hk, 'import sys\nopen(%r, "a").write(" ".join(sys.argv[1:2]) + "\\n")\n'
               'sys.exit(4 if sys.argv[1] == "type" else (1 if sys.argv[1] == "acked" else 0))\n' % calls)
        captured = {}

        def popen(argv, **kw):
            captured['argv'] = argv
            return mock.Mock()
        st = {'goal': os.path.join(tmp, 'NIGHTLANE-x.md'), 'cycle': 2, 'status': 'running', 'backend': 'cmux'}
        with mock.patch.object(core, 'save'), mock.patch.object(core, 'STATE_DIR', tmp), \
                mock.patch.object(core.subprocess, 'Popen', popen), \
                mock.patch.dict(os.environ, {'NIGHTLANE_DRY_SPAWN': ''}), \
                mock.patch.object(core, 'backend', return_value=FakeBackend()):
            core.spawn_next_cycle(st, 'S1', prompt='go on')
        argv = list(captured['argv'])
        # argv: sh -c script _ B S prompt PY HK ACK_WAIT TOK CLEAR PASTE STALL RETRIES DOWN
        argv[7] = sys.executable; argv[8] = hk
        argv[9:] = ['0', argv[10], '0', '0', '0', '3', '0']
        t0 = time.time()
        p = subprocess.run(argv, capture_output=True, text=True, timeout=_fsutil.scaled(30))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertLess(time.time() - t0, 10)
        seen = _r(calls).split()
        self.assertEqual(seen.count('type'), 1, seen)  # the /clear hit the gone tab → nothing more is typed
        self.assertNotIn('stalled', seen)
        self.assertNotIn('gaveup', seen)
        self.assertNotIn('clear-refused', seen)


if __name__ == '__main__':
    unittest.main()
