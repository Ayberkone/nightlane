"""A repo wired by an older nightlane gets the hooks added since, and a prompt suggestion is known without the hook.

The evidence, 17 Dec: the ghost-draft fix tells Claude Code's suggested prompt from the owner's unsent words through
a new `SubagentStop` hook (`hook-subagent`, init.HOOKS). Only `nightlane init` writes hooks and no repo was wired
again, so not one repo had the hook: no tab had a kept suggestion, and a manager's wakes were held for 5.5 h behind
the suggestion "try a tournament on the test address", word for word a phrase of that tab's last reply. `doctor`
said "missing: hook-subagent", but nobody runs doctor.

Now (1): whenever nightlane meets a repo whose settings already hold its hooks (the `supervisor ensure` prompt hook,
`nightlane run` / `start`, `supervisor manager <tab>`), every init.HOOKS entry that is missing is added to that same
settings file: init's merge and backup, other hooks and keys kept, one log line, nothing written when nothing is
missing. A repo with no nightlane hooks, a plugin-wired repo and global settings are left alone.
(2): a held "draft" found word for word in the tab's own last reply, with nothing sent after that reply, is the
prompt suggestion; owner text that differs from the reply in any way stays a draft.

Temp folders for every settings file and transcript, a fake backend, a fake clock; no real tab is read or typed
into, no real ~/.claude is read or written."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib, datetime as dt, glob, io, json, os, re, subprocess, sys, time, unittest
from unittest import mock

import test_ghost_draft as ghost  # noqa: E402  module import: its test classes must not run twice
import test_handoff_only_new_ends as h1  # noqa: E402  module import, as above
from nightlane import backends, core, init, run, supervisor  # noqa: E402

T0 = h1.T0
OLD_BASE = '/opt/old/bin/nightlane'  # how the older install's hooks call nightlane
NEW = 'hook-subagent'  # the hook added since the repos were wired
FORMATTER = {'matcher': 'Edit', 'hooks': [{'type': 'command', 'command': 'prettier --write'}]}
ADDED_RE = re.compile(r'hooks: added (.*) to (\S*settings(?:\.local)?\.json)')


def old_settings(missing=(NEW,)):
    """A settings dict as an older `nightlane init` left it: every hook but `missing`, beside the owner's own."""
    s = {'permissions': {'allow': ['Bash(ls *)'], 'deny': ['Bash(rm *)']}, 'env': {'KEEP': '1'},
         'statusLine': {'type': 'command', 'command': 'my-statusline'},
         'hooks': {'PostToolUse': [dict(FORMATTER)], 'SessionStart': [{'hooks': [{'type': 'command',
                                                                               'command': 'echo hi'}]}]}}
    s, _changes = init.merge(s, OLD_BASE)
    for ev, _m, sub, tok in init.HOOKS:
        if sub not in missing:
            continue
        groups = s['hooks'][ev]
        for g in groups:
            g['hooks'] = [h for h in g['hooks'] if not init.is_ours(h['command'], tok)]
        s['hooks'][ev] = [g for g in groups if g['hooks']]
        if not s['hooks'][ev]:
            del s['hooks'][ev]
    return s


def without_ours(settings):
    """`settings` with every nightlane hook taken out: what must be the same before and after a top-up."""
    out = json.loads(json.dumps(settings))
    for ev in list(out.get('hooks') or {}):
        groups = []
        for g in out['hooks'][ev]:
            g = dict(g, hooks=[h for h in g['hooks'] if 'nightlane' not in h['command']])
            if g['hooks']:
                groups.append(g)
        if groups:
            out['hooks'][ev] = groups
        else:
            del out['hooks'][ev]
    return out


