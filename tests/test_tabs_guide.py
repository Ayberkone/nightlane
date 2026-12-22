"""docs/guides/tabs.md is the one-screen guide to nightlane's cmux tabs. It exists, fits
one screen, names every command in a form the CLI accepts, says what nightlane will and won't touch, and is linked
from the README and the docs home. The CHANGELOG and the config reference carry this lane's changes."""
import contextlib, io, os, re, shlex, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401
import _changelog  # noqa: E402
from nightlane import cli, tabs  # noqa: E402

GUIDE = os.path.join(ROOT, 'docs', 'guides', 'tabs.md')
SUP_CMDS = ('status', 'ensure', 'run', 'tick', 'kick', 'queue', 'manager', 'install-launchd', 'install-systemd')


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding='utf-8') as f:
        return f.read()


def commands(text):
    """Every `nightlane …` line inside a fenced code block, without its trailing `# comment`."""
    out, fenced = [], False
    for line in text.splitlines():
        if line.startswith('```'):
            fenced = not fenced
            continue
        line = line.split(' #', 1)[0].strip()
        if fenced and line.startswith('nightlane '):
            out.append(shlex.split(line)[1:])
    return out


def parses(argv):
    """None when the CLI accepts `nightlane <argv>`, else why not."""
    cmd, rest = argv[0], argv[1:]
    if cmd not in cli.PUBLIC:
        return f'unknown command {cmd}'
    if cmd == 'tabs':
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                tabs.parser().parse_args(rest)
        except SystemExit:
            return 'tabs refuses ' + ' '.join(rest)
    if cmd == 'go' and (len(rest) > 1 or any(x.startswith('-') and x not in ('-h', '--help') for x in rest)):
        return 'go takes one project at most'
    if cmd == 'supervisor':
        if not rest or rest[0] not in SUP_CMDS:
            return 'unknown supervisor command'
        if rest[0] == 'manager':
            args = [x for x in rest[1:] if x not in ('-y', '--yes')]
            if not args or any(x.startswith('-') for x in args):
                return 'supervisor manager needs a tab'
    return None


class Guide(unittest.TestCase):
    def test_exists_and_fits_one_screen(self):
        text = read('docs', 'guides', 'tabs.md')
        self.assertTrue(text.startswith('# '))
        self.assertLessEqual(len(text.splitlines()), 110)

    def test_every_command_it_names_parses(self):
        cmds = commands(read('docs', 'guides', 'tabs.md'))
        named = {' '.join(c[:2]) for c in cmds}
        for want in ('go', 'tabs', 'tabs tile', 'tabs close', 'supervisor manager'):
            self.assertTrue(any(n == want or n.startswith(want) for n in named), want)
        for c in cmds:
            self.assertIsNone(parses(c), c)

    def test_the_checker_catches_a_bad_command(self):
        self.assertIsNotNone(parses(['tabs', 'bogus']))
        self.assertIsNotNone(parses(['gogo']))
        self.assertIsNotNone(parses(['go', 'a', 'b']))
        self.assertIsNotNone(parses(['supervisor', 'manager']))
        self.assertIsNone(parses(['tabs', 'tile']))
        self.assertIsNone(parses(['supervisor', 'manager', 'surface:3', '--yes']))

    def test_says_the_layouts_the_cap_and_what_it_touches(self):
        text = read('docs', 'guides', 'tabs.md')
        for word in ('cmux_layout', '"tile"', '"stack"', '"workspace"', 'cmux_max_panes', '★ talk here',
                     'never', 'nightlane go'):
            self.assertIn(word, text)
        self.assertRegex(text, r'(?i)will(?:n.t| not) touch|never (?:moves|touches)')

    def test_linked_from_readme_and_docs_home(self):
        self.assertIn('docs/guides/tabs.md', read('README.md'))
        self.assertIn('guides/tabs.md', read('docs', 'index.md'))

    def test_links_in_the_guide_resolve(self):
        text = read('docs', 'guides', 'tabs.md')
        for target in re.findall(r'\]\(([^)#\s]+)', text):
            if '://' in target:
                continue
            self.assertTrue(os.path.exists(os.path.join(os.path.dirname(GUIDE), target)), target)


class Changelog(unittest.TestCase):
    def test_unreleased_names_every_point_of_this_lane(self):
        text = read('CHANGELOG.md')
        for w in ('W93', 'W94', 'W95', 'W96', 'W97', 'W98', 'W99', 'W100', 'W102', 'W103'):
            self.assertTrue(_changelog.has(text, w), w)


class Reference(unittest.TestCase):
    def test_config_keys(self):
        text = read('docs', 'reference', 'configuration.md')
        for key in ('NIGHTLANE_CMUX_MAX_PANES', 'NIGHTLANE_CMUX_HOME'):
            self.assertIn(key, text)
        self.assertRegex(text, r'NIGHTLANE_CMUX_LAYOUT` \| `tile`')

    def test_cli_reference_names_the_new_commands(self):
        text = read('docs', 'reference', 'cli.md')
        for c in ('nightlane go', 'nightlane tabs tile', '--yes'):
            self.assertIn(c, text)


if __name__ == '__main__':
    unittest.main()
