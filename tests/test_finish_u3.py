"""fix-finish U3 (W139): when every unit is ticked, the review prompt reaches the lane session in the same cycle.

The cause: the prompt hook only knew `NIGHTLANE RESUME` / `NIGHTLANE SUMMARY`, so the `NIGHTLANE REVIEW` paste was
never acked — the spawn script re-pasted (refused: the session was busy with the review), marked the lane stalled
and the supervisor resumed it by command ~5 min later. The review prompt is now one of nightlane's own prompts."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, shutil, stat, subprocess, sys, tempfile, time, unittest  # noqa: E401

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import core, review  # noqa: E402
from _fsutil import _r, _w  # noqa: E402

CORE = os.path.join(ROOT, 'nightlane', 'core.py')

# a cmux that records every call; a paste of a nightlane prompt reaches the "session": the UserPromptSubmit hook runs
FAKE = '''#!/usr/bin/env python3
import json, os, subprocess, sys
d = os.environ["FAKE_DIR"]
with open(os.path.join(d, "calls"), "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1] == "paste" and sys.argv[-1].startswith("NIGHTLANE"):
    subprocess.run([sys.executable, os.environ["FAKE_CORE"], "hook-prompt"],
                   input=json.dumps({"prompt": sys.argv[-1]}), text=True, capture_output=True)
'''


def git(repo, *a):
    return subprocess.run(['git', '-C', repo, *a], capture_output=True, text=True, check=True).stdout.strip()


class ReviewPromptIsNightlanes(unittest.TestCase):
    def test_the_review_prefix_is_a_nightlane_prompt(self):
        self.assertEqual(core.REVIEW_PREFIX, review.PREFIX)
        self.assertEqual(core.prompt_kind('NIGHTLANE REVIEW round 1/2 — you are reviewing'), core.REVIEW_PREFIX)
        self.assertEqual(core.prompt_kind('\n\n<pasted_content id="x">\nNIGHTLANE REVIEW round 2/2'), core.REVIEW_PREFIX)
        self.assertIsNone(core.prompt_kind('please review NIGHTLANE REVIEW'))


class ReviewReachesTheSession(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='nl-finish-u3-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.exe = os.path.join(self.tmp, 'cmux')
        _w(self.exe, FAKE)
        os.chmod(self.exe, os.stat(self.exe).st_mode | stat.S_IEXEC)
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(self.repo)
        git(self.repo, 'init', '-q')
        for k, v in (('user.email', 't@example.invalid'), ('user.name', 'T'), ('commit.gpgsign', 'false')):
            git(self.repo, 'config', k, v)
        self.goal = os.path.join(self.repo, 'NIGHTLANE-x.md')
        _w(self.goal, '# goal\n\n- [ ] U1 a thing\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'goal')
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(('NIGHTLANE_', 'CMUX_', 'TMUX', 'HERDR_'))}
        for k in ('CLAUDE_CODE_RETRY_WATCHDOG',):
            self.env.pop(k, None)
        self.env.update(HOME=self.tmp, NIGHTLANE_STATE_DIR=self.tmp, NIGHTLANE_DASHBOARD_DIR=self.tmp,
                        NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_NO_CAFFEINATE='1',
                        NIGHTLANE_SUP_NO_DAEMON='1', NIGHTLANE_CMUX_SIDEBAR='0', CMUX_BUNDLED_CLI_PATH=self.exe,
                        CMUX_SURFACE_ID='S1', FAKE_DIR=self.tmp, FAKE_CORE=CORE,
                        NIGHTLANE_ACK_WAIT='1', NIGHTLANE_CLEAR_DELAY='0', NIGHTLANE_PASTE_DELAY='0',
                        NIGHTLANE_STALL_WAIT='0', NIGHTLANE_STALL_RETRIES='1', NIGHTLANE_DOWN_WAIT='0')

    def run_(self, *a, stdin=None, **extra):
        return subprocess.run([sys.executable, CORE, *a], env=dict(self.env, **extra), cwd=self.repo,
                              input=stdin, capture_output=True, text=True)

    def calls(self):
        p = os.path.join(self.tmp, 'calls')
        return [json.loads(x) for x in _r(p).splitlines()] if os.path.exists(p) else []

    def lane_log(self):
        p = os.path.join(self.tmp, 'S1.log')
        return _r(p) if os.path.exists(p) else ''

    def state(self):
        return json.loads(_r(os.path.join(self.tmp, 'S1.json')))

    def wait_for(self, cond, what):
        for _ in range(400):  # the spawn script runs on its own
            if cond():
                return
            time.sleep(0.05)
        self.fail(f'{what} never happened — lane log:\n{self.lane_log()}\ncalls: {self.calls()}')

    def test_review_prompt_is_acked_in_the_same_cycle(self):
        r = self.run_('start', self.goal, NIGHTLANE_DRY_SPAWN='1')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        _w(os.path.join(self.repo, 'NOTES.md'), 'a thing\n')
        git(self.repo, 'add', 'NOTES.md')
        git(self.repo, 'commit', '-qm', 'feat: U1 a thing')
        sha = git(self.repo, 'rev-parse', '--short', 'HEAD')
        _w(self.goal, f'# goal\n\n- [x] U1 a thing\n  - done: {sha}\n')  # the cycle ticked the last unit
        _w(self.goal[:-3] + '-PROGRESS.md', '### cycle 1 — U1\n- did U1\n**Next:** none\n')
        stop = json.dumps({'last_assistant_message': 'did U1\nNIGHTLANE: DONE', 'cwd': self.repo})
        r = self.run_('hook-stop', stdin=stop)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.wait_for(lambda: 'review round 1' in self.lane_log(), 'the review spawn')
        cycle = self.state()['cycle']
        self.wait_for(lambda: self.state().get('ack') == f'S1:{cycle}:running', 'the ack of the review prompt')
        time.sleep(2.5)  # past the ack wait: a script that saw no ack would paste again and mark the lane stalled
        pastes = [c for c in self.calls() if c[0] == 'paste']
        self.assertEqual(len(pastes), 1, pastes)
        self.assertTrue(pastes[0][-1].startswith(review.PREFIX), pastes[0][-1][:80])
        st = self.state()
        self.assertEqual(st['status'], 'running')
        self.assertTrue(st.get('review_pending'))
        self.assertNotIn('STALLED', self.lane_log())
        self.assertNotIn('GAVE UP', self.lane_log())

    def test_a_stalled_review_recovers_when_its_prompt_lands(self):
        r = self.run_('start', self.goal, NIGHTLANE_DRY_SPAWN='1')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        st = self.state()
        st['status'] = 'stalled'
        _w(os.path.join(self.tmp, 'S1.json'), json.dumps(st))
        r = self.run_('hook-prompt', stdin=json.dumps({'prompt': 'NIGHTLANE REVIEW round 1/2 — x'}))
        self.assertEqual(r.returncode, 0, r.stderr)
        st = self.state()
        self.assertEqual(st['status'], 'running')
        self.assertTrue(st.get('ack', '').startswith('S1:'))
        self.assertEqual(r.stdout.strip(), '')  # the reviewer gets no lane rules (it must not edit or commit)


if __name__ == '__main__':
    unittest.main()
