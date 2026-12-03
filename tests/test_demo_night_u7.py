"""fix-demo-night U7 (W110): the README leads with checking.

The owner's pick (1 Dec): lead with "nightlane checks what any agent did" — the rules-gate catch, `nightlane verify`
on any branch, the GitHub Action — then the GIF; "survives the night" moves lower, since Claude Code now does part of
that itself (`/goal`, agent view). The comparison table names both honestly, and every command in the README parses.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import argparse, os, re, shlex, unittest
from unittest import mock

from nightlane import cli, oneshot

from test_first_run_u9 import nightlane_lines, run_cli

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))


def readme():
    with open(os.path.join(ROOT, 'README.md'), encoding='utf-8') as f:
        return f.read()


def first_screen(n=30):
    return ''.join(readme().splitlines(True)[:n])


class Parsed(Exception):
    pass


class LeadsWithChecking(unittest.TestCase):
    def test_the_tagline_is_checking(self):
        top = first_screen(5)
        self.assertIn('checks what any agent did', top)

    def test_first_screen_has_the_catch_verify_and_the_action(self):
        top = first_screen()
        self.assertIn('rejected', top)                       # the rules-gate catch
        self.assertIn('nightlane verify', top)               # on any branch, whoever ran the agent
        self.assertIn('any branch', top)
        self.assertIn('docs/reference/github-action.md', top)
        self.assertIn('GitHub Action', top)

    def test_order_checking_then_gif_then_survival(self):
        text = readme()
        checking = text.find('nightlane verify')
        gif = text.find('docs/assets/demo.gif')
        survives = text.find('survives the night')
        self.assertGreaterEqual(checking, 0)
        self.assertGreater(gif, checking)
        self.assertGreater(survives, gif, '"survives the night" is said before the GIF')

    def test_survival_is_not_the_opening_pitch(self):
        top = first_screen()
        for word in ('survives the night', 'usage limit', 'sleeping laptop'):
            self.assertNotIn(word, top)


class ComparesHonestly(unittest.TestCase):
    def rows(self):
        m = re.search(r'^## How it compares\n(.*?)(?=^## )', readme(), re.M | re.S)
        self.assertTrue(m, 'README has no "## How it compares" section')
        return [ln for ln in m.group(1).splitlines() if ln.startswith('|')]

    def row(self, needle):
        hits = [r for r in self.rows() if needle in r]
        self.assertEqual(len(hits), 1, needle)
        return [c.strip() for c in hits[0].strip('|').split('|')]

    def test_goal_row_says_what_it_does_and_what_nightlane_adds(self):
        name, what, differs = self.row('`/goal`')
        self.assertIn('transcript', what)
        self.assertIn('runs', differs)
        self.assertIn('tests', differs)
        self.assertIn('git', differs)

    def test_agent_view_row(self):
        name, what, differs = self.row('agent view')
        self.assertIn('background', what)
        self.assertIn('tests', differs)
        self.assertIn('git', differs)
        self.assertIn('--backend claude-bg', differs)  # nightlane can run its lanes on those sessions


class EveryCommandParses(unittest.TestCase):
    def test_every_readme_command_parses(self):
        cmds = nightlane_lines(readme())
        self.assertGreaterEqual(len(cmds), 10)
        self.assertIn('verify', [c[0] for c in cmds if c])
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
                    if argv and argv[0] in ('accept', 'reject', 'status', 'verify'):  # hand-parsed: no usage error
                        self.assertNotRegex(err, r'unknown option|needs a value|give the goal file|usage:')
                        continue
                    if argv and argv[0] in ('help', 'demo') or not argv:
                        self.assertEqual(rc, 0, err)
                        continue
                    self.fail(f'nightlane {shlex.join(argv)} never reached its parser: rc={rc} {err}')
                else:
                    self.assertTrue(oneshot.is_task(argv), argv)
                    oneshot.parse(argv)  # raises ValueError on a bad option

    def test_no_placeholder_left_in_a_command(self):
        for argv in nightlane_lines(readme()):
            self.assertNotRegex(' '.join(argv), r'<[a-z][^>]*>', argv)


if __name__ == '__main__':
    unittest.main()