class TopUpBase(h1.Base):
    """A git repo under a temp HOME (h1.Base: HOME, the state folder and the supervisor's files are all temp)."""

    def setUp(self):
        super().setUp()
        self.tmp = os.path.realpath(self.tmp)  # macOS: /var is a link, git answers with the real path
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(os.path.join(self.repo, '.claude', 'plans'))
        h1.git(self.repo, 'init', '-q', '-b', 'main')
        # HOME is temp, so no global identity: a runner whose hostname has no domain refuses the commit
        h1.git(self.repo, 'config', 'user.name', 't'); h1.git(self.repo, 'config', 'user.email', 't@example.com')
        self.local = os.path.join(self.repo, init.LOCAL)
        self.shared = os.path.join(self.repo, init.SHARED)
        self.user = os.path.join(self.tmp, '.claude', 'settings.json')  # HOME is self.tmp
        self.goal = os.path.join(self.repo, '.claude', 'plans', 'NIGHTLANE-demo.md')
        with open(self.goal, 'w') as f:
            f.write('# goal\n\n## Units\n\n- [ ] U1 a\n')
        self.handoff = os.path.join(self.repo, '.claude', 'plans', 'PLAN-lanes.md')
        with open(self.handoff, 'w') as f:
            f.write('# plan\n')
        self.fake = ghost.FakeBackend(screens={}, ready={})
        backends.use(self.fake)
        self.addCleanup(backends.use, None)
        envp = mock.patch.dict(os.environ, CLAUDE_PROJECT_DIR=self.repo, NIGHTLANE_LANE='tab-u1',
                               NIGHTLANE_NO_CAFFEINATE='1')
        envp.start(); self.addCleanup(envp.stop)

    # -- the settings files
    def put(self, path, settings):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        text = settings if isinstance(settings, str) else json.dumps(settings, indent=2) + '\n'
        with open(path, 'w') as f:
            f.write(text)
        return text

    def text(self, path):
        with open(path) as f:
            return f.read()

    def settings(self, path):
        return json.loads(self.text(path))

    def backups(self, path):
        return sorted(glob.glob(glob.escape(path) + '.nightlane-bak-*'))

    def lane_log(self):
        try:
            return self.text(os.path.join(self.state, 'tab-u1.log'))
        except OSError:
            return ''

    # -- the three places nightlane meets a repo
    def prompt_hook(self):
        """The `supervisor ensure` UserPromptSubmit hook fires in a session of self.repo → (rc, its stdout)."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = supervisor.cli(['ensure'])
        return rc, out.getvalue()

    def in_repo(self):
        old = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, old)

    def lane_start(self):
        """`nightlane start <goal>` typed in a tab whose session runs in self.repo."""
        self.in_repo()
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = core.cli(['start', self.goal, '--for', '1h', '--no-baseline'])
        self.assertEqual(rc, 0, out.getvalue())
        return out.getvalue()

    def run_wires(self):
        """The hook step of `nightlane run` for a lane in the owner's own checkout."""
        out = io.StringIO()
        with contextlib.redirect_stderr(io.StringIO()):
            rc = run.wire_hooks(self.repo, False, 'cmux', False, out)
        self.assertEqual(rc, 0, out.getvalue())
        return out.getvalue()

    def register_manager(self, tab='MGR2'):
        """`nightlane supervisor manager <tab> <hand-off file>` for self.repo."""
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return supervisor.set_manager_cli([tab, self.handoff, '--yes'])

    def added(self, text):
        """[(hooks named, path)] of the `hooks: added … to <path>` lines in `text`."""
        return ADDED_RE.findall(text)

    def assert_topped_up(self, path, before_text, missing=(NEW,)):
        after = self.settings(path)
        wired = init.wired(after)
        self.assertEqual([sub for sub, yes in wired.items() if not yes], [], 'a nightlane hook is still missing')
        before = json.loads(before_text)
        self.assertEqual(without_ours(after), without_ours(before), 'the owner\'s own hooks or keys changed')
        ours = [c for groups in after['hooks'].values() for c in init._commands(groups) if 'nightlane' in c]
        self.assertEqual(len(ours), len(init.HOOKS), f'a nightlane hook was added twice or dropped: {ours}')
        for ev, _m, sub, tok in init.HOOKS:  # the hooks that were there keep their command, in their place
            if sub in missing:
                continue
            was = [c for c in init._commands(before['hooks'][ev]) if init.is_ours(c, tok)]
            now = [c for c in init._commands(after['hooks'][ev]) if init.is_ours(c, tok)]
            self.assertEqual(now, was, sub)
        baks = self.backups(path)
        self.assertEqual(len(baks), 1, baks)
        self.assertEqual(self.text(baks[0]), before_text, 'the backup is not the file as it was')

    def assert_untouched(self, path, before_text):
        self.assertEqual(self.text(path), before_text, f'{path} was rewritten')
        self.assertEqual(self.backups(path), [])


class AWiredRepoGetsTheNewHook(TopUpBase):
    def test_the_prompt_hook_adds_the_missing_hook(self):
        before = self.put(self.local, old_settings())
        rc, out = self.prompt_hook()
        self.assertEqual(rc, 0)
        self.assertEqual(out, '', 'a UserPromptSubmit hook\'s stdout lands in the agent\'s prompt')
        self.assert_topped_up(self.local, before)

    def test_the_prompt_hook_logs_one_line_in_the_supervisor_log(self):
        self.put(self.local, old_settings())
        self.prompt_hook()
        found = self.added(self.log())
        self.assertEqual(len(found), 1, self.log())
        self.assertIn(NEW, found[0][0])
        self.assertTrue(os.path.samefile(found[0][1], self.local), found)

    def test_a_lane_start_adds_the_missing_hook_and_says_so_in_the_lane_log(self):
        before = self.put(self.local, old_settings())
        self.lane_start()
        self.assert_topped_up(self.local, before)
        found = self.added(self.lane_log())
        self.assertEqual(len(found), 1, self.lane_log())
        self.assertIn(NEW, found[0][0])
        self.assertTrue(os.path.samefile(found[0][1], self.local), found)

    def test_nightlane_run_adds_the_missing_hook_to_a_wired_checkout(self):
        before = self.put(self.local, old_settings())
        self.run_wires()
        self.assert_topped_up(self.local, before)

    def test_registering_a_manager_adds_the_missing_hook(self):
        before = self.put(self.local, old_settings())
        self.assertEqual(self.register_manager(), 0)
        self.assert_topped_up(self.local, before)
        found = self.added(self.log())
        self.assertEqual(len(found), 1, self.log())
        self.assertIn(NEW, found[0][0])

    def test_every_missing_hook_is_added_in_one_write(self):
        missing = (NEW, 'hook-message', 'hook-notify')
        before = self.put(self.local, old_settings(missing))
        self.prompt_hook()
        self.assert_topped_up(self.local, before, missing)
        found = self.added(self.log())
        self.assertEqual(len(found), 1, self.log())
        for sub in missing:
            self.assertIn(sub, found[0][0])

    def test_the_new_hook_is_called_the_way_the_file_calls_the_others(self):
        self.put(self.local, old_settings())
        self.prompt_hook()
        cmds = list(init._commands(self.settings(self.local)['hooks'].get('SubagentStop')))
        self.assertEqual(cmds, [f'{OLD_BASE} {NEW}'])

    def test_the_shared_file_is_topped_up_when_it_is_the_one_that_holds_the_hooks(self):
        before = self.put(self.shared, old_settings())
        self.prompt_hook()
        self.assert_topped_up(self.shared, before)
        self.assertFalse(os.path.exists(self.local), 'a second settings file was written')

    def test_the_local_file_is_topped_up_and_a_shared_file_without_our_hooks_is_kept(self):
        shared = self.put(self.shared, {'hooks': {'PostToolUse': [dict(FORMATTER)]}})
        before = self.put(self.local, old_settings())
        self.prompt_hook()
        self.assert_topped_up(self.local, before)
        self.assert_untouched(self.shared, shared)

    def test_the_backup_is_kept_out_of_git(self):
        h1.git(self.repo, 'add', '-A'); h1.git(self.repo, 'commit', '-q', '-m', 'start', '--no-verify')
        self.put(self.local, old_settings())  # as init leaves it: not in git (a tracked one is not topped up, R4)
        self.prompt_hook()
        self.assertEqual(len(self.backups(self.local)), 1)
        seen = h1.git(self.repo, 'status', '--porcelain', '--untracked-files=all')
        self.assertNotIn('nightlane-bak', seen, 'an agent\'s `git add -A` would commit the backup')

    def test_a_second_prompt_writes_nothing_more(self):
        before = self.put(self.local, old_settings())
        self.prompt_hook()
        once = self.text(self.local)
        for _ in range(3):
            self.prompt_hook()
        self.lane_start()
        self.register_manager()
        self.assertEqual(self.text(self.local), once)
        self.assert_topped_up(self.local, before)  # still one backup
        self.assertEqual(len(self.added(self.log()) + self.added(self.lane_log())), 1, self.log())


