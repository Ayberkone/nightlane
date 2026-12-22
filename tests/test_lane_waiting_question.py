"""A waiting question never idles the night. A BLOCKED(owner) question notifies once, the lane keeps
working on the other ready units, and when only waiting units are left the lane ends at once with
"needs you: <question>" as its end reason (not "model reported DONE", not idling until the deadline).
Temp repos, a fake HOME and state dir, the fake agent; never a real claude."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import glob, json, os, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import core, decide  # noqa: E402

QUESTION = 'which payment provider should the checkout use?'
GOAL = f"""# Goal: a checkout

Verify-all: `python3 -c pass`

## Units

- [ ] U1 Pick the payment provider.
  - BLOCKED(owner): {QUESTION} — since 2026-11-30
- [ ] U4 Add the cart page.
- [ ] U5 Add the order list.
"""


def write(path, text):
    with open(path, 'w') as f:
        f.write(text)
    return path


class WaitingEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def goal(self, text):
        return write(os.path.join(self.tmp, 'g.md'), text)

    def test_ready_units_left_keep_the_lane_going(self):
        self.assertIsNone(decide.waiting_end(self.goal(GOAL)))

    def test_only_waiting_units_end_with_the_question(self):
        g = GOAL.replace('- [ ] U4', '- [x] U4').replace('- [ ] U5', '- [x] U5')
        self.assertEqual(decide.waiting_end(self.goal(g)), f'needs you: U1: {QUESTION}')

    def test_a_unit_after_the_waiting_one_waits_too(self):
        g = GOAL.replace('- [ ] U4 Add the cart page.', '- [ ] U4 Add the cart page. after:U1').replace(
            '- [ ] U5', '- [x] U5')
        self.assertEqual(decide.waiting_end(self.goal(g)), f'needs you: U1: {QUESTION}')

    def test_two_questions_name_the_first_and_count_the_rest(self):
        g = GOAL.replace('- [ ] U4 Add the cart page.', '- [ ] U4 Add the cart page.\n  - BLOCKED(owner): keep the '
                         'old cart? — since 2026-11-30').replace('- [ ] U5', '- [x] U5')
        self.assertEqual(decide.waiting_end(self.goal(g)), f'needs you: U1: {QUESTION} (+1 more)')

    def test_all_done_or_unreadable_is_not_waiting(self):
        g = GOAL.replace('- [ ] ', '- [x] ')
        self.assertIsNone(decide.waiting_end(self.goal(g)))
        self.assertIsNone(decide.waiting_end(os.path.join(self.tmp, 'missing.md')))

    def test_a_long_question_is_cut(self):
        long_q = 'why ' * 100
        g = GOAL.replace(QUESTION, long_q.strip()).replace('- [ ] U4', '- [x] U4').replace('- [ ] U5', '- [x] U5')
        why = decide.waiting_end(self.goal(g))
        self.assertTrue(why.startswith('needs you: U1: why why'), why)
        self.assertLessEqual(len(why), len('needs you: ') + decide.QUESTION_MAX)
        self.assertTrue(why.endswith('…'), why)


class AskOnce(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch('nightlane.core.STATE_DIR', self.tmp)
        p.start()
        self.addCleanup(p.stop)
        self.sent = []
        p2 = mock.patch('nightlane.core.notify', side_effect=lambda text, *a, **k: self.sent.append(text))
        p2.start()
        self.addCleanup(p2.stop)
        self.goal = write(os.path.join(self.tmp, 'g.md'), GOAL)
        self.st = {'goal': self.goal, 'cycle': 1}

    def test_a_question_notifies_once(self):
        self.assertEqual(decide.ask_new(self.st, 's1'), [f'U1: {QUESTION}'])
        self.st['cycle'] = 2
        self.assertEqual(decide.ask_new(self.st, 's1'), [])
        self.assertEqual(len(self.sent), 1, self.sent)
        self.assertIn(QUESTION, self.sent[0])
        self.assertIn('g.md', self.sent[0])

    def test_a_new_question_notifies_again(self):
        decide.ask_new(self.st, 's1')
        write(self.goal, GOAL.replace('- [ ] U5 Add the order list.', '- [ ] U5 Add the order list.\n'
                                      '  - BLOCKED(owner): drop the old orders table? — since 2026-11-30'))
        self.assertEqual(decide.ask_new(self.st, 's1'), ['U5: drop the old orders table?'])
        self.assertEqual(len(self.sent), 2)

    def test_end_of_cycle_ends_the_lane_without_a_second_question_notice(self):
        write(self.goal, GOAL.replace('- [ ] U4', '- [x] U4').replace('- [ ] U5', '- [x] U5'))
        self.assertEqual(decide.end_of_cycle(self.st, 's1'), f'needs you: U1: {QUESTION}')
        self.assertEqual(self.sent, [])  # the lane's end notice carries the question
        self.assertEqual(decide.ask_new(self.st, 's1'), [])  # and it counts as asked

    def test_end_of_cycle_with_ready_units_asks_and_goes_on(self):
        self.assertIsNone(decide.end_of_cycle(self.st, 's1'))
        self.assertEqual(len(self.sent), 1)


FAKE_AGENT = f'"{sys.executable}" -m nightlane.demo_agent'


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, '-c', 'user.name=t', '-c', 'user.email=t@t', *args], check=True,
                          capture_output=True, text=True).stdout.strip()


class FakeAgentLane(unittest.TestCase):
    """One blocked + two ready units: both get worked, then the lane ends with the question; it is asked once."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp())
        cls.repo = os.path.join(cls.tmp, 'repo')
        cls.state = os.path.join(cls.tmp, 'state')
        os.makedirs(cls.repo)
        os.makedirs(cls.state)
        write(os.path.join(cls.repo, 'app.py'), 'x = 1\n')
        git(cls.repo, 'init', '-q', '-b', 'work')
        git(cls.repo, 'add', '-A')
        git(cls.repo, 'commit', '-qm', 'init')
        os.makedirs(os.path.join(cls.repo, '.claude', 'plans', 'active'))
        cls.goal = write(os.path.join(cls.repo, '.claude', 'plans', 'active', 'NIGHTLANE-checkout.md'), GOAL)
        home = os.path.join(cls.tmp, 'home')
        os.makedirs(home)
        env = {k: v for k, v in os.environ.items()
               if k not in ('CMUX_SURFACE_ID', 'TMUX', 'TMUX_PANE', 'HERDR_ENV', 'CLAUDE_CONFIG_DIR')}
        env.update({'HOME': home, 'NIGHTLANE_STATE_DIR': cls.state,
                    'NIGHTLANE_DASHBOARD_DIR': os.path.join(cls.tmp, 'dash'), 'NIGHTLANE_CONFIG': os.devnull,
                    'NIGHTLANE_AGENT_CMD': FAKE_AGENT, 'NIGHTLANE_NO_NOTIFY': '1', 'NIGHTLANE_SUP_NO_DAEMON': '1',
                    'NIGHTLANE_NO_CAFFEINATE': '1', 'NIGHTLANE_DEMO_PACE': '0', 'NIGHTLANE_HEADLESS_RETRY_WAIT': '1',
                    'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't',
                    'GIT_COMMITTER_EMAIL': 't@t', 'PYTHONDONTWRITEBYTECODE': '1',
                    'PYTHONPATH': os.pathsep.join(p for p in (ROOT, os.environ.get('PYTHONPATH')) if p)})
        cls.proc = subprocess.run([sys.executable, '-m', 'nightlane', 'headless', cls.goal, '--for', '2h',
                                  '--max-cycles', '8', '--cwd', cls.repo], cwd=cls.repo, env=env,
                                 capture_output=True, text=True, timeout=_fsutil.scaled(300))
        lanes = glob.glob(os.path.join(cls.state, 'headless-*.json'))
        lanes = [p for p in lanes if '.' not in os.path.basename(p)[:-5]]  # the lane's state, not .checks/.baseline
        with open(lanes[0]) as f:
            cls.st = json.load(f)
        with open(lanes[0][:-5] + '.events.jsonl') as f:
            cls.events = [json.loads(line) for line in f if line.strip()]

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, True)

    def test_lane_exits_cleanly(self):
        self.assertEqual(self.proc.returncode, 0, self.proc.stdout + self.proc.stderr)

    def test_both_ready_units_were_worked_and_the_waiting_one_was_not(self):
        with open(self.goal) as f:
            text = f.read()
        self.assertRegex(text, r'- \[x\] U4 .*done: [0-9a-f]{7}')
        self.assertRegex(text, r'- \[x\] U5 .*done: [0-9a-f]{7}')
        self.assertIn('- [ ] U1 Pick the payment provider.', text)
        log = git(self.repo, 'log', '--format=%s')
        self.assertIn('feat: U4', log)
        self.assertIn('feat: U5', log)

    def test_the_lane_ends_on_the_question_right_after_the_last_ready_unit(self):
        self.assertEqual(self.st['status'], 'finished')
        self.assertEqual(self.st['finished_reason'], f'needs you: U1: {QUESTION}')
        self.assertEqual(len(self.st['cycles']), 2, self.st['cycles'])

    def test_the_question_was_notified_once(self):
        asks = [e for e in self.events if e['kind'] == 'ask']
        self.assertEqual(len(asks), 1, asks)
        self.assertIn(QUESTION, asks[0]['detail'])
        self.assertEqual(len([e for e in self.events if e['kind'] == 'finish']), 1)


