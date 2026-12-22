"""Token usage per cycle from the transcript, lane totals, and the statusline tee."""
import datetime as dt, importlib.util, json, os, subprocess, sys, tempfile, time, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _rj, _w  # noqa: E402

HERE = os.path.dirname(__file__)
HOOK = os.environ.get('NIGHTLANE_HOOK_UNDER_TEST') or os.path.join(HERE, '..', 'nightlane', 'core.py')
TEE = os.path.join(HERE, '..', 'nightlane', 'statusline.py')


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def iso(epoch):
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).isoformat().replace('+00:00', 'Z')


def line(ts, mid, req, inp=1, out=10, cr=100, cc=5, side=False, block='text'):
    return json.dumps({'type': 'assistant', 'timestamp': iso(ts), 'requestId': req, 'isSidechain': side,
                       'message': {'id': mid, 'role': 'assistant', 'model': 'claude-x',
                                   'content': [{'type': block, 'text': 'x'}],
                                   'usage': {'input_tokens': inp, 'output_tokens': out, 'cache_read_input_tokens': cr,
                                             'cache_creation_input_tokens': cc}}})


class TranscriptUsage(unittest.TestCase):
    def setUp(self):
        self.ap = load_module('ap_tokens', HOOK)
        self.tmp = tempfile.mkdtemp()
        self.t = os.path.join(self.tmp, 'sess.jsonl')

    def write(self, *lines):
        with open(self.t, 'w') as f:
            f.write('\n'.join(lines) + '\n')

    def test_duplicate_lines_of_one_response_count_once(self):
        now = time.time()
        self.write(line(now, 'm1', 'r1', block='thinking'), line(now, 'm1', 'r1', block='text'),
                   line(now, 'm1', 'r1', block='tool_use'), line(now, 'm2', 'r2', inp=2, out=20, cr=200, cc=0))
        u = self.ap.transcript_usage(self.t)
        self.assertEqual(u['main'], {'input': 3, 'output': 30, 'cache_read': 300, 'cache_create': 5})
        self.assertEqual(u['messages'], 2)

    def test_same_message_id_different_request_counts_twice(self):
        now = time.time()
        self.write(line(now, 'm1', 'r1'), line(now, 'm1', 'r2'))
        self.assertEqual(self.ap.transcript_usage(self.t)['main']['output'], 20)

    def test_only_lines_since_cycle_start(self):
        now = time.time()
        self.write(line(now - 3600, 'old', 'r0', out=999), line(now, 'new', 'r1'),
                   json.dumps({'type': 'assistant', 'message': {'id': 'nots', 'usage': {'output_tokens': 7}}}))
        u = self.ap.transcript_usage(self.t, since=now - 60)
        self.assertEqual(u['main']['output'], 10)
        self.assertEqual(u['messages'], 1)
        self.assertEqual(self.ap.transcript_usage(self.t)['main']['output'], 999 + 10 + 7)  # since=0 → everything

    def test_sidechain_lines_and_subagent_files_split_from_main(self):
        now = time.time()
        self.write(line(now, 'm1', 'r1'), line(now, 's1', 'rs1', out=50, side=True))
        sub = os.path.join(self.tmp, 'sess', 'subagents')
        os.makedirs(sub)
        with open(os.path.join(sub, 'agent-a.jsonl'), 'w') as f:
            f.write(line(now, 's2', 'rs2', out=70) + '\n' + line(now, 's2', 'rs2', out=70) + '\n')
        u = self.ap.transcript_usage(self.t)
        self.assertEqual(u['main']['output'], 10)
        self.assertEqual(u['side']['output'], 120)

    def test_garbage_and_missing(self):
        self.write('not json', '{"message": {"usage": "x"}}', json.dumps({'message': {'usage': {'output_tokens': True}}}),
                   '"usage" []')
        u = self.ap.transcript_usage(self.t)
        self.assertEqual(u['main']['output'], 0)
        self.assertIsNone(self.ap.transcript_usage(os.path.join(self.tmp, 'nope.jsonl')))
        self.assertIsNone(self.ap.transcript_usage(None))

    def test_add_usage_accumulates_and_tolerates_v1(self):
        u = {'main': {'input': 1, 'output': 2, 'cache_read': 3, 'cache_create': 4},
             'side': {'input': 0, 'output': 5, 'cache_read': 0, 'cache_create': 0}, 'messages': 2}
        tot = self.ap.add_usage(None, u)
        tot = self.ap.add_usage(tot, u)
        self.assertEqual(tot['main']['cache_create'], 8)
        self.assertEqual(tot['side']['output'], 10)
        self.assertEqual(tot['messages'], 4)


