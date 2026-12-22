"""A walk-through of launch-check.md's two repros (Ask(manager) 2 and 3) on the branch, run the way a
stranger runs them: `python -m nightlane verify` (headline, --strict, --json), the Action's entry `python -m nightlane.gha`
with strict off and on, and `python -m nightlane accept` (the goal-only commit refused, then --force). Plus the
CHANGELOG lines under Unreleased."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import _changelog  # noqa: E402
import json, os, shutil, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from test_verify import git  # noqa: E402


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


class WalkThrough(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, 'home')
        os.makedirs(self.home)
        self.env = dict(os.environ, HOME=self.home, PYTHONPATH=ROOT, NO_COLOR='1')
        self.r = os.path.join(self.tmp, 'r')
        os.makedirs(self.r)
        git(self.r, 'init', '-q')
        git(self.r, 'config', 'commit.gpgsign', 'false')
        git(self.r, 'config', 'core.hooksPath', os.devnull)
        self.add('a', 'init')

    def add(self, name, msg):
        with open(os.path.join(self.r, name), 'w', encoding='utf-8') as f:
            f.write(name + '\n')
        git(self.r, 'add', name)
        git(self.r, 'commit', '-qm', msg)
        return git(self.r, 'rev-parse', '--short', 'HEAD').strip()

    def repro2(self):
        """launch-check.md Ask(manager) 2, step by step: U1 and U2 share a sha, U3's commit is on a side branch."""
        s1 = self.add('b', 'feat: U1 b')
        git(self.r, 'checkout', '-qb', 'side')
        s3 = self.add('c', 'feat: U3 c')
        git(self.r, 'checkout', '-q', '-')
        with open(os.path.join(self.r, 'GOAL.md'), 'w', encoding='utf-8') as f:
            f.write(f'# G\n\n- [x] U1 one\n  - done: {s1}\n- [x] U2 two\n  - done: {s1}\n- [x] U3 three\n  - done: {s3}\n')
        git(self.r, 'add', 'GOAL.md')
        git(self.r, 'commit', '-qm', 'chore: goal')

    def repro3(self):
        """Ask(manager) 3, in the repo above: add U4 in a commit that only edits the goal file."""
        with open(os.path.join(self.r, 'GOAL.md'), 'a', encoding='utf-8') as f:
            f.write('- [ ] U4 four\n')
        git(self.r, 'commit', '-qam', 'chore: goal 2')
        return git(self.r, 'rev-parse', '--short', 'HEAD').strip()

    def run_nl(self, *args, module='nightlane', env=None):
        p = subprocess.run([sys.executable, '-m', module, *args], cwd=self.r, env=env or self.env,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                           timeout=_fsutil.scaled(120))
        return p.returncode, p.stdout, p.stderr

    def action(self, **ap):
        rt = os.path.join(self.tmp, 'rt')
        os.makedirs(rt, exist_ok=True)
        env = dict(self.env, AP_GOAL='GOAL.md', GITHUB_WORKSPACE=self.r, RUNNER_TEMP=rt,
                   GITHUB_OUTPUT=os.path.join(rt, 'out'), GITHUB_STEP_SUMMARY=os.path.join(rt, 'sum'))
        env.update({'AP_' + k.upper(): v for k, v in ap.items()})
        rc, out, err = self.run_nl(module='nightlane.gha', env=env)
        return rc, out + err

    # -- Ask(manager) 2: the verify headline, --strict, --json, the Action --
    def test_repro2_headline_never_reads_as_a_clean_pass(self):
        self.repro2()
        rc, out, err = self.run_nl('verify', 'GOAL.md')
        self.assertEqual(rc, 0, err)  # plain verify keeps today's exit code
        head = out.splitlines()[0]
        self.assertEqual(head, '! 3/3 ticks found in git, 3 suspicious — see the flags below')
        self.assertNotIn('✓', head)
        self.assertNotIn('every unit is done', out)
        self.assertIn('! suspicious: same sha as U2', out)
        self.assertIn("not in HEAD's history", out)

    def test_repro2_strict_exits_1(self):
        self.repro2()
        rc, out, err = self.run_nl('verify', 'GOAL.md', '--strict')
        self.assertEqual(rc, 1)
        self.assertIn('--strict: 3 suspicious ticks', err)

    def test_repro2_json_counts_suspicious(self):
        self.repro2()
        rc, out, _ = self.run_nl('verify', 'GOAL.md', '--json')
        self.assertEqual(rc, 0)
        data = json.loads(out)
        doc = data[0] if isinstance(data, list) else data
        self.assertEqual(doc['summary']['suspicious'], 3)
        self.assertTrue(all(u['suspicious'] for u in doc['units'] if u.get('ticked', True)))

    def test_repro2_action_strict_off_warns_and_passes(self):
        self.repro2()
        rc, log = self.action()
        self.assertEqual(rc, 0, log)
        self.assertIn('title=suspicious U1::', log)
        self.assertNotIn('::error', log)
        summ = read(os.path.join(self.tmp, 'rt', 'sum'))
        self.assertIn('3/3 ticks found in git, 3 suspicious', summ)

    def test_repro2_action_strict_on_fails(self):
        self.repro2()
        rc, log = self.action(strict='true')
        self.assertEqual(rc, 1, log)
        self.assertIn('::error title=nightlane verify::strict: 3 suspicious ticks', log)

    # -- Ask(manager) 3: accept a goal-only commit --
    def test_repro3_accept_refuses_then_force_prints_the_flag(self):
        self.repro2()
        g2 = self.repro3()
        before = read(os.path.join(self.r, 'GOAL.md'))
        rc, out, err = self.run_nl('accept', 'GOAL.md', 'U4', '--sha', g2)
        self.assertEqual(rc, 1)
        self.assertEqual(read(os.path.join(self.r, 'GOAL.md')), before)
        self.assertNotIn('VERIFIED', out + err)
        self.assertEqual(len(err.strip().splitlines()), 1, err)
        self.assertIn('only touches the goal/progress files', err)
        self.assertIn(f'nightlane accept GOAL.md U4 --sha {g2} --force', err)

        rc, out, err = self.run_nl('accept', 'GOAL.md', 'U4', '--sha', g2, '--force')
        self.assertEqual(rc, 0, err)
        self.assertNotIn('git proves it: VERIFIED', out)
        self.assertIn('! suspicious: only touches the goal/progress files', out)
        self.assertIn('- [x] U4 four', read(os.path.join(self.r, 'GOAL.md')))

        rc, out, _ = self.run_nl('verify', 'GOAL.md')
        self.assertEqual(rc, 0)
        self.assertIn('! 4/4 ticks found in git, 4 suspicious', out)
        self.assertNotIn('every unit is done', out)
        self.assertEqual(self.run_nl('verify', 'GOAL.md', '--strict')[0], 1)

    # -- the control: a clean goal still reads as a pass, strict or not --
    def test_clean_goal_is_unchanged(self):
        s1 = self.add('b', 'feat: U1 b')
        with open(os.path.join(self.r, 'GOAL.md'), 'w', encoding='utf-8') as f:
            f.write(f'# G\n\n- [x] U1 one\n  - done: {s1}\n')
        git(self.r, 'add', 'GOAL.md')
        git(self.r, 'commit', '-qm', 'chore: goal')
        rc, out, _ = self.run_nl('verify', 'GOAL.md', '--strict')
        self.assertEqual(rc, 0)
        self.assertIn('✓ 1/1 ticks proven by git; every unit is done', out)
        self.assertEqual(self.action(strict='true')[0], 0)


class Changelog(unittest.TestCase):
    def test_unreleased_names_the_three_fixes(self):
        t = read(os.path.join(ROOT, 'CHANGELOG.md'))
        unreleased = _changelog.current(t)
        for word in ('suspicious', '--strict', '`strict`', '--force', 'nightlane accept'):
            self.assertIn(word, unreleased, word)


if __name__ == '__main__':
    unittest.main()
