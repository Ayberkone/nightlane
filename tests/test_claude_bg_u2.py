"""fix-claude-bg U2: the claude-bg backend against a FAKE `claude` executable (records argv, prints canned output).
No real background session is ever started: NIGHTLANE_CLAUDE_BIN points at the fake script in a temp dir."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt, io, json, os, shutil, stat, sys, tempfile, textwrap, unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, ROOT)
from nightlane import backends, doctor, run  # noqa: E402
from nightlane.backends import claude_bg  # noqa: E402
from nightlane.backends.claude_bg import ClaudeBgBackend  # noqa: E402
from _fsutil import _r, _w, _wj  # noqa: E402

FAKE = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, sys
    d = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(d, 'calls.jsonl'), 'a') as f:
        f.write(json.dumps({'argv': sys.argv[1:], 'cwd': os.getcwd()}) + '\\n')
    def canned(name):
        p = os.path.join(d, name)
        return open(p).read() if os.path.exists(p) else None
    a = sys.argv[1:]
    if a[:1] == ['--bg']:
        out = canned('bg.out')
        if out is None:
            sys.stderr.write('Error: Workspace not trusted\\n'); sys.exit(1)
        sys.stdout.write(out); sys.exit(0)
    if a[:2] == ['agents', '--help']:
        print('Usage: claude agents [--json] [--all] [--cwd <path>]'); sys.exit(0)
    if a[:2] == ['agents', '--json']:
        out = canned('agents.json')
        if out is None:
            sys.exit(2)
        sys.stdout.write(out); sys.exit(0)
    if a[:1] == ['logs']:
        out = canned('logs-' + a[1] + '.txt')
        if out is None:
            sys.stderr.write('no such session\\n'); sys.exit(1)
        sys.stdout.write(out); sys.exit(0)
    if a[:1] == ['stop']:
        sys.exit(0 if a[1] == 'abc12345' else 1)
    sys.exit(3)
''')

BG_OUT = ('backgrounded · abc12345 · nl-lane-c1\n'
          '  claude attach abc12345   open it\n  claude logs abc12345     recent output\n')
ROWS = [
    {'pid': 11, 'cwd': '/w', 'kind': 'interactive', 'startedAt': 1, 'sessionId': 'ffff-0000', 'status': 'busy'},
    {'id': 'abc12345', 'kind': 'background', 'state': 'working', 'pid': 12, 'status': 'busy', 'cwd': '/w',
     'sessionId': 'abc12345-1111-2222-3333-444455556666', 'name': 'nl-lane-c1', 'startedAt': 2, 'extra': {'x': 1}},
    {'id': 'bbbb0001', 'kind': 'background', 'state': 'blocked', 'status': 'waiting', 'waitingFor': 'permission prompt'},
    {'id': 'cccc0002', 'kind': 'background', 'state': 'done'},
    {'id': 'dddd0003', 'kind': 'background', 'state': 'failed'},
    {'id': 'eeee0004', 'kind': 'background', 'state': 'stopped'},
]


class FakeClaude(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.bin = os.path.join(self.d, 'claude')
        _w(self.bin, FAKE)
        os.chmod(self.bin, os.stat(self.bin).st_mode | stat.S_IEXEC)
        p = mock.patch.dict(os.environ, {'NIGHTLANE_CLAUDE_BIN': self.bin, 'HOME': self.d})
        p.start()
        self.addCleanup(p.stop)

    def canned(self, name, text):
        _w(os.path.join(self.d, name), text)

    def calls(self):
        path = os.path.join(self.d, 'calls.jsonl')
        return [json.loads(x) for x in _r(path).splitlines()] if os.path.exists(path) else []


class Dispatch(FakeClaude):
    def test_prompt_is_an_argument_after_double_dash_with_settings(self):
        self.canned('bg.out', BG_OUT)
        prompt = '-starts with a dash; NIGHTLANE RESUME cycle 1 ' + 'x' * 3000  # long: never cut, never typed
        sid, err = claude_bg.dispatch(self.d, prompt, name='nl-lane-c1', lane='lane', model='opus')
        self.assertEqual((sid, err), ('abc12345', None))
        (call,) = self.calls()
        argv = call['argv']
        self.assertEqual(argv[0], '--bg')
        self.assertNotIn('-p', argv)
        self.assertNotIn('--print', argv)
        self.assertEqual(argv[-2:], ['--', prompt])
        self.assertEqual(argv[argv.index('--name') + 1], 'nl-lane-c1')
        self.assertEqual(argv[argv.index('--model') + 1], 'opus')
        settings = json.loads(argv[argv.index('--settings') + 1])
        self.assertEqual(settings['env'], {'NIGHTLANE_HEADLESS': '1', 'NIGHTLANE_LANE': 'lane'})
        self.assertEqual(settings['permissions'], {'defaultMode': 'auto'})
        self.assertEqual(settings['worktree'], {'bgIsolation': 'none'})
        self.assertEqual(os.path.realpath(call['cwd']), os.path.realpath(self.d))

    def test_resume_passes_the_session_and_rereads_the_new_id(self):
        self.canned('bg.out', 'note: session still running, continuing as a copy\nbackgrounded · 9f00aa11 · x\n')
        sid, err = claude_bg.dispatch(self.d, 'nudge', resume='abc12345-1111')
        self.assertEqual(sid, '9f00aa11')
        argv = self.calls()[0]['argv']
        self.assertEqual(argv[:3], ['--bg', '--resume', 'abc12345-1111'])

    def test_failed_dispatch_names_the_reason(self):
        sid, err = claude_bg.dispatch(self.d, 'go')
        self.assertIsNone(sid)
        self.assertIn('Workspace not trusted', err)

    def test_missing_binary_is_not_a_crash(self):
        with mock.patch.dict(os.environ, {'NIGHTLANE_CLAUDE_BIN': os.path.join(self.d, 'nope')}):
            sid, err = claude_bg.dispatch(self.d, 'go')
            self.assertIsNone(sid)
            self.assertIn('could not be run', err)
            self.assertIsNone(claude_bg.list_sessions())
            self.assertFalse(claude_bg.stop('abc12345'))

    def test_parse_id_tolerates_ansi(self):
        self.assertEqual(claude_bg.parse_id('\x1b[32mbackgrounded\x1b[0m · 7C5DCF5D · n'), '7c5dcf5d')
        self.assertIsNone(claude_bg.parse_id('Error: something'))


class State(FakeClaude):
    def test_states_from_canned_json(self):
        self.canned('agents.json', json.dumps(ROWS))
        got = {sid: claude_bg.session_state(sid) for sid in
               ('abc12345', 'bbbb0001', 'cccc0002', 'dddd0003', 'eeee0004', 'zzzz9999')}
        self.assertEqual(got, {'abc12345': 'working', 'bbbb0001': 'waiting', 'cccc0002': 'done',
                               'dddd0003': 'failed', 'eeee0004': 'stopped', 'zzzz9999': 'gone'})
        self.assertEqual(self.calls()[0]['argv'], ['agents', '--json', '--all'])

    def test_cwd_scopes_the_list_and_full_session_id_matches(self):
        self.canned('agents.json', json.dumps(ROWS))
        self.assertEqual(claude_bg.session_state('abc12345-1111-2222', cwd='/w'), 'working')
        self.assertEqual(self.calls()[0]['argv'], ['agents', '--json', '--all', '--cwd', '/w'])

    def test_unreadable_list_is_none_not_gone(self):
        self.assertIsNone(claude_bg.session_state('abc12345'))  # exit 2
        self.canned('agents.json', 'not json')
        self.assertIsNone(claude_bg.session_state('abc12345'))
        self.canned('agents.json', '{"not": "a list"}')
        self.assertIsNone(claude_bg.session_state('abc12345'))

    def test_rows_without_state_fall_back_to_status(self):
        self.assertEqual(claude_bg.state_of({'status': 'busy'}), 'working')
        self.assertEqual(claude_bg.state_of({'status': 'idle'}), 'done')
        self.assertEqual(claude_bg.state_of({'status': 'waiting'}), 'waiting')
        self.assertEqual(claude_bg.state_of({'pid': 3}), 'working')
        self.assertEqual(claude_bg.state_of({}), 'gone')
        self.assertEqual(claude_bg.state_of({'id': 'x'}), 'stopped')

    def test_logs_stop(self):
        self.canned('logs-abc12345.txt', '\x1b[1mdone U2\x1b[0m\nNIGHTLANE: CONTINUE\n')
        self.assertEqual(claude_bg.logs('abc12345'), 'done U2\nNIGHTLANE: CONTINUE\n')
        self.assertIsNone(claude_bg.logs('nope0000'))
        self.assertTrue(claude_bg.stop('abc12345'))
        self.assertFalse(claude_bg.stop('nope0000'))


class Parsing(unittest.TestCase):
    def test_marker_takes_the_last(self):
        self.assertEqual(claude_bg.marker('end with `NIGHTLANE: CONTINUE` or `NIGHTLANE: DONE`\n…\nNIGHTLANE: DONE'),
                         'DONE')
        self.assertEqual(claude_bg.marker('x\nNIGHTLANE: CONTINUE\n'), 'CONTINUE')
        self.assertIsNone(claude_bg.marker('no marker'))
        self.assertIsNone(claude_bg.marker(None))

    def test_limit_in_reuses_the_core_parser(self):
        base = dt.datetime(2026, 12, 1, 23, 0)
        at, kind = claude_bg.limit_in("You've hit your session limit · resets 3am", base)
        self.assertEqual((at, kind), (dt.datetime(2026, 12, 2, 3, 0), 'session'))
        self.assertIsNone(claude_bg.limit_in('all fine, NIGHTLANE: CONTINUE', base))
        self.assertEqual(claude_bg.limit_in('usage limit reached', base)[1], 'legacy')

    def test_session_name(self):
        self.assertEqual(claude_bg.session_name('fix claude/bg', 3), 'nl-fix-claude-bg-c3')
        self.assertEqual(claude_bg.session_name('', 1), 'nl-lane-c1')


class BackendProtocol(FakeClaude):
    def test_tab_is_the_session_id_and_it_never_types(self):
        self.canned('bg.out', BG_OUT)
        self.canned('agents.json', json.dumps(ROWS))
        b = ClaudeBgBackend(cwd=self.d, lane='lane')
        sid = b.new_tab(command='the cycle prompt', name='nl-lane-c1')
        self.assertEqual(sid, 'abc12345')
        self.assertTrue(b.tab_exists(sid))
        self.assertFalse(b.tab_exists('zzzz9999'))
        self.assertEqual(b.readiness(sid), 'busy')
        self.assertEqual(b.readiness('bbbb0001'), 'input')
        self.assertEqual(b.readiness('cccc0002'), 'idle')
        self.assertIsNone(b.readiness('zzzz9999'))
        self.assertEqual(b.turn_state(sid), 'busy')
        self.assertIs(b.turn_state('cccc0002'), False)
        self.assertTrue(b.close_tab(sid))
        n = len(self.calls())
        self.assertFalse(b.send_text(sid, 'x', submit=True))
        self.assertFalse(b.paste(sid, 'x'))
        self.assertFalse(b.send_key(sid, 'enter'))
        self.assertIs(b.has_draft(sid), False)
        self.assertEqual(len(self.calls()), n)  # typing never even calls the CLI

    def test_new_tab_failure_keeps_the_reason(self):
        b = ClaudeBgBackend(cwd=self.d)
        self.assertIsNone(b.new_tab(command='go'))
        self.assertIn('Workspace not trusted', b.last_error)
        self.assertIsNone(b.new_tab(command=''))

    def test_ping(self):
        b = ClaudeBgBackend()
        self.assertIn('did not answer', b.ping())
        self.canned('agents.json', '[]')
        self.assertIsNone(b.ping())
        self.assertIsNone(b.down)

    def test_unreadable_list_means_cannot_tell(self):
        b = ClaudeBgBackend()
        self.assertIsNone(b.tab_exists('abc12345'))
        self.assertIsNone(b.readiness('abc12345'))


class Registration(FakeClaude):
    def tearDown(self):
        backends._cache.clear()

    def test_backend_by_name_never_auto_detected(self):
        self.assertIn('claude-bg', backends.names())
        self.assertEqual(backends.resolve('claude-bg'), 'claude-bg')
        self.assertIsInstance(backends.get('claude-bg'), ClaudeBgBackend)
        self.assertIsInstance(backends.for_lane({'backend': 'claude-bg'}), ClaudeBgBackend)
        self.assertNotEqual(backends.detect({}), 'claude-bg')

    def test_run_accepts_the_name_but_does_not_start_yet(self):
        self.assertIn('claude-bg', run.CHOICES)
        self.assertEqual(run.pick_backend('claude-bg'), 'claude-bg')

    def test_doctor_shows_it_only_when_claude_agents_exists(self):
        which = lambda name: self.bin if name in (self.bin, 'claude') else None  # noqa: E731
        (row,) = [doctor.c_claude_bg(which)]
        self.assertEqual(row['name'], 'claude-bg')
        self.assertEqual(row['status'], doctor.OK)
        self.assertIn('claude attach', row['detail'])
        self.assertEqual(doctor.c_claude_bg(which, available=lambda: False), [])
        self.assertEqual(doctor.c_claude_bg(lambda n: None), [])

    def test_doctor_backend_row_for_a_selected_claude_bg(self):
        which = lambda name: self.bin if name in (self.bin, 'claude') else None  # noqa: E731
        with mock.patch.dict(os.environ, {'NIGHTLANE_BACKEND': 'claude-bg'}):
            row = doctor.c_backend(env={}, which=which)
            self.assertEqual((row['name'], row['status']), ('backend', doctor.OK))
            self.assertIn('claude-bg', row['detail'])
            with mock.patch.object(claude_bg, 'available', return_value=False):
                self.assertEqual(doctor.c_backend(env={}, which=which)['status'], doctor.FAIL)


if __name__ == '__main__':
    unittest.main()
