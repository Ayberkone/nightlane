"""`doctor` asks the picked backend a cheap read-only "are you there?" — a cmux / tmux / herdr that is
installed but does not answer is a problem with the fix, not an "ok" (29 Nov: a dead cmux looked like a draft)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, shutil, socket, stat, subprocess, sys, tempfile, threading, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import doctor  # noqa: E402
from nightlane.backends.cmux import CmuxBackend  # noqa: E402
from nightlane.backends.herdr import HerdrBackend  # noqa: E402
from nightlane.backends.tmux import TmuxBackend  # noqa: E402

# a terminal program that logs its argv and either answers or refuses like a dead server ($FAKE_MSG on stderr)
FAKE = '''#!/usr/bin/env python3
import json, os, sys
open(os.path.join(os.environ["FAKE_DIR"], "calls"), "a").write(json.dumps(sys.argv[1:]) + "\\n")
msg = os.environ.get("FAKE_MSG")
if msg:
    sys.stderr.write(msg + "\\n")
    sys.exit(1)
print("PONG")
'''
REFUSED = 'Error: Failed to connect to socket /tmp/cmux.sock: Connection refused'


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.exe = os.path.join(self.tmp, 'term')
        with open(self.exe, 'w') as f:
            f.write(FAKE)
        os.chmod(self.exe, os.stat(self.exe).st_mode | stat.S_IEXEC)
        env = {k: v for k, v in os.environ.items() if not k.startswith(('NIGHTLANE_', 'CMUX_', 'TMUX', 'HERDR_'))}
        env.update(HOME=self.tmp, NIGHTLANE_STATE_DIR=self.tmp, NIGHTLANE_DASHBOARD_DIR=self.tmp,
                   NIGHTLANE_CONFIG=os.devnull, FAKE_DIR=self.tmp, CMUX_BUNDLED_CLI_PATH=self.exe,
                   NIGHTLANE_TMUX_BIN=self.exe)
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def calls(self):
        p = os.path.join(self.tmp, 'calls')
        if not os.path.exists(p):
            return []
        with open(p) as f:
            return [json.loads(x) for x in f.read().splitlines()]

    def which(self, *have):
        return lambda exe: f'/fake/bin/{exe}' if exe in have else None


class Ping(Base):
    def test_cmux_answers(self):
        self.assertIsNone(CmuxBackend().ping())
        self.assertEqual(self.calls(), [['ping']])  # read-only: nothing typed, nothing opened

    def test_cmux_refuses(self):
        os.environ['FAKE_MSG'] = REFUSED
        self.assertEqual(CmuxBackend().ping(), 'Connection refused')

    def test_cmux_missing(self):
        os.environ['CMUX_BUNDLED_CLI_PATH'] = os.path.join(self.tmp, 'nope')
        self.assertEqual(CmuxBackend().ping(), 'not found')

    def test_tmux_no_server(self):
        os.environ['FAKE_MSG'] = 'no server running on /tmp/tmux-501/default'
        self.assertEqual(TmuxBackend().ping(), 'no server running')
        self.assertEqual(self.calls()[0][0], 'list-sessions')

    def test_herdr_dead_socket(self):
        self.assertTrue(HerdrBackend(socket=os.path.join(self.tmp, 'gone.sock')).ping())

    def test_herdr_any_reply_is_an_answer(self):
        path = os.path.join(self.tmp, 'h.sock')
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(path); srv.listen(1)
        self.addCleanup(srv.close)

        def serve():
            c, _ = srv.accept()
            c.recv(65536)
            c.sendall(b'{"id":"x","error":{"code":"unknown_method","message":"ping"}}\n')
            c.close()
        t = threading.Thread(target=serve, daemon=True); t.start()
        self.assertIsNone(HerdrBackend(socket=path).ping())
        t.join(5)


class Doctor(Base):
    def test_dead_cmux_is_a_problem_with_the_fix(self):
        os.environ['FAKE_MSG'] = REFUSED
        r = doctor.c_backend({'CMUX_SURFACE_ID': 'S1'}, self.which('cmux'), ping=lambda n: CmuxBackend().ping())
        self.assertEqual(r['status'], doctor.FAIL)
        self.assertEqual(r['detail'], 'cmux is not answering (Connection refused)')
        self.assertEqual(r['fix'], 'restart cmux, or use --backend headless')

    def test_live_cmux_is_ok(self):
        r = doctor.c_backend({'CMUX_SURFACE_ID': 'S1'}, self.which('cmux'), ping=lambda n: CmuxBackend().ping())
        self.assertEqual(r['status'], doctor.OK)

    def test_tmux_outside_tmux_is_not_pinged(self):
        os.environ['NIGHTLANE_BACKEND'] = 'tmux'
        seen = []
        r = doctor.c_backend({}, self.which('tmux'), ping=lambda n: seen.append(n) or 'no server running')
        self.assertEqual((r['status'], seen), (doctor.OK, []))  # `nightlane run --backend tmux` starts a server

    def test_tmux_inside_dead_tmux(self):
        r = doctor.c_backend({'TMUX': '/x,1,0', 'TMUX_PANE': '%1'}, self.which('tmux'), ping=lambda n: 'no server running')
        self.assertEqual(r['status'], doctor.FAIL)
        self.assertIn('restart tmux', r['fix'])

    def test_headless_is_not_pinged(self):
        r = doctor.c_backend({}, self.which(), ping=lambda n: self.fail('pinged'))
        self.assertEqual(r['status'], doctor.OK)

    def test_real_command_says_it_first(self):
        os.environ['FAKE_MSG'] = REFUSED
        bindir = os.path.join(self.tmp, 'bin'); os.makedirs(bindir)
        os.symlink(self.exe, os.path.join(bindir, 'cmux'))
        env = dict(os.environ, CMUX_SURFACE_ID='S1', PATH=bindir + os.pathsep + os.environ.get('PATH', ''))
        r = subprocess.run([sys.executable, '-m', 'nightlane', 'doctor'], cwd=ROOT, env=env, capture_output=True,
                           text=True, timeout=_fsutil.scaled(120))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('cmux is not answering (Connection refused)', r.stdout)
        self.assertIn('restart cmux, or use --backend headless', r.stdout)


if __name__ == '__main__':
    unittest.main()
