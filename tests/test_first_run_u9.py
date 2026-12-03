"""fix-first-run U9: the words are explained once.

The audit found a newcomer meets lane, unit, cycle, goal file, progress file, VERIFIED/CLAIMED, the rules gate,
Verify-all, supervisor, manager and `[P]` with no definition anywhere; no worked first night existed; and
`run --worktree` edited ~/.claude.json (Claude Code's trust record) and only said so afterwards.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import argparse, contextlib, io, json, os, re, shlex, subprocess, tempfile, unittest
from unittest import mock

from nightlane import cli, oneshot, run, trust

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
GUIDE = os.path.join(ROOT, 'docs', 'guides', 'first-night.md')
TERMS = ('lane', 'goal file', 'unit', '[P]', 'cycle', 'progress file', 'VERIFIED', 'CLAIMED', 'rules gate',
         'Verify-all', 'supervisor', 'manager')


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = cli.main(argv)
        except SystemExit as e:
            rc = e.code
    return rc, out.getvalue(), err.getvalue()


def defined(text):
    """{term: its one-line definition} from `nightlane help words` (lines `  <term>  <definition>`)."""
    out = {}
    for ln in text.splitlines():
        m = re.match(r'  (\S.*?)\s{2,}(\S.*)$', ln)
        if m:
            out[m.group(1)] = m.group(2)
    return out


class HelpWords(unittest.TestCase):
    def test_help_words_defines_every_term_in_one_line(self):
        rc, out, err = run_cli(['help', 'words'])
        self.assertEqual(rc, 0, err)
        d = defined(out)
        for term in TERMS:
            self.assertIn(term, d, out)
            self.assertGreater(len(d[term]), 20, term)
            self.assertLessEqual(len(f'  {term}  {d[term]}'), 120, term)

    def test_the_short_help_names_it(self):
        rc, out, _ = run_cli(['--help'])
        self.assertIn('nightlane help words', out)

    def test_help_of_a_command_is_its_own_help(self):
        rc, out, _ = run_cli(['help', 'status'])
        self.assertEqual(rc, 0)
        self.assertEqual(out, run_cli(['status', '--help'])[1])

    def test_an_unknown_topic_says_which_exist(self):
        rc, _, err = run_cli(['help', 'wrods'])
        self.assertEqual(rc, 2)
        self.assertIn("did you mean 'words'?", err)
        self.assertIn('nightlane help words', err)

    def test_readme_has_a_words_section_with_every_term(self):
        text = read(os.path.join(ROOT, 'README.md'))
        m = re.search(r'^## Words\n(.*?)(?=^## )', text, re.M | re.S)
        self.assertTrue(m, 'README has no "## Words" section')
        for term in TERMS:
            self.assertIn(f'**{term}**', m.group(1), term)
        self.assertIn('nightlane help words', m.group(1))


class Parsed(Exception):
    pass


def nightlane_lines(text):
    """Every `nightlane …` command in the guide's ```sh blocks, as argv lists (comments dropped)."""
    cmds = []
    for block in re.findall(r'```sh\n(.*?)```', text, re.S):
        for ln in block.splitlines():
            if ln.split()[:1] == ['nightlane']:  # file bodies and other tools' lines are not parsed
                cmds.append(shlex.split(ln, comments=True)[1:])
    return cmds


