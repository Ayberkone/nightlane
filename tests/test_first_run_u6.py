"""fix-first-run U6: the goal template is for one person by default.

The rules that only matter when several lanes of one repo run at once (other lanes' progress files, the handoff file,
the manager / `**Ask(manager):**`, `nightlane-test-` tab names) sit in an opt-in "Several lanes at once" block.
`plan` and `init` keep it only with `--multi` or when another lane of the repo is running; the solo HARD RULES fit
on one screen.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib, io, os, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, ROOT)
from nightlane import decide, init, plan, plancheck, run  # noqa: E402

LANE_WORDS = ('manager', "other lanes' progress", 'handoff', 'nightlane-test-', 'Several lanes')
SCREEN = 24  # lines


def flat(s):
    return ' '.join(s.split())


def hard_rules(md):
    return md.split('## HARD RULES', 1)[1].split('\n## ', 1)[0]


def read(p):
    with open(p, encoding='utf-8') as f:
        return f.read()


class Template(unittest.TestCase):
    def setUp(self):
        self.text = read(init.TEMPLATE)

    def test_the_example_is_the_template(self):
        self.assertEqual(self.text, read(os.path.join(ROOT, 'examples', 'goal-template.md')))

    def test_solo_has_no_lane_rules_and_fits_one_screen(self):
        solo = plan.for_lanes(self.text, False)
        for w in LANE_WORDS:
            self.assertNotIn(w, solo)
        self.assertNotIn('<!--  several', solo)
        self.assertNotIn('several lanes', solo)
        self.assertLessEqual(len(hard_rules(solo).strip().splitlines()), SCREEN)
        self.assertIn(flat(decide.ALREADY_DONE_SOLO), flat(solo))
        self.assertIn(flat(plan.OUTSIDE_WAIT), flat(hard_rules(solo)))
        self.assertIn(flat(decide.RULE), flat(hard_rules(solo)))
        self.assertNotIn('\n\n\n', solo)

    def test_multi_keeps_the_block_without_its_comment_lines(self):
        multi = plan.for_lanes(self.text, True)
        self.assertIn(plan.LANES_HEAD, hard_rules(multi))
        for r in plan.LANES_RULES:  # the template block and plan.render say the same thing
            self.assertIn(flat(r), flat(hard_rules(multi)))
        self.assertIn('**Ask(manager):**', multi.split('PROGRESS block format', 1)[1])
        self.assertNotIn('several lanes:', multi)
        self.assertNotIn('\n\n\n', multi)

    def test_solo_and_multi_still_parse_and_have_no_new_placeholder(self):
        for multi in (False, True):
            t = plan.for_lanes(self.text, multi)
            self.assertEqual(plancheck.placeholder(t), plancheck.placeholder(self.text))


class Render(unittest.TestCase):
    def test_solo_by_default(self):
        md = plan.render('add a login page', 'make test', branch='nightlane/x', repo_name='app')
        for w in LANE_WORDS:
            self.assertNotIn(w, md)
        self.assertIn('- ' + decide.ALREADY_DONE_SOLO, md.splitlines())
        self.assertLessEqual(len(hard_rules(md).strip().splitlines()), SCREEN)
        self.assertEqual(plan.validate(md), [])

    def test_multi_adds_the_block(self):
        md = plan.render('add a login page', 'make test', branch='nightlane/x', repo_name='app', multi=True)
        hard = hard_rules(md)
        self.assertIn(plan.LANES_HEAD, hard)
        for r in plan.LANES_RULES:
            self.assertIn('- ' + r, hard.splitlines())
        self.assertIn(plan.LANES_PROGRESS, md)
        self.assertEqual(plan.validate(md), [])


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, 'home'); os.makedirs(self.home)
        self.repo = os.path.join(self.tmp, 'toy'); os.makedirs(self.repo)
        subprocess.run(['git', 'init', '-q', '-b', 'main', self.repo], check=True)
        subprocess.run(['git', '-C', self.repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q',
                        '--allow-empty', '-m', 'init'], check=True)
        envp = mock.patch.dict(os.environ, HOME=self.home, NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_LANG='en',
                               NIGHTLANE_PLAN_AGENT='off')
        envp.start(); self.addCleanup(envp.stop)
        cwd = os.getcwd(); os.chdir(self.repo); self.addCleanup(os.chdir, cwd)

    def plan(self, *args, live=False):
        out = io.StringIO()
        with mock.patch.object(run, 'project_lane_live', return_value=live), contextlib.redirect_stderr(io.StringIO()):
            rc = plan.cli(['add a login page', '--repo', self.repo, '--verify', 'true', '--name', 'login', *args], out=out)
        self.assertEqual(rc, 0)
        goal = os.path.join(self.repo, '.claude', 'plans', 'active', 'NIGHTLANE-login.md')
        return read(goal), out.getvalue()

    def test_plan_solo(self):
        md, out = self.plan()
        self.assertNotIn(plan.LANES_HEAD, md)
        self.assertNotIn('Several lanes', out)

    def test_plan_multi_flag(self):
        md, out = self.plan('--multi')
        self.assertIn(plan.LANES_HEAD, md)
        self.assertIn('+ "Several lanes at once" rules (--multi)', out)

    def test_plan_another_lane_running(self):
        md, out = self.plan(live=True)
        self.assertIn(plan.LANES_HEAD, md)
        self.assertIn('another lane of this repo is running', out)

    def init(self, *args, live=False):
        out = io.StringIO()
        with mock.patch.object(run, 'project_lane_live', return_value=live), contextlib.redirect_stdout(out):
            rc = init.cli([self.repo, '--command', 'nightlane', '--no-allow', *args])
        self.assertEqual(rc, 0, out.getvalue())
        return read(os.path.join(self.repo, '.claude', 'plans', 'active', 'NIGHTLANE-main.md')), out.getvalue()

    def test_init_solo(self):
        md, out = self.init()
        for w in LANE_WORDS:
            self.assertNotIn(w, md)
        self.assertNotIn('Several lanes', out)

    def test_init_multi(self):
        md, out = self.init('--multi')
        self.assertIn(plan.LANES_HEAD, md)
        self.assertIn('"Several lanes at once" rules: --multi', out)

    def test_init_another_lane_running(self):
        md, out = self.init(live=True)
        self.assertIn(plan.LANES_HEAD, md)
        self.assertIn('another lane of this repo is running', out)


if __name__ == '__main__':
    unittest.main()
