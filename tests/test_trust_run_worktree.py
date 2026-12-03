"""wave6-trust U2: `run --worktree` (tab backend, claude agent) marks its fresh checkout trusted in Claude Code.

Only that checkout nightlane just made; a plain `run` in the user's own folder still only warns. Headless lanes
(`claude -p`) have no prompt, so nothing is written. `--dry-run` writes nothing.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, shutil, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from nightlane import run, trust, worktree  # noqa: E402


class RunWorktree(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, 'home'); os.makedirs(self.home)
        self.repo = os.path.join(self.tmp, 'code', 'repo'); os.makedirs(self.repo)
        self.wt = os.path.join(self.home, 'wt', 'repo-x'); os.makedirs(self.wt)
        p = mock.patch.dict(os.environ, HOME=self.home)
        p.start(); self.addCleanup(p.stop)
        os.environ.pop('CLAUDE_CONFIG_DIR', None)
        self.cfg = os.path.join(self.home, '.claude.json')
        self.goal = os.path.join(self.repo, 'NIGHTLANE-x.md')
        with open(self.goal, 'w') as f:
            f.write('# x\n- [ ] U1 a\n')
        wt = {'path': self.wt, 'branch': 'nightlane/x', 'action': 'create', 'goal': None, 'repo': self.repo}
        self.fake = mock.Mock()
        self.fake.new_tab.return_value = 'tab1'
        self.fake.server_args.return_value = []
        for p in (mock.patch.object(run.backends, 'get', return_value=self.fake),
                  mock.patch.object(run, 'record_tab'), mock.patch.object(run, 'hooks_wired', return_value=True),
                  mock.patch.object(run, 'goal_untracked', return_value=False),
                  mock.patch.object(run, 'on_protected', return_value=None),
                  mock.patch.object(run, 'run_headless', return_value=0),
                  mock.patch.object(worktree, 'ensure', return_value=dict(wt)),
                  mock.patch.object(worktree, 'plan', return_value=dict(wt))):
            p.start(); self.addCleanup(p.stop)

    def write_cfg(self, projects=None):
        with open(self.cfg, 'w') as f:
            json.dump({'projects': projects or {}, 'numStartups': 3}, f)

    def cli(self, *extra, backend='tmux'):
        out = io.StringIO()
        rc = run.cli([self.goal, '--backend', backend, '--permission-mode', 'auto', '--cwd', self.repo, *extra],
                     out=out)
        return rc, out.getvalue()

    def test_marks_the_worktree_before_the_tab_opens(self):
        self.write_cfg()
        seen = []
        self.fake.new_tab.side_effect = lambda **k: seen.append(trust.trusted(self.wt)) or 'tab1'
        rc, out = self.cli('--worktree')
        self.assertEqual(rc, 0, out)
        self.assertEqual(seen, [True])
        self.assertIn('trusting ~/wt/repo-x in Claude Code: editing ~/.claude.json (one key; backup: '
                      '~/.claude.json.nightlane-bak)', out)
        self.assertNotIn('Do you trust', out)
        self.assertTrue(os.path.exists(self.cfg + '.nightlane-bak'))

    def test_marking_failed_says_why_and_warns(self):
        rc, out = self.cli('--worktree')  # no ~/.claude.json at all
        self.assertEqual(rc, 0, out)
        self.assertIn('could not mark ~/wt/repo-x trusted', out)
        self.assertIn('Do you trust the files in this folder?', out)
        self.assertFalse(os.path.exists(self.cfg))
        self.fake.new_tab.assert_called_once()

    def test_already_trusted_is_quiet(self):
        self.write_cfg({self.wt: {'hasTrustDialogAccepted': True}})
        rc, out = self.cli('--worktree')
        self.assertEqual(rc, 0, out)
        self.assertNotIn('trust', out)
        self.assertFalse(os.path.exists(self.cfg + '.nightlane-bak'))

    def test_dry_run_says_it_and_writes_nothing(self):
        self.write_cfg()
        with open(self.cfg, 'rb') as f:
            before = f.read()
        rc, out = self.cli('--worktree', '--dry-run')
        self.assertEqual(rc, 0, out)
        self.assertIn('would trust ~/wt/repo-x in Claude Code: would edit ~/.claude.json (one key; backup: '
                      '~/.claude.json.nightlane-bak)', out)
        with open(self.cfg, 'rb') as f:
            self.assertEqual(f.read(), before)
        self.assertFalse(os.path.exists(self.cfg + '.nightlane-bak'))

    def test_headless_writes_nothing(self):
        self.write_cfg()
        rc, out = self.cli('--worktree', backend='headless')
        self.assertEqual(rc, 0, out)
        self.assertFalse(trust.trusted(self.wt))
        self.assertNotIn('trust', out)

    def test_plain_run_in_your_own_folder_only_warns(self):
        self.write_cfg()
        rc, out = self.cli()
        self.assertEqual(rc, 0, out)
        self.assertFalse(trust.trusted(self.repo))
        self.assertIn('Do you trust the files in this folder?', out)
        self.assertFalse(os.path.exists(self.cfg + '.nightlane-bak'))

    def test_other_agent_cmd_writes_nothing(self):
        self.write_cfg()
        rc, out = self.cli('--worktree', '--agent-cmd', 'my-wrapper')
        self.assertEqual(rc, 0, out)
        self.assertFalse(trust.trusted(self.wt))


if __name__ == '__main__':
    unittest.main()
