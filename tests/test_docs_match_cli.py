"""The README and the docs say what the code does today.

- every `nightlane <command>` in README.md, docs/index.md, docs/how-it-works.md, docs/guides/*.md and docs/reference/*.md
  is a command the CLI dispatches, every `--flag` on it is in that command's `--help` (or `nightlane help all`), and
  every `nightlane supervisor <x>` is a supervisor subcommand;
- every link resolves: relative paths to a file in the repo, GitHub `blob/main/…`, `tree/main/…` and
  `raw.githubusercontent.com/…/main/…` URLs back to the file they name, and `#anchors` to a heading of that file;
- every install line installs the package pyproject.toml names.
The sample morning report in README is a real `nightlane demo --fast --no-open` night: tests/test_demo_readme_excerpt keeps it so.
"""
import functools, glob, os, re, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401
from nightlane import cli  # noqa: E402

DOCS = (['README.md', 'docs/index.md', 'docs/how-it-works.md']
        + sorted(os.path.relpath(p, ROOT) for p in glob.glob(os.path.join(ROOT, 'docs', 'guides', '*.md')))
        + sorted(os.path.relpath(p, ROOT) for p in glob.glob(os.path.join(ROOT, 'docs', 'reference', '*.md'))))
REPO_URL = re.compile(r'https://(?:github\.com/Ayberkone/nightlane/(?:blob|tree)/main/'
                      r'|raw\.githubusercontent\.com/Ayberkone/nightlane/main/)([^#?]*)(?:#(.*))?$')
# words after `nightlane` that are not commands on purpose: placeholders, a tab title, and the typo cli.md shows refused
NOT_COMMANDS = {'…', '<cmd>', '<command>', '·', 'stauts'}
# supervisor subcommands with their own argparse --help (asked only for these: `ensure`/`run` start things)
SUP_HELP = ('queue', 'install-shell', 'uninstall-shell', 'install-launchd', 'install-systemd')
FLAG = re.compile(r'(?<![\w-])--[a-z][\w-]*')


def read(rel):
    with open(os.path.join(ROOT, rel), encoding='utf-8') as f:
        return f.read()


def prose_and_code(text):
    """(line, fenced) for every line, without the fence lines themselves."""
    fenced = False
    for line in text.splitlines():
        if line.lstrip().startswith('```'):
            fenced = not fenced
            continue
        yield line, fenced


def commands(text):
    """Every `nightlane …` a reader may type: lines of fenced blocks (each part of a && / | chain) and inline code."""
    out = []
    for line, fenced in prose_and_code(text):
        if fenced:
            line = line.split(' #', 1)[0].strip()
            if line.startswith('$ '):
                line = line[2:]
            out += [p.strip() for p in re.split(r'&&|\|\||;|\s\|\s', line) if p.strip().startswith('nightlane ')]
        else:
            out += re.findall(r'`(nightlane [^`]+)`', line)
    return out


@functools.lru_cache(maxsize=None)
def helptext(*argv):
    home = tempfile.mkdtemp(prefix='nl-u3-')
    env = dict(os.environ, HOME=home, NIGHTLANE_STATE_DIR=os.path.join(home, 'state'), PYTHONPATH=ROOT)
    r = subprocess.run([sys.executable, '-m', 'nightlane'] + list(argv), capture_output=True, text=True,
                       timeout=_fsutil.scaled(60), env=env, cwd=home)
    return r.stdout + r.stderr


def known_flag(flag, cmd, sub=None):
    pat = re.compile(r'(?<![\w-])' + re.escape(flag) + r'(?![\w-])')
    if pat.search(helptext('help', 'all')):
        return True
    if cmd == 'supervisor' and sub in SUP_HELP:
        return bool(pat.search(helptext(cmd, sub, '--help')))
    return bool(cmd and pat.search(helptext(cmd, '--help')))


def slug(heading):
    """GitHub's anchor for a Markdown heading."""
    h = re.sub(r'\[([^\]]*)\]\([^)]*\)', r'\1', heading.strip().lower())
    h = re.sub(r'[^\w\- ]', '', h)
    return h.replace(' ', '-')


def anchors(rel):
    seen, out = {}, set()
    for line, fenced in prose_and_code(read(rel)):
        m = not fenced and re.match(r'#{1,6}\s+(.*?)\s*#*\s*$', line)
        out.update(re.findall(r'<a (?:id|name)="([^"]+)"', line))
        if m:
            s = slug(m.group(1))
            n = seen.get(s, 0)
            seen[s] = n + 1
            out.add(s if n == 0 else f'{s}-{n}')
    return out


