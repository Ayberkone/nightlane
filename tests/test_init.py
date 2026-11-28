"""v3 U9a: `autopilot init` merges hooks next to existing ones, idempotently, with a backup."""
import glob, json, os, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from autopilot import init  # noqa: E402

PAI = os.path.join(HERE, 'fixtures', 'settings-pai-style.json')
SUBS = [h[2] for h in init.HOOKS]


def read(path):
    with open(path) as f:
        return f.read()


class Merge(unittest.TestCase):
    def test_empty_settings_get_every_hook_and_the_statusline(self):
        new, changes = init.merge({}, 'autopilot')
        self.assertTrue(all(init.wired(new).values()))
        self.assertEqual(new['statusLine']['command'], 'autopilot statusline')
        self.assertEqual(new['hooks']['PreToolUse'][0]['matcher'], 'Agent|Task|Workflow')
        cmds = [h['command'] for h in new['hooks']['UserPromptSubmit'][0]['hooks']]
        self.assertEqual(cmds, ['autopilot hook-prompt', 'autopilot supervisor ensure'])
        self.assertEqual(len([c for c in changes if c.startswith('+')]), len(SUBS) + 1)
        self.assertNotIn('_autopilot', json.dumps(new))

    def test_existing_pai_style_hooks_survive_in_place_and_order(self):
        old = json.loads(read(PAI))
        new, _ = init.merge(old, 'autopilot')
        for ev, groups in old['hooks'].items():
            self.assertEqual(new['hooks'][ev][:len(groups)], groups, ev)  # untouched prefix, same order
        self.assertEqual(new['hooks']['SessionStart'], old['hooks']['SessionStart'])  # not an event we use
        self.assertEqual(new['statusLine'], old['statusLine'])  # their statusline is kept
        self.assertEqual(new['env'], old['env'])
        self.assertEqual(new['permissions'], old['permissions'])
        self.assertTrue(all(init.wired(new).values()))
        self.assertEqual(json.loads(read(PAI)), old)  # input not mutated

    def test_second_merge_is_a_no_op(self):
        once, _ = init.merge(json.loads(read(PAI)), 'autopilot')
        twice, changes = init.merge(once, 'autopilot')
        self.assertEqual(once, twice)
        self.assertFalse([c for c in changes if c.startswith('+')])

    def test_old_shim_and_module_spellings_count_as_wired(self):
        s = json.loads(read(os.path.join(ROOT, 'examples', 'claude-settings-hooks.json')))
        self.assertTrue(all(init.wired(s).values()))
        new, changes = init.merge(s, 'autopilot')
        self.assertEqual(new, s)
        s2 = {'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'python3 -m autopilot hook-stop'}]}]}}
        self.assertTrue(init.wired(s2)['hook-stop'])
        self.assertFalse(init.wired(s2)['hook-stopfail'])  # hook-stop must not match hook-stopfail…
        s3 = {'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'autopilot hook-stopfail'}]}]}}
        self.assertFalse(init.wired(s3)['hook-stop'])  # …nor the other way round
        self.assertFalse(init.wired({'hooks': {'Stop': [{'hooks': [{'command': 'other hook-stop'}]}]}})['hook-stop'])

    def test_partial_wiring_only_adds_what_is_missing(self):
        s = {'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': '/x/autopilot hook-stop'}]}]}}
        new, changes = init.merge(s, 'autopilot', statusline=False)
        self.assertEqual(len(new['hooks']['Stop']), 1)
        self.assertIn('+ hooks.StopFailure: hook-stopfail', changes)
        self.assertNotIn('statusLine', new)

    def test_malformed_hooks_raise(self):
        with self.assertRaises(ValueError):
            init.merge({'hooks': []}, 'autopilot')
        with self.assertRaises(ValueError):
            init.merge({'hooks': {'Stop': {}}}, 'autopilot')


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.proj = os.path.join(self.tmp, 'proj')
        os.makedirs(os.path.join(self.proj, '.git'))
        self.env = dict(os.environ, HOME=os.path.join(self.tmp, 'home'), PYTHONPATH=ROOT,
                        AUTOPILOT_STATE_DIR=os.path.join(self.tmp, 'state'), AUTOPILOT_NO_NOTIFY='1')
        self.env.pop('AUTOPILOT_GOAL_DIR', None)
        os.makedirs(self.env['HOME'])
        self.settings = os.path.join(self.proj, '.claude', 'settings.json')

    def run_(self, *args):
        return subprocess.run([sys.executable, '-m', 'autopilot', 'init', *args], capture_output=True, text=True,
                              env=self.env, cwd=self.proj, timeout=60)

    def put(self, text):
        os.makedirs(os.path.dirname(self.settings), exist_ok=True)
        with open(self.settings, 'w') as f:
            f.write(text)

    def test_clean_project(self):
        r = self.run_('--command', 'autopilot')
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        s = json.loads(read(self.settings))
        self.assertTrue(all(init.wired(s).values()))
        self.assertEqual(glob.glob(self.settings + '.autopilot-bak-*'), [])  # nothing to back up
        goal = os.path.join(self.proj, '.claude', 'plans', 'active', 'AUTOPILOT-main.md')
        self.assertEqual(read(goal), read(init.TEMPLATE))
        self.assertTrue(read(goal[:-3] + '-PROGRESS.md').startswith('# Autopilot progress'))
        self.assertIn(init.BACKUP_GLOB, read(os.path.join(self.proj, '.gitignore')).splitlines())
        self.assertIn('autopilot run .claude/plans/active/AUTOPILOT-main.md', r.stdout)  # U12: matches the README

    def test_pai_project_twice_backs_up_once_and_keeps_everything(self):
        original = read(PAI)
        self.put(original)
        with open(os.path.join(self.proj, '.gitignore'), 'w') as f:
            f.write('node_modules/')  # no trailing newline
        goal = os.path.join(self.proj, '.claude', 'plans', 'active', 'AUTOPILOT-main.md')
        os.makedirs(os.path.dirname(goal))
        with open(goal, 'w') as f:
            f.write('my goal\n')
        r = self.run_('--command', 'autopilot')
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        baks = glob.glob(self.settings + '.autopilot-bak-*')
        self.assertEqual(len(baks), 1)
        self.assertEqual(read(baks[0]), original)
        first = read(self.settings)
        old, new = json.loads(original), json.loads(first)
        for ev, groups in old['hooks'].items():
            self.assertEqual(new['hooks'][ev][:len(groups)], groups)
        self.assertEqual(read(goal), 'my goal\n')  # never overwritten
        self.assertIn('exists, kept', r.stdout)
        r2 = self.run_('--command', 'autopilot')
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertIn('already wired', r2.stdout)
        self.assertEqual(read(self.settings), first)
        self.assertEqual(len(glob.glob(self.settings + '.autopilot-bak-*')), 1)
        gi = read(os.path.join(self.proj, '.gitignore'))
        self.assertTrue(gi.startswith('node_modules/\n'))
        self.assertEqual(gi.count(init.BACKUP_GLOB), 1)

    def test_invalid_json_is_refused_untouched(self):
        self.put('{ "hooks": { // a comment\n }')
        r = self.run_()
        self.assertEqual(r.returncode, 1)
        self.assertIn('not valid JSON', r.stdout)
        self.assertEqual(read(self.settings), '{ "hooks": { // a comment\n }')
        self.assertFalse(os.path.exists(os.path.join(self.proj, '.claude', 'plans')))
        self.assertEqual(glob.glob(self.settings + '.autopilot-bak-*'), [])

    def test_dry_run_writes_nothing(self):
        r = self.run_('--dry-run')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('+ hooks.Stop: hook-stop', r.stdout)
        self.assertEqual(os.listdir(self.proj), ['.git'])

    def test_global_writes_home_settings_and_no_gitignore(self):
        r = self.run_('--global', '--no-goal', '--command', 'autopilot')
        self.assertEqual(r.returncode, 0, r.stderr)
        s = json.loads(read(os.path.join(self.env['HOME'], '.claude', 'settings.json')))
        self.assertTrue(all(init.wired(s).values()))
        self.assertEqual(os.listdir(self.proj), ['.git'])

    def test_default_command_runs_the_hooks(self):
        """The written command must actually execute (here: no `autopilot` on PATH → interpreter + package)."""
        self.env['PATH'] = '/usr/bin:/bin'
        r = self.run_('--no-goal')
        self.assertEqual(r.returncode, 0, r.stderr)
        cmd = json.loads(read(self.settings))['hooks']['Stop'][0]['hooks'][0]['command']
        self.assertTrue(cmd.endswith(' hook-stop'), cmd)
        h = subprocess.run(cmd, shell=True, input='{}', capture_output=True, text=True, env=self.env,
                           cwd=self.proj, timeout=60)
        self.assertEqual(h.returncode, 0, h.stderr)

    def test_bad_name(self):
        self.assertEqual(self.run_('--name', '../x').returncode, 2)

    def test_template_matches_the_example(self):
        self.assertEqual(read(init.TEMPLATE),
                         read(os.path.join(ROOT, 'examples', 'goal-template.md')))


if __name__ == '__main__':
    unittest.main()