class StopRecordsTokens(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.dir = tempfile.mkdtemp()
        self.env = dict(os.environ, NIGHTLANE_STATE_DIR=self.tmp, CMUX_SURFACE_ID='SURF-TK',
                        NIGHTLANE_DRY_SPAWN='1', NIGHTLANE_NO_NOTIFY='1')
        self.goal = os.path.join(self.dir, 'NIGHTLANE-x.md')
        _w(self.goal, '# goal\n- [ ] U1 a\n')
        self.progress = self.goal[:-3] + '-PROGRESS.md'
        self.run_('start', self.goal)
        self.t = os.path.join(self.dir, 'sess.jsonl')

    def run_(self, *args, stdin=''):
        return subprocess.run([sys.executable, HOOK, *args], input=stdin, capture_output=True, text=True,
                              env=self.env, cwd=self.dir)

    def state(self):
        return _rj(os.path.join(self.tmp, 'SURF-TK.json'))

    def end(self, lines, n):
        time.sleep(0.01)
        with open(self.t, 'a') as f:
            f.write('\n'.join(lines) + '\n')
        with open(self.progress, 'a') as f:
            f.write(f'### e{n}\n**Next:** step {n}\n')
        r = self.run_('hook-stop', stdin=json.dumps({'last_assistant_message': f'r{n}\nNIGHTLANE: CONTINUE',
                                                     'transcript_path': self.t, 'session_id': f's{n}'}))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.run_('hook-prompt', stdin=json.dumps({'prompt': f'NIGHTLANE RESUME cycle {n + 1}/25'}))

    def test_per_cycle_and_lane_totals(self):
        old = time.time() - 7200  # written before this lane started → never counted
        self.end([line(old, 'o', 'ro', out=10000), line(time.time(), 'a', 'ra'), line(time.time(), 'a', 'ra')], 1)
        time.sleep(0.05)
        self.end([line(time.time(), 'b', 'rb', out=30), line(time.time(), 'c', 'rc', out=40, side=True)], 2)
        st = self.state()
        self.assertEqual(st['cycles'][0]['tokens']['main']['output'], 10)
        self.assertEqual(st['cycles'][1]['tokens']['main']['output'], 30)  # cycle 1's lines are before cycle_started
        self.assertEqual(st['cycles'][1]['tokens']['side']['output'], 40)
        self.assertEqual(st['tokens']['main']['output'], 40)
        self.assertEqual(st['tokens']['side']['output'], 40)
        self.assertEqual(st['tokens']['messages'], 3)

    def test_no_transcript_keeps_working(self):
        with open(self.progress, 'a') as f:
            f.write('### e\n**Next:** x\n')
        self.run_('hook-stop', stdin=json.dumps({'last_assistant_message': 'NIGHTLANE: CONTINUE', 'session_id': 'z'}))
        st = self.state()
        self.assertEqual(st['cycle'], 2)
        self.assertNotIn('tokens', st['cycles'][0])
        self.assertNotIn('tokens', st)


class StatuslineTee(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = dict(os.environ, NIGHTLANE_STATE_DIR=self.tmp)

    def run_(self, stdin):
        return subprocess.run([sys.executable, TEE], input=stdin, capture_output=True, text=True, env=self.env)

    def test_prints_line_and_writes_snapshot(self):
        payload = {'session_id': 'S', 'model': {'id': 'claude-x', 'display_name': 'Opus'},
                   'context_window': {'used_percentage': 41.6}, 'cost': {'total_cost_usd': 1.5},
                   'rate_limits': {'five_hour': {'used_percentage': 31.2, 'resets_at': 1764270000},
                                   'seven_day': {'used_percentage': 12, 'resets_at': 1764800000}}}
        r = self.run_(json.dumps(payload))
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), 'Opus · ctx 42% · 5h 31% · 7d 12%')
        snap = _rj(os.path.join(self.tmp, 'ratelimits.json'))
        self.assertEqual(snap['five_hour'], {'used_percentage': 31.2, 'resets_at': 1764270000})
        self.assertEqual(snap['seven_day']['used_percentage'], 12)
        self.assertEqual(snap['context_used_percentage'], 41.6)
        self.assertEqual([n for n in os.listdir(self.tmp) if n.endswith('.tmp')], [])  # atomic: no leftovers
        tee = load_module('tee', TEE)
        self.assertEqual(tee.load_ratelimits(self.tmp)['session_id'], 'S')
        self.assertIsNone(tee.load_ratelimits(self.tmp, at=time.time() + 3600))  # stale → hidden

    def test_garbage_and_no_limits(self):
        r = self.run_('not json')
        self.assertEqual((r.returncode, r.stdout.strip()), (0, 'claude'))
        r = self.run_(json.dumps({'model': {'display_name': 'Sonnet'}}))
        self.assertEqual(r.stdout.strip(), 'Sonnet')
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'ratelimits.json')))  # nothing to tee

    def test_unwritable_state_dir_still_prints(self):
        self.env['NIGHTLANE_STATE_DIR'] = '/dev/null/nope'
        r = self.run_(json.dumps({'rate_limits': {'five_hour': {'used_percentage': 5}}}))
        self.assertEqual((r.returncode, r.stdout.strip()), (0, '5h 5%'))


if __name__ == '__main__':
    unittest.main()