class TheTopUpItself(TopUpBase):
    def test_an_empty_hook_list_of_the_owner_is_kept(self):
        s = old_settings()
        s['hooks']['PreCompact'] = []
        before = self.put(self.local, s)
        self.prompt_hook()
        self.assert_topped_up(self.local, before)
        self.assertEqual(self.settings(self.local)['hooks']['PreCompact'], [])

    def test_a_dry_run_says_what_it_would_add_and_writes_nothing(self):
        before = self.put(self.local, old_settings())
        out = io.StringIO()
        self.assertEqual(run.wire_hooks(self.repo, False, 'cmux', True, out), 0)
        self.assertIn(NEW, out.getvalue())
        self.assert_untouched(self.local, before)
        self.assertEqual(self.added(self.log()), [])

    def test_a_hook_only_the_user_settings_miss_is_not_left_as_an_empty_event(self):
        # SubagentStop runs from the user's file: the repo file gets no `"SubagentStop": []` for the others' sake
        s, _ = init.merge({}, OLD_BASE)
        self.put(self.user, {'hooks': {'SubagentStop': s['hooks']['SubagentStop']}})
        before = self.put(self.local, old_settings((NEW, 'hook-notify')))
        self.prompt_hook()
        after = self.settings(self.local)
        self.assertNotIn('SubagentStop', after['hooks'])
        self.assertTrue(init.wired(after)['hook-notify'])
        self.assertEqual(len(self.backups(self.local)), 1)
        self.assertEqual(self.text(self.backups(self.local)[0]), before)

    def test_init_no_longer_says_an_open_session_needs_a_restart(self):
        # Claude Code watches its settings files (docs: edits to hooks are normally picked up); the old closing
        # line said new hooks load "only after a restart"
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(init.cli([self.repo, '--no-goal']), 0)
        said = out.getvalue()
        self.assertIn('normally pick the new hooks up by themselves', said)
        self.assertNotIn('only after a restart', said)
        self.assertTrue(init.wired(self.settings(self.local))[NEW])


class NothingMissingNothingWritten(TopUpBase):
    def full(self):
        s, _ = init.merge({'hooks': {'PostToolUse': [dict(FORMATTER)]}}, OLD_BASE)
        return s

    def test_a_fully_wired_file_is_not_rewritten(self):
        before = self.put(self.local, self.full())
        stamp = os.stat(self.local).st_mtime_ns
        self.prompt_hook()
        self.lane_start()
        self.run_wires()
        self.register_manager()
        self.assert_untouched(self.local, before)
        self.assertEqual(os.stat(self.local).st_mtime_ns, stamp)
        self.assertEqual(self.added(self.log()) + self.added(self.lane_log()), [])
        self.assertEqual(sorted(os.listdir(os.path.join(self.repo, '.claude'))), ['plans', 'settings.local.json'])

    def test_a_hook_the_user_settings_already_run_is_not_added_to_the_repo(self):
        before = self.put(self.local, old_settings())
        s, _ = init.merge({}, OLD_BASE)
        user = self.put(self.user, {'hooks': {'SubagentStop': s['hooks']['SubagentStop']}})
        self.prompt_hook()
        self.assert_untouched(self.local, before)  # it would run twice
        self.assert_untouched(self.user, user)


class LeftAlone(TopUpBase):
    def everywhere(self):
        self.prompt_hook()
        self.lane_start()
        self.register_manager()

    def test_a_repo_with_no_settings_file_gets_none(self):
        self.everywhere()
        self.assertEqual(sorted(os.listdir(os.path.join(self.repo, '.claude'))), ['plans'])
        self.assertFalse(os.path.exists(self.user))
        self.assertEqual(self.added(self.log()) + self.added(self.lane_log()), [])

    def test_a_repo_with_no_nightlane_hooks_is_left_alone(self):
        local = self.put(self.local, {'hooks': {'PostToolUse': [dict(FORMATTER)]}, 'env': {'KEEP': '1'}})
        shared = self.put(self.shared, {'permissions': {'allow': ['Bash(ls *)']}})
        self.everywhere()
        self.assert_untouched(self.local, local)
        self.assert_untouched(self.shared, shared)

    def test_a_plugin_wired_repo_is_left_alone(self):
        shared = self.put(self.shared, {'enabledPlugins': {'nightlane@nightlane': True}})
        self.everywhere()
        self.assert_untouched(self.shared, shared)
        self.assertFalse(os.path.exists(self.local))

    def test_old_hooks_beside_the_plugin_are_left_alone(self):
        # the plugin runs every hook no settings file wires, the new one too: nothing is missing
        before = self.put(self.local, old_settings())
        user = self.put(self.user, {'enabledPlugins': {'nightlane@nightlane': True}})
        self.everywhere()
        self.assert_untouched(self.local, before)
        self.assert_untouched(self.user, user)

    def test_global_settings_that_hold_the_hooks_are_left_alone(self):
        user = self.put(self.user, old_settings())
        self.everywhere()
        self.assert_untouched(self.user, user)
        self.assertEqual(sorted(os.listdir(os.path.join(self.repo, '.claude'))), ['plans'])

    def test_global_settings_are_left_alone_when_the_repo_is_topped_up(self):
        user = self.put(self.user, old_settings())
        before = self.put(self.local, old_settings())
        self.prompt_hook()
        self.assert_topped_up(self.local, before)
        self.assert_untouched(self.user, user)

    def test_a_settings_file_that_is_not_json_is_left_alone(self):
        broken = self.put(self.local, '{"hooks": {"Stop": [{"hooks": [{"type": "command", "command": '
                                      f'"{OLD_BASE} hook-stop"' + '}]}]')  # hand-edited, a bracket short
        rc, out = self.prompt_hook()
        self.assertEqual((rc, out), (0, ''))
        self.assert_untouched(self.local, broken)


