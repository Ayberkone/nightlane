"""Settings come from env > ~/.nightlane/config.toml > neutral defaults; English by default."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, subprocess, sys, tempfile, time, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from nightlane import config, dashboard_page, report  # noqa: E402

SAMPLE = '''# nightlane settings
state_dir = "~/lanes/state"   # trailing comment
lang = 'tr'
worktree_repos = ["api", "web"]
cmux_sidebar = false
path_with_hash = "a#b"
escaped = "say \\"hi\\"\\tthere"

[sup]
silent = 3_000
backoff = 1.5

[telegram]
env = "~/.secrets/tg.env"
'''


class Env(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = os.path.join(self.tmp, 'config.toml')
        keep = {k: v for k, v in os.environ.items() if not k.startswith(('NIGHTLANE_', 'XDG_'))}
        keep.update(HOME=self.tmp, NIGHTLANE_CONFIG=self.cfg)
        p = mock.patch.dict(os.environ, keep, clear=True)
        p.start()
        self.addCleanup(p.stop)
        config._cache.clear()

    def write(self, text):
        with open(self.cfg, 'w') as f:
            f.write(text)
        st = os.stat(self.cfg)  # force a fresh mtime so the cache can't serve an older write
        os.utime(self.cfg, (st.st_atime, st.st_mtime + len(config._cache) + 1))


class Parsing(Env):
    def test_sample_flattens_to_env_names(self):
        self.write(SAMPLE)
        flat = config.load()
        self.assertEqual(flat['NIGHTLANE_STATE_DIR'], '~/lanes/state')
        self.assertEqual(flat['NIGHTLANE_LANG'], 'tr')
        self.assertEqual(flat['NIGHTLANE_WORKTREE_REPOS'], 'api web')
        self.assertEqual(flat['NIGHTLANE_CMUX_SIDEBAR'], '0')
        self.assertEqual(flat['NIGHTLANE_PATH_WITH_HASH'], 'a#b')
        self.assertEqual(flat['NIGHTLANE_ESCAPED'], 'say "hi"\tthere')
        self.assertEqual(flat['NIGHTLANE_SUP_SILENT'], '3000')
        self.assertEqual(flat['NIGHTLANE_SUP_BACKOFF'], '1.5')
        self.assertEqual(flat['NIGHTLANE_TELEGRAM_ENV'], '~/.secrets/tg.env')

    def test_fallback_parser_matches_tomllib(self):
        try:
            import tomllib
        except ImportError:
            self.skipTest('tomllib needs Python 3.11+')
        self.assertEqual(config.parse_toml(SAMPLE), tomllib.loads(SAMPLE))

    def test_fallback_parser_rejects_what_it_cannot_read(self):
        for bad in ('key', 'k = "unterminated', 'k = [1,\n2]', 'k = 2026-01-01T00:00:00', '[]', 'k = "\\q"'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                config.parse_toml(bad)

    def test_broken_file_is_ignored_not_fatal(self):
        self.write('this is = = not toml [')
        with mock.patch('sys.stderr'):
            self.assertEqual(config.load(), {})
            self.assertEqual(config.get('NIGHTLANE_LANG', 'en'), 'en')

    def test_missing_file_is_empty(self):
        self.assertEqual(config.load(), {})


class Precedence(Env):
    def test_env_beats_file_beats_default(self):
        self.write('[sup]\nsilent = 42\n')
        self.assertEqual(config.get_float('NIGHTLANE_SUP_SILENT', 3000), 42.0)
        os.environ['NIGHTLANE_SUP_SILENT'] = '7'
        self.assertEqual(config.get_float('NIGHTLANE_SUP_SILENT', 3000), 7.0)
        os.environ['NIGHTLANE_SUP_SILENT'] = ''  # an empty env var counts as unset
        self.assertEqual(config.get_float('NIGHTLANE_SUP_SILENT', 3000), 42.0)
        self.assertEqual(config.get_float('NIGHTLANE_SUP_NOPE', 3000), 3000.0)

    def test_file_change_is_picked_up(self):
        self.write('lang = "tr"\n')
        self.assertEqual(config.lang(), 'tr')
        self.write('lang = "en"\n')
        self.assertEqual(config.lang(), 'en')

    def test_bad_number_falls_back_to_default(self):
        os.environ['NIGHTLANE_SUP_SILENT'] = 'soon'
        self.assertEqual(config.get_float('NIGHTLANE_SUP_SILENT', 30), 30.0)


class Defaults(Env):
    def test_state_and_dashboard_live_under_dot_nightlane(self):
        with mock.patch.object(sys, 'platform', 'darwin'):
            self.assertEqual(config.state_dir(), os.path.join(self.tmp, '.nightlane', 'state'))
        self.assertEqual(config.dashboard_dir(), os.path.join(self.tmp, '.nightlane', 'dashboard'))
        self.assertEqual(config.config_path(), self.cfg)

    def test_xdg_state_home_on_linux_only(self):
        os.environ['XDG_STATE_HOME'] = os.path.join(self.tmp, 'xdg')
        with mock.patch.object(sys, 'platform', 'linux'):
            self.assertEqual(config.state_dir(), os.path.join(self.tmp, 'xdg', 'nightlane'))
        with mock.patch.object(sys, 'platform', 'darwin'):
            self.assertEqual(config.state_dir(), os.path.join(self.tmp, '.nightlane', 'state'))

    def test_env_and_file_override_state_dir(self):
        self.write('state_dir = "~/elsewhere"\n')
        self.assertEqual(config.state_dir(), os.path.join(self.tmp, 'elsewhere'))
        os.environ['NIGHTLANE_STATE_DIR'] = os.path.join(self.tmp, 'env')
        self.assertEqual(config.state_dir(), os.path.join(self.tmp, 'env'))

    def test_lang_defaults_to_english(self):
        self.assertEqual(config.lang(), 'en')
        os.environ['NIGHTLANE_LANG'] = 'TR'
        self.assertEqual(config.lang(), 'tr')
        os.environ['NIGHTLANE_LANG'] = 'klingon'
        self.assertEqual(config.lang(), 'en')

    def test_hook_uses_neutral_state_dir_in_a_fresh_interpreter(self):
        env = {k: v for k, v in os.environ.items() if k != 'PYTHONPATH'}
        code = 'from nightlane import core, statusline, supervisor; print(core.STATE_DIR); print(statusline.STATE_DIR)'
        out = subprocess.run([sys.executable, '-I', '-c', f'import sys; sys.path.insert(0, {ROOT!r}); {code}'],
                             env=env, capture_output=True, text=True, timeout=_fsutil.scaled(60))
        self.assertEqual(out.returncode, 0, out.stderr)
        want = config.state_dir()
        self.assertEqual(out.stdout.split(), [want, want])
        self.assertNotIn('.cache', want)


class EnglishFirst(Env):
    def test_report_defaults_to_english_and_follows_config(self):
        self.assertIn('morning report', report.render([], at=time.time()).lower())
        self.write('lang = "tr"\n')
        self.assertIn('sabah raporu', report.render([], at=time.time()))
        self.assertIn('morning report', report.render([], 'en', time.time()).lower())

    def test_dashboard_page_defaults_to_english(self):
        model = {'lanes': [], 'generated_ts': time.time()}
        try:
            en = dashboard_page.page(dict(model))
            tr = dashboard_page.page(dict(model, lang='tr'))
        except Exception:  # the page wants a fuller model; build one from an empty state dir
            from nightlane import dashboard_data
            base = dashboard_data.build(os.path.join(self.tmp, 'state'))
            en = dashboard_page.page(dict(base, lang='en'))
            tr = dashboard_page.page(dict(base, lang='tr'))
        self.assertIn('data-lang="en"', en)
        self.assertIn('data-lang="tr"', tr)

    def test_no_private_project_name_in_package_code(self):
        for name in os.listdir(os.path.join(ROOT, 'nightlane')):
            if name.endswith('.py'):
                with open(os.path.join(ROOT, 'nightlane', name), encoding='utf-8') as f:
                    self.assertNotIn('farma' + 'link', f.read().lower(), name)


if __name__ == '__main__':
    unittest.main()
