"""selfcheck's owner-nudge check: every turn the owner types only to make something move ("continue", "keep managing",
"why idle", "devam") is a nightlane miss and becomes a finding.

The evidence, 12 Dec: the owner typed "keep managing please, every tab looks idle" into a manager tab and "continue"
into a lane tab. Nothing in nightlane noticed; the transcripts recorded both as `origin.kind == 'human'`.
Fake transcripts, state and supervisor queue in a temp dir."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import _changelog  # noqa: E402  reads Unreleased before a release cut, the sections after it
import datetime as dt, json, os, shutil, sys, tempfile, time, unittest  # noqa: E402
from unittest import mock  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, ROOT)
from nightlane import core, selfcheck  # noqa: E402

NUDGES = ['continue', 'Continue.', 'keep going', 'keep going please', 'keep managing please, every tab looks idle',
          'why idle?', 'why are you idle', 'are you there?', 'everything looks idle', 'go on', 'carry on',
          'devam', 'devam et', 'devam et lütfen', 'neden durdun?', 'orada mısın', 'hadi devam', 'ok continue']
WORK = ['add a test for the queue parser', 'continue with the CSV export, but use semicolons as separator',
        'why does the supervisor log say "stalled" for lane b when its tests pass?',
        'what is left?', 'stop', 'land it', 'README ekle ve testleri çalıştır']
# R3: stuck questions, Claude Code's own "continue from where you left off", Turkish "neden duruyor" forms
NUDGES_R3 = ['neden duruyor', 'neden duruyorsun?', 'niye bekliyorlar', 'neden duruyor her şey',
             'Continue from where you left off.', 'continue where you left off', 'pick up where you left off',
             'please resume from where we stopped', 'is everything stuck?', 'are you stuck?', 'is it stuck',
             'are the lanes stuck?', 'is anything happening?', 'stuck?', 'takıldın mı?', 'her şey takıldı mı',
             'durdu mu?']
WORK_R3 = ['are you stuck on the migration test? try the other fixture', 'is everything stuck because of the lock in queue.py?',
           'neden duruyor bu servis, logları incele', 'continue where you left off but skip the docs unit',
           'is the parser stuck on unicode input?', 'what is left?']


def iso(at):
    return dt.datetime.fromtimestamp(at, dt.timezone.utc).isoformat().replace('+00:00', 'Z')


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        self.projects = os.path.join(self.tmp, 'projects')
        self.wt = os.path.join(self.tmp, 'wt', 'lane-a')
        self.repo = os.path.join(self.tmp, 'app')
        for d in (self.state, self.wt, self.repo, os.path.join(self.state, 'supervisor')):
            os.makedirs(d, exist_ok=True)
        env = {'NIGHTLANE_SELFCHECK_PROJECTS': self.projects,
               'NIGHTLANE_SELFCHECK_FILE': os.path.join(self.tmp, 'selfcheck.json')}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(selfcheck, 'installed_at', lambda: 0)
        p.start()
        self.addCleanup(p.stop)
        self.now = time.time()
        with open(os.path.join(self.state, 'LANE-A.json'), 'w') as f:
            json.dump({'goal': '/x/NIGHTLANE-a.md', 'status': 'running', 'worktree': self.wt}, f)
        with open(os.path.join(self.state, 'supervisor', 'queue.json'), 'w') as f:
            json.dump({'managers': {self.repo: {'surface': 'M-APP', 'handoff': None}}}, f)
        self.rows = {}

    def turn(self, where, text, origin='human', ago=60):
        d = selfcheck.project_dir(self.wt if where == 'lane' else self.repo)
        os.makedirs(d, exist_ok=True)
        rows = self.rows.setdefault(d, [])
        rows.append({'type': 'user', 'timestamp': iso(self.now - ago), 'origin': {'kind': origin},
                     'message': {'role': 'user', 'content': text}})
        with open(os.path.join(d, 's1.jsonl'), 'w') as f:
            f.write('\n'.join(json.dumps(r) for r in rows) + '\n')

    def nudges(self):
        return [x for x in selfcheck.scan(self.state, at=self.now) if x['kind'] == 'owner-nudge']


class Shape(unittest.TestCase):
    def test_nudges_are_matched_by_shape(self):
        for t in NUDGES:
            self.assertTrue(selfcheck.is_nudge(t), t)

    def test_real_work_is_not_a_nudge(self):
        for t in WORK:
            self.assertFalse(selfcheck.is_nudge(t), t)

    def test_stuck_questions_left_off_and_turkish_duruyor_forms_are_nudges(self):
        for t in NUDGES_R3:
            self.assertTrue(selfcheck.is_nudge(t), t)
        for t in WORK_R3:
            self.assertFalse(selfcheck.is_nudge(t), t)

    def test_nightlanes_own_prompt_is_not_a_nudge(self):
        self.assertFalse(selfcheck.is_nudge(core.RESUME_PREFIX + ' continue'))


class OwnerNudge(Base):
    def test_a_continue_in_a_lane_tab_is_one_finding(self):
        self.turn('lane', 'continue')
        found = self.nudges()
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0]['where'], found[0]['goal']), ('lane', 'NIGHTLANE-a.md'))
        self.assertEqual(found[0]['text'], 'continue')

    def test_keep_managing_in_a_manager_tab_is_one_finding(self):
        self.turn('manager', 'keep managing please, every tab looks idle')
        found = self.nudges()
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0]['where'], found[0]['repo']), ('manager', self.repo))

    def test_turkish_short_form_is_found(self):
        self.turn('lane', 'devam et')
        self.assertEqual(len(self.nudges()), 1)

    def test_real_work_from_the_owner_is_no_finding(self):
        self.turn('lane', 'add a test for the queue parser')
        self.turn('manager', 'why does the supervisor log say "stalled" for lane b when its tests pass?', ago=30)
        self.assertEqual(self.nudges(), [])

    def test_a_nudge_shaped_turn_nightlane_sent_is_no_finding(self):
        self.turn('lane', 'continue', origin='peer')
        self.turn('lane', core.RESUME_PREFIX + ' continue', origin='human', ago=30)
        self.assertEqual(self.nudges(), [])

    def test_the_same_scan_twice_records_once(self):
        self.turn('lane', 'continue')
        self.assertEqual(len(selfcheck.record(selfcheck.scan(self.state, at=self.now))), 1)
        self.assertEqual(selfcheck.record(selfcheck.scan(self.state, at=self.now)), [])


def stamp(at):
    return dt.datetime.fromtimestamp(at).strftime('%Y-%m-%d %H:%M:%S')


class Episode(Base):
    def test_nudges_within_ten_minutes_are_one_episode(self):
        self.turn('lane', 'continue', ago=900)
        self.turn('lane', 'devam', ago=600)
        self.turn('lane', 'are you there?', ago=400)
        found = self.nudges()
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0]['count'], found[0]['text']), (3, 'continue'))

    def test_nudges_further_apart_are_two_findings(self):
        self.turn('lane', 'continue', ago=3000)
        self.turn('lane', 'continue', ago=60)
        self.assertEqual(len(self.nudges()), 2)


class View(Base):
    def sup(self, *lines):
        with open(os.path.join(self.state, 'supervisor', 'log'), 'w') as f:
            f.write(''.join(f'[{stamp(self.now - ago)}] {msg}\n' for ago, msg in lines))

    def lanelog(self, ago, msg='cycle 3 scheduled (/clear + resume)'):
        with open(os.path.join(self.state, 'LANE-A.log'), 'a') as f:
            f.write(f'[{stamp(self.now - ago)}] {msg}\n')

    def view(self):
        found = self.nudges()
        self.assertEqual(len(found), 1)
        return found[0]['view']

    def test_lane_quiet_below_silent_is_named(self):
        self.lanelog(60 + 33 * 60)
        self.turn('lane', 'continue')
        v = self.view()
        self.assertIn('lane status now running', v)
        self.assertIn('last lane activity 33 min before', v)
        self.assertIn('no resume because quiet 33 min < SILENT 50 min', v)

    def test_lane_events_count_as_activity(self):
        self.lanelog(60 + 40 * 60)
        with open(os.path.join(self.state, 'LANE-A.events.jsonl'), 'w') as f:
            f.write(json.dumps({'ts': self.now - 60 - 5 * 60, 'kind': 'cycle_end'}) + '\n')
        self.turn('lane', 'continue')
        self.assertIn('last lane activity 5 min before', self.view())

    def test_resume_already_used_this_quiet_spell_is_named(self):
        self.lanelog(60 + 70 * 60)
        self.sup((60 + 10 * 60, 'RESUME NIGHTLANE-a.md silent 60 min → ok'))
        self.turn('lane', 'continue')
        self.assertIn('resume already used this quiet spell', self.view())

    def test_quiet_past_silent_with_no_resume_is_named(self):
        self.lanelog(60 + 70 * 60)
        self.sup((60 + 20 * 60, 'LONG TURN NIGHTLANE-a.md in X: cycle 3 has been inside one reply for 30 min'))
        self.turn('lane', 'continue')
        v = self.view()
        self.assertIn('quiet 70 min >= SILENT 50 min yet no resume logged', v)
        self.assertIn('supervisor last said', v)
        self.assertIn('LONG TURN', v)

    def test_manager_draft_is_named(self):
        self.sup((300, 'manager tab /clear (refused: draft in prompt)'),
                 (240, 'manager tab /clear (refused: draft in prompt)'))
        self.turn('manager', 'keep managing please, every tab looks idle')
        v = self.view()
        self.assertIn('manager tab had a draft (2 /clear refused', v)
        self.assertIn('manager not woken in the hour before', v)

    def test_manager_last_wake_is_named(self):
        self.sup((60 + 20 * 60, 'manager woken: 2 lanes have news'))
        self.turn('manager', 'why idle?')
        self.assertIn('manager last woken 20 min before', self.view())

    def test_supervisor_down_is_named(self):
        self.sup((7200, 'supervisor up (pid 1)'), (3600, 'supervisor exit (signal 15)'))
        self.turn('lane', 'continue')
        self.assertIn('supervisor was not running', self.view())


class ManyManagers(Base):
    """The queue can register several managers; the supervisor's log lines `manager tab /clear (...)` and
    `manager woken: ...` do not name the tab, so the view of one manager must not take another manager's lines."""
    sup, view = View.sup, View.view

    def setUp(self):
        super().setUp()
        self.other = os.path.join(self.tmp, 'other')
        os.makedirs(self.other, exist_ok=True)
        with open(os.path.join(self.state, 'supervisor', 'queue.json'), 'w') as f:
            json.dump({'manager_surface': 'M-OTHER',
                       'managers': {self.repo: {'surface': 'M-APP', 'handoff': None},
                                    self.other: {'surface': 'M-OTHER', 'handoff': None}}}, f)

    def test_the_other_managers_draft_is_not_blamed_on_this_one(self):
        # tidy_manager clears only the queue's manager_surface (M-OTHER): these refusals are the other tab's
        self.sup((300, 'manager tab /clear (refused: draft in prompt)'),
                 (240, 'manager tab /clear (refused: draft in prompt)'))
        self.turn('manager', 'keep managing please, every tab looks idle')
        self.assertNotIn('had a draft', self.view())

    def test_the_other_managers_wake_is_not_this_ones(self):
        self.sup((60 + 20 * 60, f'manager woken: nothing has run in {self.other} for 40 min. Start the next lane'))
        self.turn('manager', 'why idle?')
        v = self.view()
        self.assertNotIn('manager last woken', v)
        self.assertIn('manager not woken in the hour before', v)

    def test_a_wake_naming_this_repo_and_its_clear_are_this_ones(self):
        self.sup((60 + 20 * 60 + 6, 'manager tab /clear (refused: draft in prompt)'),
                 (60 + 20 * 60, f'manager woken: nothing has run in {self.repo} for 40 min. Start the next lane'))
        self.turn('manager', 'why idle?')
        v = self.view()
        self.assertIn('manager last woken 20 min before', v)
        self.assertIn('manager tab had a draft (1 /clear refused', v)

    def test_a_lane_wake_belongs_to_the_manager_of_the_lanes_repo(self):
        with open(os.path.join(self.state, 'LANE-A.json'), 'w') as f:
            json.dump({'goal': '/x/NIGHTLANE-a.md', 'status': 'finished', 'worktree': self.wt, 'repo': self.repo}, f)
        self.sup((60 + 20 * 60, 'manager woken: NIGHTLANE-a.md finished: 5/5 units'))
        self.turn('manager', 'why idle?')
        self.assertIn('manager last woken 20 min before', self.view())


