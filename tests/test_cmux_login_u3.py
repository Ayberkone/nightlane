"""W126 U3: the docs say the cmux way back after a reboot (`supervisor install-shell`) next to launchd / systemd
for tmux and headless, the CLI reference lists the new commands, and the CHANGELOG says what changed."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import _changelog  # noqa: E402
import os, re, unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))


def read(rel):
    with open(os.path.join(ROOT, rel), encoding='utf-8') as f:
        return f.read()


def section(text, start):
    """The paragraph(s) from the line starting with `start` up to the next heading."""
    i = text.index(start)
    j = text.find('\n## ', i)
    return text[i:] if j < 0 else text[i:j]


class RecoveryGuide(unittest.TestCase):
    def setUp(self):
        self.reboot = section(read('docs/guides/recovery.md'), '**After a reboot**')

    def test_cmux_way_is_install_shell(self):
        self.assertIn('nightlane supervisor install-shell', self.reboot)
        self.assertIn('cmux', self.reboot)
        self.assertIn('uninstall-shell', self.reboot)

    def test_tmux_headless_keep_launchd_systemd(self):
        for w in ('tmux', 'headless', 'install-launchd', 'install-systemd'):
            self.assertIn(w, self.reboot)

    def test_says_why_launchd_fails_under_cmux(self):
        self.assertRegex(self.reboot, r'started inside (its|cmux|a cmux) tab')
        self.assertIn('--force', self.reboot)

    def test_doctor_line_no_longer_sends_cmux_users_to_launchd(self):
        para = [p for p in read('docs/guides/recovery.md').split('\n\n') if p.startswith('`doctor` says what is missing')]
        self.assertEqual(len(para), 1)
        self.assertIn('install-shell', para[0])


class CliReference(unittest.TestCase):
    def setUp(self):
        self.cli = read('docs/reference/cli.md')

    def test_new_command_lines(self):
        self.assertRegex(self.cli, r'(?m)^nightlane supervisor install-shell \[--rc FILE\] \[--dry-run\]\s+#')
        self.assertRegex(self.cli, r'(?m)^nightlane supervisor uninstall-shell \[--rc FILE\] \[--dry-run\]\s+#')

    def test_install_launchd_line_names_the_cmux_refusal(self):
        line = [l for l in self.cli.splitlines() if l.startswith('nightlane supervisor install-launchd')][0]
        self.assertIn('--force', line)

    def test_after_a_reboot_paragraph_names_install_shell(self):
        para = [p for p in self.cli.split('\n\n') if p.startswith('After a reboot')]
        self.assertEqual(len(para), 1)
        self.assertIn('install-shell', para[0])

    def test_documented_options_parse(self):
        from nightlane import supervisor
        with open(supervisor.__file__, encoding='utf-8') as f:
            src = f.read()
        for cmd in ('install-shell', 'uninstall-shell'):
            m = re.search(r'(?m)^nightlane supervisor %s (.*?)\s+#' % cmd, self.cli)
            for opt in re.findall(r'--[a-z-]+', m.group(1)):
                self.assertIn("'%s'" % opt, src)


class Changelog(unittest.TestCase):
    def test_unreleased_names_w126(self):
        text = read('CHANGELOG.md')
        self.assertTrue(_changelog.has(text, 'W126'))
        self.assertTrue(_changelog.has(text, 'install-shell'))


if __name__ == '__main__':
    unittest.main()
