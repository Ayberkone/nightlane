"""Launch copy U4: a skeptical read of the posts. Every command a post names exists today, the toy catch the posts
tell is what `nightlane verify` really prints, nothing private is in docs/launch, and the kit's README is current."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAUNCH = os.path.join(ROOT, 'docs', 'launch')
POSTS = ('linkedin.md', 'x-thread.md', 'show-hn.md', 'reddit-claudeai.md', 'blog-nights.md')
MARKER = '<!-- facts: docs/launch/facts.md -->'
LOCAL_PATH = re.compile(r'/Users/|/home/\w|/private/|C:\\\\Users|\.claude/projects')


def _read(*parts):
    with open(os.path.join(*parts), encoding='utf-8') as f:
        return f.read()


def guard_names():
    """The private names the repo's public-safety test (tests/test_config.py) guards, built the same way it builds
    them (split strings, so this file holds none of them either)."""
    src = _read(ROOT, 'tests', 'test_config.py')
    names = [a + b for a, b in re.findall(r"assertNotIn\('(\w+)' \+ '(\w+)'", src)]
    return names


def launch_texts():
    for name in sorted(os.listdir(LAUNCH)):
        if name.endswith(('.md', '.py', '.tape')):
            yield name, _read(LAUNCH, name)


def nightlane(*args, home):
    env = dict(os.environ, HOME=home, NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_NO_NOTIFY='1', PYTHONPATH=ROOT)
    return subprocess.run([sys.executable, '-m', 'nightlane'] + list(args), cwd=ROOT, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=120)


class NothingPrivate(unittest.TestCase):
    def test_the_guard_list_is_found(self):
        self.assertTrue(guard_names(), 'tests/test_config.py guard list not found: update guard_names()')

    def test_no_guarded_name_or_local_path_in_docs_launch(self):
        names = guard_names()
        for name, text in launch_texts():
            low = text.lower()
            for g in names:
                self.assertNotIn(g, low, name)
            self.assertIsNone(LOCAL_PATH.search(text), name)

    def test_local_path_check_catches_a_home_dir(self):
        self.assertTrue(LOCAL_PATH.search('see /Users/someone/x'))
        self.assertIsNone(LOCAL_PATH.search('pipx install nightlane && nightlane demo'))


class KitReadme(unittest.TestCase):
    def setUp(self):
        self.readme = _read(LAUNCH, 'README.md')

    def test_every_file_in_docs_launch_is_in_the_table(self):
        for name in os.listdir(LAUNCH):
            if name != 'README.md' and not name.startswith(('.', '__')):
                self.assertIn(f'[`{name}`]({name})', self.readme, name)

    def test_every_link_in_the_table_exists(self):
        for target in re.findall(r'\]\(([\w.-]+)\)', self.readme):
            self.assertTrue(os.path.isfile(os.path.join(LAUNCH, target)), target)

    def test_every_post_is_on_facts(self):
        for name in POSTS:
            self.assertIn(MARKER, _read(LAUNCH, name), name)


class ClaimsAreTrueToday(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.home = os.path.join(cls.tmp, 'home')
        os.makedirs(cls.home)
        cls.help = nightlane('help', 'all', home=cls.home).stdout
        cls.verify_help = nightlane('verify', '--help', home=cls.home).stdout

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_every_command_a_post_names_exists(self):
        for name in POSTS:
            for sub in set(re.findall(r'`nightlane (\w[\w-]*)', _read(LAUNCH, name))):
                self.assertTrue(re.search(r'(?m)^\s+' + re.escape(sub) + r'\b', self.help), f'{name}: nightlane {sub}')

    def test_every_verify_option_a_post_names_exists(self):
        for name in POSTS:
            for opt in set(re.findall(r'`(--[\w-]+)`', _read(LAUNCH, name))):
                self.assertTrue(opt in self.verify_help, f'{name}: {opt}')

    def test_every_plugin_command_a_post_names_exists(self):
        for name in POSTS:
            for skill in set(re.findall(r'/nightlane:(\w+)', _read(LAUNCH, name))):
                path = os.path.join(ROOT, 'plugins', 'nightlane', 'skills', skill, 'SKILL.md')
                self.assertTrue(os.path.isfile(path), f'{name}: /nightlane:{skill}')

    def test_the_action_is_what_the_posts_say(self):
        action = _read(ROOT, 'action.yml')
        self.assertIn('no install step', action)
        self.assertIn('Linux and macOS', action)
        with open(os.path.join(ROOT, 'pyproject.toml'), encoding='utf-8') as f:
            pyproject = f.read()
        self.assertIn('dependencies = []', pyproject)
        self.assertIn('requires-python = ">=3.9"', pyproject)
        self.assertIn('license = "MIT"', pyproject)

    def test_the_toy_catch_is_what_verify_prints(self):
        repo = os.path.join(self.tmp, 'toy')
        os.makedirs(repo)

        def git(*a):
            subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'commit.gpgsign=false'] + list(a),
                           cwd=repo, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        git('init', '-q')
        goal = os.path.join(repo, 'GOAL.md')
        with open(goal, 'w') as f:
            f.write('# Goal\n\n- [ ] U1 add a --dry-run flag\n- [ ] U2 add a --quiet flag\n')
        git('add', 'GOAL.md')
        git('commit', '-qm', 'goal')
        git('commit', '-q', '--allow-empty', '-m', 'feat: U1 add a --dry-run flag')
        with open(goal, 'w') as f:
            f.write('# Goal\n\n- [x] U1 add a --dry-run flag\n- [x] U2 add a --quiet flag\n')
        git('commit', '-qam', 'progress')
        r = nightlane('verify', goal, home=self.home)
        self.assertEqual(r.returncode, 1, r.stdout)
        sha = re.compile(r'\b[0-9a-f]{7}\b')
        out = [sha.sub('<sha>', line.rstrip()) for line in r.stdout.splitlines()]
        blog = _read(LAUNCH, 'blog-nights.md')
        block = blog[blog.index('```\n✗ 1/2'):]
        block = block[4:block.index('\n```', 4)]
        for line in block.splitlines():
            want = sha.sub('<sha>', line.rstrip())
            self.assertTrue(any(want in got for got in out), f'{line!r} not in:\n{r.stdout}')
        self.assertIn('1/2 ticks proven by git, 1 only claimed, 1 suspicious; 0 units still open', r.stdout)
        hn = _read(LAUNCH, 'show-hn.md')
        self.assertIn('"1/2 ticks proven by git, 1 only claimed, 1 suspicious"', hn)


class NoClaimTheCodeCannotBack(unittest.TestCase):
    def test_blog_does_not_say_a_lane_catches_a_logout_mid_run(self):
        """Today only preflight / `nightlane doctor` check the login, before a lane starts."""
        blog = _read(LAUNCH, 'blog-nights.md')
        self.assertNotIn('mid-run', blog)
        self.assertIn('before a lane starts', blog)


if __name__ == '__main__':
    unittest.main()
