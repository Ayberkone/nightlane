"""fix-disaster-recovery U6 (W120): `nightlane recover --chats`. The owner's other tabs that came back as a bare shell
and have a cmux resume binding (`cmux surface resume get --json`) are listed with their titles; asked once (y/N;
without a terminal: list only); on y each tab gets its own recorded resume command. Lane tabs and the manager are
never listed; an agent tab, a tab without a binding or a cleared binding is never touched; the supervisor never
runs this."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from _fsutil import _wj  # noqa: E402

from nightlane import backends, cli, recover  # noqa: E402
from nightlane import core as ap  # noqa: E402
from nightlane import supervisor as sup  # noqa: E402
from test_recover_u3 import CrashedCmux  # noqa: E402

DEADLINE = '2026-12-02T07:00:00'
CMD_X = ("cd -- '/Users/o/work' 2>/dev/null || [ ! -d '/Users/o/work' ] && /bin/sh -c '\"$([ -x "
         "\"${CMUX_CLAUDE_WRAPPER_SHIM:-}\" ] && printf '\\''%s'\\'' \"$CMUX_CLAUDE_WRAPPER_SHIM\" || printf claude)\" "
         "'\\''--resume'\\'' '\\''sid-x'\\'' '\\''--permission-mode'\\'' '\\''auto'\\'''")
CMD_Z = "cd -- '/Users/o/notes' && claude --resume sid-z"


def binding(cmd, cleared=False):
    """The real shape of `cmux surface resume get --json` (trimmed to the keys that matter)."""
    return {'agent_restore_admission_supported': True, 'cleared': cleared, 'pane_ref': 'pane:1',
            'restore_record': {'kind': 'claude', 'mode': 'resumeAgent'},
            'resume_binding': {'approval_policy': 'manual', 'auto_resume': False, 'command': cmd, 'cwd': '/Users/o',
                               'kind': 'claude', 'name': 'Claude Code', 'source': 'agent-hook'},
            'surface_ref': 'surface:9'}


class ChatsCmux(CrashedCmux):
    """A crashed cmux that also answers `surface resume get --json --surface <id>`."""

    def __init__(self, agents, bindings):
        super().__init__(agents)
        self.bindings = bindings

    def run(self, *args, timeout=None):
        self.calls.append(('run', *args))
        if args[:4] == ('surface', 'resume', 'get', '--json'):
            tab = args[args.index('--surface') + 1]
            if tab in self.bindings:
                return subprocess.CompletedProcess(args, 0, json.dumps(self.bindings[tab]), '')
            return subprocess.CompletedProcess(args, 1, '', 'no resume binding')
        return subprocess.CompletedProcess(args, 1, '', 'unexpected')


def surfaces(**titles):
    return [{'id': i, 'ref': f'surface:{n}', 'tty': f'/dev/ttys0{n}', 'title': t, 'type': 'terminal'}
            for n, (i, t) in enumerate(titles.items())]


class RecoverChats(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        sup_dir = os.path.join(self.state, 'supervisor')
        os.makedirs(sup_dir)
        self.tree = surfaces(A='lane a', D='old done lane', M='manager', X='owner chat: taxes', Y='busy chat',
                             Z='notes', N='plain shell', C='cleared one')
        for mod, name, val in ((ap, 'STATE_DIR', self.state), (sup, 'SUP_DIR', sup_dir),
                               (sup, 'QUEUE', os.path.join(sup_dir, 'queue.json')),
                               (sup, 'MEM', os.path.join(sup_dir, 'mem.json')),
                               (sup, 'slog', lambda *a: None),
                               (recover, 'tree', lambda b: list(self.tree))):
            p = mock.patch.object(mod, name, val)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(backends.use, None)
        for tab, status in (('A', 'running'), ('D', 'done')):
            _wj(os.path.join(self.state, f'{tab}.json'), {
                'goal': f'/w/{tab}/NIGHTLANE-{tab}.md', 'status': status, 'cycle': 3, 'deadline': DEADLINE,
                'backend': 'cmux', 'repo': f'/w/{tab}', 'agent_session': f'sid-{tab}'})
        _wj(sup.QUEUE, {'manager_surface': 'M', 'manager_session': 'sid-m'})
        every = {k: binding(f'claude --resume sid-{k}') for k in 'ADM'}
        every.update(X=binding(CMD_X), Y=binding('claude --resume sid-y'), Z=binding(CMD_Z),
                     C=binding('claude --resume sid-c', cleared=True))
        self.fake = ChatsCmux({'A': 'shell', 'D': 'shell', 'M': 'shell', 'X': 'shell', 'Y': 'agent', 'Z': 'shell',
                               'N': 'shell', 'C': 'shell'}, every)
        backends.use(self.fake)
        self.asked = []

    def typed(self):
        return [c[1:] for c in self.fake.calls if c[0] in ('send_text', 'paste', 'send_key', 'new_tab')]

    def ask(self, answer):
        def f(question, out):
            self.asked.append(question)
            return answer
        return f

    def test_lists_only_the_owners_shell_chats_with_a_binding(self):
        found = recover.chats(self.fake)
        self.assertEqual([(c['tab'], c['title'], c['command']) for c in found],
                         [('X', 'owner chat: taxes', CMD_X), ('Z', 'notes', CMD_Z)])
        self.assertEqual(self.typed(), [])

    def test_yes_types_each_tabs_own_recorded_command(self):
        out = io.StringIO()
        self.assertEqual(recover.recover_chats(out=out, ask=self.ask(True)), 0)
        self.assertEqual(len(self.asked), 1)  # asked once, for all of them
        self.assertEqual(self.typed(), [('X', CMD_X, True), ('Z', CMD_Z, True)])
        text = out.getvalue()
        self.assertIn('owner chat: taxes  (X)', text)
        self.assertIn('owner chat: taxes: restarted', text)
        self.assertIn('notes: restarted', text)

    def test_no_types_nothing(self):
        out = io.StringIO()
        self.assertEqual(recover.recover_chats(out=out, ask=self.ask(False)), 0)
        self.assertEqual(self.typed(), [])
        self.assertIn('nothing typed', out.getvalue())

    def test_without_a_terminal_only_lists(self):
        out = io.StringIO()
        with mock.patch.object(sys.stdin, 'isatty', lambda: False):
            self.assertEqual(recover.recover_chats(out=out), 0)
        self.assertEqual(self.typed(), [])
        self.assertIn('not in a terminal: only listed', out.getvalue())
        self.assertIn('notes  (Z)', out.getvalue())

    def test_dry_run_lists_and_never_asks(self):
        out = io.StringIO()
        self.assertEqual(recover.recover_chats(dry=True, out=out, ask=self.ask(True)), 0)
        self.assertEqual(self.asked, [])
        self.assertEqual(self.typed(), [])
        self.assertIn('dry run', out.getvalue())

    def test_a_tab_that_stopped_being_a_shell_is_left_alone(self):
        def ask(question, out):
            self.fake.agents['X'] = 'agent'  # the owner restarted it by hand while the question was open
            return True
        out = io.StringIO()
        recover.recover_chats(out=out, ask=ask)
        self.assertEqual(self.typed(), [('Z', CMD_Z, True)])
        self.assertIn('owner chat: taxes: no longer a shell — left alone', out.getvalue())

    def test_nothing_to_do(self):
        self.tree = surfaces(A='lane a', Y='busy chat', N='plain shell')
        out = io.StringIO()
        self.assertEqual(recover.recover_chats(out=out, ask=self.ask(True)), 0)
        self.assertEqual(self.asked, [])
        self.assertIn('no other tab came back as a shell', out.getvalue())

    def test_unreadable_binding_answer_is_skipped(self):
        def run(*args, timeout=None):
            if '--surface' in args and args[args.index('--surface') + 1] == 'X':
                return subprocess.CompletedProcess(args, 0, '{broken', '')
            return ChatsCmux.run(self.fake, *args, timeout=timeout)
        self.fake.run = run
        self.assertEqual([c['tab'] for c in recover.chats(self.fake)], ['Z'])

    def test_cli_flag_and_usage(self):
        out = io.StringIO()
        with mock.patch.object(sys.stdin, 'isatty', lambda: False):
            self.assertEqual(recover.cli(['--chats'], out=out), 0)
        self.assertIn('notes  (Z)', out.getvalue())
        self.assertEqual(self.typed(), [])
        help_ = io.StringIO()
        recover.cli(['--help'], out=help_)
        self.assertIn('--chats', help_.getvalue())
        self.assertIn('recover --chats', cli.USAGE)
        with mock.patch.object(sys, 'stderr', io.StringIO()):
            self.assertEqual(recover.cli(['--chat']), 2)

    def test_the_supervisor_never_runs_it(self):
        with open(sup.__file__, encoding='utf-8') as f:
            src = f.read()
        for name in ('recover_chats', 'recover.chats(', 'resume_command'):
            self.assertNotIn(name, src)

    def test_tr_strings_in_step(self):
        from nightlane import i18n
        keys = [k for k in i18n.STRINGS['en'] if k.startswith('recover.chats_')]
        self.assertEqual(len(keys), 7)
        for k in keys:
            self.assertIn(k, i18n.STRINGS['tr'])


if __name__ == '__main__':
    unittest.main()
