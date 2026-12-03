"""wave6-decide U5: `nightlane "<task>" --pr`. Chosen at the start; nightlane itself pushes the branch and runs
`gh pr create --draft` with the --pr-body when the lane ends ready to merge or partial; the agent's own `git push`
stays denied; no gh / gh not logged in stops the preflight with a fix line. A fake `gh` on PATH, temp repos with a
bare remote, temp state dirs only."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import glob, io, json, os, shutil, stat, subprocess, sys, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import core, draftpr, headless, oneshot, preflight, run  # noqa: E402

FAKE_GH = """#!/bin/sh
echo "$@" >> "$FAKE_GH_LOG"
if [ "$1" = auth ]; then exit "${FAKE_GH_AUTH:-0}"; fi
if [ "$1 $2" = "pr create" ]; then
  if [ -n "$FAKE_GH_FAIL" ]; then echo "GraphQL: something went wrong" >&2; exit 1; fi
  while [ $# -gt 0 ]; do
    if [ "$1" = --body-file ]; then cp "$2" "$FAKE_GH_LOG.body"; fi
    shift
  done
  echo "https://github.com/acme/shop/pull/7"
  exit 0
fi
exit 0
"""

GOAL = """# Goal: a checkout

Verify-all: `python3 -c pass`

## Units

- [ ] U4 Add the cart page.
- [ ] U5 Add the order list.
"""


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, '-c', 'user.name=t', '-c', 'user.email=t@t', *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def write(path, text):
    with open(path, 'w') as f:
        f.write(text)
    return path


def fake_bin(tmp):
    """A folder with a fake `gh`; returns (bin dir, log path)."""
    b = os.path.join(tmp, 'bin')
    os.makedirs(b, exist_ok=True)
    gh = write(os.path.join(b, 'gh'), FAKE_GH)
    os.chmod(gh, os.stat(gh).st_mode | stat.S_IEXEC)
    return b, os.path.join(tmp, 'gh.log')


def repo_with_remote(tmp, branch='work'):
    repo, bare = os.path.join(tmp, 'repo'), os.path.join(tmp, 'remote.git')
    os.makedirs(repo)
    subprocess.run(['git', 'init', '-q', '--bare', bare], check=True)
    write(os.path.join(repo, 'app.py'), 'x = 1\n')
    git(repo, 'init', '-q', '-b', branch)
    git(repo, 'add', '-A')
    git(repo, 'commit', '-qm', 'init')
    git(repo, 'remote', 'add', 'origin', bare)
    return repo, bare


class Env(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin, self.log = fake_bin(self.tmp)
        env = {'PATH': self.bin + os.pathsep + os.environ.get('PATH', ''), 'FAKE_GH_LOG': self.log}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)

    def gh_calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return [line.strip() for line in f if line.strip()]

    def which(self, name):
        return shutil.which(name, path=os.environ['PATH'])


class TheFlag(unittest.TestCase):
    def test_parse_and_run_argv_carry_pr(self):
        task = oneshot.parse(['add a cart', '--pr'])
        self.assertTrue(task.pr)
        self.assertIn('--pr', oneshot.run_argv(task, 'g.md', 'nightlane/cart', '/r', 'headless'))
        self.assertTrue(oneshot.parse(['--pr', 'add a cart']).pr)  # a flag of the task form may come first
        self.assertTrue(oneshot.is_task(['--pr', 'add a cart']))
        plain = oneshot.parse(['add a cart'])
        self.assertFalse(plain.pr)
        self.assertNotIn('--pr', oneshot.run_argv(plain, 'g.md', 'b', '/r', 'headless'))

    def test_summary_says_who_pushes(self):
        g = {'units': []}
        lines = oneshot.summary(oneshot.parse(['add a cart', '--pr']), g, 'make test', 'nightlane/cart', 'headless', 'x')
        self.assertTrue(any('a draft PR' in x and 'the agent never pushes' in x for x in lines), lines)
        lines = oneshot.summary(oneshot.parse(['add a cart']), g, 'make test', 'nightlane/cart', 'headless', 'x')
        self.assertTrue(any('never pushes' in x for x in lines), lines)

    def test_run_passes_pr_to_start_and_headless(self):
        from types import SimpleNamespace
        a = SimpleNamespace(for_='6h', until=None, max_cycles=25, max_agents=3, pr=True)
        self.assertIn('--pr', run.lane_args(a))  # `run` hands it to `start` (tab lanes) and `headless`
        self.assertNotIn('--pr', run.lane_args(SimpleNamespace(for_='6h', until=None, max_cycles=25, max_agents=3)))
        self.assertTrue(core.start_parser().parse_args(['g.md', '--pr']).pr)
        err = io.StringIO()
        with redirect_stdout(err), self.assertRaises(SystemExit):
            run.cli(['--help'])
        self.assertIn('--pr', err.getvalue())

    def test_respawn_keeps_pr(self):
        self.assertIn('--pr', headless.respawn_argv({'goal': 'g.md', 'pr': True}))
        self.assertNotIn('--pr', headless.respawn_argv({'goal': 'g.md'}))


class Preflight(Env):
    def setUp(self):
        super().setUp()
        self.repo, _ = repo_with_remote(self.tmp)

    def test_no_gh(self):
        stop = draftpr.gh_check(self.repo, which=lambda n: None)
        self.assertIn('gh (the GitHub CLI) is not installed — fix:', stop)
        self.assertIn('https://cli.github.com', stop)

    def test_not_logged_in(self):
        with mock.patch.dict(os.environ, {'FAKE_GH_AUTH': '1'}):
            stop = draftpr.gh_check(self.repo, which=self.which)
        self.assertEqual(stop, 'gh is not logged in — fix: run `gh auth login`, then run this again (or leave out --pr)')
        self.assertEqual(self.gh_calls(), ['auth status'])

    def test_no_remote(self):
        git(self.repo, 'remote', 'remove', 'origin')
        self.assertIn('no remote to push the branch to', draftpr.gh_check(self.repo, which=self.which))

    def test_ready(self):
        self.assertIsNone(draftpr.gh_check(self.repo, which=self.which))

    def test_preflight_stops_only_with_pr(self):
        fake_claude = write(os.path.join(self.bin, 'claude'), '#!/bin/sh\nexit 0\n')
        os.chmod(fake_claude, 0o755)
        env = {'HOME': self.tmp, 'ANTHROPIC_API_KEY': 'x', 'PATH': os.environ['PATH']}
        with mock.patch.dict(os.environ, {'FAKE_GH_AUTH': '1', 'NIGHTLANE_AGENT_CMD': 'claude'}):
            res = preflight.check(self.repo, env=env, which=self.which, dry_run=True, backend='headless', pr=True)
            self.assertEqual(res.stop, 'gh is not logged in — fix: run `gh auth login`, then run this again '
                                       '(or leave out --pr)')
            res = preflight.check(self.repo, env=env, which=self.which, dry_run=True, backend='headless')
            self.assertTrue(res.ok, res.stop)

    def test_oneshot_stops_before_planning(self):
        res = preflight.Result()
        res.stop = 'gh is not logged in — fix: run `gh auth login`, then run this again (or leave out --pr)'
        err = io.StringIO()
        with mock.patch.object(preflight, 'check', return_value=res) as chk, \
                mock.patch('nightlane.plan.cli') as plan_cli, mock.patch.object(run, 'pick_backend',
                                                                               return_value='headless'), \
                redirect_stderr(err), redirect_stdout(io.StringIO()):
            rc = oneshot.cli(['add a cart', '--pr', '--yes'])
        self.assertEqual(rc, 1)
        self.assertTrue(chk.call_args.kwargs.get('pr'))
        plan_cli.assert_not_called()
        self.assertIn('nightlane: not started: gh is not logged in — fix: run `gh auth login`', err.getvalue())


class AgentPushStaysBlocked(unittest.TestCase):
    def test_a_pr_lane_still_denies_the_agents_push(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        st = {'status': 'running', 'goal': 'g.md', 'pr': True, 'cycle': 1}
        out = io.StringIO()
        with mock.patch.object(core, 'STATE_DIR', tmp), mock.patch.object(core, 'surface', return_value='s1'), \
                mock.patch.object(core, 'load', return_value=st), mock.patch.object(core, 'event'), \
                mock.patch.object(core, 'log'), redirect_stdout(out):
            core.hook_bash({'tool_name': 'Bash', 'tool_input': {'command': 'git push -u origin HEAD'}})
        self.assertEqual(json.loads(out.getvalue())['hookSpecificOutput']['permissionDecision'], 'deny')


class OpenPr(Env):
    """draftpr.open_pr on a finished lane: ready → push + gh pr create --draft with the PR body; needs you → none."""

    def setUp(self):
        super().setUp()
        self.repo, self.bare = repo_with_remote(self.tmp, 'nightlane/checkout')
        self.start = git(self.repo, 'rev-parse', 'HEAD')
        write(os.path.join(self.repo, 'cart.py'), 'cart = []\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'feat: U4 cart')
        self.u4 = git(self.repo, 'rev-parse', '--short=7', 'HEAD')
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.state)
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-checkout.md')
        self.progress = write(os.path.join(self.tmp, 'NIGHTLANE-checkout-PROGRESS.md'), '# progress\n')
        self.st = {'status': 'finished', 'finished_reason': 'model reported DONE', 'goal': self.goal,
                   'progress': self.progress, 'cycle': 1, 'started': '2026-11-30T01:00:00', 'pr': True,
                   'repo': self.repo, 'start_sha': self.start, 'branch': 'nightlane/checkout', 'start_units': 0}
        self.said = []

    def goal_text(self, u5='x'):
        sha = f' done: {self.u4}'
        write(self.goal, GOAL.replace('- [ ] U4 Add the cart page.', f'- [x] U4 Add the cart page.{sha}')
              .replace('- [ ] U5 Add the order list.', f'- [{u5}] U5 Add the order list.' + (sha if u5 == 'x' else '')))

    def open(self):
        return draftpr.open_pr(self.st, 'lane-1', self.state, event=self.said.append)

    def test_ready_pushes_and_opens_a_draft(self):
        self.goal_text()
        self.assertEqual(self.open(), 'draft PR: https://github.com/acme/shop/pull/7')
        self.assertEqual(self.st['pr_url'], 'https://github.com/acme/shop/pull/7')
        self.assertEqual(git(self.bare, 'rev-parse', 'nightlane/checkout'), git(self.repo, 'rev-parse', 'HEAD'))
        create = [c for c in self.gh_calls() if c.startswith('pr create')]
        self.assertEqual(len(create), 1)
        self.assertIn('--draft --head nightlane/checkout --title a checkout --body-file', create[0])
        with open(self.log + '.body') as f:
            body = f.read()
        self.assertIn('**Result: ready to merge**', body)
        self.assertEqual(self.said, ['opened https://github.com/acme/shop/pull/7'])
        self.assertEqual(self.open(), 'draft PR: https://github.com/acme/shop/pull/7')  # once only
        self.assertEqual(len([c for c in self.gh_calls() if c.startswith('pr create')]), 1)

    def test_partial_opens_too(self):
        self.goal_text(u5=' ')
        self.st['finished_reason'] = 'no progress in 3 cycles'
        self.assertEqual(self.open(), 'draft PR: https://github.com/acme/shop/pull/7')
        with open(self.log + '.body') as f:
            self.assertIn('**Result: partial: 1 of 2 units**', f.read())

    def test_base_on_the_remote_is_used(self):
        self.goal_text()
        git(self.repo, 'push', '-q', 'origin', f'{self.start}:refs/heads/main')
        git(self.repo, 'fetch', '-q', 'origin')
        self.st['base'] = 'main'
        self.open()
        self.assertTrue(any(c.startswith('pr create') and c.endswith('--base main') for c in self.gh_calls()))

    def test_needs_you_opens_nothing(self):
        write(self.goal, GOAL.replace('- [ ] U5 Add the order list.',
                                      '- [ ] U5 Add the order list.\n  - BLOCKED(owner): which currency? — since 2026-11-30'))
        self.st['finished_reason'] = 'needs you: U5: which currency?'
        self.assertEqual(self.open(), 'draft PR: not opened, the lane needs you first')
        self.assertEqual(self.gh_calls(), [])
        self.assertNotIn('nightlane/checkout', git(self.bare, 'branch', '--list'))

    def test_not_asked_for(self):
        self.goal_text()
        self.st.pop('pr')
        self.assertIsNone(self.open())
        self.assertEqual(self.gh_calls(), [])

    def test_gh_failure_says_how_to_open_it(self):
        self.goal_text()
        with mock.patch.dict(os.environ, {'FAKE_GH_FAIL': '1'}):
            line = self.open()
        self.assertIn('draft PR: not opened, gh pr create failed (GraphQL: something went wrong)', line)
        self.assertIn(f'cd {self.repo} && gh pr create --draft --fill --head nightlane/checkout', line)
        self.assertNotIn('pr_url', self.st)


class FinishNotice(OpenPr):
    def test_the_lane_end_notice_carries_the_pr_line(self):
        self.goal_text()
        sent = []
        with mock.patch.object(core, 'STATE_DIR', self.state), mock.patch.object(core, 'notify',
                                                                                 side_effect=lambda t, *a, **k: sent.append(t)), \
                mock.patch.object(core, 'release_awake'), mock.patch('nightlane.handoff.write', return_value=None):
            st = dict(self.st, status='running')
            core.finish(st, 'lane-1', 'model reported DONE')
        self.assertEqual(len(sent), 1)
        lines = sent[0].splitlines()
        self.assertEqual(lines[0], '✅ NIGHTLANE-checkout.md: ready to merge')
        self.assertEqual(lines[1], 'draft PR: https://github.com/acme/shop/pull/7')
        self.assertEqual(st['pr_url'], 'https://github.com/acme/shop/pull/7')
        with open(os.path.join(self.state, 'lane-1.json')) as f:
            self.assertEqual(json.load(f)['pr_url'], 'https://github.com/acme/shop/pull/7')


FAKE_AGENT = f'"{sys.executable}" -m nightlane.demo_agent'


class FakeAgentLane(unittest.TestCase):
    """A real headless lane with --pr and the fake agent: both units done, the branch pushed, one draft PR."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp())
        cls.bin, cls.log = fake_bin(cls.tmp)
        cls.repo, cls.bare = repo_with_remote(cls.tmp, 'nightlane/checkout')
        cls.state = os.path.join(cls.tmp, 'state')
        os.makedirs(cls.state)
        os.makedirs(os.path.join(cls.repo, '.claude', 'plans', 'active'))
        cls.goal = write(os.path.join(cls.repo, '.claude', 'plans', 'active', 'NIGHTLANE-checkout.md'), GOAL)
        home = os.path.join(cls.tmp, 'home')
        os.makedirs(home)
        env = {k: v for k, v in os.environ.items()
               if k not in ('CMUX_SURFACE_ID', 'TMUX', 'TMUX_PANE', 'HERDR_ENV', 'CLAUDE_CONFIG_DIR')}
        env.update({'HOME': home, 'NIGHTLANE_STATE_DIR': cls.state, 'PATH': cls.bin + os.pathsep + env.get('PATH', ''),
                    'FAKE_GH_LOG': cls.log,
                    'NIGHTLANE_DASHBOARD_DIR': os.path.join(cls.tmp, 'dash'), 'NIGHTLANE_CONFIG': os.devnull,
                    'NIGHTLANE_AGENT_CMD': FAKE_AGENT, 'NIGHTLANE_NO_NOTIFY': '1', 'NIGHTLANE_SUP_NO_DAEMON': '1',
                    'NIGHTLANE_NO_CAFFEINATE': '1', 'NIGHTLANE_DEMO_PACE': '0', 'NIGHTLANE_HEADLESS_RETRY_WAIT': '1',
                    'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't',
                    'GIT_COMMITTER_EMAIL': 't@t', 'PYTHONDONTWRITEBYTECODE': '1',
                    'PYTHONPATH': os.pathsep.join(p for p in (ROOT, os.environ.get('PYTHONPATH')) if p)})
        cls.proc = subprocess.run([sys.executable, '-m', 'nightlane', 'headless', cls.goal, '--for', '2h',
                                   '--max-cycles', '6', '--cwd', cls.repo, '--pr'], cwd=cls.repo, env=env,
                                  capture_output=True, text=True, timeout=300)
        lanes = [p for p in glob.glob(os.path.join(cls.state, 'headless-*.json'))
                 if '.' not in os.path.basename(p)[:-5]]  # the lane's state, not its .baseline.json
        with open(lanes[0]) as f:
            cls.st = json.load(f)
        with open(lanes[0][:-5] + '.events.jsonl') as f:
            cls.events = [json.loads(line) for line in f if line.strip()]

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, True)

    def test_lane_ended_ready_and_opened_one_draft(self):
        self.assertEqual(self.proc.returncode, 0, self.proc.stdout + self.proc.stderr)
        self.assertEqual(self.st['status'], 'finished')
        self.assertTrue(self.st['pr'])
        self.assertEqual(self.st['pr_url'], 'https://github.com/acme/shop/pull/7')
        with open(self.log) as f:
            calls = [line for line in f if line.startswith('pr create')]
        self.assertEqual(len(calls), 1)
        self.assertIn('--draft --head nightlane/checkout', calls[0])
        self.assertEqual(git(self.bare, 'rev-parse', 'nightlane/checkout'), git(self.repo, 'rev-parse', 'HEAD'))
        self.assertEqual([e['detail'] for e in self.events if e['kind'] == 'pr'],
                         ['opened https://github.com/acme/shop/pull/7'])


if __name__ == '__main__':
    unittest.main()
