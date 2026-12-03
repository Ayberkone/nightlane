"""W17: the command in a lane's first prompt must parse as `nightlane start` arguments as written.

The old prompt was "Run: <cmd> . Then …". A real lane passed the "." to `start`, which failed and cost a retry and
an approval prompt. Now the command sits in backticks, and these tests feed exactly that text to start's parser.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import argparse, os, re, shlex, sys, unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from nightlane import core, run, supervisor  # noqa: E402

BASE = "PYTHONPATH='/x y/site' '/x y/bin/python' -m nightlane"


def command_in(prompt):
    found = re.findall(r'`([^`]*)`', prompt)
    assert len(found) == 1, f'one backticked command expected in {prompt!r}'
    return shlex.split(found[0])


def start_args(words):
    i = words.index('start')
    return core.start_parser().parse_args(words[i + 1:])  # SystemExit (exit 2) on a stray argument


class RunPrompt(unittest.TestCase):
    def ns(self, **kw):
        d = dict(for_='1h', until=None, max_cycles=25, max_agents=3, max_tokens=None, max_cost=None, allow_push=False)
        d.update(kw)
        return argparse.Namespace(**d)

    def test_command_parses_with_no_stray_dot(self):
        goal = '/tmp/my repo/NIGHTLANE-a b.md'
        p = run.first_prompt(self.ns(allow_push=True, max_tokens=500000), goal, 'cmux', BASE)
        words = command_in(p)
        self.assertNotIn('.', words)
        a = start_args(words)
        self.assertEqual((a.goal, a.for_, a.max_cycles, a.backend, a.allow_push), (goal, '1h', 25, 'cmux', True))
        self.assertNotIn('\n', p, 'the supervisor pastes prompts into a tab: a newline would submit early')
        self.assertIn('NIGHTLANE: CONTINUE or NIGHTLANE: DONE', p)

    def test_until_variant(self):
        a = start_args(command_in(run.first_prompt(self.ns(for_=None, until='07:30'), '/g.md', 'tmux', BASE)))
        self.assertEqual((a.until, a.backend), ('07:30', 'tmux'))


class SupervisorPrompt(unittest.TestCase):
    def test_begin_types_a_command_that_parses(self):
        typed = []
        fake = mock.Mock()
        fake.paste.side_effect = lambda s, text: typed.append(text) or True
        with mock.patch.object(supervisor, 'bk', return_value=fake), mock.patch.object(supervisor.time, 'sleep'), \
                mock.patch.object(supervisor, 'slog'):
            supervisor.begin('s1', {}, 1_700_000_000, {'goal': '/r/NIGHTLANE-x.md', 'hours': 8, 'max_cycles': 12})
        words = command_in(typed[0])
        self.assertNotIn('.', words)
        a = start_args(words)
        self.assertEqual((a.goal, a.max_cycles), ('/r/NIGHTLANE-x.md', 12))
        self.assertRegex(a.until, r'^\d\d:\d\d$')
        self.assertNotIn('\n', typed[0])


if __name__ == '__main__':
    unittest.main()