class OneTab(View):
    def test_lane_records_sharing_a_worktree_count_a_nudge_once_for_the_one_that_reacted(self):
        with open(os.path.join(self.state, 'LANE-B.json'), 'w') as f:
            json.dump({'goal': '/x/NIGHTLANE-a.md', 'status': 'finished', 'worktree': self.wt}, f)
        with open(os.path.join(self.state, 'LANE-B.log'), 'w') as f:
            f.write(f'[{stamp(self.now - 60)}] PAUSED at cycle 4 (was running): '
                    'the owner typed in the tab ("continue")\n')
        self.lanelog(9000)
        self.turn('lane', 'continue')
        found = self.nudges()
        self.assertEqual([x['lane'] for x in found], ['LANE-B'])

    def test_a_lane_with_a_worktree_does_not_claim_turns_in_its_repo(self):
        with open(os.path.join(self.state, 'LANE-A.json'), 'w') as f:
            json.dump({'goal': '/x/NIGHTLANE-a.md', 'status': 'finished', 'worktree': self.wt, 'repo': self.repo}, f)
        self.turn('manager', 'continue')
        self.assertEqual([x['where'] for x in self.nudges()], ['manager'])

    def test_the_hooks_own_lines_about_the_owners_turn_are_no_lane_activity(self):
        self.lanelog(60 + 33 * 60)
        self.lanelog(60, 'PAUSED at cycle 1 (was running): the owner typed in the tab ("continue")')
        self.lanelog(30, 'UNPAUSED at cycle 1')
        self.turn('lane', 'continue')
        self.assertIn('last lane activity 33 min before', self.view())



