"""U43: docs/launch/night_stats.py reads a temp copy of a state dir and prints aggregate, redacted numbers;
docs/launch/blog-nights.md is a marked draft built from them."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import _names  # noqa: E402
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, 'docs', 'launch', 'night_stats.py')
BLOG = os.path.join(ROOT, 'docs', 'launch', 'blog-nights.md')
SECRET_GOAL = 'NIGHTLANE-secret-client-goal.md'
SECRET_REPO = '/home/someone/secret-repo'
LANE_A = 'AAAAAAAA-1111-2222-3333-444444444444'
LANE_B = 'BBBBBBBB-1111-2222-3333-444444444444'


def _w(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)


def _read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def _iso(t):
    return t.strftime('%Y-%m-%dT%H:%M:%S')


def _logt(t):
    return t.strftime('[%Y-%m-%d %H:%M:%S]')


def make_state(d):
    """Two lanes: A finished DONE overnight with per-cycle records, B (old format) stopped after a stall."""
    night = (dt.datetime.now() - dt.timedelta(days=3)).replace(hour=23, minute=0, second=0, microsecond=0)
    a0, a1 = night, night + dt.timedelta(hours=4)          # 23:00 → 03:00: one night
    cyc = lambda n, units, prog: {'n': n, 'marker': 'CONTINUE', 'units_done': units, 'progress': prog,
                                  'sha': 'f' * 40, 'tokens': {'main': {'output': 100 * n, 'cache_read': 10}}}
    _w(os.path.join(d, LANE_A + '.json'), json.dumps({
        'status': 'finished', 'goal': f'{SECRET_REPO}/{SECRET_GOAL}', 'repo': SECRET_REPO, 'cycle': 4,
        'started': _iso(a0), 'finished_at': _iso(a1), 'finished_reason': 'model reported DONE',
        'start_units': 1,
        'cycles': [cyc(1, 2, True), cyc(2, 4, False), cyc(3, 4, True)]}))  # claimed 3, verified 1
    _w(os.path.join(d, LANE_A + '.log'), '\n'.join([
        f'{_logt(a0)} START goal={SECRET_REPO}/{SECRET_GOAL}',
        f'{_logt(a0)} LIMIT five_hour until 02:00: You hit the limit of {SECRET_GOAL}',
        f'{_logt(a0)} STALLED: the resume prompt never reached the session (tab asleep / draft / dialog)',
        f'{_logt(a0)} cycle 3 scheduled (/clear + resume)',
        f'{_logt(a0)} Error: Socket closed before reply',
        f'{_logt(a1)} FINISHED: model reported DONE']) + '\n')
    _w(os.path.join(d, LANE_A + '.events.jsonl'), '\n'.join(json.dumps(e) for e in [
        {'ts': 1, 'kind': 'limit', 'cycle': 1, 'detail': SECRET_GOAL},
        {'ts': 2, 'kind': 'limit', 'cycle': 2, 'detail': 'again'},   # timeline has more than the log → 2
        {'ts': 3, 'kind': 'quarantine', 'cycle': 2, 'detail': 'x'},
        {'ts': 4, 'kind': 'restart', 'cycle': 2, 'detail': 'watchdog'},
        'not json']) + '\n')
    b0 = night - dt.timedelta(days=1, hours=10)                    # a daytime lane on an earlier day
    _w(os.path.join(d, LANE_B + '.json'), json.dumps({
        'status': 'finished', 'goal': f'{SECRET_REPO}/other.md', 'cycle': 2, 'started': _iso(b0),
        'finished_at': _iso(b0 + dt.timedelta(hours=1)), 'finished_reason': 'stopped by command'}))
    _w(os.path.join(d, LANE_B + '.log'), '\n'.join([
        f'{_logt(b0)} cycle 2 scheduled (/clear + resume)',
        f'{_logt(b0)} STALLED: the resume prompt never reached the session',
        f'{_logt(b0)} STALLED — GAVE UP after the stall retries',
        f'{_logt(b0)} RESUME by command at cycle 2',
        f'{_logt(b0)} BLOCKED: authentication_failed — Not logged in']) + '\n')
    _w(os.path.join(d, 'ratelimits.json'), json.dumps({'ts': 1, 'session_id': 'zzz', 'cost_usd': 1}))
    _w(os.path.join(d, 'supervisor', 'log'), '\n'.join([
        f'{_logt(a0)} supervisor up',
        f'{_logt(a0)} START {SECRET_GOAL} in tab {LANE_A}',
        f'{_logt(a0)} RESUME {SECRET_GOAL}',
        f'{_logt(a0)} manager woken: {SECRET_GOAL} finished',
        f'{_logt(a0)} slept 319 s',
        f'{_logt(a0)} QUARANTINE {SECRET_GOAL} in {LANE_A}: too many resumes',
        f'{_logt(a0)} LIMIT {SECRET_GOAL} cycle 2: five_hour limit, no resume before 02:00']) + '\n')
    _w(os.path.join(d, 'supervisor', 'queue.json.lock'), '')
    return d


def snapshot(d):
    out = {}
    for root, _, files in os.walk(d):
        for f in files:
            p = os.path.join(root, f)
            st = os.stat(p)
            with open(p, 'rb') as fh:
                out[os.path.relpath(p, d)] = (fh.read(), st.st_mtime_ns, st.st_mode)
    return out


def run(*args, env=None):
    e = dict(os.environ, **(env or {}))
    return subprocess.run([sys.executable, '-B', SCRIPT, *args], capture_output=True, text=True, env=e, timeout=30)


class NightStats(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = make_state(os.path.join(self.tmp.name, 'state'))

    def tearDown(self):
        self.tmp.cleanup()

    def stats(self):
        r = run('--state-dir', self.state, '--json')
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_counts(self):
        s = self.stats()
        self.assertEqual(s['lanes'], 2)                 # ratelimits.json is not a lane
        self.assertEqual(s['cycles'], 6)
        self.assertEqual(s['finished'], {'done': 1, 'stopped by command': 1})
        self.assertEqual(s['nights'], 1)
        self.assertEqual(s['days_spanned'], 3)
        self.assertEqual(s['lane_hours'], 5.0)
        self.assertEqual((s['cycles_recorded'], s['cycles_with_commit']), (3, 2))
        self.assertEqual((s['ticks_claimed'], s['ticks_verified']), (3, 1))
        self.assertEqual(s['limits'], 2)                # max(log 1, timeline 2)
        self.assertEqual(s['quarantines'], 1)
        self.assertEqual(s['watchdog_restarts'], 1)
        self.assertEqual(s['stalls'], 2)                # B's GAVE UP line ends its stall, it's not a new one
        self.assertEqual(s['stalls_recovered'], 0 + 1)  # A went on after its stall; B never did
        self.assertEqual(s['stalls_gave_up'], 1)
        self.assertEqual((s['resumes_by_command'], s['blocked_on_owner'], s['backend_errors']), (1, 1, 1))
        self.assertEqual((s['supervisor_chained_starts'], s['supervisor_resumes'], s['supervisor_handoffs'],
                          s['sleeps_detected'], s['supervisor_quarantines'], s['supervisor_limit_holds']),
                         (1, 1, 1, 1, 1, 1))
        self.assertEqual(s['output_tokens'], 600)

    def test_source_dir_is_left_exactly_as_it_was(self):
        before = snapshot(self.state)
        self.stats()
        run('--state-dir', self.state)
        self.assertEqual(snapshot(self.state), before)

    def test_output_is_redacted(self):
        for args in (('--json',), ()):
            out = run('--state-dir', self.state, *args).stdout
            for secret in (SECRET_GOAL, 'secret', SECRET_REPO, '/home/', LANE_A, LANE_B, 'AAAAAAAA', 'zzz',
                           'Not logged in', 'Socket closed', self.state):
                self.assertNotIn(secret, out, (args, secret))

    def test_markdown_table_and_env_default(self):
        r = run(env={'NIGHTLANE_STATE_DIR': self.state})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('| What | Count |', r.stdout)
        self.assertIn('| Lanes (one goal file each) | 2 |', r.stdout)
        self.assertIn('done 1, stopped by command 1', r.stdout)

    def test_missing_dir_and_empty_dir(self):
        r = run('--state-dir', os.path.join(self.tmp.name, 'nope'))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('no state dir', r.stderr)
        empty = os.path.join(self.tmp.name, 'empty')
        os.makedirs(empty)
        r = run('--state-dir', empty, '--json')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)['lanes'], 0)

    def test_script_is_stdlib_and_private(self):
        src = _read(SCRIPT)
        self.assertNotIn('/Users/', src)
        self.assertNotRegex(src.lower(), _names.PRIVATE_RE)
        self.assertIn('copytree', src)
        self.assertFalse(os.path.exists(os.path.join(ROOT, 'docs', 'launch', '__pycache__')))


class BlogDraft(unittest.TestCase):
    def test_draft_is_marked_and_uses_the_script(self):
        text = _read(BLOG)
        self.assertRegex(text.lower(), r'draft.*nothing (has been )?posted|nothing posted')
        self.assertIn('night_stats.py', text)
        self.assertIn('| What | Count |', text)
        self.assertIn('VERIFIED', text)
        for bad in ('/Users/', '/home/', 'NIGHTLANE-'):
            self.assertNotIn(bad, text)
        self.assertNotRegex(text.lower(), _names.PRIVATE_RE)
        self.assertNotRegex(text, r'[0-9A-F]{8}-[0-9A-F]{4}-')   # no lane/session ids

    def test_listed_in_the_launch_readme(self):
        readme = _read(os.path.join(ROOT, 'docs', 'launch', 'README.md'))
        self.assertIn('blog-nights.md', readme)
        self.assertIn('night_stats.py', readme)


if __name__ == '__main__':
    unittest.main()
