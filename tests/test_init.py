"""`nightlane init` merges hooks next to existing ones, idempotently, with a backup."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import glob, json, os, shutil, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import init, plan  # noqa: E402

PAI = os.path.join(HERE, 'fixtures', 'settings-pai-style.json')
SUBS = [h[2] for h in init.HOOKS]


def read(path):
    with open(path) as f:
        return f.read()


class Merge(unittest.TestCase):
    def test_empty_settings_get_every_hook_and_the_statusline(self):
        new, changes = init.merge({}, 'nightlane')
        self.assertTrue(all(init.wired(new).values()))
        self.assertEqual(new['statusLine']['command'], 'nightlane statusline')
        self.assertEqual(new['hooks']['PreToolUse'][0]['matcher'], 'Agent|Task|Workflow')
        cmds = [h['command'] for h in new['hooks']['UserPromptSubmit'][0]['hooks']]
        self.assertEqual(cmds, ['nightlane hook-prompt', 'nightlane supervisor ensure'])
        self.assertEqual(len([c for c in changes if c.startswith('+')]), len(SUBS) + 1)
        self.assertNotIn('_nightlane', json.dumps(new))

    def test_existing_pai_style_hooks_survive_in_place_and_order(self):
        old = json.loads(read(PAI))
        new, _ = init.merge(old, 'nightlane')
        for ev, groups in old['hooks'].items():
            self.assertEqual(new['hooks'][ev][:len(groups)], groups, ev)  # untouched prefix, same order
        self.assertEqual(new['hooks']['SessionStart'], old['hooks']['SessionStart'])  # not an event we use
        self.assertEqual(new['statusLine'], old['statusLine'])  # their statusline is kept
        self.assertEqual(new['env'], old['env'])
        self.assertEqual(new['permissions'], old['permissions'])
        self.assertTrue(all(init.wired(new).values()))
        self.assertEqual(json.loads(read(PAI)), old)  # input not mutated

    def test_second_merge_is_a_no_op(self):
        once, _ = init.merge(json.loads(read(PAI)), 'nightlane')
        twice, changes = init.merge(once, 'nightlane')
        self.assertEqual(once, twice)
        self.assertFalse([c for c in changes if c.startswith('+')])

    def test_old_shim_and_module_spellings_count_as_wired(self):
        s = json.loads(read(os.path.join(ROOT, 'examples', 'claude-settings-hooks.json')))
        self.assertTrue(all(init.wired(s).values()))
        new, changes = init.merge(s, 'nightlane')
        self.assertEqual(new, s)
        s2 = {'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'python3 -m nightlane hook-stop'}]}]}}
        self.assertTrue(init.wired(s2)['hook-stop'])
        self.assertFalse(init.wired(s2)['hook-stopfail'])  # hook-stop must not match hook-stopfail…
        s3 = {'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'nightlane hook-stopfail'}]}]}}
        self.assertFalse(init.wired(s3)['hook-stop'])  # …nor the other way round
        self.assertFalse(init.wired({'hooks': {'Stop': [{'hooks': [{'command': 'other hook-stop'}]}]}})['hook-stop'])

    def test_partial_wiring_only_adds_what_is_missing(self):
        s = {'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': '/x/nightlane hook-stop'}]}]}}
        new, changes = init.merge(s, 'nightlane', statusline=False)
        self.assertEqual(len(new['hooks']['Stop']), 1)
        self.assertIn('+ hooks.StopFailure: hook-stopfail', changes)
        self.assertNotIn('statusLine', new)

    def test_malformed_hooks_raise(self):
        with self.assertRaises(ValueError):
            init.merge({'hooks': []}, 'nightlane')
        with self.assertRaises(ValueError):
            init.merge({'hooks': {'Stop': {}}}, 'nightlane')


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.proj = os.path.join(self.tmp, 'proj')
        os.makedirs(os.path.join(self.proj, '.git'))
        self.env = dict(os.environ, HOME=os.path.join(self.tmp, 'home'), PYTHONPATH=ROOT,
                        NIGHTLANE_STATE_DIR=os.path.join(self.tmp, 'state'), NIGHTLANE_NO_NOTIFY='1')
        self.env.pop('NIGHTLANE_GOAL_DIR', None)
        os.makedirs(self.env['HOME'])
        self.settings = os.path.join(self.proj, '.claude', 'settings.local.json')  # the default

    def run_(self, *args):
        return subprocess.run([sys.executable, '-m', 'nightlane', 'init', *args], capture_output=True, text=True,
                              env=self.env, cwd=self.proj, timeout=_fsutil.scaled(60))

    def put(self, text):
        os.makedirs(os.path.dirname(self.settings), exist_ok=True)
        with open(self.settings, 'w') as f:
            f.write(text)

    def test_clean_project(self):
        r = self.run_('--command', 'nightlane')
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        s = json.loads(read(self.settings))
        self.assertTrue(all(init.wired(s).values()))
        self.assertEqual(glob.glob(self.settings + '.nightlane-bak-*'), [])  # nothing to back up
        goal = os.path.join(self.proj, '.claude', 'plans', 'active', 'NIGHTLANE-main.md')
        self.assertEqual(read(goal), plan.for_lanes(init.fill_known(read(init.TEMPLATE), self.proj, goal), False))  # U3, U6
        self.assertNotIn('<repo>', read(goal))
        self.assertTrue(read(goal[:-3] + '-PROGRESS.md').startswith('# Nightlane progress'))
        self.assertFalse(os.path.exists(os.path.join(self.proj, '.gitignore')))  # never edited
        self.assertFalse(os.path.exists(os.path.join(self.proj, '.claude', 'settings.json')))
        self.assertIn('nightlane run .claude/plans/active/NIGHTLANE-main.md', r.stdout)  # U12: matches the README

    def test_pai_project_twice_backs_up_once_and_keeps_everything(self):
        original = read(PAI)
        self.put(original)
        with open(os.path.join(self.proj, '.gitignore'), 'w') as f:
            f.write('node_modules/')  # no trailing newline
        goal = os.path.join(self.proj, '.claude', 'plans', 'active', 'NIGHTLANE-main.md')
        os.makedirs(os.path.dirname(goal))
        with open(goal, 'w') as f:
            f.write('my goal\n')
        r = self.run_('--command', 'nightlane')
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        baks = glob.glob(self.settings + '.nightlane-bak-*')
        self.assertEqual(len(baks), 1)
        self.assertEqual(read(baks[0]), original)
        first = read(self.settings)
        old, new = json.loads(original), json.loads(first)
        for ev, groups in old['hooks'].items():
            self.assertEqual(new['hooks'][ev][:len(groups)], groups)
        self.assertEqual(read(goal), 'my goal\n')  # never overwritten
        self.assertIn('no starter written', r.stdout)
        self.assertEqual(os.listdir(os.path.dirname(goal)), ['NIGHTLANE-main.md'])  # no PROGRESS starter either
        r2 = self.run_('--command', 'nightlane')
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertIn('already wired', r2.stdout)
        self.assertEqual(read(self.settings), first)
        self.assertEqual(len(glob.glob(self.settings + '.nightlane-bak-*')), 1)
        self.assertEqual(read(os.path.join(self.proj, '.gitignore')), 'node_modules/')  # untouched

    def test_invalid_json_is_refused_untouched(self):
        self.put('{ "hooks": { // a comment\n }')
        r = self.run_()
        self.assertEqual(r.returncode, 1)
        self.assertIn('not valid JSON', r.stdout)
        self.assertEqual(read(self.settings), '{ "hooks": { // a comment\n }')
        self.assertFalse(os.path.exists(os.path.join(self.proj, '.claude', 'plans')))
        self.assertEqual(glob.glob(self.settings + '.nightlane-bak-*'), [])

    def test_dry_run_writes_nothing(self):
        r = self.run_('--dry-run')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('+ hooks.Stop: hook-stop', r.stdout)
        self.assertEqual(os.listdir(self.proj), ['.git'])

    def test_global_writes_home_settings_and_no_gitignore(self):
        r = self.run_('--global', '--no-goal', '--command', 'nightlane')
        self.assertEqual(r.returncode, 0, r.stderr)
        s = json.loads(read(os.path.join(self.env['HOME'], '.claude', 'settings.json')))
        self.assertTrue(all(init.wired(s).values()))
        self.assertEqual(os.listdir(self.proj), ['.git'])

    def test_default_command_runs_the_hooks(self):
        """The written command must actually execute (here: no `nightlane` on PATH → interpreter + package)."""
        self.env['PATH'] = '/usr/bin:/bin'
        r = self.run_('--no-goal')
        self.assertEqual(r.returncode, 0, r.stderr)
        cmd = json.loads(read(self.settings))['hooks']['Stop'][0]['hooks'][0]['command']
        self.assertTrue(cmd.endswith(' hook-stop'), cmd)
        h = subprocess.run(cmd, shell=True, input='{}', capture_output=True, text=True, env=self.env,
                           cwd=self.proj, timeout=_fsutil.scaled(60))
        self.assertEqual(h.returncode, 0, h.stderr)

    def test_bad_name(self):
        self.assertEqual(self.run_('--name', '../x').returncode, 2)

    def test_template_matches_the_example(self):
        self.assertEqual(read(init.TEMPLATE),
                         read(os.path.join(ROOT, 'examples', 'goal-template.md')))



class W59LocalByDefault(unittest.TestCase):
    """Hooks hold the home path → the local settings file by default, kept out of git without editing .gitignore;
    no starter goal when the project already has goal files."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.proj = os.path.join(self.tmp, 'proj')
        os.makedirs(self.proj)
        self.env = dict(os.environ, HOME=os.path.join(self.tmp, 'home'), PYTHONPATH=ROOT,
                        NIGHTLANE_STATE_DIR=os.path.join(self.tmp, 'state'), NIGHTLANE_NO_NOTIFY='1',
                        GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')
        self.env.pop('NIGHTLANE_GOAL_DIR', None)
        os.makedirs(self.env['HOME'])
        self.git('init', '-q')
        with open(os.path.join(self.proj, '.gitignore'), 'w') as f:
            f.write('build/\n')
        self.git('add', '-A')
        self.git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'init')

    def git(self, *args):
        return subprocess.run(['git', '-C', self.proj, *args], capture_output=True, text=True, env=self.env,
                              check=True).stdout

    def run_(self, *args):
        return subprocess.run([sys.executable, '-m', 'nightlane', 'init', '--command', 'nightlane', *args],
                              capture_output=True, text=True, env=self.env, cwd=self.proj, timeout=_fsutil.scaled(60))

    def test_local_file_is_excluded_not_gitignored(self):
        r = self.run_('--no-goal')
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn('hooks in .claude/settings.local.json', r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.proj, '.claude', 'settings.json')))
        self.assertEqual(read(os.path.join(self.proj, '.gitignore')), 'build/\n')
        self.assertEqual(self.git('status', '--porcelain'), '')
        self.assertIn('/.claude/settings.local.json', read(os.path.join(self.proj, '.git', 'info', 'exclude')))
        r2 = self.run_('--no-goal', '--no-allow')  # a second change: the backup is excluded too
        self.assertEqual(r2.returncode, 0, r2.stderr + r2.stdout)
        self.assertEqual(self.git('status', '--porcelain'), '')

    def test_already_ignored_adds_nothing(self):
        with open(os.path.join(self.proj, '.gitignore'), 'a') as f:
            f.write('.claude/settings.local.json*\n')
        r = self.run_('--no-goal')
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertNotIn('info/exclude', r.stdout)
        self.assertNotIn('settings.local', read(os.path.join(self.proj, '.git', 'info', 'exclude')))

    def test_shared_writes_settings_json_on_purpose(self):
        r = self.run_('--shared', '--no-goal')
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertTrue(all(init.wired(json.loads(read(os.path.join(self.proj, '.claude', 'settings.json'))))
                            .values()))
        self.assertFalse(os.path.exists(os.path.join(self.proj, '.claude', 'settings.local.json')))
        self.assertIn('home folder', r.stdout)
        self.assertIn('?? .claude/', self.git('status', '--porcelain'))  # meant to be committed: not excluded

    def test_shared_and_global_together_is_refused(self):
        self.assertEqual(self.run_('--shared', '--global').returncode, 2)

    def test_no_starter_when_goal_files_exist(self):
        with open(os.path.join(self.proj, 'NIGHTLANE-wave1.md'), 'w') as f:
            f.write('# mine\n')
        r = self.run_()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn('no starter written', r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.proj, '.claude', 'plans')))
        r2 = self.run_('--name', 'extra')  # asked for by name: written
        self.assertTrue(os.path.isfile(os.path.join(self.proj, '.claude', 'plans', 'active', 'NIGHTLANE-extra.md')))

if __name__ == '__main__':
    unittest.main()
