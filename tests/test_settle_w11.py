"""Wave 6 W11 (U2): `nightlane accept <goal> U3 --sha <sha>` and `nightlane reject <goal> U3 [--note]` settle a
claimed unit in one step, editing only that unit's lines."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, os, shutil, subprocess, sys, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import cli as apcli, goalfile, settle, verify  # noqa: E402

GOAL = """# goal

## Units

- [x] U1 First thing. done: {u1}
  - verify: `true`
- [x] U2 Second thing after:U1
  - verify: `true`
  - done: deadbee
- [x] U3 Third thing after:U2
  - verify: `true`
- [ ] U4 Fourth after:U3
  - verify: `true`
"""


def git(repo, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.com', GIT_COMMITTER_NAME='t',
               GIT_COMMITTER_EMAIL='t@example.com')
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True,
                          env=env).stdout.strip()


def read(path):
    with open(path) as f:
        return f.read()


def write(path, text):
    with open(path, 'w') as f:
        f.write(text)


class Settle(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(self.repo)
        git(self.repo, 'init', '-q')
        git(self.repo, 'config', 'commit.gpgsign', 'false')
        git(self.repo, 'config', 'core.hooksPath', os.devnull)
        self.goal = os.path.join(self.repo, 'GOAL.md')
        write(self.goal, GOAL.format(u1='0000000'))
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'add goal')
        write(os.path.join(self.repo, 'a.txt'), 'a\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'feat: U1 a')
        self.u1 = git(self.repo, 'rev-parse', 'HEAD')
        write(os.path.join(self.repo, 'b.txt'), 'b\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'feat: third thing, b')
        self.u3 = git(self.repo, 'rev-parse', 'HEAD')
        write(self.goal, GOAL.format(u1=self.u1[:7]))

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = apcli.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def status(self, uid):
        res = verify.audit(self.goal)
        return next(r['status'] for r in res['units'] if r['id'] == uid)

    def test_accept_real_sha_makes_it_verified(self):
        self.assertEqual(self.status('U3'), 'CLAIMED')
        before = read(self.goal)
        rc, out, err = self.run_cli('accept', self.goal, 'U3', '--sha', self.u3[:10])
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.status('U3'), 'VERIFIED')
        after = read(self.goal)
        self.assertIn(f'- [x] U3 Third thing after:U2 done: {self.u3[:7]}\n', after)
        # only U3's lines changed
        self.assertEqual([l for l in before.splitlines() if 'U3' not in l],
                         [l for l in after.splitlines() if 'U3' not in l])
        first = out.splitlines()[0]
        self.assertIn('U3 accepted', first)
        self.assertIn('VERIFIED', out)
        self.assertIn('nightlane verify', out)

    def test_accept_replaces_a_wrong_sha_in_the_body(self):
        rc, _, err = self.run_cli('accept', self.goal, 'U2', '--sha', self.u3)
        self.assertEqual(rc, 0, err)
        text = read(self.goal)
        self.assertNotIn('deadbee', text)
        self.assertIn(f'  - done: {self.u3[:7]}\n', text)
        self.assertEqual(self.status('U2'), 'VERIFIED')

    def test_accept_unknown_sha_is_refused_and_file_unchanged(self):
        before = read(self.goal)
        rc, out, err = self.run_cli('accept', self.goal, 'U3', '--sha', 'abcdef1234')
        self.assertEqual(rc, 1)
        self.assertEqual(read(self.goal), before)
        self.assertIn('abcdef1234', err)
        self.assertIn('not a commit', err)

    def test_accept_needs_sha(self):
        before = read(self.goal)
        rc, _, err = self.run_cli('accept', self.goal, 'U3')
        self.assertEqual(rc, 2)
        self.assertIn('--sha', err)
        self.assertEqual(read(self.goal), before)

    def test_unknown_unit_is_a_usage_error(self):
        before = read(self.goal)
        rc, _, err = self.run_cli('reject', self.goal, 'U9')
        self.assertEqual(rc, 2)
        self.assertIn('U9', err)
        self.assertIn('U1, U2, U3, U4', err)
        self.assertEqual(read(self.goal), before)

    def test_reject_unticks_drops_sha_and_notes_why(self):
        before = read(self.goal)
        g = goalfile.parse_goal(self.goal)
        self.assertNotIn('U2', g['ready'])
        rc, out, err = self.run_cli('reject', self.goal, 'U2')
        self.assertEqual(rc, 0, err)
        after = read(self.goal)
        self.assertIn('- [ ] U2 Second thing after:U1\n', after)
        self.assertNotIn('deadbee', after)
        self.assertRegex(after, r'\n  - rejected \d{4}-\d\d-\d\d: no commit proves it\n')
        g = goalfile.parse_goal(self.goal)
        self.assertIn('U2', g['ready'])
        today = after.split('rejected ')[1][:10]
        self.assertEqual(after, before.replace('- [x] U2 Second thing after:U1\n  - verify: `true`\n  - done: deadbee\n',
                                               '- [ ] U2 Second thing after:U1\n  - rejected ' + today +
                                               ': no commit proves it\n  - verify: `true`\n'))
        self.assertIn('U2 rejected', out.splitlines()[0])
        self.assertIn('nightlane run', out)

    def test_reject_with_note_and_sha_on_the_title_line(self):
        with redirect_stdout(io.StringIO()):
            rc = settle.reject(self.goal, 'U1', note='tests do not pass', today='2026-11-29')
        self.assertEqual(rc, 0)
        text = read(self.goal)
        self.assertIn('- [ ] U1 First thing.\n  - rejected 2026-11-29: tests do not pass\n  - verify: `true`\n', text)
        self.assertNotIn(self.u1[:7], text)

    def test_reject_last_line_without_newline(self):
        write(self.goal, '# g\n- [x] U1 a done: deadbee')
        with redirect_stdout(io.StringIO()):
            self.assertEqual(settle.reject(self.goal, 'U1', today='2026-11-29'), 0)
        self.assertEqual(read(self.goal), '# g\n- [ ] U1 a\n  - rejected 2026-11-29: no commit proves it')

    def test_reject_open_unit_is_refused(self):
        before = read(self.goal)
        rc, _, err = self.run_cli('reject', self.goal, 'U4')
        self.assertEqual(rc, 1)
        self.assertIn('not ticked', err)
        self.assertEqual(read(self.goal), before)

    def test_listed_in_help_all_and_docs(self):
        rc, out, _ = self.run_cli('help', 'all')
        self.assertIn('accept <goal.md> U<n> --sha SHA', out)
        self.assertIn('reject <goal.md> U<n> [--note TEXT]', out)
        self.assertIn('accept', apcli.PUBLIC)
        self.assertIn('reject', apcli.PUBLIC)
        docs = read(os.path.join(ROOT, 'docs', 'reference', 'cli.md'))
        self.assertIn('nightlane accept', docs)
        self.assertIn('nightlane reject', docs)
        rc, out, _ = self.run_cli('accept', '--help')
        self.assertEqual(rc, 0)
        self.assertIn('usage: nightlane accept', out)

    def test_crlf_and_other_lines_kept_byte_for_byte(self):
        write(self.goal, GOAL.format(u1=self.u1[:7]).replace('\n', '\r\n'))
        with open(self.goal, 'rb') as f:
            before = f.read()
        with redirect_stdout(io.StringIO()):
            self.assertEqual(settle.accept(self.goal, 'U3', self.u3), 0)
        with open(self.goal, 'rb') as f:
            after = f.read()
        old, new = b'- [x] U3 Third thing after:U2\r\n', f'- [x] U3 Third thing after:U2 done: {self.u3[:7]}\r\n'.encode()
        self.assertEqual(before.replace(old, new), after)


class DashboardSecondLine(unittest.TestCase):
    def test_claimed_item_shows_verify_then_reject(self):
        from nightlane import dashboard_page
        lane = {'surface': 'S', 'goal_name': 'G', 'goal': '/nowhere/g.md', 'status': 'finished', 'state': 'claimed',
                'units': {'total': 3, 'done': 3}, 'claimed': ['U3'], 'run_units': [], 'merged': None}
        html = dashboard_page.review_card(lane, 1)
        self.assertLess(html.index('nightlane verify /nowhere/g.md'), html.index('nightlane reject /nowhere/g.md U3'))
        self.assertEqual(html.count('class="copy"'), 2)
        html = dashboard_page.review_card(dict(lane, claimed=[]), 1)
        self.assertNotIn('nightlane reject', html)


if __name__ == '__main__':
    unittest.main()
