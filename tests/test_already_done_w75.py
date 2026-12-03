"""W75: never build what is already built.

A side finding one lane left "open for the manager" was fixed and shipped by a second lane, but the first lane's note
still read open, so a fresh session was sent to build it again. Lanes now check before building, tick a unit whose
work is already on the base with `already done: <sha>` (accepted by the tick checks and `nightlane verify` when that
commit is in the lane's history), and close the source note in their own branch. The manager's wake prompt says the
same for open items."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  clean NIGHTLANE_* env
import argparse, os, shutil, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
from nightlane import decide, goalfile, plan, rules, run, verify  # noqa: E402


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)


def flat(text):
    return ' '.join(text.split())


def goal_text(line):
    return f'# g\n\n## Units\n\n{line}\n- [ ] U2 Later.\n'


class TheRuleIsEverywhere(unittest.TestCase):
    def test_rule_says_check_tick_and_close(self):
        r = decide.ALREADY_DONE
        for part in ('Check before you build', 'git log', "other lanes' progress files", 'do not redo',
                     'already done: <sha>', 'CLOSED: <item>', 'in your branch'):
            self.assertIn(part, r)
        self.assertNotIn('\n', r)
        self.assertNotIn('`', r, 'the first prompt keeps exactly one backticked command')

    def test_templates_plan_and_first_prompt_carry_it(self):
        for rel in ('nightlane/templates/goal-template.md', 'examples/goal-template.md'):
            with open(os.path.join(HERE, '..', rel)) as f:
                text = flat(f.read())  # fix-first-run U6: the solo half, and the other half in the lanes block
                self.assertIn(flat(decide.ALREADY_DONE_SOLO), text, rel)
                self.assertIn(flat(decide.ALREADY_DONE_LANES), text, rel)
        md = plan.render('add a login page', 'make test', branch='nightlane/x', repo_name='app', multi=True)
        self.assertIn('- ' + decide.ALREADY_DONE_SOLO, md.splitlines())
        self.assertIn('- ' + decide.ALREADY_DONE_LANES, md.splitlines())
        self.assertEqual(plan.validate(md), [])
        ns = argparse.Namespace(for_='1h', until=None, max_cycles=25, max_agents=3, max_tokens=None, max_cost=None,
                                allow_push=False)
        p = run.first_prompt(ns, '/g.md', 'tmux', 'nightlane')
        self.assertIn(decide.ALREADY_DONE, p)
        self.assertEqual(p.count('`nightlane start'), 1)

    def test_manager_wake_prompt_checks_open_items(self):
        with open(os.path.join(HERE, '..', 'nightlane', 'supervisor.py')) as f:
            src = flat(f.read())
        self.assertIn('not already done on the base or taken by a running lane', src)


class Parse(unittest.TestCase):
    def test_already_done_is_a_sha_and_a_flag(self):
        u = goalfile.parse_goal_text(goal_text('- [x] U1 Gate the popup. already done: abc1234'))['units'][0]
        self.assertEqual(u['sha'], 'abc1234')
        self.assertTrue(u['already'])
        u = goalfile.parse_goal_text(goal_text('- [x] U1 Gate the popup. done: abc1234'))['units'][0]
        self.assertFalse(u['already'])


class Repo(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp(prefix='nl-w75-')
        self.addCleanup(shutil.rmtree, self.repo, True)
        git(self.repo, 'init', '-q', '-b', 'main')
        git(self.repo, 'config', 'user.email', 't@example.com')
        git(self.repo, 'config', 'user.name', 't')
        write(os.path.join(self.repo, 'a.txt'), 'bad\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', 'start')
        write(os.path.join(self.repo, 'a.txt'), 'good\n')
        git(self.repo, 'commit', '-qam', 'fix a (another lane)')
        self.fix = git(self.repo, 'rev-parse', 'HEAD')
        self.goal = os.path.join(self.repo, 'GOAL.md')
        write(self.goal, goal_text('- [ ] U1 Make a.txt good.'))
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', 'goal')
        self.lane_start = git(self.repo, 'rev-parse', 'HEAD')

    def unit(self, line):
        write(self.goal, goal_text(line))
        return goalfile.parse_goal(self.goal)['units'][0]

    def test_tick_check_accepts_a_commit_already_on_the_base(self):
        ok, rule, detail = rules.check_commit(self.repo, self.unit(f'- [x] U1 Make a.txt good. already done: '
                                                                    f'{self.fix[:7]}'), 'GOAL.md', self.lane_start)
        self.assertTrue(ok, detail)
        self.assertIn('already done before the lane', detail)

    def test_a_plain_done_with_an_old_commit_still_fails(self):
        ok, _, detail = rules.check_commit(self.repo, self.unit(f'- [x] U1 Make a.txt good. done: {self.fix[:7]}'),
                                           'GOAL.md', self.lane_start)
        self.assertFalse(ok)
        self.assertIn('older than the lane', detail)

    def test_verify_marks_it_verified_with_a_note(self):
        self.unit(f'- [x] U1 Make a.txt good. already done: {self.fix[:7]}')
        r = verify.audit(self.goal, self.repo)
        row = r['units'][0]
        self.assertEqual(row['status'], 'VERIFIED', row)
        self.assertIn('already done', row['note'])
        self.unit(f'- [x] U1 Make a.txt good. done: {self.fix[:7]}')
        self.assertEqual(verify.audit(self.goal, self.repo)['units'][0]['status'], 'CLAIMED')


if __name__ == '__main__':
    unittest.main()
