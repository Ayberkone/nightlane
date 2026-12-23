"""A stop signal whose KeyboardInterrupt Python drops still stops the process.

22 Dec: under a full suite's load, a `nightlane dashboard --serve` sent SIGTERM was still serving when the test's
10 s wait ran out (2 of 24 runs when 12 ran side by side). Its handler raised KeyboardInterrupt. The signal had
landed while the main thread ran a weakref callback, where Python prints "Exception ignored" and drops the
exception. So a stop handler must not rely on its raise alone. The dashboard's handler now asks serve_forever to end
(srv.shutdown()), and the slot runner checks for the signal again before it starts the command."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import os  # noqa: E402
import shutil  # noqa: E402
import signal  # noqa: E402
import socketserver  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import unittest  # noqa: E402
import weakref  # noqa: E402
from unittest import mock  # noqa: E402

from nightlane import dashboard_serve as ds, slots  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV = {'NIGHTLANE_CONFIG': '/dev/null', 'NIGHTLANE_NO_NOTIFY': '1', 'NIGHTLANE_DRY_SPAWN': '1',
       'NIGHTLANE_SUP_NO_DAEMON': '1', 'NIGHTLANE_DASHBOARD_TOKEN': ''}


def in_weakref_callback(fn):
    """Run fn inside a weakref callback, as a signal handler can be. → the exception types Python dropped there."""
    dropped = []

    class Obj:
        pass
    o = Obj()
    ref = weakref.ref(o, lambda _: fn())
    with mock.patch.object(sys, 'unraisablehook', lambda u: dropped.append(u.exc_type)):
        del o
    del ref
    return dropped


class Premise(unittest.TestCase):
    def test_a_raise_inside_a_weakref_callback_is_dropped(self):
        def stop():
            raise KeyboardInterrupt
        self.assertEqual(in_weakref_callback(stop), [KeyboardInterrupt])  # nothing reached this frame


class Dashboard(unittest.TestCase):
    def test_its_handler_stops_serve_forever_even_inside_a_weakref_callback(self):
        srv = socketserver.TCPServer(('127.0.0.1', 0), socketserver.BaseRequestHandler)
        self.addCleanup(srv.server_close)
        t = threading.Thread(target=srv.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        t.start()
        handler = ds._stop_on(srv)
        self.assertEqual(in_weakref_callback(lambda: handler(signal.SIGTERM, None)), [])
        t.join(10)
        self.assertFalse(t.is_alive(), 'the server went on serving after the stop signal')

    def test_sigterm_and_ctrl_c_stop_a_real_server_cleanly(self):
        for sig in (signal.SIGTERM, signal.SIGINT):
            tmp = tempfile.mkdtemp()
            self.addCleanup(shutil.rmtree, tmp, True)
            state = os.path.join(tmp, 's')
            env = dict(os.environ, **ENV, HOME=tmp, NIGHTLANE_STATE_DIR=state, PYTHONPATH=ROOT)
            # SIGINT back to its default: a suite run as a background job inherits it ignored
            p = subprocess.Popen([sys.executable, '-m', 'nightlane', 'dashboard', '--serve', '--port', '0', '--quiet'],
                                 env=env, cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                 preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
            try:
                first = p.stdout.readline()
                self.assertIn('serving', first, p.stderr.read() if not first else first)
                record = os.path.join(state, 'inbox', 'server.json')
                self.assertTrue(os.path.exists(record), sig)
                p.send_signal(sig)
                self.assertEqual(p.wait(15), 0, sig)
                self.assertFalse(os.path.exists(record), f'{sig!r}: server.json was left behind')
                self.assertNotIn('Traceback', p.stderr.read())
            finally:
                if p.poll() is None:
                    p.kill()
                    p.wait()
                p.stdout.close()
                p.stderr.close()

    def _serve_in_process(self, srv, on_print=None):
        for s in (signal.SIGTERM, signal.SIGINT):
            self.addCleanup(signal.signal, s, signal.getsignal(s))
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        signal.signal(signal.SIGINT, signal.default_int_handler)  # as in a terminal, not a suite in the background
        with mock.patch.object(ds, 'make_server', return_value=srv), \
                mock.patch.object(ds, 'running', return_value=None), \
                mock.patch.object(ds, 'record') as record, mock.patch.object(ds, 'forget') as forget, \
                mock.patch.object(ds, 'print', side_effect=on_print or (lambda *a, **k: None), create=True):
            try:
                code = ds.cli(['--serve', '--port', '0', '--quiet'])
            except KeyboardInterrupt:  # would end the whole suite run, not fail this test
                self.fail('a Ctrl-C escaped cli: exit -2, server.json left behind')
        return code, record, forget

    def test_the_stop_handlers_are_in_before_the_serving_line(self):
        # 23 Dec CI (ubuntu, 3.9): the Ctrl-C sent on the "serving" line came before the handlers → exit -2, record kept
        seen = {}

        def on_print(*args, **kw):
            if args and 'serving' in str(args[0]):
                seen.update(term=signal.getsignal(signal.SIGTERM), int=signal.getsignal(signal.SIGINT))
        code, _record, forget = self._serve_in_process(mock.Mock(server_address=('127.0.0.1', 1234)), on_print)
        self.assertEqual(code, 0)
        self.assertIn('term', seen, 'the serving line was never printed')
        self.assertNotIn(seen['term'], (signal.SIG_DFL, signal.SIG_IGN, None), 'SIGTERM still default at "serving"')
        self.assertIsNot(seen['int'], signal.default_int_handler, 'Ctrl-C still raises at "serving"')
        forget.assert_called_once_with()

    def test_a_ctrl_c_before_serving_still_drops_the_record_and_closes(self):
        srv = mock.Mock(server_address=('127.0.0.1', 1234))
        srv.cache.warm.side_effect = KeyboardInterrupt
        code, record, forget = self._serve_in_process(srv)
        self.assertEqual(code, 0)
        srv.serve_forever.assert_not_called()
        srv.server_close.assert_called_once_with()
        forget.assert_called_once_with()


class SlotRunner(unittest.TestCase):
    def test_a_sigterm_dropped_while_waiting_for_the_slot_still_keeps_the_command_from_starting(self):
        class SlotThatGetsSigterm:
            """The wait for the slot, during which SIGTERM arrives inside a weakref callback."""
            def __init__(self, *a, **k):
                pass

            def __enter__(self):
                handler = signal.getsignal(signal.SIGTERM)
                in_weakref_callback(lambda: handler(signal.SIGTERM, None))
                return self

            def __exit__(self, *a):
                return False
        before = signal.getsignal(signal.SIGTERM)
        with mock.patch.object(slots, 'Slot', SlotThatGetsSigterm), \
                mock.patch.object(slots.subprocess, 'Popen') as popen:
            code = slots.main(['--label', 'x', '--', 'true'])  # sleep=None: the real SIGTERM handler
        popen.assert_not_called()
        self.assertEqual(code, 128 + int(signal.SIGTERM))
        self.assertIs(signal.getsignal(signal.SIGTERM), before)


if __name__ == '__main__':
    unittest.main()
