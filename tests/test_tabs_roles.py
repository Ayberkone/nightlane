"""`nightlane tabs` as a "which tab is what" table — a role and one action for every tab (pure, fake tree)."""
import json, os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (clean NIGHTLANE_* environment)
from nightlane import tabs  # noqa: E402


def surf(sid, title, tty):
    return {'id': sid, 'ref': 'surface:' + sid[-1], 'title': title, 'tty': tty, 'type': 'terminal'}


def ws(ref, uuid, title, *surfaces):
    return {'id': uuid, 'ref': ref, 'title': title, 'panes': [{'surfaces': list(surfaces)}]}


SECRET = 'acme-payroll secret roadmap'  # another repo's tab title: must appear nowhere

TREE = {'windows': [{'workspaces': [
    ws('workspace:1', 'UUID-MGR', 'manager',
       surf('S-MGR1', 'batch manager', 'ttys001'),
       surf('S-HLP2', '✳ quick question', 'ttys002'),      # the owner's helper Claude session
       surf('S-SH3', 'zsh', 'ttys003')),                   # a plain shell
    ws('workspace:4', 'UUID-RUN', 'fix-login', surf('S-RUN4', 'fix-login', 'ttys004')),
    ws('workspace:5', 'UUID-FIN', 'docs', surf('S-FIN5', 'docs', 'ttys005')),
    ws('workspace:6', 'UUID-OTHER', SECRET, surf('S-OTH6', SECRET, 'ttys006'))]}]}

LANES = {
    'S-RUN4': {'status': 'running', 'goal': '/r/NIGHTLANE-fix-login.md', 'workspace': 'UUID-RUN', 'backend': 'cmux'},
    'S-FIN5': {'status': 'finished', 'goal': '/r/NIGHTLANE-docs.md', 'workspace': 'UUID-FIN', 'backend': 'cmux',
               'summary_at': '2026-12-01T05:00:00'},
    'S-GONE': {'status': 'finished', 'goal': '/r/NIGHTLANE-old.md', 'workspace': 'UUID-GONE', 'backend': 'cmux'},
}
Q = {'manager_surface': 'S-MGR1'}
CLAUDE_TTYS = {'ttys001', 'ttys002', 'ttys004', 'ttys005'}


class Classify(unittest.TestCase):
    def rows(self, **kw):
        kw.setdefault('claude_ttys', CLAUDE_TTYS)
        return {r['surface']: r for r in tabs.classify(TREE, LANES, Q, **kw)}

    def test_every_tab_gets_its_role(self):
        by = self.rows()
        self.assertEqual({k: r['role'] for k, r in by.items()}, {
            'S-MGR1': tabs.MANAGER, 'S-HLP2': tabs.HELPER, 'S-SH3': tabs.SHELL,
            'S-RUN4': tabs.LANE_RUNNING, 'S-FIN5': tabs.LANE_FINISHED, 'S-OTH6': tabs.NOT_NIGHTLANE})

    def test_one_action_per_role_and_only_the_manager_talks(self):
        by = self.rows()
        self.assertEqual(by['S-MGR1']['action'], tabs.TALK_HERE)
        self.assertEqual(by['S-RUN4']['action'], tabs.LEAVE_IT)
        self.assertEqual(by['S-FIN5']['action'], tabs.CAN_CLOSE)
        for s in ('S-HLP2', 'S-SH3', 'S-OTH6'):
            self.assertEqual(by[s]['action'], '', s)
        self.assertEqual([s for s, r in by.items() if r['action'] == tabs.TALK_HERE], ['S-MGR1'])
        self.assertTrue(by['S-FIN5']['why'])  # a can-close row says why
        self.assertTrue(all(r['why'] for s, r in by.items() if s != 'S-OTH6'))

    def test_titles_of_nightlane_tabs(self):
        by = self.rows()
        self.assertEqual(by['S-MGR1']['title'], 'batch manager')
        self.assertEqual(by['S-RUN4']['title'], 'fix-login')

    def test_another_repos_tab_says_nothing_more(self):
        rows = tabs.classify(TREE, LANES, Q, claude_ttys=CLAUDE_TTYS)
        other = next(r for r in rows if r['role'] == tabs.NOT_NIGHTLANE)
        self.assertEqual(other['title'], '')
        self.assertEqual(other['why'], '')
        self.assertNotIn('acme', json.dumps(rows))

    def test_a_closed_lane_tab_has_no_row(self):
        self.assertNotIn('S-GONE', self.rows())

    def test_a_held_lane_is_left_alone(self):
        lanes = dict(LANES, **{'S-RUN4': dict(LANES['S-RUN4'], status='blocked')})
        r = {x['surface']: x for x in tabs.classify(TREE, lanes, Q, claude_ttys=CLAUDE_TTYS)}['S-RUN4']
        self.assertEqual((r['role'], r['action']), (tabs.LANE_RUNNING, tabs.LEAVE_IT))
        self.assertIn('blocked', r['why'])

    def test_without_process_info_a_claude_title_marks_a_helper(self):
        by = self.rows(claude_ttys=None)
        self.assertEqual(by['S-HLP2']['role'], tabs.HELPER)
        self.assertEqual(by['S-SH3']['role'], tabs.SHELL)

    def test_no_manager_set(self):
        by = {r['surface']: r for r in tabs.classify(TREE, LANES, {}, claude_ttys=CLAUDE_TTYS)}
        self.assertNotIn(tabs.TALK_HERE, [r['action'] for r in by.values()])
        self.assertEqual(by['S-MGR1']['role'], tabs.NOT_NIGHTLANE)  # its workspace is no longer nightlane's
        self.assertEqual(by['S-RUN4']['role'], tabs.LANE_RUNNING)

    def test_lane_states_reads_the_state_dir(self):
        import tempfile
        from _fsutil import _wj
        d = tempfile.mkdtemp()
        _wj(os.path.join(d, 'S-RUN4.json'), LANES['S-RUN4'])
        _wj(os.path.join(d, 'S-RUN4.baseline.json'), {'tests': 1})
        _wj(os.path.join(d, 'S-TMUX.json'), dict(LANES['S-RUN4'], backend='tmux'))
        self.assertEqual(set(tabs.lane_states(d)), {'S-RUN4'})


