"""wave6-decide U6: the fake agent ends a non-demo lane with DONE and its summary names that lane's units."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

GOAL = """# Goal: a checkout

Verify-all: `python3 -c pass`

## Units

- [ ] U4 Add the cart page.
  - decide: name the module cart.py (why: matches orders.py; to undo: rename the file)
- [ ] U5 Add the order list.
"""


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, '-c', 'user.name=t', '-c', 'user.email=t@t', *args], check=True,
                          capture_output=True, text=True).stdout.strip()


class FakeAgentEndsReady(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp())
        cls.repo = os.path.join(cls.tmp, 'repo')
        state, home = os.path.join(cls.tmp, 'state'), os.path.join(cls.tmp, 'home')
        os.makedirs(state)
        os.makedirs(home)
        subprocess.run(['git', 'init', '-q', '-b', 'work', cls.repo], check=True)
        with open(os.path.join(cls.repo, 'README.md'), 'w') as f:
            f.write('shop\n')
        os.makedirs(os.path.join(cls.repo, '.claude', 'plans', 'active'))
        goal = os.path.join(cls.repo, '.claude', 'plans', 'active', 'NIGHTLANE-checkout.md')
        with open(goal, 'w') as f:
            f.write(GOAL)
        git(cls.repo, 'add', '.')
        git(cls.repo, 'commit', '-qm', 'init')
        env = {k: v for k, v in os.environ.items()
               if k not in ('CMUX_SURFACE_ID', 'TMUX', 'TMUX_PANE', 'HERDR_ENV', 'CLAUDE_CONFIG_DIR')}
        env.update({'HOME': home, 'NIGHTLANE_STATE_DIR': state, 'NIGHTLANE_DASHBOARD_DIR': os.path.join(cls.tmp, 'd'),
                    'NIGHTLANE_CONFIG': os.devnull, 'NIGHTLANE_AGENT_CMD': f'"{sys.executable}" -m nightlane.demo_agent',
                    'NIGHTLANE_NO_NOTIFY': '1', 'NIGHTLANE_SUP_NO_DAEMON': '1', 'NIGHTLANE_NO_CAFFEINATE': '1',
                    'NIGHTLANE_DEMO_PACE': '0', 'NIGHTLANE_HEADLESS_RETRY_WAIT': '1', 'PYTHONDONTWRITEBYTECODE': '1',
                    'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't',
                    'GIT_COMMITTER_EMAIL': 't@t',
                    'PYTHONPATH': os.pathsep.join(p for p in (ROOT, os.environ.get('PYTHONPATH')) if p)})
        cls.proc = subprocess.run([sys.executable, '-m', 'nightlane', 'headless', goal, '--for', '2h',
                                   '--max-cycles', '6', '--cwd', cls.repo], cwd=cls.repo, env=env,
                                  capture_output=True, text=True, timeout=300)
        lanes = [p for p in glob.glob(os.path.join(state, 'headless-*.json')) if '.' not in os.path.basename(p)[:-5]]
        with open(lanes[0]) as f:
            cls.st = json.load(f)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, True)

    def test_lane_ends_done_not_no_progress(self):
        self.assertEqual(self.proc.returncode, 0, self.proc.stdout + self.proc.stderr)
        self.assertNotIn('no progress', self.st.get('finished_reason', ''))
        self.assertEqual(self.st.get('cycle'), 2)

    def test_summary_names_this_lanes_units(self):
        self.assertIn('U4, U5', self.proc.stdout)
        self.assertNotIn('Demo run summary', self.proc.stdout)


if __name__ == '__main__':
    unittest.main()
