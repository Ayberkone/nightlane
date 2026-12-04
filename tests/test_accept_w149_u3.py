"""fix-accept U3 (W149): a walk-through on a temp lane repo — the gate rejects a unit twice (BLOCKED), the owner
accepts it, and then `status --all`, the report, the board and `verify` all agree that nothing waits on the owner.

Same shape as the owner's report: the agent ticks `done: <sha>, tests <sha>.`, the gate unticks it twice."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, shutil, subprocess, sys, tempfile, unittest

from nightlane import dashboard_data, decide, goalfile, report, rules  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TODAY = '2026-12-03'
TITLE = 'U2 Second thing, with text after the title.'
GOAL = f"""# goal

Verify-all: `true`

## Units

- [x] U1 First thing. done: {{u1}}
  - verify: `true`
- [ ] {TITLE}
  - verify: `true`
"""
FAIL = [{'unit': 'U2', 'ok': False, 'checks': [(False, 'tests', '2 new failures (test_x.T.test_a)')]}]


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True).stdout.strip()


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def write(path, text):
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)


class WalkThrough(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.state)
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(os.path.join(self.repo, 'plans'))
        git(self.repo, 'init', '-q', '-b', 'main')
        for k, v in (('commit.gpgsign', 'false'), ('core.hooksPath', os.devnull), ('user.name', 't'),
                     ('user.email', 't@example.com')):
            git(self.repo, 'config', k, v)
        self.goal = os.path.join(self.repo, 'plans', 'NIGHTLANE-walk.md')
        write(self.goal, '# goal\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'base')
        git(self.repo, 'checkout', '-qb', 'nightlane/walk')
        self.u1 = self.commit('a.txt', 'feat: U1 first')
        write(self.goal, GOAL.format(u1=self.u1))
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'goal')
        self.u2 = self.commit('b.txt', 'feat: U2 second')
        self.env = dict(os.environ, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_NO_NOTIFY='1',
                        PYTHONPATH=ROOT + os.pathsep + os.environ.get('PYTHONPATH', ''))
        self.env.pop('CMUX_SURFACE_ID', None)

    def commit(self, name, msg):
        write(os.path.join(self.repo, name), msg + '\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', msg)
        return git(self.repo, 'rev-parse', '--short=7', 'HEAD')

    def nl(self, *args):
        r = subprocess.run([sys.executable, '-m', 'nightlane', *args], capture_output=True, text=True,
                           env=self.env, cwd=self.repo)
        return r.returncode, r.stdout + r.stderr

    def tick(self):  # what the agent writes, as in the owner's report
        write(self.goal, read(self.goal).replace(f'- [ ] {TITLE}', f'- [x] {TITLE} done: {self.u2}, tests {self.u2}.'))

    def finish(self):
        """The lane ends the way the owner's did: its saved reason is the one the goal file gave at the time."""
        st = {'status': 'finished', 'goal': self.goal, 'branch': 'nightlane/walk', 'cycle': 7, 'max_cycles': 25,
              'finished_reason': decide.waiting_end(self.goal)}
        with open(os.path.join(self.state, 'SURF-WALK.json'), 'w') as f:
            json.dump(st, f)
        return st

    def screens(self, st):
        rc, status = self.nl('status', '--all')
        self.assertEqual(rc, 0, status)
        self.assertIn('NIGHTLANE-walk', status)  # the lane's own row
        rc, out = self.nl('verify', self.goal, '--json')
        self.assertIn(rc, (0, 1), out)
        ver = json.loads(out)
        return {'status': status, 'report': report.verdict(st, goalfile.parse_goal(self.goal))[0],
                'board': dashboard_data.lane_reason(st), 'verify': ver['summary']}

    def test_reject_twice_blocked_then_accept_every_screen_agrees(self):
        # 1. the gate rejects the tick twice: the second time blocks the unit
        self.tick()
        self.assertEqual([a['action'] for a in rules.apply(self.goal, FAIL, TODAY)], ['rejected'])
        self.assertIn(f'- [ ] {TITLE}\n', read(self.goal))  # the untick leaves no ", tests <sha>." fragment
        self.tick()
        self.assertEqual([a['action'] for a in rules.apply(self.goal, FAIL, TODAY)], ['blocked'])
        text = read(self.goal)
        self.assertIn(f'- [ ] {TITLE}\n', text)
        self.assertNotIn(', tests', text)
        self.assertEqual(text.count('REJECTED(nightlane)'), 2)
        self.assertIn('BLOCKED(nightlane): rejected twice', text)
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'progress: walk cycle 7')

        # 2. blocked: every screen says the owner is needed
        st = self.finish()
        s = self.screens(st)
        self.assertIn('needs you: U2', s['status'])
        self.assertEqual(s['report'], 'rulesblocked')
        self.assertIn('needs you: U2', s['board'])
        self.assertEqual((s['verify']['ticked'], s['verify']['open']), (1, 1))

        # 3. the owner accepts the unit
        rc, out = self.nl('accept', self.goal, 'U2', '--sha', self.u2)
        self.assertEqual(rc, 0, out)
        self.assertIn('VERIFIED', out)
        self.assertIn('ACCEPTED(owner)', out)
        self.assertIn('committed the goal file on nightlane/walk', out)
        self.assertEqual(git(self.repo, 'status', '--porcelain'), '')  # nothing left uncommitted
        self.assertTrue(git(self.repo, 'log', '-1', '--format=%s').startswith('settle: U2 accepted at'))
        text = read(self.goal)
        self.assertIn(f'- [x] {TITLE} done: {self.u2}\n', text)  # done: where a normal tick puts it
        self.assertNotIn('BLOCKED(nightlane)', text)
        self.assertEqual(text.count('REJECTED(nightlane)'), 2)  # kept as history
        self.assertIn(f'ACCEPTED(owner) {self.u2}', text)

        # 4. the same saved lane record: nothing says "needs you" any more, and all agree it is done
        s = self.screens(st)
        self.assertNotIn('needs you', s['status'])
        self.assertIn(decide.SETTLED, s['status'])
        self.assertIn('2/2 proven', s['status'])
        self.assertEqual(s['report'], 'done')
        self.assertEqual(s['board'], decide.SETTLED)
        v = s['verify']
        self.assertEqual((v['ticked'], v['open'], v['verified'], v['claimed'], v['ok']), (2, 0, 2, 0, True))
        self.assertEqual(goalfile.parse_goal(self.goal)['rules_blocked'], [])

        # 5. a later rejection counts again from the accept: one more is not a block
        self.assertEqual([a['action'] for a in rules.apply(self.goal, FAIL, TODAY)], ['rejected'])
        self.assertNotIn('BLOCKED(nightlane)', read(self.goal))


if __name__ == '__main__':
    unittest.main()