class Cli(unittest.TestCase):
    """U2: `nightlane tabs` prints the table and points at one tab; --json gains role/action/why."""

    def setUp(self):
        import tempfile
        from unittest import mock
        from _fsutil import _wj
        self.sd = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.sd, 'supervisor'))
        for s, st in LANES.items():
            _wj(os.path.join(self.sd, s + '.json'), st)
        self.q = dict(Q)
        self.tree = TREE
        p = mock.patch.object(tabs, '_tree', lambda b: self.tree); p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(tabs.cmux_group, 'groups', lambda b: []); p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(tabs, 'claude_ttys', lambda: CLAUDE_TTYS); p.start(); self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ, {'NIGHTLANE_LANG': 'en'}); p.start(); self.addCleanup(p.stop)

    def run_cli(self, *argv):
        import io
        from contextlib import redirect_stdout
        from _fsutil import _wj
        _wj(os.path.join(self.sd, 'supervisor', 'queue.json'), self.q)
        out = io.StringIO()
        with redirect_stdout(out):
            code = tabs.cli(list(argv), state_dir=self.sd)
        return code, out.getvalue()

    def test_table_has_tab_role_action_and_one_pointer(self):
        code, out = self.run_cli()
        self.assertEqual(code, 0)
        self.assertIn('which tab is what', out.lower())
        lines = out.splitlines()
        head = next(x for x in lines if x.strip().startswith('tab ') and 'role' in x and 'action' in x)
        self.assertTrue(head)
        fin = next(x for x in lines if 'docs' in x and tabs.LANE_FINISHED in x)
        self.assertIn(tabs.CAN_CLOSE, fin)
        run = next(x for x in lines if 'fix-login' in x and tabs.LANE_RUNNING in x)
        self.assertIn(tabs.LEAVE_IT, run)
        self.assertIn(tabs.NOT_NIGHTLANE, out)
        talk = [x for x in lines if x.startswith('talk here:')]
        self.assertEqual(talk, ['talk here: batch manager'])
        self.assertEqual(lines[-1], talk[0])  # the table ends pointing at ONE tab
        self.assertNotIn('acme', out)

    def test_no_manager_says_how_to_set_one(self):
        self.q = {}
        code, out = self.run_cli()
        self.assertEqual(code, 0)
        self.assertFalse([x for x in out.splitlines() if x.startswith('talk here:')])
        self.assertIn('nightlane supervisor manager', out.splitlines()[-1])
        self.assertNotIn('acme', out)

    def test_json_keeps_old_keys_and_adds_role_action_why(self):
        code, out = self.run_cli('--json')
        d = json.loads(out)
        self.assertTrue({'cmux', 'tabs', 'leftovers'} <= set(d))
        old = {'project', 'project_path', 'tab', 'goal', 'state', 'group', 'workspace', 'surface', 'manager'}
        for r in d['tabs']:
            self.assertTrue(old | {'role', 'action', 'why'} <= set(r), r)
        by = {r['surface']: r for r in d['tabs']}
        self.assertEqual(by['S-MGR1']['action'], tabs.TALK_HERE)
        self.assertEqual(by['S-RUN4']['role'], tabs.LANE_RUNNING)
        which = {r['surface']: r for r in d['which']}
        self.assertEqual(which['S-FIN5']['action'], tabs.CAN_CLOSE)
        self.assertEqual(which['S-OTH6']['role'], tabs.NOT_NIGHTLANE)
        self.assertEqual(d['talk_here'], 'S-MGR1')
        self.assertNotIn('acme', out)


class ClaudeTtys(unittest.TestCase):
    def test_reads_ps(self):
        from unittest import mock
        ps = 'ttys000  /u/.nvm/bin/claude\n??  /x/claude-code/bin/claude.exe\nttys003  -zsh\nttys004  claude.exe\n'
        with mock.patch.object(tabs.subprocess, 'run',
                               return_value=mock.Mock(returncode=0, stdout=ps)):
            self.assertEqual(tabs.claude_ttys(), {'ttys000', 'ttys004'})
        with mock.patch.object(tabs.subprocess, 'run', side_effect=OSError):
            self.assertIsNone(tabs.claude_ttys())


if __name__ == '__main__':
    unittest.main()