class DeadRecord(View):
    """U4a: a retired lane record (not running, no log line or event within 6 h before the turn nor 10 min after it)
    whose worktree is a repo the owner still types in is not the tab the owner typed into (11 of 50 real findings)."""
    def retire(self, home):
        with open(os.path.join(self.state, 'LANE-A.json'), 'w') as f:
            json.dump({'goal': '/x/AUTOPILOT-old.md', 'status': 'finished', 'worktree': home}, f)

    def test_a_dead_record_on_the_managers_repo_leaves_the_turn_to_the_manager(self):
        self.retire(self.repo)
        self.lanelog(3 * 86400)
        self.turn('manager', 'continue')
        self.assertEqual([x['where'] for x in self.nudges()], ['manager'])

    def test_a_dead_record_with_no_log_claims_nothing(self):
        self.retire(self.wt)
        self.turn('lane', 'continue')
        self.assertEqual(self.nudges(), [])

    def test_a_finished_lane_active_shortly_before_still_claims_the_turn(self):
        self.retire(self.wt)
        self.lanelog(5 * 3600)
        self.turn('lane', 'continue')
        self.assertEqual([x['lane'] for x in self.nudges()], ['LANE-A'])

    def test_a_finished_lane_that_reacts_after_the_turn_still_claims_it(self):
        self.retire(self.wt)
        self.lanelog(3 * 86400)
        self.lanelog(30, 'cycle 5 scheduled after the owner')
        self.turn('lane', 'continue')
        self.assertEqual([x['lane'] for x in self.nudges()], ['LANE-A'])

    def test_a_running_lane_claims_the_turn_however_quiet(self):
        self.lanelog(3 * 86400)
        self.turn('lane', 'continue')
        self.assertEqual([x['lane'] for x in self.nudges()], ['LANE-A'])