class StopHookEnd(unittest.TestCase):
    """The interactive path (core.hook_stop) ends the lane the same way, even when the model says CONTINUE."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for name, val in (('STATE_DIR', self.tmp),):
            p = mock.patch(f'nightlane.core.{name}', val)
            p.start()
            self.addCleanup(p.stop)
        self.sent = []
        for target in ('nightlane.core.notify',):
            p = mock.patch(target, side_effect=lambda text, *a, **k: self.sent.append(text))
            p.start()
            self.addCleanup(p.stop)
        self.calls = []
        p = mock.patch('nightlane.core.finish', side_effect=lambda st, s, reason, summarize=False:
                       self.calls.append((reason, summarize)))
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch('nightlane.core.spawn_next_cycle', side_effect=lambda *a, **k: self.calls.append('next'))
        p.start()
        self.addCleanup(p.stop)
        self.goal = write(os.path.join(self.tmp, 'g.md'), GOAL.replace('- [ ] U4', '- [x] U4').replace(
            '- [ ] U5', '- [x] U5'))
        self.progress = write(os.path.join(self.tmp, 'p.md'), '# progress\n')

    def stop(self):
        st = {'status': 'running', 'goal': self.goal, 'progress': self.progress, 'cycle': 2, 'max_cycles': 9,
              'cycle_started': 0, 'deadline': '2099-01-01T00:00:00', 'max_agents': 3}
        with mock.patch('nightlane.core.surface', return_value='s1'), \
                mock.patch('nightlane.core.load', return_value=st), mock.patch('nightlane.core.save'), \
                mock.patch('nightlane.handoff.write_asks'):
            core.hook_stop({'last_assistant_message': 'U5 done.\nNIGHTLANE: CONTINUE', 'session_id': 'x'})

    def test_continue_with_only_waiting_units_ends_with_the_question(self):
        self.stop()
        self.assertEqual(self.calls, [(f'needs you: U1: {QUESTION}', True)])


if __name__ == '__main__':
    unittest.main()
