"""W73: three starts in a row each printed the same "note: Claude Code never trusted this folder …" and then sat for
1–1.5 min with no line while claude planned ("planned by claude" appeared only at the end). Now the start says
`planning with claude (about a minute) …` before the planner is called, and the trust note shows once per folder
(remembered in a small file in the state dir; a dry run shows it without remembering)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import io, json, os, shutil, subprocess, tempfile, types, unittest  # noqa: E402
from unittest import mock  # noqa: E402

from nightlane import core, oneshot, preflight  # noqa: E402

PLAN = '# x\n\n## Units\n\n- [ ] U1 a\n  - verify: `python3 -m unittest tests.test_a`\n'


class PlanningLine(unittest.TestCase):
    def test_planning_line_comes_before_the_agent(self):
        err = io.StringIO()
        seen = []

        def ask_agent(agent, idea, template, root, issue):
            seen.append(err.getvalue())
            return PLAN, None

        task = types.SimpleNamespace(kind='text', source='do a thing')
        with mock.patch('sys.stderr', err), mock.patch('nightlane.plan.validate', return_value=[]), \
                mock.patch('nightlane.plancheck.agent_ask', return_value=''), \
                mock.patch('nightlane.plancheck.questions', return_value=[]), \
                mock.patch('nightlane.plancheck.bad_verifies', return_value=[]):
            got, src = oneshot.agent_plan(task, 'TEMPLATE', '/r', ask_agent=ask_agent)
        self.assertEqual(src, oneshot.AGENT)
        self.assertEqual(len(seen), 1)
        self.assertIn(f'planning with {oneshot.AGENT} (about a minute) …', seen[0])
        out = err.getvalue()
        self.assertLess(out.index('planning with'), out.index('planned by'))


class TrustNoteOnce(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, 'home')
        os.makedirs(self.home)
        with open(os.path.join(self.home, '.claude.json'), 'w') as f:
            json.dump({'projects': {}}, f)
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.state)
        for p in (mock.patch.object(core, 'STATE_DIR', self.state),
                  mock.patch.dict(os.environ, {'HOME': self.home, 'NIGHTLANE_AGENT_CMD': 'claude',
                                               'ANTHROPIC_API_KEY': 'x'})):
            p.start(); self.addCleanup(p.stop)
        self.which = lambda n: '/usr/bin/claude' if n == 'claude' else shutil.which(n)

    def repo(self, name):
        r = os.path.join(self.tmp, name)
        os.makedirs(r)
        for c in (['init', '-q'], ['-c', 'user.email=t@t', '-c', 'user.name=t', 'commit', '-q', '--allow-empty',
                                   '-m', 'first']):
            subprocess.run(['git', '-C', r, *c], check=True, capture_output=True)
        return r

    def note(self, root, **kw):
        r = preflight.check(root, which=self.which, backend='tmux', **kw)
        self.assertTrue(r.ok, r.stop)
        return any('never trusted this folder' in l for l in r.lines)

    def test_once_per_folder(self):
        a, b = self.repo('a'), self.repo('b')
        self.assertTrue(self.note(a))
        self.assertFalse(self.note(a))
        self.assertTrue(self.note(b))  # a different folder gets it again
        self.assertFalse(self.note(b))

    def test_dry_run_shows_it_without_remembering(self):
        a = self.repo('a')
        self.assertTrue(self.note(a, dry_run=True))
        self.assertTrue(self.note(a))
        self.assertFalse(self.note(a))

    def test_seen_file_is_in_the_state_dir(self):
        a = self.repo('a')
        self.note(a)
        self.assertTrue(os.path.exists(os.path.join(self.state, preflight.TRUST_SEEN)))

    def test_broken_seen_file_still_shows_the_note(self):
        with open(os.path.join(self.state, preflight.TRUST_SEEN), 'w') as f:
            f.write('{nope')
        self.assertTrue(self.note(self.repo('a')))


if __name__ == '__main__':
    unittest.main()
