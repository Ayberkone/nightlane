"""One voice across help.

The audit found: `help all` said init writes `.claude/settings.json` (it writes settings.local.json); the deadline and
cycle defaults were repeated (and could drift) in three parsers; `nightlane "<task>"` had no --max-cost / --max-tokens /
--model / --backend; `status --bogus` printed the lane as if nothing was wrong; `report --sinc 2h` silently meant
--since (argparse abbreviations); help pointed at repo paths (docs/…, examples/…) a pip user does not have; several
options had no help; "nothing ran yet" hints said `run <goal.md>` (a file a newcomer has not written); and `status`
outside any terminal tab said it "needs a terminal tab" instead of showing the lanes.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import argparse, contextlib, glob, io, os, re, shutil, tempfile, unittest
from unittest import mock

from nightlane import cli, core, i18n, init, oneshot, plancheck, run

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
# every command that builds an argparse parser, called with --help so each parser is made (and nothing runs)
HELP_CALLS = (['run'], ['headless'], ['plan'], ['init'], ['doctor'], ['demo'], ['land'], ['report'],
              ['dashboard', '--serve'], ['do'], ['supervisor', 'queue'], ['supervisor', 'install-launchd'],
              ['supervisor', 'install-systemd'], ['tabs'])
MUST_SEE = {'nightlane run', 'nightlane headless', 'nightlane plan', 'nightlane init', 'nightlane doctor',
            'nightlane demo', 'nightlane land', 'nightlane report', 'nightlane dashboard --serve', 'nightlane do',
            'nightlane start'}
# files a parallel lane owned (tabs.py, supervisor.py) were left out here until that lane landed; empty since
OTHER_LANE = set()  # tabs.py / supervisor.py use core.Parser now
OTHER_LANE_FILES = ()


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def made_parsers():
    made = []
    orig = argparse.ArgumentParser.__init__

    def record(self, *a, **kw):
        orig(self, *a, **kw)
        made.append(self)

    with mock.patch.object(argparse.ArgumentParser, '__init__', record):
        for call in HELP_CALLS:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                try:
                    cli.main(call + ['--help'])
                except SystemExit:
                    pass
        core.start_parser()
    return made


def run_cli(argv, env=None):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.dict(os.environ, env or {}):
        try:
            rc = cli.main(argv)
        except SystemExit as e:
            rc = e.code
    return rc, out.getvalue(), err.getvalue()


NO_TAB = {'CMUX_SURFACE_ID': '', 'TMUX_PANE': '', 'TMUX': '', 'HERDR_PANE_ID': '', 'NIGHTLANE_LANE': '',
          'NIGHTLANE_BACKEND': ''}


class EveryParser(unittest.TestCase):
    """AC: a test walks every subparser and fails on an option without help, and on allow_abbrev left on."""

    @classmethod
    def setUpClass(cls):
        cls.parsers = made_parsers()

    def test_the_walk_reaches_every_command(self):
        self.assertLessEqual(MUST_SEE, {p.prog for p in self.parsers})

    def test_no_parser_allows_abbreviations(self):
        on = sorted({p.prog for p in self.parsers if p.allow_abbrev and p.prog not in OTHER_LANE})
        self.assertEqual(on, [], 'parsers with allow_abbrev on (pass allow_abbrev=False or use core.Parser)')

    def test_every_option_has_help(self):
        bad = sorted({f"{p.prog} {(act.option_strings or [act.dest])[0]}" for p in self.parsers
                      if p.prog not in OTHER_LANE for act in p._actions
                      if not isinstance(act, argparse._HelpAction) and not act.help})
        self.assertEqual(bad, [], 'options without a help string')

    def test_every_parser_in_the_source_turns_abbreviations_off(self):
        """A parser the walk does not reach (dashboard_data's own main) is caught here."""
        bad = []
        for f in glob.glob(os.path.join(ROOT, 'nightlane', '*.py')):
            if os.path.basename(f) in OTHER_LANE_FILES:
                continue
            for n, line in enumerate(read(f).splitlines(), 1):
                if 'ArgumentParser(' in line and 'allow_abbrev=False' not in line and 'class ' not in line \
                        and not line.strip().startswith('#'):
                    bad.append(f'{os.path.basename(f)}:{n}')
        self.assertEqual(bad, [])


class NoAbbreviations(unittest.TestCase):
    def test_report_sinc_is_an_error_with_a_did_you_mean(self):
        rc, out, err = run_cli(['report', '--sinc', '2h'])
        self.assertEqual(rc, 2)
        self.assertIn('did you mean --since?', err)

    def test_run_dry_is_not_dry_run(self):
        rc, out, err = run_cli(['run', 'goal.md', '--dry'])
        self.assertEqual(rc, 2)
        self.assertIn('did you mean --dry-run?', err)

    def test_task_form_unknown_option_names_the_close_one(self):
        rc, out, err = run_cli(['do', 'add a thing', '--max-cots', '3'])
        self.assertEqual(rc, 2)
        self.assertIn('did you mean --max-cost?', err)

    def test_task_form_refuses_an_abbreviation(self):
        with self.assertRaises(ValueError):
            oneshot.parse(['do', 'add a thing', '--dry'])


class TaskFormPassesThrough(unittest.TestCase):
    def test_budget_model_and_backend_reach_run(self):
        t = oneshot.parse(['add a greet function', '--max-cost', '5', '--max-tokens', '2M', '--model', 'opus',
                           '--backend', 'headless'])
        self.assertEqual((t.max_cost, t.max_tokens, t.model, t.backend), (5.0, 2000000, 'opus', 'headless'))
        argv = oneshot.run_argv(t, '/g.md', 'nightlane/x', '/repo', 'headless')
        for pair in (['--model', 'opus'], ['--max-tokens', '2000000'], ['--max-cost', '5'], ['--backend', 'headless']):
            i = argv.index(pair[0])
            self.assertEqual(argv[i:i + 2], pair)

    def test_flags_may_come_first(self):
        self.assertTrue(oneshot.is_task(['--model', 'opus', 'add a thing']))

    def test_nothing_extra_without_the_flags(self):
        argv = oneshot.run_argv(oneshot.parse(['add a thing']), '/g.md', 'b', '/r', 'cmux')
        self.assertFalse({'--model', '--max-tokens', '--max-cost'} & set(argv))

    def test_a_bad_backend_or_cost_is_refused_before_planning(self):
        for extra in (['--backend', 'screen'], ['--max-cost', 'lots']):
            with self.assertRaises(ValueError):
                oneshot.parse(['add a thing'] + extra)

    def test_the_backend_flag_picks_the_backend(self):
        self.assertEqual(run.pick_backend(oneshot.parse(['add a thing', '--backend', 'tmux']).backend), 'tmux')

    def test_help_names_the_flags(self):
        rc, out, err = run_cli(['do', '--help'])
        for flag in ('--max-cost', '--max-tokens', '--model', '--backend'):
            self.assertIn(flag, out)
            self.assertIn(flag, cli.USAGE.split('\n\n')[0])


class Status(unittest.TestCase):
    def test_unknown_flag_is_refused(self):
        rc, out, err = run_cli(['status', '--alll'], NO_TAB)
        self.assertEqual(rc, 2)
        self.assertIn("unknown option '--alll', did you mean --all?", err)
        self.assertEqual(out, '')

    def test_unknown_flag_is_refused_inside_a_tab_too(self):
        rc, out, err = run_cli(['status', '--bogus'], dict(NO_TAB, NIGHTLANE_LANE='x'))
        self.assertEqual(rc, 2)

    def test_outside_a_tab_status_lists_the_lanes_and_never_says_this_tab(self):
        # its own empty state dir: the run's shared sandbox holds whatever lane another test saved there (17 Dec, a
        # paused lane left by a baseline test failed this check in a land run)
        state = tempfile.mkdtemp(prefix='nl-status-empty-')
        self.addCleanup(shutil.rmtree, state, True)
        with mock.patch.object(core, 'STATE_DIR', state):
            rc, out, err = run_cli(['status'], NO_TAB)
        self.assertEqual(rc, 0)
        self.assertNotIn('tab', out + err)
        self.assertIn('nightlane "<task>"', out)  # nothing ran yet: the newcomer's start

    def test_outside_a_tab_json_says_how_to_name_a_lane(self):
        rc, out, err = run_cli(['status', '--json'], NO_TAB)
        self.assertEqual(rc, 2)
        self.assertIn('NIGHTLANE_LANE=<lane>', err)

    def test_help_says_tab_only_for_the_tab_case(self):
        text = cli.sub_help('status')
        self.assertIn("outside a lane's tab", text)


class OneVoice(unittest.TestCase):
    def test_help_all_names_the_settings_file_init_writes(self):
        self.assertIn(init.LOCAL, cli.USAGE)
        self.assertNotRegex(cli.USAGE, r'into \.claude/settings\.json')

    def test_defaults_are_said_once_and_match_the_code(self):
        said = f'until {core.DEFAULT_UNTIL}, at most {core.DEFAULT_MAX_CYCLES} cycles'
        self.assertEqual(cli.USAGE.count(said), 1)
        self.assertEqual(cli.USAGE.count(core.DEFAULT_UNTIL), 1)
        self.assertEqual(cli.USAGE.count(f'at most {oneshot.CAP}'), 1)
        self.assertNotIn('default', cli.SHORT_USAGE)  # the short list states no default to drift
        p = core.start_parser()
        self.assertEqual((p.get_default('max_cycles'), p.get_default('max_agents')),
                         (core.DEFAULT_MAX_CYCLES, core.DEFAULT_MAX_AGENTS))
        self.assertEqual(plancheck.MAX_CYCLES, core.DEFAULT_MAX_CYCLES)
        self.assertIn(core.DEFAULT_UNTIL, core.overnight_hint())

    def test_pointers_are_urls_or_help_topics(self):
        bare = re.compile(r'(?<![/\w.])(docs|examples)/')
        texts = {'USAGE': cli.USAGE, 'SHORT_USAGE': cli.SHORT_USAGE, 'run.NO_MODE': run.NO_MODE}
        texts.update({f'sub_help {c}': cli.sub_help(c) for c in cli.OWN_HELP_MISSING})
        for lang, table in i18n.STRINGS.items():
            texts.update({f'i18n {lang} {k}': v for k, v in table.items() if isinstance(v, str)})
        bad = [k for k, v in texts.items() if bare.search(v)]
        self.assertEqual(bad, [])
        self.assertTrue(cli.DOCS_URL.startswith('https://github.com/'))
        for name in ('doctor.py', 'notify.py', 'run.py'):  # the fix lines they print
            src = read(os.path.join(ROOT, 'nightlane', name))
            self.assertNotRegex(src, r"see (docs|examples)/", name)

    def test_nothing_ran_yet_hints_suggest_the_task_form(self):
        for lang in ('en', 'tr'):
            for key in ('report.sum_none', 'dash.v3.start_one'):
                text = i18n.t(key, lang)
                self.assertNotIn('run <', text, (lang, key))
                self.assertIn('nightlane "<', text, (lang, key))
