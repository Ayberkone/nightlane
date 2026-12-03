"""W88: the hand-off for a finished lane offers a squash with a clean, repo-style message (no `U<n>` labels).

Lane commit subjects are unit labels (`feat: U1 return str(value)…`); upstream wants one commit with a plain
message. The block shows `git merge --squash <branch>` and a `git commit -F-` here-doc whose subject has no
`feat: U1` prefix and whose body lists the changes, oldest first, without the bookkeeping commits."""
import os, subprocess, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _fsutil import _w  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from nightlane import handoff, land  # noqa: E402

GOAL = ('# Fix naturaltime overflow on infinite floats\n\n## Units\n\n- [x] U1 first done: {a}\n'
        '- [x] U2 second done: {b}\n')


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True).stdout.strip()


class SquashOffer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.repo = os.path.join(self.tmp, 'repo'); os.makedirs(self.repo)
        git(self.repo, 'init', '-q', '-b', 'nightlane/524-naturaltime')
        git(self.repo, 'config', 'user.email', 't@t'); git(self.repo, 'config', 'user.name', 't')
        git(self.repo, 'commit', '-q', '--allow-empty', '-m', 'base')
        start = git(self.repo, 'rev-parse', 'HEAD')
        shas = []
        for msg in ('feat: U1 return str(value) for inf and nan in naturaltime', 'progress: cycle 1, U1 done',
                    'feat: U2 W69b: precisedelta handles inf too', 'goal: demo'):
            git(self.repo, 'commit', '-q', '--allow-empty', '-m', msg); shas.append(git(self.repo, 'rev-parse', 'HEAD'))
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-demo.md'); _w(self.goal, GOAL.format(a=shas[0][:7], b=shas[2][:7]))
        self.progress = os.path.join(self.tmp, 'NIGHTLANE-demo-PROGRESS.md'); _w(self.progress, '# progress\n')
        self.st = {'status': 'finished', 'goal': self.goal, 'progress': self.progress,
                   'finished_at': '2026-12-01T09:00:00', 'finished_reason': 'model reported DONE', 'cycle': 2,
                   'repo': self.repo, 'start_sha': start, 'start_units': 0,
                   'branch': 'nightlane/524-naturaltime', 'worktree': self.repo}

    def test_block_offers_a_squash_with_a_clean_message(self):
        text = handoff.block('LANE', self.st)
        self.assertIn('git merge --squash nightlane/524-naturaltime', text)
        self.assertIn("git commit -F- <<'EOF'", text)
        msg = text.split("git commit -F- <<'EOF'\n", 1)[1].split('\nEOF\n', 1)[0]
        lines = msg.splitlines()  # not indented: a copied here-doc keeps every leading space
        self.assertEqual(lines[0], 'Fix naturaltime overflow on infinite floats')
        self.assertEqual(lines[1], '')
        self.assertEqual(lines[2:], ['- Return str(value) for inf and nan in naturaltime',
                                     '- Precisedelta handles inf too'])
        self.assertNotRegex(msg, r'\bU\d|feat:|progress:|goal:|W69')

    def test_squash_message_subject_from_one_unit_when_the_goal_title_is_cut(self):
        subject, body = land.squash_message(['feat: U1 keep plan files out of git'],
                                            'Fix these rough edges seen on real use (one unit each, tests…')
        self.assertEqual(subject, 'Keep plan files out of git')
        self.assertEqual(body, [])
        subject, body = land.squash_message(['feat: U1 a', 'fix(x): U2b b thing', 'progress: cycle 3'],
                                            'Fix these rough edges seen on real use (one unit each, tests…')
        self.assertEqual(subject, 'Fix these rough edges seen on real use')
        self.assertEqual(body, ['A', 'B thing'])

    def test_plan_files_in_the_branch_are_left_out_of_the_squash(self):
        self.assertNotIn('git reset', handoff.block('LANE', self.st))
        d = os.path.join(self.repo, '.claude', 'plans', 'active'); os.makedirs(d)
        _w(os.path.join(d, 'NIGHTLANE-demo.md'), 'goal\n')
        git(self.repo, 'add', '-A'); git(self.repo, 'commit', '-q', '-m', 'feat: U3 third')
        text = handoff.block('LANE', self.st)
        self.assertIn("git merge --squash nightlane/524-naturaltime\n"
                      "git reset -q -- ':(glob).claude/plans/active/NIGHTLANE-*.md'\ngit commit -F-", text)
        # the line works: after a real squash the plan file is not staged
        git(self.repo, 'checkout', '-q', '-b', 'base', self.st['start_sha'])
        git(self.repo, 'merge', '--squash', 'nightlane/524-naturaltime')
        git(self.repo, 'reset', '-q', '--', handoff.PLAN_GLOB)
        self.assertEqual(git(self.repo, 'diff', '--cached', '--name-only'), '')

    def test_no_offer_without_unit_commits(self):
        git(self.repo, 'reset', '-q', '--hard', self.st['start_sha'])
        self.assertNotIn('--squash', handoff.block('LANE', self.st))


if __name__ == '__main__':
    unittest.main()
