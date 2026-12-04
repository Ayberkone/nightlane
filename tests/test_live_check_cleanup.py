"""Lanes clean up after live checks — the prompt rule, and `nightlane tabs` names leftover check workspaces."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, sys, unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
from nightlane import plan, tabs  # noqa: E402
from test_tabs_list_and_tidy import Tabs, ws  # noqa: E402

RULE = 'nightlane-test-'


class PromptRule(unittest.TestCase):
    def test_skeleton_has_cleanup_rule(self):
        md = plan.render('add a login page', 'make test', branch='nightlane/x', repo_name='app', multi=True)  # U6
        hard = md.split('## HARD RULES', 1)[1].split('## Units', 1)[0]
        line = next(ln for ln in hard.splitlines() if RULE in ln)
        self.assertIn('no desktop notifications', line)
        self.assertIn('close', line)

    def test_template_has_cleanup_rule(self):
        with open(os.path.join(HERE, '..', 'nightlane', 'templates', 'goal-template.md')) as f:
            hard = f.read().split('## HARD RULES', 1)[1].split('## Conventions', 1)[0]
        self.assertIn(RULE, hard)


class Leftovers(unittest.TestCase):
    """Borrow the tabs test's mocked-cmux setup without re-running its tests."""
    setUp = Tabs.setUp
    lane = Tabs.lane
    set_cmux = Tabs.set_cmux
    calls = Tabs.calls
    changes = Tabs.changes
    cli = Tabs.cli

    def add_ws(self, *w):
        self.tree['windows'][0]['workspaces'].extend(w)
        self.set_cmux(groups=[])

    def test_none_left(self):
        code, out = self.cli()
        self.assertEqual(code, 0)
        self.assertNotIn('Left over', out)
        self.assertEqual(json.loads(self.cli('--json')[1])['leftovers'], [])

    def test_lists_test_and_probe_workspaces(self):
        self.add_ws(ws('workspace:6', 'UUID-T', 'nightlane-test-U3', 'S-T6'),
                    ws('workspace:7', 'UUID-P', 'nl-probe-groups', 'S-P7'),
                    ws('workspace:8', 'UUID-N', 'my nightlane-test notes', 'S-N8'))  # not a prefix: not a leftover
        code, out = self.cli()
        self.assertEqual(code, 0)
        self.assertIn('Left over from a check', out)
        self.assertIn('nightlane-test-U3', out)
        self.assertIn('nl-probe-groups', out)
        self.assertNotIn('my nightlane-test notes', out)
        j = json.loads(self.cli('--json')[1])
        self.assertEqual([x['title'] for x in j['leftovers']], ['nightlane-test-U3', 'nl-probe-groups'])
        self.assertEqual(j['leftovers'][0]['workspace'], 'workspace:6')

    def test_never_closes_them(self):
        self.add_ws(ws('workspace:6', 'UUID-T', 'nightlane-test-U3', 'S-T6'))
        self.cli()
        self.cli('tidy')
        self.assertFalse([c for c in self.calls() if c[0] != 'tree' and c[:2] != ['workspace-group', 'list']
                          and 'workspace:6' in c])

    def test_no_cmux_tree(self):
        self.assertEqual(tabs.leftovers(None), [])
        self.assertEqual(tabs.leftovers({'windows': []}), [])

if __name__ == '__main__':
    unittest.main()