class Commands(unittest.TestCase):
    def test_the_scan_finds_the_docs_and_their_commands(self):
        self.assertIn('docs/guides/first-night.md', DOCS)
        self.assertIn('docs/reference/cli.md', DOCS)
        self.assertGreater(sum(len(commands(read(d))) for d in DOCS), 100)
        self.assertEqual(commands('```sh\ncd x && nightlane doctor   # check\n```\nthen `nightlane report --since 12h`'),
                         ['nightlane doctor', 'nightlane report --since 12h'])

    def test_every_command_is_one_the_cli_dispatches(self):
        real = set(cli.PUBLIC) | set(cli.HOOKS) | set(cli.INTERNAL) | {'plugin-hook', 'help'}
        bad = []
        for doc in DOCS:
            for c in commands(read(doc)):
                word = c.split()[1].rstrip('…')
                if word in NOT_COMMANDS or word[:1] in '"\'-#<':
                    continue  # a task (`nightlane "fix x"`, `nightlane '#42'`, `nightlane -f t.md`) or a placeholder
                if word not in real:
                    bad.append(f'{doc}: {c}')
        self.assertEqual(bad, [])

    def test_the_typo_example_is_still_refused(self):
        self.assertIn("unknown command 'stauts', did you mean status?", helptext('stauts'))
        self.assertIn('stauts', read('docs/reference/cli.md'))

    def test_every_flag_is_in_the_commands_help(self):
        bad = []
        for doc in DOCS:
            for c in commands(read(doc)):
                w = c.split()
                cmd = w[1] if w[1] in cli.PUBLIC else None
                sub = w[2] if len(w) > 2 else None
                body = re.sub(r'"[^"]*"', '""', c)  # a quoted task or --cmd "nightlane …" is not this command's flags
                for flag in FLAG.findall(body):
                    if not known_flag(flag, cmd, sub):
                        bad.append(f'{doc}: {flag} in {c}')
        self.assertEqual(bad, [])

    def test_every_supervisor_subcommand_exists(self):
        usage = helptext('help', 'all')
        subs = set(re.search(r'supervisor \[([^\]]+)\]', usage).group(1).split('|'))
        bad = []
        for doc in DOCS:
            for c in commands(read(doc)):
                w = c.split()
                if len(w) > 2 and w[1] == 'supervisor' and re.match(r'[a-z]', w[2]) and w[2] not in subs:
                    bad.append(f'{doc}: {c}')
        self.assertEqual(bad, [])

    def test_a_made_up_flag_or_command_is_caught(self):
        self.assertFalse(known_flag('--no-such-flag', 'report'))
        self.assertTrue(known_flag('--since', 'report'))
        self.assertTrue(known_flag('--rc', 'supervisor', 'install-shell'))
        self.assertFalse(known_flag('--rc', 'supervisor', 'ensure'))
        self.assertNotIn('frobnicate', set(cli.PUBLIC))


class Links(unittest.TestCase):
    def target(self, doc, url):
        """(repo-relative path, anchor) a link points at, or None for an outside URL."""
        m = REPO_URL.match(url)
        if m:
            return m.group(1).rstrip('/'), m.group(2)
        if re.match(r'[a-z][\w+.-]*:', url):
            return None
        path, _, anchor = url.partition('#')
        rel = os.path.normpath(os.path.join(os.path.dirname(doc), path)) if path else doc
        return rel, anchor or None

    def links(self, doc):
        for line, fenced in prose_and_code(read(doc)):
            if not fenced:
                yield from re.findall(r'\]\(<?([^)\s>]+)>?(?:\s+"[^"]*")?\)', line)

    def test_every_link_resolves_with_its_anchor(self):
        bad, checked = [], 0
        for doc in DOCS:
            for url in self.links(doc):
                t = self.target(doc, url)
                if t is None:
                    continue
                checked += 1
                rel, anchor = t
                if not os.path.exists(os.path.join(ROOT, rel)):
                    bad.append(f'{doc}: {url} (no file {rel})')
                elif anchor and rel.endswith('.md') and anchor not in anchors(rel):
                    bad.append(f'{doc}: {url} (no heading #{anchor} in {rel})')
        self.assertGreater(checked, 50)
        self.assertEqual(bad, [])

    def test_github_urls_map_back_to_files(self):
        self.assertEqual(self.target('README.md', 'https://github.com/Ayberkone/nightlane/blob/main/docs/index.md#x'),
                         ('docs/index.md', 'x'))
        self.assertEqual(self.target('README.md',
                                     'https://raw.githubusercontent.com/Ayberkone/nightlane/main/docs/assets/demo.gif'),
                         ('docs/assets/demo.gif', None))
        self.assertEqual(self.target('docs/guides/tabs.md', '../reference/cli.md#verify'), ('docs/reference/cli.md', 'verify'))
        self.assertIsNone(self.target('README.md', 'https://ghuntley.com/ralph/'))

    def test_slug_is_githubs(self):
        self.assertEqual(slug('Codex CLI (`--agent codex`)'), 'codex-cli---agent-codex')
        self.assertEqual(slug('3. A real lane in 5 minutes'), '3-a-real-lane-in-5-minutes')
        self.assertEqual(slug('Why not just a while-loop?'), 'why-not-just-a-while-loop')


class Install(unittest.TestCase):
    def test_install_lines_name_this_package(self):
        name = re.search(r'^name\s*=\s*"([^"]+)"', read('pyproject.toml'), re.M).group(1)
        bad = []
        for doc in DOCS:
            for m in re.finditer(r'(?:pipx install|pip3? install|uvx --from|uv tool install)((?:\s+--?[a-z][\w-]*)*)\s+'
                                 r'([^\s`)]+)', read(doc)):
                pkg = m.group(2).strip('"\'')
                if pkg == '.' or pkg.startswith(('-', '<', 'git+', './', '/', 'dist/')) or pkg.endswith('.whl'):
                    continue
                if re.split(r'[<>=!\[;]', pkg, maxsplit=1)[0] != name:
                    bad.append(f'{doc}: {m.group(0)}')
        self.assertEqual(bad, [])


if __name__ == '__main__':
    unittest.main()