class AllDirs(View):
    """U4b: `nightlane selfcheck --all` scans every state dir; a transcript turn that tabs of two state dirs claim is
    still one finding (14 of 50 real findings were the same turn twice)."""
    def setUp(self):
        super().setUp()
        self.state2 = os.path.join(self.tmp, 'state2')
        os.makedirs(os.path.join(self.state2, 'supervisor'))
        p = mock.patch.object(core, 'STATE_DIR', self.state)
        p.start()
        self.addCleanup(p.stop)
        import glob
        real = glob.glob
        p = mock.patch.object(selfcheck.glob, 'glob',
                              lambda pat, *a, **k: [self.state2] if pat.endswith('.nightlane*/state') else real(pat, *a, **k))
        p.start()
        self.addCleanup(p.stop)

    def run_all(self):
        import contextlib, io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            selfcheck.cli(['--all', '--json', '--dry-run'])
        return [x for x in json.loads(out.getvalue()) if x['kind'] == 'owner-nudge']

    def test_one_turn_claimed_by_lanes_of_two_state_dirs_is_one_finding(self):
        with open(os.path.join(self.state2, 'LANE-Z.json'), 'w') as f:
            json.dump({'goal': '/y/NIGHTLANE-z.md', 'status': 'running', 'worktree': self.wt}, f)
        self.lanelog(9000)
        with open(os.path.join(self.state2, 'LANE-Z.log'), 'w') as f:
            f.write(f'[{stamp(self.now - 30)}] cycle 2 scheduled after the owner\n')
        self.turn('lane', 'continue')
        found = self.run_all()
        self.assertEqual([x['lane'] for x in found], ['LANE-Z'])  # the lane whose log reacted to the turn

    def test_one_turn_claimed_by_a_manager_in_each_state_dir_is_one_finding(self):
        with open(os.path.join(self.state2, 'supervisor', 'queue.json'), 'w') as f:
            json.dump({'managers': {self.repo: {'surface': 'M-APP2', 'handoff': None}}}, f)
        self.turn('manager', 'keep managing please')
        self.assertEqual(len(self.run_all()), 1)

    def test_turns_in_different_state_dirs_tabs_stay_separate(self):
        other = os.path.join(self.tmp, 'other')
        os.makedirs(other)
        with open(os.path.join(self.state2, 'supervisor', 'queue.json'), 'w') as f:
            json.dump({'managers': {other: {'surface': 'M-OTHER', 'handoff': None}}}, f)
        self.turn('manager', 'continue')
        d = selfcheck.project_dir(other)
        os.makedirs(d)
        with open(os.path.join(d, 's9.jsonl'), 'w') as f:
            f.write(json.dumps({'type': 'user', 'timestamp': iso(self.now - 90), 'origin': {'kind': 'human'},
                                'message': {'role': 'user', 'content': 'devam'}}) + '\n')
        self.assertEqual(sorted(os.path.basename(x['repo']) for x in self.run_all()), ['app', 'other'])