# ---------------------------------------------------------------- (2) the suggestion is in the tab's last reply
PHRASE = 'try a tournament on the test address'
REPLY = ('The tournament flow is merged and the page builds.\n\n'
         f'Nothing else can start until you look at it. Next you could {PHRASE}, or review the diff first.\n')
OTHER_REPLY = 'Both lanes landed. Nothing can start until the owner picks the next plan.\n'
SESSION = '11111111-2222-3333-4444-555555555555'


def iso(at):
    return dt.datetime.fromtimestamp(at, dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.000Z')


class ReplyBase(ghost.Base):
    """A manager tab whose session transcript is on disk (temp), and no SubagentStop hook: the session started
    before the hook was added, so the tab has no kept suggestion."""

    def setUp(self):
        super().setUp()
        self.tmp = os.path.realpath(self.tmp)
        self.repo = os.path.join(self.tmp, 'repo'); os.makedirs(self.repo)
        self.config = os.path.join(self.tmp, 'claude')
        envp = mock.patch.dict(os.environ, CLAUDE_CONFIG_DIR=self.config,
                               NIGHTLANE_SELFCHECK_PROJECTS=os.path.join(self.config, 'projects'))
        envp.start(); self.addCleanup(envp.stop)
        with open(supervisor.QUEUE, 'w') as f:
            json.dump({'manager_surface': 'MGR', 'managers': {self.repo: {'surface': 'MGR', 'handoff': None}}}, f)
        self.fake.screens['MGR'] = ghost.screen(f'❯ {PHRASE}')

    def transcript(self, session=SESSION, cwd=None):
        d = os.path.join(self.config, 'projects', re.sub(r'[^A-Za-z0-9]', '-', cwd or self.repo))
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, f'{session}.jsonl')

    def record(self, rec, session=SESSION, cwd=None):
        with open(self.transcript(session, cwd), 'a') as f:
            f.write(json.dumps(dict(rec, sessionId=session, cwd=cwd or self.repo, isSidechain=False)) + '\n')

    def owner_sends(self, text, at=T0 - 600, **kw):
        self.record({'type': 'user', 'timestamp': iso(at), 'origin': {'kind': 'human'},
                     'message': {'role': 'user', 'content': text}}, **kw)

    def hook_fires(self, sub, payload, tab):
        """A nightlane hook that every older install already has fires in tab `tab` (through the hook CLI, as
        Claude Code runs it): how nightlane learns which session and transcript the tab holds."""
        with mock.patch.dict(os.environ, CMUX_SURFACE_ID=tab), mock.patch.object(sys, 'stdin', io.StringIO(
                json.dumps(payload))), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            core.cli([sub])

    def reply_ends(self, text=REPLY, at=T0 - 60, tab='MGR', session=SESSION, cwd=None):
        """The tab's reply ends: its text is the transcript's last record, and the Stop hook fires."""
        self.record({'type': 'assistant', 'timestamp': iso(at), 'requestId': f'req-{at}',
                     'message': {'role': 'assistant', 'id': f'msg-{at}', 'stop_reason': 'end_turn',
                                 'content': [{'type': 'text', 'text': text}]}}, session=session, cwd=cwd)
        self.hook_fires('hook-stop', {'hook_event_name': 'Stop', 'session_id': session, 'cwd': cwd or self.repo,
                                      'transcript_path': self.transcript(session, cwd), 'stop_hook_active': False,
                                      'last_assistant_message': text}, tab)

    def draft(self, tab='MGR'):
        with self.at(T0):
            return supervisor.draft_watch(tab, T0)

    def shows(self, *prompt, tab='MGR'):
        self.fake.screens[tab] = ghost.screen(*prompt)

    def cleared(self):
        """The log lines that say a held text was taken for the prompt suggestion because the reply holds it."""
        return [ln for ln in self.log() if 'prompt suggestion' in ln and 'reply' in ln]


