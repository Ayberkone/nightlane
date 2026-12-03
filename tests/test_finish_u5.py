"""fix-finish U5: the never-push guard denies only a real `git push` invocation — never the words inside a commit
message, -m/-F text or a heredoc body (since U1 a false deny counts in push_blocked and can mark a lane
'blocked: needs --allow-push')."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import json, os, shutil, subprocess, sys, tempfile, unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, ROOT)
from nightlane import guard  # noqa: E402

CORE = os.path.join(ROOT, 'nightlane', 'core.py')
P = 'git ' + 'push'  # spelt in two parts so this file is easy to grep for real invocations

WORDS_ONLY = (
    f'git commit -m "U5: the guard; never {P} from a lane"',
    f"git commit -m 'fix && {P} later'",
    f'git commit -m "a | {P}" -m "second (paragraph) & {P}"',
    f"git commit -F msg.txt  # message says {P}",
    f"git commit -m \"$(cat <<'EOF'\nfeat: U5 guard\n\nno {P}; ever (really)\nEOF\n)\"",
    f"cat > notes.md <<'EOF'\n- Ask: {P} is the owner's call\n- don't {P} (it's denied)\nEOF\ngit status",
    f"cat <<EOF > notes.md\n{P} origin main\nEOF",
    f"cat <<-EOF | wc -l\n\t{P}\n\tEOF",
    f'echo "note: {P} && more"',
    f"python3 - <<'PY'\nprint('{P}')\nos.system(\"x; {P}\")\nPY",
    f'gh pr view "x" --json body | grep -c "{P}"',
)

REAL = (
    P,
    f'git commit -m "msg with {P} words" && {P}',
    f"cat <<'EOF' > f\n{P} in the body\nEOF\n{P} origin main",
    f'echo "$({P})"',
    f'echo "`{P}`"',
    f'echo $(cd x && {P} origin)',
    f"cat <<EOF\n$({P})\nEOF",
    f"git commit -m \"$(cat <<'EOF'\nmsg\nEOF\n)\" && {P} -u origin HEAD",
    f'git commit -m "unterminated && {P}',  # does not parse: the loose regex errs on the side of blocking
    f"bash -c '{P} origin main'",
    f'(cd repo; {P})',
)


class Pushes(unittest.TestCase):
    def test_words_in_messages_and_heredocs_pass(self):
        for cmd in WORDS_ONLY:
            self.assertFalse(guard.pushes(cmd), cmd)

    def test_real_pushes_still_denied(self):
        for cmd in REAL:
            self.assertTrue(guard.pushes(cmd), cmd)


class Hook(unittest.TestCase):
    """End to end through `hook-bash`: a message with the words is allowed and not counted in push_blocked."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = dict(os.environ, NIGHTLANE_STATE_DIR=self.tmp, CMUX_SURFACE_ID='SURF-U5', NIGHTLANE_DRY_SPAWN='1',
                        NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_CONFIG=os.devnull)
        for k in ('NIGHTLANE_LANE', 'TMUX', 'TMUX_PANE', 'HERDR_PANE_ID', 'HERDR_ENV', 'NIGHTLANE_BACKEND',
                  'NIGHTLANE_RUN', 'NIGHTLANE_PERMISSION_MODE'):
            self.env.pop(k, None)
        goal = os.path.join(self.tmp, 'NIGHTLANE-u5.md')
        with open(goal, 'w') as f:
            f.write('# goal\n\n- [ ] U1 x\n')
        r = subprocess.run([sys.executable, CORE, 'start', goal, '--for', '1h'], capture_output=True, text=True,
                           env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)

    def bash(self, command):
        r = subprocess.run([sys.executable, CORE, 'hook-bash'], capture_output=True, text=True, env=self.env,
                           input=json.dumps({'tool_name': 'Bash', 'tool_input': {'command': command}}))
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def blocked(self):
        with open(os.path.join(self.tmp, 'SURF-U5.json')) as f:
            return json.load(f).get('push_blocked') or 0

    def test_message_allowed_and_not_counted(self):
        self.assertEqual(self.bash(WORDS_ONLY[0]), '')
        self.assertEqual(self.bash(WORDS_ONLY[4]), '')
        self.assertEqual(self.blocked(), 0)

    def test_real_push_denied_and_counted(self):
        self.assertIn('"deny"', self.bash(REAL[1]))
        self.assertEqual(self.blocked(), 1)


if __name__ == '__main__':
    unittest.main()
