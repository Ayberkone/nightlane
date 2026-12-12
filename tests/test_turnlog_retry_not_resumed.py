"""A reply stuck in Claude Code's API retry loop shows no working footer, so its screen looks idle. 11 Dec: the
supervisor "resumed" such a lane five times; every /clear + resume prompt only queued behind the stuck reply and the
manager heard "draft or dialog?". The lane's transcript says what the screen does not: a streak of unanswered
main-thread `api-request` records, and typed input still queued. Then nothing is typed, and a long one is alerted
as the API being unreachable. Fake screens, injected clock, a temp transcript."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt, json, os, shutil, sys, tempfile, unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, ROOT)
from nightlane import backends, supervisor as sup, turnlog  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

T0 = 1_800_000_000.0  # the reply started here (cycle_started)
MIN = 60
PROMPT = '╭──────────────╮\n│ >            │\n╰──────────────╯\n  ? for shortcuts\n'


def iso(t):
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat().replace('+00:00', 'Z')


def req(t, source='repl_main_thread'):
    return {'type': 'api-request', 'timestamp': iso(t), 'querySource': source}


def msg(kind, t):
    return {'type': kind, 'timestamp': iso(t), 'message': {'role': kind, 'content': [{'type': 'text', 'text': 'x'}]}}


def queue(op, t, content='/clear'):
    return {'type': 'queue-operation', 'operation': op, 'timestamp': iso(t), 'content': content}


def retry_loop(start, end, every=45):
    """The prompt, then one unanswered request every `every` s from `start` to `end`, with the metadata in between."""
    out = [msg('user', start - 1)]
    t = start
    while t <= end:
        out += [req(t), {'type': 'mode'}, {'type': 'last-prompt'}]
        t += every
    return out


class Summarize(unittest.TestCase):
    def test_a_retry_streak_is_seen(self):
        r = turnlog.summarize(retry_loop(T0, T0 + 10 * MIN), now=T0 + 10 * MIN + 30)
        self.assertEqual(r['retrying_since'], T0)
        self.assertGreaterEqual(r['retries'], 10)

    def test_a_normal_reply_is_no_streak(self):
        recs = [msg('user', T0), req(T0 + 1), msg('assistant', T0 + 20), msg('user', T0 + 21), req(T0 + 22),
                msg('assistant', T0 + 300)]
        self.assertIsNone(turnlog.summarize(recs, now=T0 + 301)['retrying_since'])

    def test_one_long_request_is_no_streak(self):  # a long think is one request, not a retry loop
        self.assertIsNone(turnlog.summarize([msg('user', T0), req(T0 + 1)], now=T0 + 900)['retrying_since'])

    def test_an_answer_ends_the_streak(self):
        recs = retry_loop(T0, T0 + 5 * MIN) + [msg('assistant', T0 + 5 * MIN + 10)]
        self.assertIsNone(turnlog.summarize(recs, now=T0 + 6 * MIN)['retrying_since'])

    def test_a_streak_gone_quiet_is_a_dead_process_not_a_retry_loop(self):
        recs = retry_loop(T0, T0 + 5 * MIN)
        self.assertIsNone(turnlog.summarize(recs, now=T0 + 5 * MIN + turnlog.RETRY_FRESH + 60)['retrying_since'])

    def test_side_requests_do_not_count(self):  # titles, subagents: not the reply's own requests
        recs = [msg('user', T0)] + [req(T0 + i * 45, source='ai_title') for i in range(6)]
        self.assertIsNone(turnlog.summarize(recs, now=T0 + 300)['retrying_since'])

    def test_the_queue(self):
        recs = [queue('enqueue', T0), queue('enqueue', T0 + 1, 'RESUME')]
        self.assertEqual(turnlog.summarize(recs, now=T0)['queued'], 2)
        self.assertEqual(turnlog.summarize(recs + [queue('dequeue', T0 + 2)], now=T0)['queued'], 1)
        gone = recs + [queue('remove', T0 + 2, 'RESUME'), queue('popAll', T0 + 2, '/clear')]
        self.assertEqual(turnlog.summarize(gone, now=T0)['queued'], 0)
        # an item queued in the session before a /clear is not in this file: removing it changes nothing here
        self.assertEqual(turnlog.summarize([queue('remove', T0, 'old')], now=T0)['queued'], 0)

    def test_a_queue_on_a_quiet_transcript_is_a_miscount(self):
        recs = [msg('user', T0), queue('enqueue', T0 + 10)]
        self.assertEqual(turnlog.summarize(recs, now=T0 + 60)['queued'], 1)
        self.assertEqual(turnlog.summarize(recs, now=T0 + 10 + turnlog.RETRY_FRESH + 1)['queued'], 0)

    def test_a_cut_first_line_and_garbage_are_skipped(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        p = os.path.join(d, 's.jsonl')
        with open(p, 'w') as f:
            f.write('{"type": "user", "partial\nnot json\n' + '\n'.join(json.dumps(r) for r in retry_loop(T0, T0 + 300)) + '\n')
        recs = turnlog.records(p, limit=10_000)
        self.assertTrue(recs and all(isinstance(r, dict) for r in recs))
        self.assertIsNone(turnlog.records(os.path.join(d, 'missing.jsonl')))

    def test_the_path_follows_the_session(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        proj = os.path.join(d, 'projects', '-x-y')
        os.makedirs(proj)
        old, new = os.path.join(proj, 'old-sid.jsonl'), os.path.join(proj, 'new-sid.jsonl')
        for p in (old, new):
            open(p, 'w').close()
        with mock.patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': d}):
            self.assertEqual(turnlog.path({'agent_session': 'new-sid', 'transcript_path': new}), new)
            # a /clear gave a new session id: the stored path of the old session is not trusted
            self.assertEqual(turnlog.path({'agent_session': 'new-sid', 'transcript_path': old}), new)
            self.assertIsNone(turnlog.path({'agent_session': 'nope'}))
            self.assertIsNone(turnlog.path({}))


class Supervisor(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.state, True)
        sd = os.path.join(self.state, 'supervisor')
        for obj, name, val in ((sup.ap, 'STATE_DIR', self.state), (sup, 'SUP_DIR', sd), (sup, 'LOG', os.path.join(sd, 'log')),
                               (sup, 'MEM', os.path.join(sd, 'mem.json')), (sup, 'QUEUE', os.path.join(sd, 'queue.json'))):
            p = mock.patch.object(obj, name, val)
            p.start()
            self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {'NIGHTLANE_LONG_TURN_MIN': ''})
        env.start()
        self.addCleanup(env.stop)
        self.fake = FakeBackend(ready={'LANE': 'idle'})  # the retry loop's screen: no footer, nothing moves
        backends.use(self.fake)
        self.addCleanup(backends.use, None)
        self.resumed, self.notified = [], []
        p = mock.patch.object(sup, 'run_resume', side_effect=lambda *a: self.resumed.append(a))
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(sup.ap, 'notify', side_effect=lambda *a, **k: self.notified.append(a[0]))
        p.start()
        self.addCleanup(p.stop)
        self.transcript = os.path.join(self.state, 'sid.jsonl')
        self.m = {}

    def write(self, recs):
        with open(self.transcript, 'w') as f:
            f.write('\n'.join(json.dumps(r) for r in recs) + '\n')

    def tick(self, mins, quiet_since=T0):
        st = {'status': 'running', 'goal': '/r/NIGHTLANE-a.md', 'cycle': 4, 'cycle_started': T0,
              'heartbeat': int(T0), 'deadline': '2099-01-01T00:00:00', 'transcript_path': self.transcript}
        with open(os.path.join(self.state, 'LANE.json'), 'w') as f:
            json.dump(st, f)
        self.fake.screens['LANE'] = PROMPT
        with mock.patch.object(sup, 'last_activity', return_value=quiet_since), \
                mock.patch.object(sup, 'gone_or_unreadable', return_value=False):
            sup.act('LANE', st, self.m, {}, T0 + mins * MIN)

    def log(self):
        with open(sup.LOG) as f:
            return f.read()

    def test_a_retry_loop_is_never_resumed_and_is_told_as_the_api(self):
        self.m.update(resumes={'4': sup.MAX_RESUMES})  # the real lane had "used up" its tries
        for mins in (31, 51, 70, 130):  # within LONG_TURN_REPEAT: one alert
            self.write(retry_loop(T0 + 13 * MIN, T0 + mins * MIN))
            self.tick(mins)
        self.assertEqual(self.resumed, [])
        self.assertNotIn('draft or dialog', self.log())
        self.assertEqual(self.m['long_turn']['kind'], 'retrying')
        # the long-reply alert is not repeated for a retry loop: api_watch says it sooner, naming the link that
        # is down (tests/test_api_down_alert.py)
        self.assertEqual(self.notified, [])
        self.assertFalse(any(k.startswith('long:') for k in self.m.get('alerts') or []))

    def test_a_retry_loop_younger_than_the_long_turn_limit_is_not_typed_into(self):
        self.write(retry_loop(T0 + 5 * MIN, T0 + 20 * MIN))
        with mock.patch.object(sup, 'SILENT', 10 * MIN):
            self.tick(20)
        self.assertEqual(self.resumed, [])
        self.assertIn('NOT RESUMED NIGHTLANE-a.md cycle 4', self.log())
        self.assertIn('retrying the API', self.log())
        self.write(retry_loop(T0 + 5 * MIN, T0 + 22 * MIN))
        with mock.patch.object(sup, 'SILENT', 10 * MIN):
            self.tick(22)
        self.assertEqual(self.log().count('NOT RESUMED'), 1)  # a growing try count is not news every tick

    def test_queued_input_is_never_added_to(self):
        self.write([msg('user', T0), msg('assistant', T0 + 60), queue('enqueue', T0 + 52 * MIN),
                    req(T0 + 59 * MIN)])  # the reply still writes
        self.tick(60)
        self.assertEqual(self.resumed, [])
        self.assertIn('typed input(s) still queued', self.log())
        self.tick(61)
        self.assertEqual(self.log().count('NOT RESUMED'), 1)  # said once, not every tick

    def test_a_reply_that_ended_is_resumed_as_before(self):
        self.write([msg('user', T0), req(T0 + 1), msg('assistant', T0 + 60)])
        self.tick(60)
        self.assertEqual(len(self.resumed), 1)

    def test_no_transcript_is_resumed_as_before(self):
        self.tick(60)  # nothing written: the screen decides, as before
        self.assertEqual(len(self.resumed), 1)


if __name__ == '__main__':
    unittest.main()
