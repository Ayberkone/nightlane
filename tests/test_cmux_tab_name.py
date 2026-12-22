"""Short, telling lane tab names (cmux: the goal's short name, branch added on a clash; others unchanged)."""
import json, os, stat, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _r, _w  # noqa: E402
from nightlane import tabname  # noqa: E402
from nightlane.backends.cmux import CmuxBackend  # noqa: E402
from test_run import Base  # noqa: E402

# Logs each argv; refuses --description when $FAKE_NO_DESC is set (an older cmux).
FAKE = '''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
open(os.environ["FAKE_LOG"], "a").write(json.dumps(a) + "\\n")
if os.environ.get("FAKE_NO_DESC") and "--description" in a:
    sys.stderr.write("Error: unknown flag --description"); sys.exit(1)
if a[0] == "new-workspace":
    print("OK workspace:7")
'''


def _git(*a, cwd):
    subprocess.run(['git', *a], cwd=cwd, check=True, capture_output=True)


class Names(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.state = os.path.join(self.tmp, 'state'); os.makedirs(self.state)
        self.repo = os.path.join(self.tmp, 'repo'); os.makedirs(self.repo)
        _git('init', '-q', '-b', 'nightlane/batch-tabs-b', cwd=self.repo)
        _git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'x', cwd=self.repo)
        self.goal = os.path.join(self.repo, 'NIGHTLANE-batch-tabs.md')
        self.plain = os.path.join(self.tmp, 'plain'); os.makedirs(self.plain)

    def lane(self, sid, goal, status='running', branch=None):
        _w(os.path.join(self.state, sid + '.json'), json.dumps({'status': status, 'goal': goal, 'branch': branch}))

    def name(self, backend='cmux', name=None, cwd=None):
        return tabname.tab_name(backend, self.goal, cwd or self.repo, name, state_dir=self.state)

    def test_prefix_and_md_are_stripped(self):
        self.assertEqual(tabname.short_goal('/x/NIGHTLANE-batch-tabs.md'), 'batch-tabs')
        self.assertEqual(tabname.short_goal('AUTOPILOT-night.md'), 'night')
        self.assertEqual(tabname.short_goal('fix-login.md'), 'fix-login')
        self.assertEqual(tabname.short_goal('NIGHTLANE-.md'), 'NIGHTLANE-')  # never an empty name

    def test_cmux_gets_the_short_name(self):
        self.assertEqual(self.name(), 'batch-tabs')

    def test_name_flag_wins(self):
        self.assertEqual(self.name(name='mine'), 'mine')
        self.assertEqual(self.name('tmux', name='mine'), 'mine')

    def test_other_backends_unchanged(self):
        for b in ('tmux', 'herdr', 'fake'):
            self.assertEqual(self.name(b), 'nightlane NIGHTLANE-batch-tabs')
        self.lane('a', '/other/wt/NIGHTLANE-batch-tabs.md')
        self.assertEqual(self.name('tmux'), 'nightlane NIGHTLANE-batch-tabs')

    def test_a_clash_adds_the_branch(self):
        self.lane('a', '/other/wt/NIGHTLANE-batch-tabs.md', branch='nightlane/batch-tabs')
        self.assertEqual(self.name(), 'batch-tabs (batch-tabs-b)')

    def test_no_clash_with_itself_a_finished_lane_or_another_name(self):
        self.lane('a', self.goal)
        self.lane('b', '/other/wt/NIGHTLANE-batch-tabs.md', status='done')
        self.lane('c', '/other/wt/NIGHTLANE-batch-report.md')
        self.assertEqual(self.name(), 'batch-tabs')

    def test_clash_outside_git_keeps_the_short_name(self):
        self.lane('a', '/other/wt/NIGHTLANE-batch-tabs.md')
        self.assertEqual(self.name(cwd=self.plain), 'batch-tabs')

    def test_description(self):
        self.assertEqual(tabname.description(self.goal, self.repo), 'nightlane/batch-tabs-b · NIGHTLANE-batch-tabs.md')
        self.assertEqual(tabname.description(self.goal, self.plain), 'NIGHTLANE-batch-tabs.md')


class CmuxDescription(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        exe = os.path.join(self.tmp, 'cmux'); _w(exe, FAKE)
        os.chmod(exe, os.stat(exe).st_mode | stat.S_IEXEC)
        self.log = os.path.join(self.tmp, 'calls')
        p = mock.patch.dict(os.environ, {'CMUX_BUNDLED_CLI_PATH': exe, 'FAKE_LOG': self.log,
                                         'NIGHTLANE_CMUX_GROUP': 'off',
                                         'NIGHTLANE_CMUX_LAYOUT': 'workspace'})
        p.start(); self.addCleanup(p.stop)
        os.environ.pop('FAKE_NO_DESC', None)

    def opened(self):
        return [json.loads(x) for x in _r(self.log).splitlines() if json.loads(x)[0] == 'new-workspace']

    def test_description_is_passed(self):
        self.assertEqual(CmuxBackend().new_tab(cwd=self.tmp, name='batch-tabs', description='b · g.md'), 'workspace:7')
        (c,) = self.opened()
        self.assertEqual(c[c.index('--description') + 1], 'b · g.md')

    def test_older_cmux_without_description_still_opens(self):
        os.environ['FAKE_NO_DESC'] = '1'
        self.assertEqual(CmuxBackend().new_tab(cwd=self.tmp, name='batch-tabs', description='b · g.md'), 'workspace:7')
        first, second = self.opened()
        self.assertIn('--description', first)
        self.assertNotIn('--description', second)


class DryRun(Base):
    def test_cmux_dry_run_shows_the_short_name(self):
        goal = os.path.join(self.repo, 'NIGHTLANE-batch-tabs.md')
        _w(goal, '# goal\n- [ ] U1 a\n')
        rc, out = self.run_cli(goal, '--backend', 'cmux', '--cwd', self.repo, '--dry-run', '--verbose')
        self.assertEqual(rc, 0, out)
        self.assertIn('tab:     batch-tabs\n', out)
        rc, out = self.run_cli(goal, '--backend', 'tmux', '--cwd', self.repo, '--dry-run', '--verbose')
        self.assertIn('tab:     nightlane NIGHTLANE-batch-tabs\n', out)


if __name__ == '__main__':
    unittest.main()