class Reach(Base):
    """U3: an owner-nudge reaches the nightlane manager through the hourly selfcheck round, and `nightlane selfcheck`
    shows it, each with a one-line "why nothing moved"."""
    def setUp(self):
        super().setUp()
        from nightlane import supervisor
        self.supervisor = supervisor
        self.src = os.path.join(self.tmp, 'nightlane-src')
        os.makedirs(os.path.join(self.src, 'nightlane'))
        for n in ('core.py', 'selfcheck.py'):
            open(os.path.join(self.src, 'nightlane', n), 'w').close()
        p = mock.patch.object(core, 'STATE_DIR', self.state)
        p.start()
        self.addCleanup(p.stop)
        View.lanelog(self, 20 * 60)
        self.turn('lane', 'continue', ago=60)

    def round(self):
        q = {'managers': {self.src: {'surface': 'M-SRC', 'handoff': None}}}
        with mock.patch.object(self.supervisor, 'wake_manager', return_value=True) as wake:
            self.supervisor.selfcheck_round(q, {}, self.now)
        return wake

    def test_the_hourly_round_tells_the_nightlane_manager_why_nothing_moved(self):
        wake = self.round()
        self.assertEqual(wake.call_count, 1)
        text = wake.call_args[0][1]
        self.assertIn('[owner-nudge]', text)
        self.assertIn('NIGHTLANE-a.md', text)
        self.assertIn('"continue"', text)
        self.assertIn('why nothing moved: ', text)
        self.assertIn('no resume because quiet', text)
        self.assertIn('make that tab move on its own', text)
        self.assertNotIn('core.owner_typed', text)  # a nudge is not a wrong owner-typed guess
        self.assertEqual(selfcheck.untold(), [])

    def test_a_manager_nudge_names_the_manager_tab(self):
        self.turn('manager', 'keep managing please', ago=30)
        text = self.round().call_args[0][1]
        self.assertIn('manager app: "keep managing please"', text)

    def test_an_episode_says_how_many_nudges(self):
        self.turn('lane', 'devam', ago=50)
        self.turn('lane', 'keep going', ago=40)
        self.assertIn('(3x in 0 min)', self.round().call_args[0][1])

    def test_nightlane_selfcheck_prints_the_why_line(self):
        import contextlib, io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = selfcheck.cli([])
        self.assertEqual(rc, 1)
        text = out.getvalue()
        self.assertIn('owner-nudge (NIGHTLANE-a.md)', text)
        why = [ln.strip() for ln in text.splitlines() if 'why nothing moved' in ln]
        self.assertEqual(len(why), 1, text)
        self.assertRegex(why[0], r'^why nothing moved: .*no resume because quiet \d+ min < SILENT')

    def test_dry_run_reports_but_records_nothing(self):
        """U4: `nightlane selfcheck --dry-run` reads the real transcripts read-only: the findings file stays untouched."""
        import contextlib, io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = selfcheck.cli(['--dry-run'])
        self.assertEqual(rc, 1)
        self.assertIn('why nothing moved', out.getvalue())
        self.assertFalse(os.path.exists(selfcheck.findings_path()))
        self.assertEqual(selfcheck.load(), {'findings': {}})


