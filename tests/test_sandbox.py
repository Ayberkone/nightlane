"""The sandbox (Dockerfile, .dockerignore, .devcontainer) checked statically, an optional real build, and
`nightlane run` refusing a non-worktree lane on a protected branch unless --allow-protected."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, re, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import run  # noqa: E402


def read(rel):
    with open(os.path.join(ROOT, rel), encoding='utf-8') as f:
        return f.read()


def instructions(text):
    """Dockerfile instructions as (KEYWORD, args), with comments dropped and `\\` continuations joined."""
    out, buf = [], ''
    for line in text.splitlines():
        if not buf and line.lstrip().startswith('#'):
            continue
        buf += line.rstrip()
        if buf.endswith('\\'):
            buf = buf[:-1] + ' '
            continue
        if buf.strip():
            kw, _, rest = buf.strip().partition(' ')
            out.append((kw.upper(), rest.strip()))
        buf = ''
    return out


def jsonc(text):
    """devcontainer.json allows // comments; drop whole-line ones (the file has no // inside strings at line start)."""
    return json.loads('\n'.join(l for l in text.splitlines() if not l.lstrip().startswith('//')))


class Dockerfile(unittest.TestCase):
    def setUp(self):
        self.ins = instructions(read('Dockerfile'))
        self.args = {a.split('=', 1)[0]: a.split('=', 1)[1].strip('"') if '=' in a else None
                     for k, a in self.ins if k == 'ARG'}
        self.runs = ' '.join(a for k, a in self.ins if k == 'RUN')

    def first(self, kw):
        return [a for k, a in self.ins if k == kw]

    def test_python_slim_base_and_node_for_the_agent_clis(self):
        self.assertRegex(self.args['PYTHON_IMAGE'], r'^python:3\.\d+-slim')
        self.assertRegex(self.args['NODE_IMAGE'], r'^node:(2\d)-')
        self.assertGreaterEqual(int(re.match(r'node:(\d+)', self.args['NODE_IMAGE']).group(1)), 20)  # gemini-cli
        froms = self.first('FROM')
        self.assertEqual(froms[-1], '${PYTHON_IMAGE}')
        self.assertIn('${NODE_IMAGE} AS node', froms)
        copies = self.first('COPY')
        self.assertIn('--from=node /usr/local/bin/node /usr/local/bin/node', copies)
        self.assertIn('npm install -g $AGENT_CLIS', self.runs)
        self.assertEqual(self.args['AGENT_CLIS'], '@anthropic-ai/claude-code')

    def test_git_installed_and_nightlane_from_source(self):
        self.assertRegex(self.runs, r'apt-get install -y --no-install-recommends [^&]*\bgit\b')
        self.assertIn('rm -rf /var/lib/apt/lists/*', self.runs)
        self.assertIn('. /opt/nightlane', self.first('COPY'))
        self.assertIn('pip install --no-cache-dir /opt/nightlane', self.runs)

    def test_runs_as_a_non_root_user_in_the_mounted_repo(self):
        users = self.first('USER')
        self.assertTrue(users and users[-1] not in ('root', '0'), users)
        self.assertIn(f'useradd --uid "$UID" --gid "$GID" --create-home', self.runs)
        self.assertIn(users[-1], self.runs)
        self.assertEqual(self.first('WORKDIR')[-1], '/work')
        self.assertIn('safe.directory /work', self.runs)
        # everything after the last USER runs as that user, so no apt/pip installs there
        last = max(i for i, (k, _) in enumerate(self.ins) if k == 'USER')
        self.assertFalse([a for k, a in self.ins[last:] if k == 'RUN' and ('apt-get' in a or 'npm install' in a)])

    def test_entrypoint_state_volume_and_no_secrets(self):
        self.assertEqual(json.loads(self.first('ENTRYPOINT')[-1]), ['nightlane'])
        self.assertEqual(json.loads(self.first('VOLUME')[-1]), ['/home/agent/.nightlane'])
        env = ' '.join(self.first('ENV'))
        self.assertIn('NIGHTLANE_NO_CAFFEINATE=1', env)
        for k, a in self.ins:
            if k in ('ENV', 'ARG'):
                self.assertNotRegex(a, r'(?i)(api_key|token|secret|password)\s*=', a)

    def test_dockerignore_keeps_git_and_private_docs_out(self):
        lines = {l.strip() for l in read('.dockerignore').splitlines() if l.strip() and not l.startswith('#')}
        for must in ('.git', 'docs/private', '.claude', 'build', '*.egg-info', '**/__pycache__'):
            self.assertIn(must, lines)
        self.assertNotIn('nightlane', lines)
        self.assertNotIn('pyproject.toml', lines)