class ASuggestionFoundInTheLastReply(ReplyBase):
    def test_without_the_reply_check_the_phrase_holds(self):
        # no transcript known for the tab: the text counts as typed (the safe answer)
        self.assertTrue(self.draft())

    def test_a_phrase_of_the_last_reply_is_the_suggestion(self):
        self.owner_sends('where are we?')
        self.reply_ends()
        self.assertFalse(self.draft(), self.log())
        self.assertEqual(self.held(), [], self.log())

    def test_a_held_lane_wake_goes_in_over_it(self):
        self.owner_sends('where are we?')
        self.reply_ends()
        mem = {'A': {'wake': 'lane A finished'}}
        self.lane_wakes(mem, T0)
        self.assertNotIn('wake', mem['A'], self.log())
        self.assertEqual(len([c for c in self.fake.calls if c[0] == 'paste' and c[1] == 'MGR']), 1, self.fake.calls)
        self.assertEqual(self.held(), [], self.log())

    def test_the_phrase_wrapped_over_two_lines_is_the_suggestion(self):
        self.reply_ends()
        self.shows('❯ try a tournament on the', '  test address')
        self.assertFalse(self.draft(), self.log())

    def test_a_phrase_the_reply_breaks_over_two_lines_is_the_suggestion(self):
        self.reply_ends(REPLY.replace('on the test', 'on the\ntest'))
        self.assertFalse(self.draft(), self.log())

    def test_the_log_says_once_which_rule_cleared_it(self):
        self.reply_ends()
        for k in range(30):
            with self.at(T0 + 60 * k):
                self.assertFalse(supervisor.draft_watch('MGR', T0 + 60 * k))
        said = self.cleared()
        self.assertEqual(len(said), 1, self.log())
        self.assertIn('MGR', said[0])
        self.assertIn(PHRASE, said[0])

    def test_an_episode_already_open_ends_when_the_reply_explains_it(self):
        # the supervisor held the text before the fix was installed: the open episode closes, the wakes go in
        self.assertTrue(self.draft())
        self.assertEqual(len(self.held()), 1, self.log())
        self.reply_ends()
        with self.at(T0 + 60):
            self.assertFalse(supervisor.draft_watch('MGR', T0 + 60))
        self.assertNotIn('MGR', supervisor.jload(supervisor._drafts_path(), {}))


class OwnerTextStaysADraft(ReplyBase):
    def assert_held(self):
        self.assertTrue(self.draft(), self.log())
        self.assertEqual(self.cleared(), [], self.log())
        mem = {'A': {'wake': 'lane A finished'}}
        self.lane_wakes(mem, T0)
        self.assertEqual(self.fake.sent(), [], 'typed over the owner\'s text')
        self.assertEqual(mem['A'].get('wake'), 'lane A finished')

    def test_text_that_is_not_in_the_reply_holds(self):
        self.reply_ends()
        self.shows('❯ hold the landing until I read the diff')
        self.assert_held()

    def test_the_phrase_with_more_words_holds(self):
        self.reply_ends()
        self.shows(f'❯ {PHRASE} after lunch')
        self.assert_held()

    def test_the_phrase_with_one_word_changed_holds(self):
        self.reply_ends()
        self.shows('❯ try a tournament on the live address')
        self.assert_held()

    def test_the_phrase_in_other_letters_holds(self):
        self.reply_ends()
        self.shows(f'❯ {PHRASE.upper()}')
        self.assert_held()

    def test_text_that_starts_in_the_middle_of_a_word_holds(self):
        self.reply_ends()
        self.shows('❯ ry a tournament on the test address')
        self.assert_held()

    def test_text_that_ends_in_the_middle_of_a_word_holds(self):
        self.reply_ends()
        self.shows('❯ try a tournament on the test addr')
        self.assert_held()

    def test_a_word_or_two_of_the_reply_holds(self):
        # "the page", "review the diff": words an owner types anyway prove nothing
        self.reply_ends()
        for text in ('the page', 'Next', 'review the'):
            self.shows(f'❯ {text}')
            self.assertTrue(self.draft(), text)
        self.assertEqual(self.cleared(), [], self.log())

    def test_a_pasted_block_holds(self):
        self.reply_ends()
        self.fake.screens['MGR'] = ghost.PASTED
        self.assert_held()

    def test_a_phrase_of_an_earlier_reply_holds(self):
        self.owner_sends('where are we?', at=T0 - 900)
        self.reply_ends(at=T0 - 800)
        self.owner_sends('and the other lane?', at=T0 - 300)
        self.reply_ends(OTHER_REPLY, at=T0 - 200)
        self.assert_held()

    def test_a_prompt_sent_after_the_reply_ends_the_suggestion(self):
        # the owner sent a prompt and stopped it (Esc): what the prompt box holds now is theirs
        self.reply_ends(at=T0 - 300)
        self.owner_sends('check the tournament page', at=T0 - 100)
        self.hook_fires('hook-prompt', {'hook_event_name': 'UserPromptSubmit', 'session_id': SESSION,
                                        'cwd': self.repo, 'transcript_path': self.transcript(),
                                        'prompt': 'check the tournament page'}, 'MGR')
        self.assert_held()

    def test_another_tabs_reply_does_not_empty_this_prompt(self):
        other = '99999999-2222-3333-4444-555555555555'
        self.reply_ends(tab='OTHER', session=other)  # a second session of the same repo said the phrase
        self.reply_ends(OTHER_REPLY)                 # this tab's own last reply did not
        self.assert_held()

    def test_a_transcript_that_is_gone_holds(self):
        self.reply_ends()
        os.remove(self.transcript())
        self.assert_held()

    def test_a_reply_cut_off_in_the_transcript_holds(self):
        self.reply_ends()
        with open(self.transcript(), 'a') as f:
            f.write('{"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "te')
        self.shows('❯ hold the landing until I read the diff')
        self.assert_held()


