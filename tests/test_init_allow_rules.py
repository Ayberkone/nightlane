"""`nightlane init` adds a narrow permissions.allow, and every hint recommends --permission-mode auto.

The first real lane in acceptEdits asked 4 times in cycle 1 (nightlane's own `start`, a `sed -i`, grep loops);
in auto mode the later cycles asked nothing.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, subprocess, sys, tempfile, shutil, unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, ROOT)
from nightlane import doctor, init, plan, run  # noqa: E402


def read(p):
    with open(p) as f:
        return f.read()


class Rules(unittest.TestCase):
    def test_rules_cover_nightlane_git_and_tests_but_not_push(self):
        rules = init.allow_rules("PYTHONPATH=/x /usr/bin/python3 -m nightlane", 'python3 -m pytest')
        self.assertIn('Bash(PYTHONPATH=/x /usr/bin/python3 -m nightlane *)', rules)
        self.assertIn('Bash(nightlane *)', rules)
        self.assertIn('Bash(git commit *)', rules)
        self.assertIn('Bash(python3 -m pytest *)', rules)
        self.assertFalse([r for r in rules if 'push' in r or r in ('Bash(*)', 'Bash')])
        self.assertEqual(init.allow_rules('nightlane').count('Bash(nightlane *)'), 1)

    def test_merge_keeps_existing_rules_and_order(self):
        old = {'permissions': {'allow': ['Bash(make *)', 'Bash(git commit *)'], 'deny': ['Bash(rm *)']}}
        new, changes = init.merge_allow(old, init.allow_rules('nightlane'))
        allow = new['permissions']['allow']
        self.assertEqual(allow[:2], ['Bash(make *)', 'Bash(git commit *)'])
        self.assertEqual(allow.count('Bash(git commit *)'), 1)
        self.assertEqual(new['permissions']['deny'], ['Bash(rm *)'])
        self.assertNotIn('+ permissions.allow: Bash(git commit *)', changes)
        self.assertEqual(old['permissions']['allow'], ['Bash(make *)', 'Bash(git commit *)'], 'not mutated')
        self.assertEqual(init.merge_allow(new, init.allow_rules('nightlane'))[1], [], 'idempotent')

    def test_bad_shapes_refused(self):
        for bad in ({'permissions': []}, {'permissions': {'allow': 'Bash(x)'}}):
            with self.assertRaises(ValueError):
                init.merge_allow(bad, ['Bash(x *)'])


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.proj = os.path.join(self.tmp, 'proj')
        os.makedirs(os.path.join(self.proj, '.git'))
        os.makedirs(os.path.join(self.proj, 'tests'))
        self.env = dict(os.environ, HOME=os.path.join(self.tmp, 'home'), PYTHONPATH=ROOT,
                        NIGHTLANE_STATE_DIR=os.path.join(self.tmp, 'state'), NIGHTLANE_NO_NOTIFY='1')
        self.env.pop('NIGHTLANE_GOAL_DIR', None)
        os.makedirs(self.env['HOME'])
        self.settings = os.path.join(self.proj, '.claude', 'settings.local.json')

    def init(self, *args):
        return subprocess.run([sys.executable, '-m', 'nightlane', 'init', '--command', 'nightlane', *args],
                              capture_output=True, text=True, env=self.env, cwd=self.proj, timeout=_fsutil.scaled(60))

    def test_project_init_writes_the_allow_list_and_recommends_auto(self):
        r = self.init()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        allow = json.loads(read(self.settings))['permissions']['allow']
        self.assertIn('Bash(nightlane *)', allow)
        self.assertIn('Bash(git commit *)', allow)
        self.assertIn('Bash(python3 -m unittest discover -s tests *)', allow)
        self.assertIn('--permission-mode auto', r.stdout)
        self.assertIn('+ permissions.allow: Bash(git commit *)', r.stdout)
        r2 = self.init()
        self.assertIn('already wired', r2.stdout)

    def test_no_allow(self):
        r = self.init('--no-allow')
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertNotIn('permissions', json.loads(read(self.settings)))

    def test_unknown_test_command_is_not_allowed(self):
        shutil.rmtree(os.path.join(self.proj, 'tests'))
        self.assertEqual(plan.guess_verify(self.proj), plan.UNKNOWN_VERIFY)
        self.init()
        allow = json.loads(read(self.settings))['permissions']['allow']
        self.assertFalse([r for r in allow if 'exit 1' in r or 'echo' in r])


class Hints(unittest.TestCase):
    def test_hints_say_auto(self):
        self.assertIn('--permission-mode auto', run.NO_MODE)
        src = read(os.path.join(ROOT, 'nightlane', 'doctor.py')) + read(os.path.join(ROOT, 'nightlane', 'plan.py'))
        self.assertNotIn('--permission-mode acceptEdits`', src)
        self.assertIn('--permission-mode auto', read(os.path.join(ROOT, 'README.md')))


if __name__ == '__main__':
    unittest.main()
