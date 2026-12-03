"""W15: a folder Claude Code never trusted stops a tab lane at the trust prompt; `doctor` and `run` say so.

Claude Code records trust in ~/.claude.json (projects[<path>].hasTrustDialogAccepted); a trusted parent covers the
folders under it. These tests only read it; marking a `--worktree` checkout is in test_trust_mark/test_trust_run_worktree.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, shutil, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from nightlane import doctor, run, trust  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, 'home'); os.makedirs(self.home)
        self.repo = os.path.join(self.tmp, 'code', 'repo'); os.makedirs(self.repo)
        p = mock.patch.dict(os.environ, HOME=self.home)
        p.start(); self.addCleanup(p.stop)
        os.environ.pop('CLAUDE_CONFIG_DIR', None)

    def record(self, projects, where=None):
        with open(where or os.path.join(self.home, '.claude.json'), 'w') as f:
            json.dump({'projects': projects, 'numStartups': 3}, f)


class Trusted(Base):
    def test_no_config_file_means_not_trusted(self):
        self.assertFalse(trust.trusted(self.repo))

    def test_exact_path_and_parent(self):
        self.record({self.repo: {'hasTrustDialogAccepted': True}})
        self.assertTrue(trust.trusted(self.repo))
        self.assertTrue(trust.trusted(os.path.join(self.repo, 'sub')))
        self.assertFalse(trust.trusted(os.path.join(self.tmp, 'code')))
        self.record({os.path.join(self.tmp, 'code'): {'hasTrustDialogAccepted': True}})
        self.assertTrue(trust.trusted(self.repo))

    def test_refused_or_unanswered_is_not_trust(self):
        self.record({self.repo: {'hasTrustDialogAccepted': False}, self.home: {}})
        self.assertFalse(trust.trusted(self.repo))

    def test_a_sibling_worktree_is_not_covered_by_its_main_repo(self):
        # the first real lane: ~/nightlane trusted, ~/nightlane-wave6-cli (its worktree) still prompted
        self.record({self.repo: {'hasTrustDialogAccepted': True}})
        self.assertFalse(trust.trusted(self.repo + '-wave6-cli'))

    def test_claude_config_dir_and_garbage(self):
        cfg = os.path.join(self.tmp, 'cfg'); os.makedirs(cfg)
        self.record({self.repo: {'hasTrustDialogAccepted': True}}, os.path.join(cfg, '.claude.json'))
        self.assertTrue(trust.trusted(self.repo, {'CLAUDE_CONFIG_DIR': cfg}))
        self.assertFalse(trust.trusted(self.repo))
        with open(os.path.join(self.home, '.claude.json'), 'w') as f:
            f.write('{not json')
        self.assertFalse(trust.trusted(self.repo))

    def test_symlinked_path(self):
        link = os.path.join(self.tmp, 'link')
        os.symlink(self.repo, link)
        self.record({self.repo: {'hasTrustDialogAccepted': True}})
        self.assertTrue(trust.trusted(link))

    def test_never_writes(self):
        self.record({})
        path = os.path.join(self.home, '.claude.json')
        before = os.stat(path).st_mtime_ns, os.path.getsize(path)
        trust.trusted(self.repo)
        self.assertEqual((os.stat(path).st_mtime_ns, os.path.getsize(path)), before)


class Doctor(Base):
    def test_warns_with_the_fix(self):
        with mock.patch.object(doctor, 'agent_words', return_value=['claude']):
            r = doctor.c_trust(self.repo)
        self.assertEqual(r['status'], doctor.WARN)
        self.assertIn('Do you trust', r['detail'])
        self.assertIn(f'cd {self.repo} && claude', r['fix'])
        self.assertNotIn('all good', doctor.render([r]))

    def test_ok_when_trusted(self):
        self.record({self.repo: {'hasTrustDialogAccepted': True}})
        with mock.patch.object(doctor, 'agent_words', return_value=['claude']):
            self.assertEqual(doctor.c_trust(self.repo)['status'], doctor.OK)

    def test_diagnose_runs_it(self):
        with mock.patch.object(doctor, 'c_trust', return_value=doctor.check('trust', doctor.OK, 'x')) as m:
            names = [r['name'] for r in doctor.diagnose(self.repo)]
        self.assertIn('trust', names)
        m.assert_called_once()

    def test_other_agent_has_no_prompt(self):
        with mock.patch.object(doctor, 'agent_words', return_value=['codex']):
            self.assertEqual(doctor.c_trust(self.repo)['status'], doctor.OK)


class Run(Base):
    def setUp(self):
        super().setUp()
        self.goal = os.path.join(self.repo, 'NIGHTLANE-x.md')
        with open(self.goal, 'w') as f:
            f.write('# x\n- [ ] U1 a\n')
        self.fake = mock.Mock()
        self.fake.new_tab.return_value = 'tab1'
        self.fake.server_args.return_value = []  # outside tmux, run prints an `attach:` line built from it
        for p in (mock.patch.object(run.backends, 'get', return_value=self.fake),
                  mock.patch.object(run, 'record_tab'), mock.patch.object(run, 'hooks_wired', return_value=True),
                  mock.patch.object(run, 'goal_untracked', return_value=False),
                  mock.patch.object(run, 'on_protected', return_value=None)):
            p.start(); self.addCleanup(p.stop)

    def cli(self, *extra):
        out = io.StringIO()
        rc = run.cli([self.goal, '--backend', 'tmux', '--permission-mode', 'auto', '--cwd', self.repo, *extra], out=out)
        return rc, out.getvalue()

    def test_untrusted_tab_lane_is_warned_but_still_opens(self):
        rc, out = self.cli()
        self.assertEqual(rc, 0, out)
        self.assertIn('Do you trust the files in this folder?', out)
        self.fake.new_tab.assert_called_once()

    def test_trusted_is_quiet(self):
        self.record({self.repo: {'hasTrustDialogAccepted': True}})
        rc, out = self.cli()
        self.assertEqual(rc, 0, out)
        self.assertNotIn('trust', out)


if __name__ == '__main__':
    unittest.main()
