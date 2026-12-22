"""The Claude Code plugin — manifests, hooks.json == `nightlane init`'s hooks, skills, the hook wrapper,
`plugin-hook` stepping aside for hooks a settings.json already wires, and doctor seeing an enabled plugin."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, re, shutil, subprocess, sys, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import __version__, cli as apcli, doctor, init, plugin  # noqa: E402

PLUGIN = os.path.join(ROOT, 'plugins', 'nightlane')
WRAPPER = os.path.join(PLUGIN, 'scripts', 'nightlane-hook')
NAME_RE = re.compile(r'^[a-z0-9]+(-[a-z0-9]+)*$')


def load(path):
    with open(path) as f:
        return json.load(f)


def frontmatter(path):
    with open(path) as f:
        text = f.read()
    m = re.match(r'^---\n(.*?)\n---\n(.*)$', text, re.S)
    assert m, path
    fm = dict(line.split(':', 1) for line in m.group(1).splitlines() if ':' in line)
    return {k.strip(): v.strip() for k, v in fm.items()}, m.group(2)


class Manifests(unittest.TestCase):
    def test_plugin_json(self):
        pj = load(os.path.join(PLUGIN, '.claude-plugin', 'plugin.json'))
        self.assertEqual(pj['name'], 'nightlane')
        self.assertRegex(pj['name'], NAME_RE)
        self.assertTrue(pj['description'])
        self.assertEqual(pj['license'], 'MIT')
        from test_release_version import semver  # PEP 440 (3.0.0rc1) -> semver (3.0.0-rc1)
        self.assertEqual(pj['version'], semver(__version__))

    def test_marketplace_points_at_the_plugin(self):
        mk = load(os.path.join(ROOT, '.claude-plugin', 'marketplace.json'))
        self.assertRegex(mk['name'], NAME_RE)
        self.assertTrue(mk['owner']['name'])
        [entry] = mk['plugins']
        pj = load(os.path.join(PLUGIN, '.claude-plugin', 'plugin.json'))
        self.assertEqual(entry['name'], pj['name'])  # the install id must equal the manifest name
        self.assertEqual(entry['version'], pj['version'])
        self.assertTrue(entry['source'].startswith('./') and '..' not in entry['source'])
        self.assertEqual(os.path.realpath(os.path.join(ROOT, entry['source'])), os.path.realpath(PLUGIN))

    def test_hooks_match_init(self):
        hj = load(os.path.join(PLUGIN, 'hooks', 'hooks.json'))
        self.assertIn('hooks', hj)  # the wrapper object is required for plugin hook files
        got = []
        for ev, groups in hj['hooks'].items():
            for g in groups:
                for h in g['hooks']:
                    self.assertEqual(h['type'], 'command')
                    m = re.fullmatch(r'"\$\{CLAUDE_PLUGIN_ROOT\}/scripts/nightlane-hook" (.+)', h['command'])
                    self.assertTrue(m, h['command'])
                    got.append((ev, g.get('matcher'), m.group(1)))
        want = [(ev, m, sub) for ev, m, sub, _t in init.HOOKS]
        self.assertEqual(sorted(got, key=str), sorted(want, key=str))

    def test_skills(self):
        names = sorted(os.listdir(os.path.join(PLUGIN, 'skills')))
        self.assertEqual(names, ['report', 'start', 'status', 'verify'])
        for n in names:
            fm, body = frontmatter(os.path.join(PLUGIN, 'skills', n, 'SKILL.md'))
            self.assertEqual(fm['name'], n)
            self.assertTrue(fm['description'])
            self.assertIn('Bash(nightlane', fm['allowed-tools'])
            self.assertIn(f'nightlane {n} $ARGUMENTS', body)
        fm, _ = frontmatter(os.path.join(PLUGIN, 'skills', 'start', 'SKILL.md'))
        self.assertEqual(fm.get('disable-model-invocation'), 'true')  # never start a lane on the model's own idea

    def test_wrapper_is_executable(self):
        self.assertTrue(os.access(WRAPPER, os.X_OK))

    @unittest.skipUnless(shutil.which('claude'), 'claude CLI not installed')
    def test_claude_validates_both(self):
        for target in (PLUGIN, ROOT):
            r = subprocess.run(['claude', 'plugin', 'validate', target], capture_output=True, text=True,
                               timeout=_fsutil.scaled(60), stdin=subprocess.DEVNULL)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, 'home'); os.makedirs(self.home)
        self.repo = os.path.join(self.tmp, 'repo'); os.makedirs(self.repo)
        p = mock.patch.dict(os.environ, HOME=self.home, CLAUDE_PROJECT_DIR=self.repo, NIGHTLANE_CONFIG=os.devnull)
        p.start(); self.addCleanup(p.stop)

    def settings(self, data, where='project'):
        path = {'project': os.path.join(self.repo, '.claude', 'settings.json'),
                'user': os.path.join(self.home, '.claude', 'settings.json')}[where]
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as f:
            json.dump(data, f)

    def wired_settings(self, subs):
        s, _ = init.merge({}, 'nightlane', statusline=False)
        for ev in list(s['hooks']):
            for g in s['hooks'][ev]:
                g['hooks'] = [h for h in g['hooks'] if any(init.is_ours(h['command'], t) for _e, _m, sub, t
                                                           in init.HOOKS if sub in subs)]
            s['hooks'][ev] = [g for g in s['hooks'][ev] if g['hooks']]
        return s


class PluginHook(Base):
    def call(self, *args):
        err = io.StringIO()
        with mock.patch('nightlane.core.cli', return_value=0) as core_cli, \
                mock.patch('nightlane.supervisor.cli', return_value=0) as sup_cli, redirect_stderr(err):
            rc = apcli.main(['plugin-hook', *args])
        return rc, core_cli, sup_cli, err.getvalue()

    def test_dispatches_when_nothing_else_wires_it(self):
        rc, core_cli, sup_cli, _ = self.call('hook-stop')
        self.assertEqual(rc, 0)
        core_cli.assert_called_once_with(['hook-stop'])
        rc, core_cli, sup_cli, _ = self.call('supervisor', 'ensure')
        sup_cli.assert_called_once_with(['ensure'])
        core_cli.assert_not_called()

    def test_steps_aside_for_hooks_init_already_wired(self):
        self.settings(self.wired_settings({'hook-stop'}), where='user')
        rc, core_cli, _, _ = self.call('hook-stop')
        self.assertEqual(rc, 0)
        core_cli.assert_not_called()  # one Stop per cycle, not two
        rc, core_cli, _, _ = self.call('hook-prompt')
        core_cli.assert_called_once_with(['hook-prompt'])

    def test_unknown_hook_and_errors_exit_zero(self):
        rc, core_cli, _, err = self.call('hook-bogus')
        self.assertEqual(rc, 0)
        core_cli.assert_not_called()
        self.assertIn('unknown hook', err)
        with mock.patch('nightlane.core.cli', side_effect=RuntimeError('boom')), redirect_stderr(io.StringIO()):
            self.assertEqual(plugin.hook(['hook-stop']), 0)

    def test_hook_decision_rc_is_passed_through(self):
        with mock.patch('nightlane.core.cli', return_value=0):
            self.assertEqual(plugin.hook(['hook-agent']), 0)
        with mock.patch('nightlane.core.cli', side_effect=SystemExit(0)):
            self.assertEqual(plugin.hook(['hook-agent']), 0)

    def test_plugin_enabled(self):
        self.assertTrue(plugin.plugin_enabled({'enabledPlugins': {'nightlane@nightlane': True}}))
        self.assertTrue(plugin.plugin_enabled({'enabledPlugins': {'nightlane@someone-else': True}}))
        self.assertFalse(plugin.plugin_enabled({'enabledPlugins': {'nightlane@nightlane': False}}))
        self.assertFalse(plugin.plugin_enabled({'enabledPlugins': {'nightlane-x@m': True}}))
        self.assertFalse(plugin.plugin_enabled({'enabledPlugins': ['nightlane@m']}))
        self.assertFalse(plugin.plugin_enabled([]))


class Wrapper(Base):
    def run_wrapper(self, env, *args, stdin=''):
        return subprocess.run([WRAPPER, *args], capture_output=True, text=True, input=stdin, env=env,
                              timeout=_fsutil.scaled(30))

    def test_missing_cli_exits_zero_with_a_hint(self):
        env = {'PATH': '/usr/bin:/bin', 'HOME': self.home}
        r = self.run_wrapper(env, 'hook-stop')
        self.assertEqual(r.returncode, 0)
        self.assertIn('not on PATH', r.stderr)
        self.assertIn('pipx install', r.stderr)

    def test_forwards_args_and_stdin(self):
        log = os.path.join(self.tmp, 'log')
        fake = os.path.join(self.tmp, 'bin', 'nightlane')
        os.makedirs(os.path.dirname(fake))
        with open(fake, 'w') as f:
            f.write(f'#!/bin/sh\necho "$@" > {log}\ncat >> {log}\n')
        os.chmod(fake, 0o755)
        env = {'PATH': f'{os.path.dirname(fake)}:/usr/bin:/bin', 'HOME': self.home}
        r = self.run_wrapper(env, 'supervisor', 'ensure', stdin='{"hook":"json"}')
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(log) as f:
            self.assertEqual(f.read(), 'plugin-hook supervisor ensure\n{"hook":"json"}')

    def test_nightlane_bin_override_runs_the_checkout(self):
        env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'HOME': self.home, 'CLAUDE_PROJECT_DIR': self.repo,
               'NIGHTLANE_BIN': f'env PYTHONPATH={ROOT} {sys.executable} -m nightlane', 'NIGHTLANE_CONFIG': os.devnull}
        r = self.run_wrapper(env, 'hook-bogus')
        self.assertEqual(r.returncode, 0)
        self.assertIn('unknown hook', r.stderr)


class Doctor(Base):
    def test_enabled_plugin_counts_as_wired(self):
        [r] = doctor.c_hooks(self.repo, lambda _p: '/usr/local/bin/nightlane')
        self.assertEqual(r['status'], doctor.FAIL)
        self.settings({'enabledPlugins': {'nightlane@nightlane': True}}, where='user')
        [r] = doctor.c_hooks(self.repo, lambda _p: '/usr/local/bin/nightlane')
        self.assertEqual(r['status'], doctor.OK, r)
        self.assertIn('plugin via user', r['detail'])


if __name__ == '__main__':
    unittest.main()
