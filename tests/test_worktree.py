"""`nightlane run --worktree` — the lane works in its own git worktree on branch nightlane/<goal>; the
state, report, `verify` and `doctor` name the branch; the owner's checkout is never touched."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import core, doctor, headless, report, run, supervisor, verify, worktree  # noqa: E402

# One cycle per call: tick the first open unit of the goal in the cwd, commit it with `done: <sha>`-free text,
# then print a claude -p JSON result that ends the lane.
FAKE = r'''#!/usr/bin/env python3
import json, os, subprocess
g = "NIGHTLANE-demo.md"
open("work.txt", "a").write("x\n")
subprocess.run(["git", "add", "work.txt"], check=True)
subprocess.run(["git", "commit", "-qm", "feat: U1"], check=True)
sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
t = open(g).read().replace("- [ ] U1 a", "- [x] U1 a done: " + sha, 1)
open(g, "w").write(t)
open("NIGHTLANE-demo-PROGRESS.md", "a").write("### c1\nResult: U1\n**Next:** -\n")
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "session_id": "s1",
                  "result": "did U1\nNIGHTLANE: DONE", "usage": {"input_tokens": 1, "output_tokens": 1}}))
'''
TERM_VARS = ('CMUX_SURFACE_ID', 'CMUX_WORKSPACE_ID', 'TMUX', 'TMUX_PANE', 'HERDR_PANE_ID', 'HERDR_ENV',
             'NIGHTLANE_LANE', 'NIGHTLANE_BACKEND', 'NIGHTLANE_AGENT_CMD')


def git(repo, *a):
    return subprocess.run(['git', '-C', repo, *a], capture_output=True, text=True, check=True).stdout.strip()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)


def read(path):
    with open(path) as f:
        return f.read()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state'); os.makedirs(self.state)
        self.home = os.path.join(self.tmp, 'home'); os.makedirs(self.home)
        self.repo = os.path.join(self.tmp, 'repo'); os.makedirs(self.repo)
        envp = mock.patch.dict(os.environ, HOME=self.home, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_NO_NOTIFY='1',
                               NIGHTLANE_DRY_SPAWN='1', NIGHTLANE_SUP_NO_DAEMON='1', NIGHTLANE_CONFIG=os.devnull,
                               NIGHTLANE_HEADLESS_RETRY_WAIT='0', GIT_AUTHOR_NAME='T', GIT_COMMITTER_NAME='T',
                               GIT_AUTHOR_EMAIL='t@example.invalid', GIT_COMMITTER_EMAIL='t@example.invalid')
        envp.start(); self.addCleanup(envp.stop)
        for k in TERM_VARS:
            os.environ.pop(k, None)
        sup = os.path.join(self.state, 'supervisor')
        for p in (mock.patch.object(core, 'STATE_DIR', self.state), mock.patch.object(supervisor, 'SUP_DIR', sup),
                  mock.patch.object(supervisor, 'QUEUE', os.path.join(sup, 'queue.json')),
                  mock.patch.object(headless, 'POLL', 0.2), mock.patch.object(headless, 'PAUSE_POLL', 0.2)):
            p.start(); self.addCleanup(p.stop)
        git(self.repo, 'init', '-q', '-b', 'main')
        git(self.repo, 'config', 'commit.gpgsign', 'false')
        write(os.path.join(self.repo, 'README'), 'x\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'first')
        self.goal = os.path.join(self.repo, 'NIGHTLANE-demo.md')
        write(self.goal, '# goal\n- [ ] U1 a\n- [ ] U2 b\n')
        write(os.path.join(self.repo, 'NIGHTLANE-demo-PROGRESS.md'), '# progress\n')
        self.wt = os.path.join(self.state, 'worktrees', 'repo-demo')

    def run_cli(self, *args):
        out = io.StringIO()
        rc = run.cli(list(args), out=out)
        return rc, out.getvalue()


class Ensure(Base):
    def test_names(self):
        self.assertEqual(worktree.branch_for('/x/NIGHTLANE-v3.md'), 'nightlane/v3')
        self.assertEqual(worktree.branch_for('/x/My Goal!.md'), 'nightlane/my-goal')
        self.assertEqual(worktree.branch_for('/x/nightlane.md'), 'nightlane/nightlane')
        self.assertEqual(worktree.default_path(self.repo, self.goal), self.wt)

    def test_creates_branch_and_copies_the_uncommitted_goal_progress_and_settings(self):
        write(os.path.join(self.repo, '.claude', 'settings.json'), '{"hooks": {}}')
        head = git(self.repo, 'rev-parse', 'HEAD')
        r = worktree.ensure(self.goal, self.repo)
        self.assertNotIn('error', r, r)
        self.assertEqual((r['action'], r['branch'], r['path']), ('create', 'nightlane/demo', self.wt))
        self.assertEqual(r['goal'], os.path.join(self.wt, 'NIGHTLANE-demo.md'))
        self.assertEqual(sorted(r['copied']), ['.claude/settings.json', 'NIGHTLANE-demo-PROGRESS.md',
                                               'NIGHTLANE-demo.md'])
        self.assertEqual(git(self.wt, 'rev-parse', '--abbrev-ref', 'HEAD'), 'nightlane/demo')
        self.assertEqual(git(self.wt, 'rev-parse', 'HEAD'), head)
        self.assertEqual(git(self.repo, 'rev-parse', '--abbrev-ref', 'HEAD'), 'main')  # your checkout: untouched
        self.assertEqual(worktree.info(self.wt), {'branch': 'nightlane/demo', 'worktree': True})
        self.assertEqual(worktree.info(self.repo), {'branch': 'main', 'worktree': False})
        self.assertEqual([w['branch'] for w in worktree.lane_worktrees(self.repo)], ['nightlane/demo'])

    def test_reuse_is_idempotent_and_keeps_the_lane_copy(self):
        worktree.ensure(self.goal, self.repo)
        write(os.path.join(self.wt, 'NIGHTLANE-demo.md'), 'lane edits\n')
        r = worktree.ensure(self.goal, self.repo)
        self.assertEqual((r['action'], r['copied']), ('reuse', []))
        self.assertEqual(read(os.path.join(self.wt, 'NIGHTLANE-demo.md')), 'lane edits\n')
        # from inside the worktree it finds itself too
        self.assertEqual(worktree.ensure(self.goal, self.wt)['action'], 'reuse')

    def test_existing_branch_without_a_worktree_is_checked_out(self):
        git(self.repo, 'branch', 'nightlane/demo')
        r = worktree.ensure(self.goal, self.repo)
        self.assertEqual(r['action'], 'checkout', r)
        self.assertEqual(git(self.wt, 'rev-parse', '--abbrev-ref', 'HEAD'), 'nightlane/demo')

    def test_committed_goal_is_not_copied_and_custom_branch_and_dir(self):
        git(self.repo, 'add', '-A'); git(self.repo, 'commit', '-qm', 'goal')
        d = os.path.join(self.tmp, 'elsewhere')
        r = worktree.ensure(self.goal, self.repo, branch='lane/x', path=d)
        self.assertEqual((r['branch'], r['path'], r['copied']), ('lane/x', d, []))
        self.assertTrue(os.path.exists(os.path.join(d, 'NIGHTLANE-demo.md')))

    def test_a_new_branch_gets_the_goal_you_ran_over_a_different_committed_copy(self):
        """On a new branch the goal and progress you ran replace a differing committed copy in the worktree (the
        committed one stays in your branch); a kept branch checked out again keeps its own. docs/reference/safety.md
        and the CHANGELOG say so."""
        git(self.repo, 'add', '-A'); git(self.repo, 'commit', '-qm', 'goal')
        committed = read(self.goal)
        write(self.goal, '# goal\n- [ ] U1 a, edited\n- [ ] U2 b\n')  # an uncommitted edit of a committed goal
        write(os.path.join(self.repo, 'NIGHTLANE-demo-PROGRESS.md'), '# progress\nedited\n')
        r = worktree.ensure(self.goal, self.repo)
        self.assertEqual(r['action'], 'create', r)
        self.assertEqual(sorted(r['copied']), ['NIGHTLANE-demo-PROGRESS.md', 'NIGHTLANE-demo.md'])
        self.assertEqual(read(r['goal']), read(self.goal))
        self.assertEqual(read(os.path.join(self.wt, 'NIGHTLANE-demo-PROGRESS.md')), '# progress\nedited\n')
        self.assertEqual(git(self.repo, 'show', 'HEAD:NIGHTLANE-demo.md') + '\n', committed)  # not changed
        self.assertEqual(git(self.wt, 'show', 'HEAD:NIGHTLANE-demo.md') + '\n', committed)
        # a kept branch checked out again keeps the copy committed on it
        git(self.repo, 'worktree', 'remove', '--force', self.wt)
        r = worktree.ensure(self.goal, self.repo)
        self.assertEqual((r['action'], r['copied']), ('checkout', []))
        self.assertEqual(read(r['goal']), committed)
        for doc, marker, wants in (
                ('docs/reference/safety.md', '- **Goal file:**',
                 ('On a new branch', 'differs from the one committed in your `HEAD`', 'the committed copy stays',
                  'A reused worktree, or a kept branch checked out again, keeps its own copy')),
                ('CHANGELOG.md', 'works the goal you ran, not a different copy committed',
                 ('replace a copy that differs', 'The committed copy in your branch is not changed',
                  'a kept branch checked out again keep their own copy'))):
            para = next(p for p in read(os.path.join(ROOT, doc)).split('\n') if marker in p)
            for want in wants:
                self.assertIn(want, para, doc)

    def test_goal_outside_the_repo_is_used_where_it_is(self):
        g = os.path.join(self.tmp, 'NIGHTLANE-out.md'); write(g, '- [ ] U1\n')
        r = worktree.ensure(g, self.repo)
        self.assertIsNone(r['goal'])
        self.assertEqual(r['copied'], [])

    def test_errors(self):
        plain = os.path.join(self.tmp, 'plain'); os.makedirs(plain)
        self.assertIn('not one', worktree.ensure(self.goal, plain)['error'])
        empty = os.path.join(self.tmp, 'empty'); os.makedirs(empty); git(empty, 'init', '-q')
        self.assertIn('at least one commit', worktree.ensure(self.goal, empty)['error'])
        self.assertIn('main checkout', worktree.ensure(self.goal, self.repo, branch='main')['error'])
        self.assertIn('valid branch', worktree.ensure(self.goal, self.repo, branch='bad..name')['error'])
        write(os.path.join(self.wt, 'junk'), 'x')
        self.assertIn('exists', worktree.ensure(self.goal, self.repo)['error'])


class Run(Base):
    def test_dry_run_plans_without_creating(self):
        rc, out = self.run_cli(self.goal, '--worktree', '--backend', 'headless', '--permission-mode', 'acceptEdits',
                               '--cwd', self.repo, '--dry-run', '--verbose')
        self.assertEqual(rc, 0, out)
        self.assertIn(f'worktree: {self.wt} on branch nightlane/demo (would be creating)', out)
        self.assertIn(f'--cwd {self.wt}', out)
        self.assertIn(os.path.join(self.wt, 'NIGHTLANE-demo.md'), out)
        self.assertFalse(os.path.exists(self.wt))

    def test_tab_command_cds_into_the_worktree(self):
        rc, out = self.run_cli(self.goal, '--worktree', '--backend', 'tmux', '--permission-mode', 'acceptEdits',
                               '--cwd', self.repo, '--dry-run', '--verbose')
        self.assertEqual(rc, 0, out)
        self.assertIn(f'cd {self.wt} &&', out)

    def test_flags_need_worktree_and_errors_exit_2(self):
        self.assertEqual(self.run_cli(self.goal, '--branch', 'x', '--dry-run', '--verbose')[0], 2)
        self.assertEqual(self.run_cli(self.goal, '--worktree-dir', 'x', '--dry-run', '--verbose')[0], 2)
        plain = os.path.join(self.tmp, 'plain'); os.makedirs(plain)
        rc, out = self.run_cli(self.goal, '--worktree', '--cwd', plain, '--backend', 'headless', '--dry-run', '--verbose')
        self.assertEqual(rc, 2)
        self.assertIn('needs a git repo', out)

    def test_headless_lane_commits_on_the_lane_branch_and_report_verify_doctor_name_it(self):
        agent = os.path.join(self.tmp, 'fake-claude'); write(agent, FAKE)
        main_head = git(self.repo, 'rev-parse', 'HEAD')
        rc, out = self.run_cli(self.goal, '--worktree', '--backend', 'headless', '--foreground', '--for', '1h',
                               '--permission-mode', 'acceptEdits', '--cwd', self.repo,
                               '--agent-cmd', f'{sys.executable} {agent}')
        self.assertEqual(rc, 0, out)
        wgoal = os.path.join(self.wt, 'NIGHTLANE-demo.md')
        # the owner's checkout: same HEAD, goal still unticked, no work file
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), main_head)
        self.assertEqual(git(self.repo, 'rev-parse', '--abbrev-ref', 'HEAD'), 'main')
        self.assertIn('- [ ] U1 a', read(self.goal))
        self.assertFalse(os.path.exists(os.path.join(self.repo, 'work.txt')))
        # the lane branch has the commit
        self.assertEqual(git(self.repo, 'log', '-1', '--format=%s', 'nightlane/demo'), 'feat: U1')
        st = core.load(headless.lane_id(wgoal))
        self.assertEqual((st['branch'], st['worktree'], st['repo'], st['cwd']),
                         ('nightlane/demo', self.wt, self.wt, self.wt))
        text = report.render([report.lane_report(headless.lane_id(wgoal), st)], lang='en')
        self.assertIn(f'⎇ branch nightlane/demo · worktree {self.wt}', text)
        res = verify.audit(wgoal)
        self.assertEqual((res['branch'], res['worktree'], res['summary']['verified']), ('nightlane/demo', True, 1))
        self.assertIn('branch: nightlane/demo (a git worktree)', verify.render(res))
        c = doctor.c_worktrees(self.repo)
        c = c if isinstance(c, list) else [c]
        self.assertEqual(c[0]['status'], doctor.OK)
        self.assertIn(f'nightlane/demo at {self.wt}', c[0]['detail'])

    def test_record_branch_on_a_plain_checkout_has_no_worktree(self):
        st = {'repo': self.repo}
        core.record_branch(st)
        self.assertEqual(st, {'repo': self.repo, 'branch': 'main'})
        text = report.render([report.lane_report('x', dict(st, status='finished', goal=self.goal))], lang='en')
        self.assertNotIn('⎇', text)


class Doctor(Base):
    def test_no_worktrees_and_a_live_lane_whose_worktree_is_gone(self):
        self.assertEqual(doctor.c_worktrees(self.repo)['detail'], 'no lane worktrees')
        gone = os.path.join(self.tmp, 'gone')
        core.save({'status': 'running', 'goal': self.goal, 'deadline': (core.now() + core.dt.timedelta(hours=1)).isoformat(), 'worktree': gone},
                  'hl-x')
        c = doctor.c_worktrees(self.repo)
        self.assertEqual(c[0]['status'], doctor.FAIL)
        self.assertIn('hl-x', c[0]['detail'])


if __name__ == '__main__':
    unittest.main()