class WhatEndsTheReplyRule(ReplyBase):
    """U3: the edges of "the tab's last reply, and nothing sent since"."""

    def test_a_prompt_the_transcript_never_got_holds(self):
        # sent and stopped before a record was written: only the prompt hook knows
        self.reply_ends()
        self.hook_fires('hook-prompt', {'hook_event_name': 'UserPromptSubmit', 'session_id': SESSION,
                                        'cwd': self.repo, 'transcript_path': self.transcript(),
                                        'prompt': PHRASE}, 'MGR')
        self.assertTrue(self.draft(), self.log())
        self.assertEqual(self.cleared(), [], self.log())

    def test_the_next_reply_end_opens_the_rule_again(self):
        self.reply_ends(OTHER_REPLY, at=T0 - 300)
        self.hook_fires('hook-prompt', {'hook_event_name': 'UserPromptSubmit', 'session_id': SESSION,
                                        'cwd': self.repo, 'transcript_path': self.transcript(),
                                        'prompt': 'where are we?'}, 'MGR')
        self.owner_sends('where are we?', at=T0 - 200)
        self.reply_ends()
        self.assertFalse(self.draft(), self.log())

    def test_a_reply_that_ends_in_a_tool_call_holds(self):
        self.reply_ends()
        self.record({'type': 'assistant', 'timestamp': iso(T0 - 30),
                     'message': {'role': 'assistant', 'id': 'msg-tool', 'content': [
                         {'type': 'tool_use', 'id': 'toolu_1', 'name': 'Bash', 'input': {'command': 'ls'}}]}})
        self.assertTrue(self.draft(), self.log())

    def test_a_tool_result_after_the_text_holds(self):
        self.reply_ends()
        self.record({'type': 'user', 'timestamp': iso(T0 - 30), 'message': {'role': 'user', 'content': [
            {'type': 'tool_result', 'tool_use_id': 'toolu_1', 'content': 'ok'}]}})
        self.assertTrue(self.draft(), self.log())

    def test_notes_and_side_chains_after_the_reply_do_not_end_it(self):
        # what Claude Code writes after a reply on its own: a system note, a snapshot, the suggestion fork's turns
        self.reply_ends()
        self.record({'type': 'system', 'subtype': 'turn_duration', 'timestamp': iso(T0 - 50), 'durationMs': 900})
        self.record({'type': 'file-history-snapshot', 'messageId': 'm1', 'snapshot': {}})
        with open(self.transcript(), 'a') as f:
            for rec in ({'type': 'user', 'message': {'role': 'user', 'content': 'suggest the next prompt'}},
                        {'type': 'assistant', 'message': {'role': 'assistant', 'content': [
                            {'type': 'text', 'text': 'something else entirely'}]}}):
                f.write(json.dumps(dict(rec, sessionId=SESSION, isSidechain=True)) + '\n')
        self.assertFalse(self.draft(), self.log())

    def test_another_session_in_the_tab_starts_closed(self):
        # /clear or a resume: a hook of the new session (no reply of its own yet) must not open the old rule
        self.reply_ends()
        new = '77777777-2222-3333-4444-555555555555'
        self.hook_fires('hook-bash', {'hook_event_name': 'PreToolUse', 'session_id': new, 'cwd': self.repo,
                                      'transcript_path': self.transcript(new), 'tool_name': 'Bash',
                                      'tool_input': {'command': 'true'}}, 'MGR')
        self.assertTrue(core.tab_session('MGR')['prompted'])
        self.assertTrue(self.draft(), self.log())

    def test_the_tab_record_is_written_only_on_a_change(self):
        self.reply_ends()
        path = core.tab_session_path('MGR')
        os.utime(path, (T0 - 5000, T0 - 5000))
        before = os.stat(path).st_mtime
        self.hook_fires('hook-bash', {'hook_event_name': 'PreToolUse', 'session_id': SESSION, 'cwd': self.repo,
                                      'transcript_path': self.transcript(), 'tool_name': 'Bash',
                                      'tool_input': {'command': 'true'}}, 'MGR')
        self.assertEqual(os.stat(path).st_mtime, before)

    def test_every_reader_of_the_prompt_gets_the_rule(self):
        # the readers that ask "may I type or close here?" share backends.unsent (LESSONS: sibling readers)
        self.reply_ends()
        self.assertIs(backends.unsent(self.fake, 'MGR'), False)
        self.assertEqual(backends.prompt_state(self.fake, 'MGR'), 'idle')
        self.assertEqual(backends.suggestion_rule('MGR'), ('reply', PHRASE))
        self.shows('❯ hold the landing until I read the diff')
        self.assertIs(backends.unsent(self.fake, 'MGR'), True)
        self.assertEqual(backends.suggestion_rule('MGR'), (None, None))

    def test_new_text_after_a_cleared_suggestion_is_held_and_a_later_suggestion_is_said_again(self):
        self.reply_ends()
        self.assertFalse(self.draft())
        self.shows('❯ hold the landing until I read the diff')
        with self.at(T0 + 60):
            self.assertTrue(supervisor.draft_watch('MGR', T0 + 60))
        self.shows(f'❯ {PHRASE}')
        with self.at(T0 + 120):
            self.assertFalse(supervisor.draft_watch('MGR', T0 + 120))
        self.assertEqual(len(self.cleared()), 2, self.log())

    def test_a_phrase_that_only_touches_a_longer_word_holds(self):
        self.reply_ends('We could retry a tournament on the test addresses later.\n')
        self.assertTrue(self.draft(), self.log())


class TheHookRuleStillWorks(ReplyBase):
    def test_a_kept_suggestion_needs_no_transcript(self):
        self.suggest(PHRASE)
        self.assertFalse(self.draft())
        self.assertEqual(self.cleared(), [], 'the reply rule was named for a suggestion the hook had kept')

    def test_owner_text_holds_with_both_a_kept_suggestion_and_a_reply(self):
        self.suggest('land the finished lane')
        self.reply_ends()
        self.shows('❯ hold the landing until I read the diff')
        self.assertTrue(self.draft())



ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class R1SafetyPageFollowsTheTopUp(unittest.TestCase):
    """R1: safety.md told a user to run `nightlane init` again for a hook added since; the top-up adds it by itself."""

    def test_the_page_points_at_the_top_up(self):
        with open(os.path.join(ROOT, 'docs', 'reference', 'safety.md'), encoding='utf-8') as f:
            text = f.read()
        self.assertNotIn('Run `nightlane init` again: it adds only the missing hook', text)
        self.assertIn('hooks.md#hooks-added-by-a-later-version', text)
        self.assertIn('nightlane init --global', text)


