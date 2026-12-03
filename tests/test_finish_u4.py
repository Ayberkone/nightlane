"""fix-finish U4: leftovers.

- core.py never hands `open(...)` straight to a Popen (the parent's handle leaked: a ResourceWarning per spawn);
- rules.next_check_kind says 'full' (row `all tests`) while there is no finished baseline — the picker never runs then;
- `nightlane headless` refuses a goal that is a folder or has no units before a runner starts (manager 09:57)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import ast, io, os, shutil, sys, tempfile, unittest  # noqa: E401
from contextlib import redirect_stderr
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import core, headless, rules  # noqa: E402

CORE = os.path.join(ROOT, 'nightlane', 'core.py')
CLEAN = {'status': 'done', 'exit': 0, 'failed': [], 'cmd': 'python3 -m unittest'}
GOAL = '# G\n\nVerify-all: `python3 -m unittest`\n\n## Units\n\n- [ ] U1 Work.\n  - verify: `true`\n'


class Tmp(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)

    def write(self, name, text):
        p = os.path.join(self.d, name)
        with open(p, 'w') as f:
            f.write(text)
        return p


class NoLeakedLogHandle(Tmp):
    def test_no_popen_gets_an_open_call(self):
        with open(CORE) as f:
            tree = ast.parse(f.read())
        bad = []
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and getattr(n.func, 'attr', None) == 'Popen':
                for k in n.keywords:
                    v = k.value
                    if isinstance(v, ast.Call) and getattr(v.func, 'id', None) == 'open':
                        bad.append(n.lineno)
        self.assertEqual(bad, [])

    def test_spawn_closes_its_log_handle(self):
        seen = []
        st = {'backend': 'cmux', 'cycle': 2, 'status': 'running', 'goal': self.write('g.md', GOAL)}
        with mock.patch.object(core, 'STATE_DIR', self.d), \
                mock.patch.object(core.subprocess, 'Popen', side_effect=lambda *a, **k: seen.append(k['stdout'])), \
                mock.patch.dict(os.environ):
            os.environ.pop('NIGHTLANE_DRY_SPAWN', None)
            core.spawn_next_cycle(st, 'lane', prompt='NIGHTLANE RESUME test')
        self.assertEqual(len(seen), 1)
        self.assertTrue(seen[0].closed)


class LabelWithoutBaseline(Tmp):
    def setUp(self):
        super().setUp()
        self.goal = self.write('g.md', GOAL)
        self.log = os.path.join(self.d, 'lane.gate.log')

    def kind(self, base):
        with mock.patch.object(rules, 'checks_path', return_value=os.path.join(self.d, 'checks.json')), \
                mock.patch.object(rules.config, 'checks_mode', return_value='picked'):
            return rules.next_check_kind(self.goal, self.log, base)

    def test_no_baseline_is_all_tests(self):
        self.assertEqual(self.kind(None), 'full')
        self.assertEqual(self.kind({'status': 'running'}), 'full')
        self.assertEqual(rules.doing_label(self.kind(None)), 'all tests')

    def test_a_finished_baseline_can_pick(self):
        self.assertEqual(self.kind(CLEAN), 'picked')


class HeadlessRefusesNoGoal(Tmp):
    def start(self, goal):
        err = io.StringIO()
        with mock.patch.object(headless, 'runner_for') as rf, mock.patch.object(core, 'STATE_DIR', self.d), \
                redirect_stderr(err), mock.patch.object(sys.stdin, 'isatty', return_value=False):
            rc = headless.cli([goal, '--for', '1h', '--cwd', self.d, '--no-baseline'], out=io.StringIO())
        rf.assert_not_called()
        return rc, err.getvalue()

    def test_a_folder_is_not_a_goal(self):
        rc, err = self.start(self.d)
        self.assertEqual(rc, 2)
        self.assertIn('goal file missing: ', err)

    def test_a_goal_without_units(self):
        goal = self.write('empty.md', '# Nothing to do\n\nVerify-all: `true`\n')
        rc, err = self.start(goal)
        self.assertEqual(rc, 2)
        self.assertIn(f'no units in {goal}: a unit line looks like - [ ] U1 <what>', err)


if __name__ == '__main__':
    unittest.main()
