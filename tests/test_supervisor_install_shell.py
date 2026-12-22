"""`nightlane supervisor install-shell` adds one marked block to the shell rc that starts the supervisor
from a cmux tab (cmux refuses programs started outside its tabs, so a launchd supervisor cannot reach it).
`uninstall-shell` removes exactly that block. Every test uses a temp HOME; no real rc file, no real supervisor."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, os, shutil, stat, subprocess, sys, tempfile, time, unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import supervisor  # noqa: E402

START, END = '# >>> nightlane supervisor >>>', '# <<< nightlane supervisor <<<'


class Base(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix='nl-home-')
        self.addCleanup(shutil.rmtree, self.home, True)
        env = {'HOME': self.home, 'SHELL': '/bin/zsh', 'NIGHTLANE_LANG': 'en'}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        for k in ('ZDOTDIR', 'XDG_CONFIG_HOME'):
            os.environ.pop(k, None)

    def sup(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = supervisor.cli(list(argv))
        return rc, out.getvalue()

    def read(self, path):
        with open(path) as f:
            return f.read()

    def write(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as f:
            f.write(text)


class PicksTheFile(Base):
    def test_zsh_bash_fish_from_shell(self):
        self.assertEqual(supervisor.shell_rc('/bin/zsh'), ('zsh', os.path.join(self.home, '.zshrc')))
        self.assertEqual(supervisor.shell_rc('/usr/local/bin/bash'), ('bash', os.path.join(self.home, '.bashrc')))
        self.assertEqual(supervisor.shell_rc('/opt/homebrew/bin/fish'),
                         ('fish', os.path.join(self.home, '.config', 'fish', 'conf.d', 'nightlane-supervisor.fish')))

    def test_zdotdir_and_xdg_are_followed(self):
        with mock.patch.dict(os.environ, {'ZDOTDIR': os.path.join(self.home, 'z'),
                                          'XDG_CONFIG_HOME': os.path.join(self.home, 'cfg')}):
            self.assertEqual(supervisor.shell_rc('/bin/zsh')[1], os.path.join(self.home, 'z', '.zshrc'))
            self.assertEqual(supervisor.shell_rc('fish')[1],
                             os.path.join(self.home, 'cfg', 'fish', 'conf.d', 'nightlane-supervisor.fish'))

    def test_unknown_shell_asks_for_rc(self):
        with mock.patch.dict(os.environ, {'SHELL': '/bin/tcsh'}):
            rc, out = self.sup('install-shell')
        self.assertEqual(rc, 2)
        self.assertIn('--rc', out)
        self.assertEqual(os.listdir(self.home), [])


class Install(Base):
    def test_adds_one_block_and_prints_it_first(self):
        rc_file = os.path.join(self.home, '.zshrc')
        self.write(rc_file, 'export FOO=1\n')
        rc, out = self.sup('install-shell')
        self.assertEqual(rc, 0)
        self.assertIn(rc_file, out)
        self.assertIn(START, out)
        text = self.read(rc_file)
        self.assertTrue(text.startswith('export FOO=1\n'))
        self.assertEqual(text.count(START), 1)
        self.assertEqual(text.count(END), 1)
        block = text[text.index(START):]
        self.assertIn('CMUX_SURFACE_ID', block)
        self.assertIn('command -v nightlane', block)
        self.assertIn('nightlane supervisor ensure', block)
        self.assertIn('>/dev/null 2>&1 &', block)  # background, quiet: the prompt never waits

    def test_second_run_says_already_there_and_changes_nothing(self):
        rc_file = os.path.join(self.home, '.zshrc')
        self.sup('install-shell')
        before = self.read(rc_file)
        rc, out = self.sup('install-shell')
        self.assertEqual(rc, 0)
        self.assertIn('already there', out)
        self.assertEqual(self.read(rc_file), before)

    def test_missing_rc_is_created(self):
        rc, _ = self.sup('install-shell')
        self.assertEqual(rc, 0)
        self.assertTrue(self.read(os.path.join(self.home, '.zshrc')).startswith(START))

    def test_dry_run_writes_nothing(self):
        rc, out = self.sup('install-shell', '--dry-run')
        self.assertEqual(rc, 0)
        self.assertIn(START, out)
        self.assertIn(os.path.join(self.home, '.zshrc'), out)
        self.assertEqual(os.listdir(self.home), [])

    def test_rc_option_and_fish_block(self):
        path = os.path.join(self.home, 'my.fish')
        rc, _ = self.sup('install-shell', '--rc', path)
        self.assertEqual(rc, 0)
        text = self.read(path)
        self.assertIn('set -q CMUX_SURFACE_ID', text)
        self.assertIn('command -q nightlane', text)
        self.assertIn('disown', text)

    def test_fish_creates_conf_d(self):
        with mock.patch.dict(os.environ, {'SHELL': '/usr/bin/fish'}):
            rc, _ = self.sup('install-shell')
        self.assertEqual(rc, 0)
        self.assertIn('set -q CMUX_SURFACE_ID', self.read(
            os.path.join(self.home, '.config', 'fish', 'conf.d', 'nightlane-supervisor.fish')))

    def test_a_symlinked_rc_stays_a_symlink(self):
        real = os.path.join(self.home, 'dotfiles', 'zshrc')
        self.write(real, 'alias x=y\n')
        link = os.path.join(self.home, '.zshrc')
        os.symlink(real, link)
        self.sup('install-shell')
        self.sup('uninstall-shell')
        self.assertTrue(os.path.islink(link))
        self.assertEqual(self.read(real), 'alias x=y\n')

    def test_no_trailing_newline_is_handled(self):
        rc_file = os.path.join(self.home, '.zshrc')
        self.write(rc_file, 'export FOO=1')
        self.sup('install-shell')
        self.assertIn('export FOO=1\n', self.read(rc_file))
        self.sup('uninstall-shell')
        self.assertEqual(self.read(rc_file), 'export FOO=1\n')


class Uninstall(Base):
    def test_removes_exactly_the_block(self):
        rc_file = os.path.join(self.home, '.zshrc')
        self.write(rc_file, 'export A=1\n\nexport B=2\n')
        self.sup('install-shell')
        with open(rc_file, 'a') as f:
            f.write('export C=3\n')  # the owner added a line after the block
        rc, out = self.sup('uninstall-shell')
        self.assertEqual(rc, 0)
        self.assertIn(rc_file, out)
        self.assertEqual(self.read(rc_file), 'export A=1\n\nexport B=2\nexport C=3\n')

    def test_keeps_the_file_mode(self):
        rc_file = os.path.join(self.home, '.zshrc')
        self.write(rc_file, 'x=1\n')
        os.chmod(rc_file, 0o600)
        self.sup('install-shell')
        self.sup('uninstall-shell')
        self.assertEqual(stat.S_IMODE(os.stat(rc_file).st_mode), 0o600)

    def test_nothing_to_remove(self):
        rc, out = self.sup('uninstall-shell')
        self.assertEqual(rc, 0)
        self.assertIn('not there', out)
        self.assertEqual(os.listdir(self.home), [])

    def test_dry_run_keeps_the_block(self):
        rc_file = os.path.join(self.home, '.zshrc')
        self.sup('install-shell')
        before = self.read(rc_file)
        rc, _ = self.sup('uninstall-shell', '--dry-run')
        self.assertEqual(rc, 0)
        self.assertEqual(self.read(rc_file), before)


@unittest.skipUnless(shutil.which('bash'), 'needs bash')
class TheBlockRuns(Base):
    """Source the real block in bash with a fake `nightlane` on PATH (never the real one)."""
    def setUp(self):
        super().setUp()
        self.bin = os.path.join(self.home, 'bin')
        os.makedirs(self.bin)
        self.mark = os.path.join(self.home, 'called')
        fake = os.path.join(self.bin, 'nightlane')
        self.write(fake, f'#!/bin/sh\necho "$@" > "{self.mark}.tmp"; mv "{self.mark}.tmp" "{self.mark}"\n')
        os.chmod(fake, 0o755)
        self.rc_file = os.path.join(self.home, 'rc.sh')
        self.sup('install-shell', '--rc', self.rc_file)

    def source(self, cmux):
        env = {'HOME': self.home, 'PATH': f'{self.bin}:/usr/bin:/bin'}
        if cmux:
            env['CMUX_SURFACE_ID'] = 'surface:1'
        return subprocess.run(['bash', '--norc', '--noprofile', '-c', f'. "{self.rc_file}"; echo done'],
                              capture_output=True, text=True, env=env, timeout=_fsutil.scaled(30))

    def wait_mark(self, secs=10):
        end = time.monotonic() + secs
        while not os.path.exists(self.mark) and time.monotonic() < end:
            time.sleep(0.05)
        return os.path.exists(self.mark)

    def test_in_a_cmux_tab_it_ensures_quietly(self):
        r = self.source(cmux=True)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, 'done\n', ''))
        self.assertTrue(self.wait_mark())
        self.assertEqual(self.read(self.mark).strip(), 'supervisor ensure')

    def test_outside_cmux_it_does_nothing(self):
        r = self.source(cmux=False)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, 'done\n', ''))
        self.assertFalse(os.path.exists(self.mark))

    def test_without_nightlane_on_path_it_does_nothing(self):
        os.remove(os.path.join(self.bin, 'nightlane'))
        r = self.source(cmux=True)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, 'done\n', ''))


class Strings(unittest.TestCase):
    def test_en_and_tr_in_step(self):
        from nightlane import i18n
        keys = [k for k in i18n.STRINGS['en'] if k.startswith('sup.shell_')]
        self.assertGreaterEqual(len(keys), 5)
        for k in keys:
            self.assertIn(k, i18n.STRINGS['tr'], k)


if __name__ == '__main__':
    unittest.main()