class R2DoctorSaysTheRightFix(TopUpBase):
    """R2: `doctor`'s fix for `missing: <hooks>` names what really adds them: the top-up (and `init` with the scope
    that holds the hooks) for a project-wired repo, `nightlane init --global` for a user-wired one."""

    def fix(self):
        from nightlane import doctor
        rs = doctor.c_hooks(self.repo, which=lambda exe: '/usr/bin/' + exe)  # (OLD_BASE is gone: a stale row too)
        [r] = [r for r in rs if r['detail'].startswith('missing:')]
        self.assertEqual(r['detail'], 'missing: hook-subagent')
        return r['fix']

    def test_local_wired(self):
        self.put(self.local, old_settings())
        fix = self.fix()
        self.assertIn('by itself', fix)
        self.assertIn(f'nightlane init {self.repo}', fix)
        self.assertNotIn('--global', fix)
        self.assertNotIn('--shared', fix)

    def test_shared_wired(self):
        self.put(self.shared, old_settings())
        fix = self.fix()
        self.assertIn('by itself', fix)
        self.assertIn(f'nightlane init --shared {self.repo}', fix)

    def test_global_wired(self):
        self.put(self.user, old_settings())
        fix = self.fix()
        self.assertIn('nightlane init --global', fix)
        self.assertNotIn('by itself', fix)  # the top-up never writes the user's own settings



class R3AStartTopUpIsInTheSupervisorLogToo(TopUpBase):
    """R3: a top-up on `nightlane start` went to the lane log only; every other path writes the supervisor log."""

    def test_a_lane_start_top_up_is_in_both_logs(self):
        self.put(self.local, old_settings())
        self.lane_start()
        for name, text in (('lane log', self.lane_log()), ('supervisor log', self.log())):
            found = self.added(text)
            self.assertEqual(len(found), 1, f'{name}: {text}')
            self.assertIn(NEW, found[0][0])
            self.assertTrue(os.path.samefile(found[0][1], self.local), found)



class R4ATrackedSettingsFileStaysClean(TopUpBase):
    """R4: only `run.wire_hooks` marked a tracked settings file skip-worktree; the prompt hook and `start` wrote a
    tracked `.claude/settings.json` in the owner's own checkout, where `git add -A` commits it with a home path in it.
    A top-up never leaves a tracked file changed: in the owner's checkout it is not written (doctor says how), a file
    nightlane already marked skip-worktree is, and `nightlane run` in a checkout it made marks it first."""

    def commit(self):
        h1.git(self.repo, 'add', '-A'); h1.git(self.repo, 'commit', '-q', '-m', 'wired', '--no-verify')

    def dirty(self):
        return h1.git(self.repo, 'status', '--porcelain', '--untracked-files=all').strip()

    def test_the_prompt_hook_leaves_a_tracked_file_alone(self):
        before = self.put(self.shared, old_settings())
        self.commit()
        rc, _out = self.prompt_hook()
        self.assertEqual(rc, 0)
        self.assert_untouched(self.shared, before)
        self.assertEqual(self.dirty(), '')
        self.assertEqual(self.added(self.log()), [])

    def test_a_lane_start_leaves_a_tracked_file_alone(self):
        before = self.put(self.shared, old_settings())
        self.commit()
        self.lane_start()
        self.assert_untouched(self.shared, before)
        self.assertNotIn('.claude/settings.json', self.dirty())

    def test_a_tracked_file_marked_skip_worktree_is_topped_up(self):
        before = self.put(self.shared, old_settings())
        self.commit()
        h1.git(self.repo, 'update-index', '--skip-worktree', '--', init.SHARED)
        self.prompt_hook()
        self.assert_topped_up(self.shared, before)
        self.assertEqual(self.dirty(), '')

    def test_run_in_a_checkout_nightlane_made_marks_it_and_tops_it_up(self):
        before = self.put(self.shared, old_settings())
        self.commit()
        with contextlib.redirect_stderr(io.StringIO()):
            rc = run.wire_hooks(self.repo, True, 'cmux', False, io.StringIO())
        self.assertEqual(rc, 0)
        self.assert_topped_up(self.shared, before)
        self.assertEqual(self.dirty(), '')

    def test_run_in_the_owners_checkout_leaves_it_alone(self):
        before = self.put(self.shared, old_settings())
        self.commit()
        self.run_wires()
        self.assert_untouched(self.shared, before)
        self.assertEqual(self.dirty(), '')

    def test_doctor_says_init_for_a_tracked_file(self):
        from nightlane import doctor
        self.put(self.shared, old_settings())
        self.commit()
        rs = doctor.c_hooks(self.repo, which=lambda exe: '/usr/bin/' + exe)
        [r] = [r for r in rs if r['detail'].startswith('missing:')]
        self.assertIn(f'nightlane init --shared {self.repo}', r['fix'])
        self.assertNotIn('by itself', r['fix'])