class AfterFailedReply(Base):
    """17 Dec 18:47: a lane's reply died on "API Error: Your computer went to sleep mid-response" and the owner typed
    "internet is back, continue" 17 s later. nightlane resumes such a reply by itself STALL_GRACE after it failed
    (once the API answers), so a nudge typed before that resume was due is the owner being faster, not a miss; one
    typed after it is still a miss (the resume did not come)."""
    def failed_reply(self, where, ago, uuid='err-1'):
        d = selfcheck.project_dir(self.wt if where == 'lane' else self.repo)
        os.makedirs(d, exist_ok=True)
        self.rows.setdefault(d, []).append(
            {'type': 'assistant', 'uuid': uuid, 'timestamp': iso(self.now - ago), 'isApiErrorMessage': True,
             'apiError': 'computer_slept', 'error': 'server_error',
             'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': 'API Error: Your computer went '
                                                           'to sleep mid-response.'}]}})

    def nudge_after(self, where, text, ago, parent):
        self.turn(where, text, ago=ago)
        d = selfcheck.project_dir(self.wt if where == 'lane' else self.repo)
        self.rows[d][-1]['parentUuid'] = parent
        with open(os.path.join(d, 's1.jsonl'), 'w') as f:
            f.write('\n'.join(json.dumps(r) for r in self.rows[d]) + '\n')

    def test_a_nudge_before_nightlanes_own_resume_is_no_finding(self):
        self.failed_reply('lane', ago=300)
        self.nudge_after('lane', 'internet is back, continue', ago=283, parent='err-1')  # 17 s after the failure
        self.assertEqual(self.nudges(), [])

    def test_the_same_in_a_manager_tab(self):
        self.failed_reply('manager', ago=300)
        self.nudge_after('manager', 'continue', ago=250, parent='err-1')
        self.assertEqual(self.nudges(), [])

    def test_a_nudge_after_the_resume_was_due_is_still_a_finding(self):
        self.failed_reply('lane', ago=1200)
        self.nudge_after('lane', 'continue', ago=600, parent='err-1')  # 10 min later: the resume never came
        found = self.nudges()
        self.assertEqual(len(found), 1)
        self.assertIn('failed reply', found[0]['view'])

    def test_the_window_follows_stall_grace(self):
        self.failed_reply('lane', ago=1200)
        self.nudge_after('lane', 'continue', ago=900, parent='err-1')  # 5 min after the failure
        with mock.patch.dict(os.environ, {'NIGHTLANE_SUP_STALL_GRACE': '600'}):
            self.assertEqual(self.nudges(), [])
        self.assertEqual(len(self.nudges()), 1)  # default 120 s + one 60 s tick: 5 min is past it

    def test_a_nudge_not_answering_a_failed_reply_is_unchanged(self):
        self.failed_reply('lane', ago=300)
        self.turn('lane', 'continue', ago=283)  # its parent is another turn, not the failed reply
        self.assertEqual(len(self.nudges()), 1)


class Docs(unittest.TestCase):
    def test_changelog_and_help_name_the_nudge_check(self):
        with open(os.path.join(ROOT, 'CHANGELOG.md'), encoding='utf-8') as f:
            log = f.read()
        unreleased = _changelog.current(log)
        self.assertIn('owner-nudge', unreleased)
        self.assertIn('--dry-run', unreleased)
        for example in ('continue', 'devam et', 'why idle'):  # the CHANGELOG's examples really are nudges
            self.assertTrue(selfcheck.is_nudge(example), example)
        with open(os.path.join(ROOT, 'nightlane', 'cli.py'), encoding='utf-8') as f:
            helptext = f.read()
        entry = helptext.split('  selfcheck [', 1)[1].split('\n  report', 1)[0]
        self.assertIn('nudge', entry)
        self.assertIn('--dry-run', entry)


if __name__ == '__main__':
    unittest.main()