class Devcontainer(unittest.TestCase):
    def test_builds_the_same_dockerfile_as_the_agent_user(self):
        d = jsonc(read('.devcontainer/devcontainer.json'))
        b = d['build']
        self.assertTrue(os.path.isfile(os.path.normpath(os.path.join(ROOT, '.devcontainer', b['dockerfile']))))
        self.assertEqual(os.path.normpath(os.path.join(ROOT, '.devcontainer', b['context'])), ROOT)
        self.assertEqual(d['workspaceFolder'], '/work')
        self.assertIn('target=/work', d['workspaceMount'])
        self.assertEqual(d['remoteUser'], 'agent')
        self.assertIn('USER agent', read('Dockerfile'))
        self.assertTrue(any('target=/home/agent/.nightlane' in m for m in d['mounts']))
        self.assertEqual(d['remoteEnv']['ANTHROPIC_API_KEY'], '${localEnv:ANTHROPIC_API_KEY}')
        self.assertEqual(b['args']['AGENT_CLIS'], '@anthropic-ai/claude-code')

    def test_sandbox_doc_is_linked_and_says_when_bypass_is_ok(self):
        doc = read('docs/reference/sandbox.md')
        self.assertIn('## When `bypassPermissions` is acceptable', doc)
        self.assertIn('--allow-protected', doc)
        self.assertIn('reference/sandbox.md', read('docs/index.md'))
        self.assertIn('sandbox.md', read('docs/reference/safety.md'))
        self.assertIn('--allow-protected', read('docs/reference/cli.md'))
        self.assertIn('NIGHTLANE_PROTECTED_BRANCHES', read('docs/reference/configuration.md'))


def docker_ready():
    if os.environ.get('NIGHTLANE_TEST_DOCKER') != '1' or not shutil.which('docker'):
        return False
    try:
        return subprocess.run(['docker', 'info'], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@unittest.skipUnless(docker_ready(), 'set NIGHTLANE_TEST_DOCKER=1 with a running Docker daemon to build the image')
class Build(unittest.TestCase):
    def test_image_builds_and_runs_nightlane_as_agent(self):
        tag = 'nightlane-u35-test'
        r = subprocess.run(['docker', 'build', '-q', '-t', tag, '--build-arg', 'AGENT_CLIS=', ROOT],
                           capture_output=True, text=True, timeout=_fsutil.scaled(1800))
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        self.addCleanup(subprocess.run, ['docker', 'image', 'rm', '-f', tag], capture_output=True)
        r = subprocess.run(['docker', 'run', '--rm', '--entrypoint', 'sh', tag, '-c',
                            'id -un && git --version && node --version && nightlane --help >/dev/null && echo ok'],
                           capture_output=True, text=True, timeout=_fsutil.scaled(300))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.split()[0], 'agent')
        self.assertTrue(r.stdout.strip().endswith('ok'))


def git(cwd, *args):
    subprocess.run(['git', '-C', cwd, *args], check=True, capture_output=True)


