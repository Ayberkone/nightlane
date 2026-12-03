"""v3 U24: `nightlane mcp` — an MCP server over stdio, driven over real pipes like a client would."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt, json, os, select, subprocess, sys, tempfile, textwrap, time, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from nightlane import cli, mcp_server  # noqa: E402


def iso(t):
    return dt.datetime.fromtimestamp(t).isoformat(timespec='seconds')


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True).stdout.strip()


class Server:
    """One `python3 -m nightlane mcp` process; send() writes a line, recv() reads one with a timeout."""

    def __init__(self, env, cwd):
        self.p = subprocess.Popen([sys.executable, '-m', 'nightlane', 'mcp'], cwd=cwd, env=env, text=True,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=1)
        self.n = 0

    def send(self, obj):
        self.p.stdin.write((obj if isinstance(obj, str) else json.dumps(obj)) + '\n')
        self.p.stdin.flush()

    def recv(self, timeout=20):
        r, _, _ = select.select([self.p.stdout], [], [], timeout)
        if not r:
            raise AssertionError('no reply from the server')
        line = self.p.stdout.readline()
        if not line:
            raise AssertionError('server closed stdout: ' + self.p.stderr.read())
        return json.loads(line)

    def request(self, method, params=None):
        self.n += 1
        msg = {'jsonrpc': '2.0', 'id': self.n, 'method': method}
        if params is not None:
            msg['params'] = params
        self.send(msg)
        out = self.recv()
        assert out['id'] == self.n, out
        return out

    def call(self, name, **args):
        return self.request('tools/call', {'name': name, 'arguments': args})['result']

    def init(self, version='2025-11-25'):
        out = self.request('initialize', {'protocolVersion': version, 'capabilities': {},
                                          'clientInfo': {'name': 'test', 'version': '0'}})
        self.send({'jsonrpc': '2.0', 'method': 'notifications/initialized'})
        return out

    def close(self):
        try:
            self.p.stdin.close()
        except OSError:
            pass
        try:
            rc = self.p.wait(timeout=10)
        finally:
            for f in (self.p.stdout, self.p.stderr):
                f.close()
        return rc


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.state)
        self.env = dict(os.environ, HOME=self.tmp, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_CONFIG='/dev/null',
                        NIGHTLANE_DRY_SPAWN='1', NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_SUP_NO_DAEMON='1',
                        PYTHONPATH=ROOT)
        for k in ('NIGHTLANE_LANE', 'CMUX_SURFACE_ID', 'TMUX', 'TMUX_PANE', 'HERDR_PANE_ID'):
            self.env.pop(k, None)
        self.srv = Server(self.env, self.tmp)
        self.addCleanup(self.srv.close)

    def lane(self, name, status='running', **extra):
        goal = os.path.join(self.tmp, f'{name}.md')
        with open(goal, 'w') as f:
            f.write('# g\n\n- [ ] U1 do it\n  - verify: `true`\n')
        prog = os.path.join(self.tmp, f'{name}-PROGRESS.md')
        with open(prog, 'w') as f:
            f.write('# p\n')
        now = time.time()
        st = {'status': status, 'goal': goal, 'progress': prog, 'cycle': 2, 'max_cycles': 25, 'max_agents': 3,
              'agents_this_cycle': 0, 'started': iso(now - 3600), 'deadline': iso(now + 3600), 'surface': name,
              'backend': 'headless', 'heartbeat': int(now), 'cycle_started': now}
        st.update(extra)
        with open(os.path.join(self.state, f'{name}.json'), 'w') as f:
            json.dump(st, f)
        return goal

    def state_of(self, name):
        with open(os.path.join(self.state, f'{name}.json')) as f:
            return json.load(f)


class Lifecycle(Base):
    def test_initialize_negotiates_and_declares_tools(self):
        out = self.srv.init()
        r = out['result']
        self.assertEqual(r['protocolVersion'], '2025-11-25')
        self.assertEqual(r['capabilities'], {'tools': {'listChanged': False}})
        self.assertEqual(r['serverInfo']['name'], 'nightlane')
        self.assertTrue(r['serverInfo']['version'])
        self.assertIn('VERIFIED', r['instructions'])

    def test_older_version_is_echoed_unknown_gets_latest(self):
        self.assertEqual(self.srv.init('2025-06-18')['result']['protocolVersion'], '2025-06-18')
        self.assertEqual(self.srv.request('initialize', {'protocolVersion': '1900-01-01'})['result']
                         ['protocolVersion'], mcp_server.PROTOCOL_VERSIONS[0])

    def test_notification_gets_no_reply_ping_does(self):
        self.srv.init()
        self.srv.send({'jsonrpc': '2.0', 'method': 'notifications/cancelled', 'params': {'requestId': 9}})
        out = self.srv.request('ping')  # the next line on stdout is the ping reply, not a reply to the notification
        self.assertEqual(out['result'], {})

    def test_tools_list_shape(self):
        self.srv.init()
        tools = self.srv.request('tools/list')['result']['tools']
        self.assertEqual([t['name'] for t in tools], ['status', 'report', 'verify', 'pause', 'resume', 'queue'])
        for t in tools:
            self.assertEqual(set(t) - {'name', 'title', 'description', 'inputSchema', 'annotations'}, set())
            self.assertEqual(t['inputSchema']['type'], 'object')
            self.assertIsInstance(t['description'], str)
        ro = {t['name']: t['annotations'].get('readOnlyHint') for t in tools}
        self.assertEqual(ro, {'status': True, 'report': True, 'verify': False, 'pause': False, 'resume': False,
                              'queue': False})
        self.assertEqual(tools[2]['inputSchema']['required'], ['goal'])

    def test_protocol_errors(self):
        self.srv.init()
        self.assertEqual(self.srv.request('nope/nope')['error']['code'], -32601)
        self.assertEqual(self.srv.request('tools/call', {'name': 'rm_rf'})['error']['code'], -32602)
        self.assertEqual(self.srv.request('tools/call', {'name': 'status', 'arguments': [1]})['error']['code'],
                         -32602)
        self.srv.send('{not json')
        self.assertEqual(self.srv.recv()['error']['code'], -32700)
        self.srv.send([{'jsonrpc': '2.0', 'id': 99, 'method': 'ping'}])
        self.assertEqual(self.srv.recv()['error']['code'], -32600)
        self.srv.send({'id': 5, 'method': 'ping'})  # no jsonrpc member
        self.assertEqual(self.srv.recv()['error']['code'], -32600)
        self.assertEqual(self.srv.request('ping')['result'], {})  # still alive after all that

    def test_unknown_argument_is_a_tool_error(self):
        self.srv.init()
        r = self.srv.call('status', bogus=1)
        self.assertTrue(r['isError'])
        self.assertIn('bogus', r['content'][0]['text'])

    def test_stdout_only_carries_protocol_and_eof_exits_clean(self):
        self.srv.init()
        self.lane('L1')
        self.srv.call('pause', lane='L1')  # core.cli prints; that must not reach stdout as a stray line
        self.assertEqual(self.srv.request('ping')['result'], {})
        self.assertEqual(self.srv.close(), 0)


class Tools(Base):
    def setUp(self):
        super().setUp()
        self.srv.init()

    def test_status_lists_lanes_and_one_lane(self):
        r = self.srv.call('status')
        self.assertFalse(r['isError'])
        self.assertEqual(r['structuredContent'], {'lanes': []})
        self.lane('L1')
        self.lane('L2', status='finished', finished_reason='model reported DONE')
        with open(os.path.join(self.state, 'junk.json'), 'w') as f:
            f.write('{broken')
        r = self.srv.call('status')
        rows = {x['lane']: x for x in r['structuredContent']['lanes']}
        self.assertEqual(set(rows), {'L1', 'L2'})
        self.assertEqual(rows['L1']['status'], 'running')
        self.assertEqual(rows['L2']['finished_reason'], 'model reported DONE')
        # units first (the goal has 1 open unit, outside git: nothing proven), cycles as a detail
        self.assertIn('L1: running 0/1 proven · cycle 2/25', r['content'][0]['text'])
        self.assertEqual((rows['L1']['proven'], rows['L1']['claimed'], rows['L1']['units']), (0, 0, 1))
        one = self.srv.call('status', lane='L1')
        self.assertEqual(one['structuredContent']['state']['cycle'], 2)
        bad = self.srv.call('status', lane='../etc/passwd')
        self.assertTrue(bad['isError'])
        self.assertTrue(self.srv.call('status', lane='nope')['isError'])

    def test_pause_then_resume_unpauses(self):
        self.lane('L1')
        r = self.srv.call('pause')  # one live lane: no id needed
        self.assertFalse(r['isError'], r)
        self.assertEqual(r['structuredContent'], {'lane': 'L1', 'status': 'paused'})
        self.assertEqual(self.state_of('L1')['status'], 'paused')
        again = self.srv.call('pause', lane='L1')
        self.assertTrue(again['isError'])
        self.assertIn('already paused', again['content'][0]['text'])
        r = self.srv.call('resume', lane='L1')
        self.assertFalse(r['isError'], r)
        self.assertEqual(r['structuredContent']['did'], 'unpause')
        self.assertEqual(self.state_of('L1')['status'], 'running')

    def test_resume_a_stalled_lane(self):
        self.lane('L1', status='stalled')
        r = self.srv.call('resume')
        self.assertFalse(r['isError'], r)
        self.assertEqual(r['structuredContent']['did'], 'resume')
        self.assertEqual(self.state_of('L1')['status'], 'running')
        with open(os.path.join(self.state, 'L1.log')) as f:
            self.assertIn('RESUME by command', f.read())  # a headless lane: its runner starts the next cycle

    def test_ambiguous_lane_is_a_tool_error(self):
        self.lane('L1')
        self.lane('L2')
        r = self.srv.call('pause')
        self.assertTrue(r['isError'])
        self.assertIn('L1, L2', r['content'][0]['text'])
        self.assertEqual(self.state_of('L1')['status'], 'running')
        self.assertTrue(self.srv.call('resume')['isError'])  # nothing paused/stalled

    def test_report(self):
        self.lane('L1')
        r = self.srv.call('report', since='2h')
        self.assertFalse(r['isError'], r)
        self.assertEqual(len(r['structuredContent']['lanes']), 1)
        self.assertIn('L1.md', r['content'][0]['text'])
        self.assertTrue(self.srv.call('report', since='soon')['isError'])
        self.assertTrue(self.srv.call('report', lang='fr')['isError'])

    def test_verify_verified_and_claimed(self):
        repo = os.path.join(self.tmp, 'repo')
        os.makedirs(repo)
        git(repo, 'init', '-q')
        git(repo, 'config', 'user.email', 't@example.invalid')
        git(repo, 'config', 'user.name', 't')
        goal = os.path.join(repo, 'GOAL.md')
        with open(goal, 'w') as f:
            f.write('# g\n\n- [ ] U1 a\n  - verify: `true`\n- [ ] U2 b\n')
        git(repo, 'add', '.')
        git(repo, 'commit', '-qm', 'goal')
        with open(os.path.join(repo, 'a.txt'), 'w') as f:
            f.write('a')
        git(repo, 'add', '.')
        git(repo, 'commit', '-qm', 'first change')
        sha = git(repo, 'rev-parse', '--short', 'HEAD')
        with open(goal, 'w') as f:
            f.write(textwrap.dedent(f"""\
                # g

                - [x] U1 a done: {sha}
                  - verify: `true`
                - [x] U2 b
                """))
        r = self.srv.call('verify', goal=goal, run_verify=True, timeout=30)
        self.assertFalse(r['isError'], r)
        s = r['structuredContent']['summary']
        self.assertEqual((s['verified'], s['claimed'], s['verify_ran'], s['ok']), (1, 1, 1, False))
        self.assertIn('CLAIMED', r['content'][0]['text'])
        self.assertTrue(self.srv.call('verify', goal=os.path.join(self.tmp, 'none.md'))['isError'])
        self.assertTrue(self.srv.call('verify')['isError'])  # goal is required
        self.assertTrue(self.srv.call('verify', goal=goal, timeout=0)['isError'])
        self.assertTrue(self.srv.call('verify', goal=goal, run_verify='yes')['isError'])

    def test_queue_add_and_list(self):
        r = self.srv.call('queue')
        self.assertFalse(r['isError'], r)
        self.assertEqual(r['structuredContent']['chains'], {})
        nxt = self.lane('NEXT', status='finished')
        r = self.srv.call('queue', lane='L1', goal=nxt, hours=2, max_cycles=5)
        self.assertFalse(r['isError'], r)
        self.assertEqual(r['structuredContent']['chain'], [{'goal': nxt, 'hours': 2.0, 'max_cycles': 5}])
        r = self.srv.call('queue', lane='L1')
        self.assertEqual(list(r['structuredContent']['chains']), ['L1'])
        self.assertIn('NEXT.md', r['content'][0]['text'])
        self.assertTrue(self.srv.call('queue', goal=nxt)['isError'])  # lane required with goal
        self.assertTrue(self.srv.call('queue', lane='L1', goal=os.path.join(self.tmp, 'x.md'))['isError'])
        self.assertTrue(self.srv.call('queue', lane='L1', goal=nxt, max_cycles=0)['isError'])
        self.assertTrue(self.srv.call('queue', lane='a/b', goal=nxt)['isError'])


class InProcess(unittest.TestCase):
    def test_handle_line_edge_cases(self):
        self.assertIsNone(mcp_server.handle_line('   '))
        self.assertIsNone(mcp_server.handle_line('{"jsonrpc":"2.0","id":1,"result":{}}'))  # a response to us
        self.assertEqual(mcp_server.handle_line('{"jsonrpc":"2.0","id":true,"method":"ping"}')['error']['code'],
                         -32600)
        self.assertEqual(mcp_server.handle_line('{"jsonrpc":"2.0","id":"a","method":"ping","params":[]}')
                         ['error']['code'], -32602)
        self.assertEqual(mcp_server.handle_line('{"jsonrpc":"2.0","id":"a","method":"ping"}'),
                         {'jsonrpc': '2.0', 'id': 'a', 'result': {}})

    def test_tool_crash_is_an_iserror_result(self):
        old = mcp_server.HANDLERS['status']
        mcp_server.HANDLERS['status'] = lambda a: 1 / 0
        try:
            r = mcp_server.call_tool('status', {})
        finally:
            mcp_server.HANDLERS['status'] = old
        self.assertTrue(r['isError'])
        self.assertIn('ZeroDivisionError', r['content'][0]['text'])

    def test_cli_wiring_and_help(self):
        import contextlib, io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(cli.main(['mcp', '--help']), 0)
        self.assertIn('claude mcp add nightlane -- nightlane mcp', buf.getvalue())
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(['mcp', 'extra']), 2)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli.main(['help', 'all'])
        self.assertIn('  mcp ', buf.getvalue())

    def test_docs(self):
        with open(os.path.join(ROOT, 'docs', 'reference', 'mcp.md')) as f:
            doc = f.read()
        for needle in ('claude mcp add nightlane -- nightlane mcp', '2025-11-25', 'status', 'queue', 'mcpServers'):
            self.assertIn(needle, doc)
        with open(os.path.join(ROOT, 'docs', 'reference', 'cli.md')) as f:
            self.assertIn('nightlane mcp', f.read())


if __name__ == '__main__':
    unittest.main()