class R5TheLastReplyIsReadOncePerChange(ReplyBase):
    """R5: `last_reply` read and parsed up to 512 KB of transcript on every look at a tab whose prompt holds owner
    text: a draft held for hours cost that on every supervisor tick. The answer is kept per transcript, by its size
    and modification time: an unchanged transcript costs one stat, a changed one is read again."""

    def reads(self, n=3):
        """How often the tab's transcript is opened over `n` looks."""
        real, path, opened = open, self.transcript(), []

        def spy(file, *a, **kw):
            if isinstance(file, str) and os.path.realpath(file) == os.path.realpath(path):
                opened.append(file)
            return real(file, *a, **kw)
        with mock.patch('builtins.open', side_effect=spy):
            got = [core.last_reply('MGR') for _ in range(n)]
        return got, len(opened)

    def test_an_unchanged_transcript_is_read_once(self):
        self.owner_sends('where are we?')
        self.reply_ends()
        got, n = self.reads()
        self.assertEqual(got, [REPLY] * 3)
        self.assertEqual(n, 1, 'the transcript was read again although it did not change')

    def test_a_changed_transcript_is_read_again(self):
        self.owner_sends('where are we?')
        self.reply_ends()
        self.assertEqual(self.reads(1)[0], [REPLY])
        self.owner_sends('and now?', at=T0 - 40)
        self.reply_ends(text='Another reply that ended later.', at=T0 - 30)
        got, n = self.reads(2)
        self.assertEqual(got, ['Another reply that ended later.'] * 2)
        self.assertEqual(n, 1)

    def test_a_prompt_sent_since_still_wins_over_the_kept_answer(self):
        self.owner_sends('where are we?')
        self.reply_ends()
        self.assertEqual(self.reads(1)[0], [REPLY])
        self.hook_fires('hook-prompt', {'hook_event_name': 'UserPromptSubmit', 'session_id': SESSION,
                                        'transcript_path': self.transcript(), 'prompt': 'go on'}, 'MGR')
        self.assertIsNone(core.last_reply('MGR'))



class R6APluginHookCallIsNoBase(TopUpBase):
    """R6: `_base_of` took everything before the sub-command as the base, so a file whose hooks call `nightlane
    plugin-hook hook-stop` (or the plugin's `nightlane-hook` script) got `… plugin-hook hook-subagent`, which steps
    aside for a hook a settings file wires: itself, so it never ran. Such a call is no base; the plain one is."""

    def settings_calling(self, prefix):
        s = old_settings()
        for groups in s['hooks'].values():
            for g in groups:
                for h in g['hooks']:
                    if h['command'].startswith(OLD_BASE + ' '):
                        h['command'] = prefix + h['command'][len(OLD_BASE):]
        return s

    def added_command(self):
        return list(init._commands(self.settings(self.local)['hooks'].get('SubagentStop')))

    def test_a_plugin_hook_call_is_not_copied(self):
        self.put(self.local, self.settings_calling('/opt/x/bin/nightlane plugin-hook'))
        with mock.patch.object(init, 'base_command', return_value='/new/bin/nightlane'):
            self.prompt_hook()
        self.assertEqual(self.added_command(), [f'/new/bin/nightlane {NEW}'])

    def test_the_plugin_script_is_not_copied(self):
        self.put(self.local, self.settings_calling('/opt/plugins/nightlane/scripts/nightlane-hook'))
        with mock.patch.object(init, 'base_command', return_value='/new/bin/nightlane'):
            self.prompt_hook()
        self.assertEqual(self.added_command(), [f'/new/bin/nightlane {NEW}'])

    def test_a_plain_call_beside_them_is_the_base(self):
        s = self.settings_calling('/opt/x/bin/nightlane plugin-hook')
        s['hooks']['Stop'][0]['hooks'][0]['command'] = f'{OLD_BASE} hook-stop'
        self.put(self.local, s)
        with mock.patch.object(init, 'base_command', return_value='/new/bin/nightlane'):
            self.prompt_hook()
        self.assertEqual(self.added_command(), [f'{OLD_BASE} {NEW}'])



class R7AClosedTabsFilesGo(ReplyBase):
    """R7: `<state>/suggestions/<tab>.session.json` (and the tab's kept fork lines `<tab>.txt`) stayed for good, one
    per tab id. The supervisor sweeps them once an hour: a tab the backend says is gone loses its files, and so does
    one no hook touched for two weeks; a tab that is there, or that the backend cannot tell about, keeps them."""

    def files(self, tab):
        return sorted(os.path.basename(p) for p in glob.glob(os.path.join(core.STATE_DIR, 'suggestions',
                                                                          glob.escape(tab) + '.*')))

    def seed(self, tab):
        self.reply_ends(tab=tab)
        self.suggest('a suggestion line', tab=tab)
        self.assertEqual(self.files(tab), [f'{tab}.session.json', f'{tab}.txt'])

    def test_a_gone_tab_loses_its_files_and_a_live_one_keeps_them(self):
        self.seed('GONE'); self.seed('MGR')
        self.fake.tabs = {'MGR'}
        mem = {}
        supervisor.forget_closed_tabs(mem, T0)
        self.assertEqual(self.files('GONE'), [])
        self.assertEqual(self.files('MGR'), ['MGR.session.json', 'MGR.txt'])

    def test_a_tab_the_backend_cannot_tell_about_keeps_them_until_they_are_old(self):
        self.seed('MAYBE')
        self.fake.tabs = None  # cannot tell
        supervisor.forget_closed_tabs({}, T0)
        self.assertEqual(self.files('MAYBE'), ['MAYBE.session.json', 'MAYBE.txt'])
        old = time.time() - supervisor.TAB_FILES_MAX_AGE - 60
        for name in self.files('MAYBE'):
            os.utime(os.path.join(core.STATE_DIR, 'suggestions', name), (old, old))
        supervisor.forget_closed_tabs({}, T0)
        self.assertEqual(self.files('MAYBE'), [])

    def test_once_an_hour(self):
        self.seed('GONE')
        self.fake.tabs = set()
        mem = {'~tabfiles': {'at': T0 - 60}}
        supervisor.forget_closed_tabs(mem, T0)
        self.assertEqual(self.files('GONE'), ['GONE.session.json', 'GONE.txt'], 'swept again within the hour')
        supervisor.forget_closed_tabs(mem, T0 + supervisor.TAB_FILES_EVERY)
        self.assertEqual(self.files('GONE'), [])

    def test_the_tick_sweeps(self):
        self.seed('GONE')
        self.fake.tabs = {'MGR'}
        with self.at(T0):
            supervisor.tick(T0)
        self.assertEqual(self.files('GONE'), [])


if __name__ == '__main__':
    unittest.main()
