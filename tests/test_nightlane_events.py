"""Per-lane events.jsonl timeline, repo/start_sha/head_sha, git helpers, heartbeat."""
import importlib.util, json, os, subprocess, sys, tempfile, time, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _r, _rj, _w, _wj  # noqa: E402

HOOK = os.environ.get('NIGHTLANE_HOOK_UNDER_TEST') or os.path.join(os.path.dirname(__file__), '..', 'nightlane', 'core.py')


def load_module():
    spec = importlib.util.spec_from_file_location('ap_under_test', HOOK)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True).stdout.strip()


def make_repo():
    repo = os.path.realpath(tempfile.mkdtemp())
    git(repo, 'init', '-q')
    git(repo, 'config', 'user.email', 't@example.invalid'); git(repo, 'config', 'user.name', 'T')
    git(repo, 'config', 'commit.gpgsign', 'false')
    commit(repo, 'a.txt', 'one\n', 'first')
    return repo


def commit(repo, name, text, msg):
    with open(os.path.join(repo, name), 'a') as f:
        f.write(text)
    git(repo, 'add', name); git(repo, 'commit', '-q', '-m', msg)
    return git(repo, 'rev-parse', 'HEAD')


class Events(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.repo = make_repo()
        self.env = dict(os.environ, NIGHTLANE_STATE_DIR=self.tmp, CMUX_SURFACE_ID='SURF-EV',
                        NIGHTLANE_DRY_SPAWN='1', NIGHTLANE_NO_NOTIFY='1')
        self.goal = os.path.join(self.repo, 'NIGHTLANE-x.md'); _w(self.goal, '# goal\n')

    def run_(self, *args, stdin='', cwd=None):
        return subprocess.run([sys.executable, HOOK, *args], input=stdin, capture_output=True, text=True,
                              env=self.env, cwd=cwd or self.repo)

    def state(self):
        return _rj(os.path.join(self.tmp, 'SURF-EV.json'))

    def events(self):
        p = os.path.join(self.tmp, 'SURF-EV.events.jsonl')
        return [json.loads(l) for l in _r(p).splitlines(True)] if os.path.exists(p) else []

    def kinds(self):
        return [e['kind'] for e in self.events()]

    def stop_with(self, text, **extra):
        time.sleep(0.01); _w(self.goal[:-3] + '-PROGRESS.md', '- unit\n', 'a')
        return self.run_('hook-stop', stdin=json.dumps({'last_assistant_message': text, 'cwd': self.repo, **extra}))

    def test_start_records_repo_and_start_sha_and_event(self):
        head = git(self.repo, 'rev-parse', 'HEAD')
        sub = os.path.join(self.repo, 'sub'); os.makedirs(sub)
        r = self.run_('start', self.goal, cwd=sub); self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        st = self.state()
        self.assertEqual(st['repo'], self.repo)
        self.assertEqual(st['start_sha'], head)
        ev = self.events()
        self.assertEqual(ev[0]['kind'], 'start')
        self.assertEqual(ev[0]['cycle'], 1)
        self.assertEqual(set(ev[0]), {'ts', 'kind', 'cycle', 'detail'})
        self.assertAlmostEqual(ev[0]['ts'], time.time(), delta=30)

    def test_cycle_end_stores_head_sha_and_events_follow_transitions(self):
        self.run_('start', self.goal)
        new = commit(self.repo, 'b.txt', 'two\n', 'second')
        self.stop_with('did it\nNIGHTLANE: CONTINUE')
        st = self.state()
        self.assertEqual(st['head_sha'], new)
        self.assertNotEqual(st['start_sha'], new)
        end = [e for e in self.events() if e['kind'] == 'cycle_end'][0]
        self.assertEqual(end['cycle'], 1)
        self.assertIn('CONTINUE', end['detail'])
        # stall → resume prompt recovers; pause/unpause; DONE finishes
        tok = st['spawn']
        self.run_('stalled', tok)
        self.run_('hook-prompt', stdin=json.dumps({'prompt': 'NIGHTLANE RESUME cycle 2/25 — goal'}))
        self.run_('pause'); self.run_('unpause')
        self.run_('resume')
        self.stop_with('NIGHTLANE: DONE')
        self.assertEqual(self.kinds(), ['start', 'cycle_end', 'stall', 'recover', 'pause', 'pause', 'resume',
                                        'cycle_end', 'finish'])
        self.assertEqual(self.events()[-1]['detail'], 'model reported DONE')
        self.assertEqual([e['detail'] for e in self.events() if e['kind'] == 'pause'], ['paused', 'unpaused'])

    def test_hooks_store_heartbeat(self):
        self.run_('start', self.goal)
        st = self.state(); st.pop('heartbeat', None)
        _wj(os.path.join(self.tmp, 'SURF-EV.json'), st)
        before = time.time()
        self.run_('hook-prompt', stdin=json.dumps({'prompt': 'hello', 'cwd': self.repo}))
        self.assertGreaterEqual(self.state()['heartbeat'], int(before))
        self.run_('hook-agent', stdin=json.dumps({'tool_name': 'Read'}))
        self.assertIn('heartbeat', self.state())

    def test_v1_state_without_repo_gets_it_from_the_hook_payload(self):
        self.run_('start', self.goal)
        st = self.state()
        for k in ('repo', 'start_sha', 'head_sha', 'heartbeat'):
            st.pop(k, None)
        _wj(os.path.join(self.tmp, 'SURF-EV.json'), st)
        self.stop_with('NIGHTLANE: CONTINUE')
        st = self.state()
        self.assertEqual(st['repo'], self.repo)
        self.assertEqual(st['head_sha'], git(self.repo, 'rev-parse', 'HEAD'))
        self.assertEqual(st['start_sha'], st['head_sha'])

    def test_non_git_dir_is_tolerated(self):
        plain = tempfile.mkdtemp()
        goal = os.path.join(plain, 'NIGHTLANE-y.md'); _w(goal, '# g\n')
        r = self.run_('start', goal, cwd=plain); self.assertEqual(r.returncode, 0, r.stderr)
        st = self.state()
        self.assertIsNone(st.get('repo')); self.assertIsNone(st.get('start_sha'))
        time.sleep(0.01); _w(goal[:-3] + '-PROGRESS.md', '- u\n', 'a')
        r = self.run_('hook-stop', stdin=json.dumps({'last_assistant_message': 'NIGHTLANE: CONTINUE', 'cwd': plain}),
                      cwd=plain)
        self.assertEqual(r.returncode, 0); self.assertEqual(self.state()['cycle'], 2)
        self.assertIsNone(self.state().get('head_sha'))

    def test_unwritable_events_file_never_breaks_a_hook(self):
        self.run_('start', self.goal)
        p = os.path.join(self.tmp, 'SURF-EV.events.jsonl'); os.remove(p); os.makedirs(p)  # a dir: open() fails
        r = self.stop_with('NIGHTLANE: CONTINUE')
        self.assertEqual(r.returncode, 0, r.stderr); self.assertEqual(self.state()['cycle'], 2)


class GitHelpers(unittest.TestCase):
    def setUp(self):
        self.ap = load_module()
        self.repo = make_repo()
        self.start = git(self.repo, 'rev-parse', 'HEAD')

    def test_repo_root_head_commits_and_shortstat(self):
        sub = os.path.join(self.repo, 'deep'); os.makedirs(sub)
        self.assertEqual(self.ap.repo_root(sub), self.repo)
        self.assertEqual(self.ap.head_sha(self.repo), self.start)
        self.assertEqual(self.ap.commits_since(self.repo, self.start), [])
        self.assertEqual(self.ap.diff_shortstat(self.repo, self.start),
                         {'files': 0, 'insertions': 0, 'deletions': 0, 'raw': ''})
        c1 = commit(self.repo, 'b.txt', 'x\ny\n', 'add b')
        c2 = commit(self.repo, 'a.txt', 'z\n', 'grow a')
        cs = self.ap.commits_since(self.repo, self.start)
        self.assertEqual([c['sha'] for c in cs], [c2, c1])  # newest first
        self.assertEqual(cs[0]['subject'], 'grow a')
        self.assertAlmostEqual(cs[0]['ts'], time.time(), delta=60)
        d = self.ap.diff_shortstat(self.repo, self.start)
        self.assertEqual((d['files'], d['insertions'], d['deletions']), (2, 3, 0))
        self.assertIn('2 files changed', d['raw'])

    def test_non_git_and_bad_sha_return_none(self):
        plain = tempfile.mkdtemp()
        self.assertIsNone(self.ap.repo_root(plain))
        self.assertIsNone(self.ap.repo_root(None))
        self.assertIsNone(self.ap.head_sha(plain))
        self.assertIsNone(self.ap.commits_since(plain, self.start))
        self.assertIsNone(self.ap.commits_since(self.repo, 'deadbeef' * 5))
        self.assertIsNone(self.ap.diff_shortstat(self.repo, None))
        self.assertIsNone(self.ap.repo_root(os.path.join(plain, 'missing')))

    def test_git_timeout_is_tolerated(self):
        bindir = tempfile.mkdtemp()
        fake = os.path.join(bindir, 'git'); _w(fake, '#!/bin/sh\nsleep 5\n'); os.chmod(fake, 0o755)
        old = os.environ['PATH']; os.environ['PATH'] = bindir + os.pathsep + old
        try:
            t = time.time()
            self.assertIsNone(self.ap.git_out(['rev-parse', 'HEAD'], self.repo, timeout=0.3))
            self.assertLess(time.time() - t, 3)
        finally:
            os.environ['PATH'] = old


if __name__ == '__main__':
    unittest.main()