class Protected(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, 'repo'); os.makedirs(self.repo)
        git(self.repo, 'init', '-q', '-b', 'main')
        git(self.repo, 'config', 'user.email', 't@example.com'); git(self.repo, 'config', 'user.name', 't')
        self.goal = os.path.join(self.repo, 'NIGHTLANE-demo.md')
        with open(self.goal, 'w') as f:
            f.write('# goal\n- [ ] U1 a\n')
        git(self.repo, 'add', '.'); git(self.repo, 'commit', '-qm', 'goal')
        env = {k: v for k, v in os.environ.items()
               if k not in ('TMUX', 'TMUX_PANE', 'CMUX_SURFACE_ID', 'CMUX_WORKSPACE_ID', 'HERDR_PANE_ID', 'HERDR_ENV',
                            'NIGHTLANE_BACKEND', 'NIGHTLANE_PROTECTED_BRANCHES', 'NIGHTLANE_LANE')}
        env.update(NIGHTLANE_CONFIG=os.devnull, HOME=self.tmp, NIGHTLANE_STATE_DIR=os.path.join(self.tmp, 'state'),
                   NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_DRY_SPAWN='1', NIGHTLANE_SUP_NO_DAEMON='1')
        p = mock.patch.dict(os.environ, env, clear=True); p.start(); self.addCleanup(p.stop)

    def run_cli(self, *extra, dry=True):
        out = io.StringIO()
        with mock.patch.object(run, 'run_headless', return_value=0) as rh:
            rc = run.cli([self.goal, '--backend', 'headless', '--permission-mode', 'acceptEdits', '--cwd', self.repo,
                          *(['--dry-run'] if dry else []), *extra], out=out)
        return rc, out.getvalue(), rh

    def test_main_is_refused_with_the_ways_out(self):
        rc, text, rh = self.run_cli(dry=False)
        self.assertEqual(rc, 2)
        self.assertFalse(rh.called)
        self.assertIn("protected branch 'main'", text)
        for hint in ('--worktree', 'git switch -c', '--allow-protected', 'NIGHTLANE_PROTECTED_BRANCHES'):
            self.assertIn(hint, text)
        self.assertEqual(self.run_cli()[0], 2)  # --dry-run says so too

    def test_master_is_refused_and_a_work_branch_is_not(self):
        git(self.repo, 'branch', '-m', 'master')
        self.assertIn("'master'", self.run_cli()[1])
        git(self.repo, 'switch', '-qc', 'nightlane/night')
        rc, text, rh = self.run_cli(dry=False)
        self.assertEqual(rc, 0, text)
        self.assertTrue(rh.called)

    def test_allow_protected_starts_it(self):
        rc, text, rh = self.run_cli('--allow-protected', dry=False)
        self.assertEqual(rc, 0, text)
        self.assertTrue(rh.called)
        self.assertNotIn('refusing', text)

    def test_worktree_is_never_refused(self):
        rc, text, _ = self.run_cli('--worktree')
        self.assertEqual(rc, 0, text)
        self.assertIn('nightlane/demo', text)

    def test_the_list_comes_from_env_or_config_with_globs(self):
        with mock.patch.dict(os.environ, NIGHTLANE_PROTECTED_BRANCHES='develop, release/*'):
            self.assertEqual(run.protected_branches(), ('develop', 'release/*'))
            self.assertEqual(self.run_cli()[0], 0)  # main is no longer on the list
            git(self.repo, 'switch', '-qc', 'release/1.2')
            self.assertIn("'release/1.2'", self.run_cli()[1])
        with mock.patch.dict(os.environ, NIGHTLANE_PROTECTED_BRANCHES='none'):
            self.assertEqual(run.protected_branches(), ())
            self.assertEqual(self.run_cli()[0], 0)
        cfg = os.path.join(self.tmp, 'config.toml')
        with open(cfg, 'w') as f:
            f.write('protected_branches = ["trunk", "release/*"]\n')
        with mock.patch.dict(os.environ, NIGHTLANE_CONFIG=cfg):
            self.assertEqual(run.protected_branches(), ('trunk', 'release/*'))
            self.assertEqual(self.run_cli()[0], 2)
        self.assertEqual(run.protected_branches(), ('main', 'master'))

    def test_detached_head_and_non_repos_are_not_checked(self):
        git(self.repo, 'checkout', '-q', '--detach')
        self.assertIsNone(run.current_branch(self.repo))
        self.assertEqual(self.run_cli()[0], 0)
        plain = os.path.join(self.tmp, 'plain'); os.makedirs(plain)
        self.assertIsNone(run.on_protected(plain))

    def test_an_unborn_main_is_still_main(self):
        fresh = os.path.join(self.tmp, 'fresh'); os.makedirs(fresh)
        git(fresh, 'init', '-q', '-b', 'main')
        self.assertEqual(run.on_protected(fresh), 'main')


if __name__ == '__main__':
    unittest.main()