class FirstNightGuide(unittest.TestCase):
    def test_it_walks_start_to_morning_to_land(self):
        text = read(GUIDE)
        cmds = [c[0] if c else '' for c in nightlane_lines(text)]
        for step in ('doctor', 'status', 'report', 'land'):
            self.assertIn(step, cmds, step)
        self.assertTrue(any(argv and argv[0] not in cli.PUBLIC and oneshot.is_task(argv)
                            for argv in nightlane_lines(text)), 'the guide starts no lane with nightlane "<task>"')
        self.assertIn('first-night.md', read(os.path.join(ROOT, 'README.md')))

    def test_every_command_parses(self):
        """Each `nightlane …` line goes through its real parser; parsing must succeed (nothing runs after it)."""
        cmds = nightlane_lines(read(GUIDE))
        self.assertGreaterEqual(len(cmds), 8)
        orig = argparse.ArgumentParser.parse_args

        def parse_then_stop(self, args=None, namespace=None):
            orig(self, args, namespace)
            raise Parsed()

        for argv in cmds:
            with self.subTest(argv=argv):
                if argv and argv[0] in cli.PUBLIC + ('help',) or not argv:
                    with mock.patch.object(argparse.ArgumentParser, 'parse_args', parse_then_stop), \
                            mock.patch.object(cli.sys, 'argv', ['nightlane']):
                        try:
                            rc, out, err = run_cli(argv)
                        except Parsed:
                            continue
                    if argv and argv[0] in ('accept', 'reject', 'status'):  # hand-parsed: no usage error
                        self.assertNotRegex(err, r'unknown option|needs a value|give the goal file')
                        continue
                    if argv and argv[0] in ('help', 'demo') or not argv:
                        self.assertEqual(rc, 0, err)
                        continue
                    self.fail(f'nightlane {shlex.join(argv)} never reached its parser: rc={rc} {err}')
                else:
                    self.assertTrue(oneshot.is_task(argv), argv)
                    oneshot.parse(argv)  # raises ValueError on a bad option

    def test_no_placeholder_left_in_a_command(self):
        for argv in nightlane_lines(read(GUIDE)):
            self.assertNotRegex(' '.join(argv), r'<[a-z][^>]*>', argv)


class TrustLine(unittest.TestCase):
    """The run --worktree trust edit is said before it happens, with the file and the backup."""

    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(lambda: subprocess.run(['rm', '-rf', self.home]))
        self.cfg = os.path.join(self.home, '.claude.json')
        with open(self.cfg, 'w') as f:
            json.dump({'projects': {}}, f)
        p = mock.patch.dict(os.environ, {'HOME': self.home, 'CLAUDE_CONFIG_DIR': ''})
        p.start(); self.addCleanup(p.stop)

    def test_the_line_comes_before_the_edit(self):
        wt = os.path.join(self.home, 'wt')
        order = []
        real = trust.mark_trusted

        def spy(path, env=None):
            order.append(('edit', buf.getvalue()))
            return real(path, env)

        buf = io.StringIO()
        with mock.patch.object(trust, 'mark_trusted', spy):
            run.say_trust(wt, buf, dry=False)
        self.assertEqual(len(order), 1)
        self.assertIn('trusting ~/wt in Claude Code: editing ~/.claude.json (one key; backup: '
                      '~/.claude.json.nightlane-bak)', order[0][1])
        self.assertTrue(trust.trusted(wt))

    def test_dry_run_names_the_file_and_the_backup(self):
        buf = io.StringIO()
        line = run.say_trust(os.path.join(self.home, 'wt'), buf, dry=True)
        self.assertEqual(line, 'would trust ~/wt in Claude Code: would edit ~/.claude.json (one key; backup: '
                               '~/.claude.json.nightlane-bak)')
        self.assertEqual(buf.getvalue(), '')
        self.assertFalse(os.path.exists(self.cfg + '.nightlane-bak'))

    def test_dry_run_without_a_settings_file_says_it_would_not(self):
        os.remove(self.cfg)
        line = run.say_trust(os.path.join(self.home, 'wt'), io.StringIO(), dry=True)
        self.assertEqual(line, 'would not mark ~/wt trusted: no Claude Code settings file at ~/.claude.json '
                               '(start claude once first)')

    def test_no_settings_file_says_nothing_before_and_why_after(self):
        os.remove(self.cfg)
        buf = io.StringIO()
        run.say_trust(os.path.join(self.home, 'wt'), buf, dry=False)
        self.assertNotIn('trusting', buf.getvalue())
        self.assertIn('could not mark ~/wt trusted: no Claude Code settings file', buf.getvalue())


if __name__ == '__main__':
    unittest.main()
