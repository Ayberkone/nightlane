"""A manager is woken with its own project's plan file, never another project's.

16 Dec: three managers were registered, one (repo B) with no plan file, and the queue's top-level `handoff` was the
plan of another project (repo A). The idle nudge for B's manager typed "Read <A's plan>, act on it", so B's manager
started a lane of project A. Cause: the callers fill a missing per-repo plan with the global `q['handoff']`, which is
whichever project set it last.

Now every prompt typed into a manager tab names only a file inside that manager's repo (or, for a lane's end, the
file that lane's hand-off block went to); with none it says no plan file is registered and how to set one.
`supervisor status` and `nightlane doctor` flag a registered manager with no plan file. `nightlane run` (and
--dry-run) from a tab names the file a lane of this repo hands off to, and leaves a tab that already is this repo's
manager as it is.

Two throwaway git repos, a fake backend that only records pastes, a fake clock. No real tab is read or typed into."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, shutil, subprocess, tempfile, unittest
from contextlib import redirect_stdout
from unittest import mock

from nightlane import backends, core, doctor, handoff, run, selfcheck, supervisor  # noqa: E402

T0 = 1_800_000_000  # fixed fake clock


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True,
                          env=dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t', GIT_COMMITTER_NAME='t',
                                   GIT_COMMITTER_EMAIL='t@t')).stdout.strip()


class Pastes:
    """A backend that records what would be typed into a tab; it never reaches a terminal."""
    def __init__(self):
        self.typed = []
        self.gone = set()  # tabs the backend says are closed

    def paste(self, target, text, submit=True):
        self.typed.append((target, text))
        return True

    def tab_exists(self, s):
        return s not in self.gone


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state'); sup = os.path.join(self.state, 'supervisor'); os.makedirs(sup)
        envp = mock.patch.dict(os.environ, HOME=self.tmp, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_SUP_NO_DAEMON='1',
                               NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_LANG='en', NIGHTLANE_NO_NOTIFY='1')
        envp.start(); self.addCleanup(envp.stop)
        self.tabs = Pastes()
        self.logged = []
        for p in (mock.patch.object(core, 'STATE_DIR', self.state), mock.patch.object(supervisor, 'SUP_DIR', sup),
                  mock.patch.object(supervisor, 'QUEUE', os.path.join(sup, 'queue.json')),
                  mock.patch.object(supervisor, 'MEM', os.path.join(sup, 'mem.json')),
                  mock.patch.object(supervisor, 'PID', os.path.join(sup, 'pid')),
                  mock.patch.object(supervisor, 'HEARTBEAT', os.path.join(sup, 'heartbeat.json')),
                  mock.patch.object(supervisor, 'LOG', os.path.join(sup, 'log')),
                  mock.patch.object(supervisor, 'MGR_NUDGE', 900),
                  mock.patch.object(core, 'notify', lambda *a, **k: None),
                  # the manager tabs: an idle agent with an empty prompt, every paste recorded, nothing real touched
                  mock.patch.object(supervisor, 'bk', lambda s=None: self.tabs),
                  mock.patch.object(supervisor, 'agent_state', lambda s: 'claude'),
                  mock.patch.object(supervisor, 'idle', lambda s, ws=None: True),
                  mock.patch.object(supervisor, 'safe_to_clear', lambda s: False),
                  mock.patch.object(supervisor, 'draft_watch', lambda *a, **k: False),
                  mock.patch.object(supervisor, 'tab_exists', lambda s: True),
                  mock.patch.object(supervisor, 'slog', self.logged.append)):
            p.start(); self.addCleanup(p.stop)
        self.repos, self.plans = {}, {}
        for k in ('a', 'b'):
            r = os.path.join(self.tmp, f'repo-{k}'); os.makedirs(os.path.join(r, 'docs', 'private'))
            git(r, 'init', '-q', '-b', 'main')
            with open(os.path.join(r, 'README.md'), 'w') as f:
                f.write(f'# project {k}\n')
            git(r, 'add', '-A'); git(r, 'commit', '-qm', 'init')
            self.repos[k] = r
        # only repo A has a plan file registered; B's manager has none
        self.plans['a'] = os.path.join(self.repos['a'], 'docs', 'private', 'PLAN-launch-lanes.md')
        with open(self.plans['a'], 'w') as f:
            f.write('# plan a\n')
        # the 16 Dec state: the global `handoff` is A's plan, the last-registered tab is B's manager
        self.q = {'manager_surface': 'TB', 'handoff': self.plans['a'],
                  'managers': {self.repos['a']: {'surface': 'TA', 'handoff': self.plans['a']},
                               self.repos['b']: {'surface': 'TB', 'handoff': None}}}
        self.save_q()

    def save_q(self):
        with open(supervisor.QUEUE, 'w') as f:
            json.dump(self.q, f)

    def typed_to(self, tab):
        return [text for s, text in self.tabs.typed if s == tab]

    def lane(self, k, name):
        """A finished lane of repo k (its goal file inside that repo)."""
        goal = os.path.join(self.repos[k], f'NIGHTLANE-{name}.md')
        with open(goal, 'w') as f:
            f.write('# g\n\n## Units\n\n- [x] U1 a\n')
        return {'status': 'finished', 'goal': goal, 'repo': self.repos[k], 'finished_at': '2027-01-15T08:00:00',
                'finished_reason': 'model reported DONE', 'cycle': 1}


class IdleNudge(Base):
    def nudge_both(self):
        mem = {}
        supervisor.nudge_idle_managers(self.q, mem, T0, [])
        supervisor.nudge_idle_managers(self.q, mem, T0 + 900, [])  # MGR_NUDGE later: both are due

    def test_the_idle_wake_for_a_manager_without_a_plan_never_names_another_projects_plan(self):
        self.nudge_both()
        b = self.typed_to('TB')
        self.assertEqual(len(b), 1, self.tabs.typed)
        self.assertNotIn(self.plans['a'], b[0])
        self.assertNotIn(self.repos['a'], b[0])
        self.assertIn('none is registered', b[0])  # says so, and how to set one
        self.assertIn('nightlane supervisor manager', b[0])

    def test_the_idle_wake_for_a_manager_with_a_plan_still_names_it(self):
        self.nudge_both()
        a = self.typed_to('TA')
        self.assertEqual(len(a), 1, self.tabs.typed)
        self.assertIn(self.plans['a'], a[0])

    def test_a_registered_plan_outside_the_managers_repo_is_never_named(self):
        self.q['managers'][self.repos['b']]['handoff'] = self.plans['a']  # an old registration kept A's file for B
        self.save_q()
        self.nudge_both()
        b = self.typed_to('TB')
        self.assertEqual(len(b), 1, self.tabs.typed)
        self.assertNotIn(self.plans['a'], b[0])


class LaneEnd(Base):
    def wake(self, k, lane):
        mem = {lane: {'wake': f'lane {lane} finished.'}}
        with mock.patch.object(supervisor, 'drop_stale', lambda s, m, st: False):  # not landed: still news
            self.assertTrue(supervisor.deliver_wakes(mem, self.q, {lane: self.lane(k, lane.lower())}))

    def test_a_lane_end_routed_to_manager_b_never_names_plan_a(self):
        self.wake('b', 'LB')
        b = self.typed_to('TB')
        self.assertEqual(len(b), 1, self.tabs.typed)
        self.assertNotIn(self.plans['a'], b[0])
        self.assertEqual(self.typed_to('TA'), [])
        # B's lane block went to the state dir's file (B's manager has no plan): the wake points there
        self.assertIn(os.path.join(self.state, 'handoff.md'), b[0])

    def test_a_lane_end_whose_state_is_gone_never_names_another_projects_plan(self):
        # B's manager is the only one; the lane's record is gone, so no file is known for its block: the wake used to
        # fall back to the top-level file (A's plan, left by whichever project registered last)
        self.q = {'manager_surface': 'TB', 'handoff': self.plans['a'],
                  'managers': {self.repos['b']: {'surface': 'TB', 'handoff': None}}}
        self.save_q()
        self.assertTrue(supervisor.deliver_wakes({'LX': {'wake': 'lane LX finished.'}}, self.q, {}))
        b = self.typed_to('TB')
        self.assertEqual(len(b), 1, self.tabs.typed)
        self.assertNotIn(self.plans['a'], b[0])
        self.assertIn('none is registered', b[0])

    def test_a_lane_event_for_a_still_names_plan_a(self):
        self.wake('a', 'LA')
        a = self.typed_to('TA')
        self.assertEqual(len(a), 1, self.tabs.typed)
        self.assertIn(self.plans['a'], a[0])
        self.assertEqual(self.typed_to('TB'), [])

    def test_the_selfcheck_wake_for_manager_b_never_names_plan_a(self):
        # B is the nightlane source checkout: its manager gets the selfcheck findings
        items = [{'id': 'x1', 'kind': 'owner-nudge'}]
        with mock.patch.object(selfcheck, 'is_nightlane_source', lambda r: r == self.repos['b']), \
                mock.patch.object(selfcheck, 'untold', lambda: items), \
                mock.patch.object(selfcheck, 'wake_text', lambda xs: 'selfcheck found 1 wrong guess.'), \
                mock.patch.object(selfcheck, 'mark_told', lambda ids, at=None: None):
            supervisor.selfcheck_round(self.q, {'~selfcheck': {'at': T0}}, T0)  # scanned just now: no new scan
        b = self.typed_to('TB')
        self.assertEqual(len(b), 1, self.tabs.typed)
        self.assertNotIn(self.plans['a'], b[0])
        self.assertIn('none is registered', b[0])

    def test_the_error_alert_for_the_last_registered_manager_never_names_another_projects_plan(self):
        with open(os.path.join(self.state, 'supervisor', 'errors.json'), 'w') as f:
            json.dump({'wake': 'tick failed 3 times.', 'wake_at': T0}, f)
        supervisor.deliver_error_wake(self.q, at=T0)
        b = self.typed_to('TB')
        self.assertEqual(len(b), 1, self.tabs.typed)
        self.assertNotIn(self.plans['a'], b[0])
        self.assertIn('none is registered', b[0])


class StatusAndDoctor(Base):
    def test_supervisor_status_flags_a_manager_without_a_plan_file_and_how_to_set_one(self):
        out = io.StringIO()
        with redirect_stdout(out):
            supervisor.cli(['status'])
        lines = out.getvalue().splitlines()
        b = [x for x in lines if 'TB' in x and self.repos['b'] in x]
        self.assertEqual(len(b), 1, lines)
        self.assertIn('no plan file', b[0])
        self.assertIn('nightlane supervisor manager TB', b[0])
        a = [x for x in lines if 'TA' in x and self.repos['a'] in x]
        self.assertEqual(len(a), 1, lines)
        self.assertIn(self.plans['a'], a[0])
        self.assertNotIn('no plan file', a[0])

    def test_doctor_flags_a_manager_without_a_plan_file(self):
        r = doctor.c_manager()
        self.assertEqual(r['status'], doctor.WARN, r)
        self.assertIn('TB', r['detail'])
        self.assertIn('no plan file', r['detail'])
        self.assertNotIn('TA', r['detail'])
        self.assertIn('nightlane supervisor manager TB', r['fix'])

    def test_doctor_stays_ok_when_every_manager_has_its_plan(self):
        plan_b = os.path.join(self.repos['b'], 'docs', 'private', 'PLAN-b.md')
        with open(plan_b, 'w') as f:
            f.write('# plan b\n')
        self.q['managers'][self.repos['b']]['handoff'] = plan_b
        self.save_q()
        self.assertEqual(doctor.c_manager()['status'], doctor.OK)


class AFolderThatHoldsRepos(Base):
    """Review round 2: a file under the manager's folder is not always that manager's. A manager registered from a
    folder that is no git repo (a tab in the folder holding the projects) "holds" every repo below it, and a repo can
    sit inside another (a nested checkout). Neither may be told another repo's plan."""
    def setUp(self):
        super().setUp()
        self.top = self.tmp  # holds repo-a and repo-b, and is no git repo itself
        self.assertIsNone(core.repo_root(self.top))
        self.q = {'manager_surface': 'TX', 'handoff': self.plans['a'],
                  'managers': {self.repos['a']: {'surface': 'TA', 'handoff': self.plans['a']},
                               self.top: {'surface': 'TX', 'handoff': None}}}
        self.save_q()

    def nested(self):
        """Repo N checked out inside repo A, with its plan as the top-level file; A's manager has none of its own."""
        n = os.path.join(self.repos['a'], 'vendor', 'n'); os.makedirs(n)
        git(n, 'init', '-q', '-b', 'main')
        plan_n = os.path.join(n, 'PLAN-n.md')
        with open(plan_n, 'w') as f:
            f.write('# plan n\n')
        self.q = {'manager_surface': 'TA', 'handoff': plan_n,
                  'managers': {self.repos['a']: {'surface': 'TA', 'handoff': None}}}
        self.save_q()
        return plan_n

    def nudge(self):
        mem = {}
        supervisor.nudge_idle_managers(self.q, mem, T0, [])
        supervisor.nudge_idle_managers(self.q, mem, T0 + 900, [])

    def test_a_manager_of_a_folder_holding_repos_is_never_told_a_repos_plan(self):
        self.nudge()
        x = self.typed_to('TX')
        self.assertEqual(len(x), 1, self.tabs.typed)
        self.assertNotIn(self.plans['a'], x[0])
        self.assertIn('none is registered', x[0])
        self.assertIn(self.plans['a'], self.typed_to('TA')[0])  # A's own manager still is

    def test_doctor_and_status_flag_the_manager_of_a_folder_holding_repos(self):
        r = doctor.c_manager()
        self.assertEqual(r['status'], doctor.WARN, r)
        self.assertIn('manager tab TX', r['detail'])
        self.assertNotIn('TA', r['detail'])
        out = io.StringIO()
        with redirect_stdout(out):
            supervisor.cli(['status'])
        x = [line for line in out.getvalue().splitlines() if line.strip().startswith('manager TX')]
        self.assertEqual(len(x), 1, out.getvalue())
        self.assertIn('no plan file', x[0])
        self.assertNotIn(self.plans['a'], x[0])

    def test_a_manager_is_never_told_the_plan_of_a_repo_nested_in_its_own(self):
        plan_n = self.nested()
        self.nudge()
        a = self.typed_to('TA')
        self.assertEqual(len(a), 1, self.tabs.typed)
        self.assertNotIn(plan_n, a[0])
        self.assertIn('none is registered', a[0])

    def test_a_plan_in_a_plain_folder_under_the_managers_folder_is_still_its_own(self):
        notes = os.path.join(self.top, 'notes'); os.makedirs(notes)
        plan_x = os.path.join(notes, 'PLAN-x.md')
        with open(plan_x, 'w') as f:
            f.write('# plan x\n')
        self.q['managers'][self.top]['handoff'] = plan_x
        self.save_q()
        self.assertEqual(supervisor.manager_plan(self.top, self.q['managers'][self.top], self.q), plan_x)

    def test_a_plan_whose_folder_is_not_made_yet_is_still_its_repos_own(self):
        plan_b = os.path.join(self.repos['b'], '.claude', 'plans', 'PLAN-b.md')  # .claude/plans does not exist yet
        m = {'surface': 'TB', 'handoff': plan_b}
        self.assertEqual(supervisor.manager_plan(self.repos['b'], m, self.q), plan_b)
        self.assertIsNone(supervisor.manager_plan(self.top, {'surface': 'TX', 'handoff': plan_b}, self.q))


class AdoptFromATab(Base):
    """`nightlane run` (and --dry-run) from a tab, B's manager tab TB gone. 16 Dec: from TA, A's registered manager,
    the dry run said "This tab would become the manager … (handoff file: <state>/handoff.md)" though A's lanes hand
    off to plan A; a real run re-made TA the manager and dropped the top-level file."""
    def setUp(self):
        super().setUp()
        self.plans['b'] = os.path.join(self.repos['b'], 'docs', 'private', 'PLAN-b.md')
        with open(self.plans['b'], 'w') as f:
            f.write('# plan b\n')
        self.tabs.gone.add('TB')
        for p in (mock.patch.object(run, 'inside', return_value='cmux'),
                  mock.patch.object(supervisor, 'hand_over', lambda old: [])):
            p.start(); self.addCleanup(p.stop)

    def adopt(self, tab, k, dry=False, ask=None):
        with mock.patch.object(backends, 'target_id', lambda here, env=None: tab), \
                mock.patch('os.getcwd', return_value=self.repos[k]):
            return supervisor.adopt_manager(env={'CMUX_SURFACE_ID': tab}, dry=dry, ask=ask)

    def queue(self):
        with open(supervisor.QUEUE) as f:
            return json.load(f)

    def b_registered_last(self):
        """B's manager registered last, with its own plan: the top-level file is plan B."""
        self.q['handoff'] = self.plans['b']
        self.q['managers'][self.repos['b']]['handoff'] = self.plans['b']
        self.save_q()

    def test_a_dry_run_from_this_repos_manager_tab_does_not_offer_to_make_it_the_manager(self):
        self.b_registered_last()
        self.assertIsNone(self.adopt('TA', 'a', dry=True))
        self.assertEqual(self.queue(), self.q)

    def test_a_run_from_this_repos_manager_tab_changes_nothing(self):
        self.b_registered_last()
        self.assertIsNone(self.adopt('TA', 'a'))
        q = self.queue()  # not re-made the manager; B's top-level file not dropped
        self.assertEqual(q['managers'], self.q['managers'])
        self.assertEqual(q['handoff'], self.plans['b'])
        self.assertEqual(q['manager_surface'], 'TA')  # only the gone tab's place is taken (R1)

    def live_lane_of_a(self):
        """A running lane of repo A; `tab_exists` reads the closed-tab set (TB gone), as manager_missing asks it."""
        with open(os.path.join(self.state, 'L1.json'), 'w') as f:
            json.dump({'status': 'running', 'goal': os.path.join(self.repos['a'], 'NIGHTLANE-x.md'),
                       'repo': self.repos['a'], 'deadline': '2027-01-15T08:00:00'}, f)
        p = mock.patch.object(supervisor, 'tab_exists', self.tabs.tab_exists)
        p.start(); self.addCleanup(p.stop)

    def test_a_run_from_this_repos_manager_tab_takes_the_closed_manager_tabs_place(self):
        # review round 1: TB (named as manager) is closed and TA, A's manager, starts a lane of A: `run` said nothing
        # and left manager_surface on TB, so status/doctor warned "no manager tab" while A's lanes report to TA
        self.b_registered_last()
        self.live_lane_of_a()
        # 21 Dec (managers everywhere): manager_missing is per repo now, so TB being gone no longer warns while
        # A's lane reports to TA, alive. This line pinned that false warning (assertTrue) before.
        self.assertFalse(supervisor.manager_missing())
        self.assertIsNone(self.adopt('TA', 'a'))  # nothing printed
        q = self.queue()
        self.assertEqual(q['manager_surface'], 'TA')
        self.assertEqual(q['managers'], self.q['managers'])  # registration and every plan file left as they are
        self.assertEqual(q['handoff'], self.plans['b'])
        self.assertFalse(supervisor.manager_missing())
        self.assertEqual(self.tabs.typed, [])

    def test_a_dry_run_from_this_repos_manager_tab_leaves_the_closed_manager_tab_named(self):
        self.b_registered_last()
        self.live_lane_of_a()
        self.assertIsNone(self.adopt('TA', 'a', dry=True))
        self.assertEqual(self.queue(), self.q)  # dry: nothing changed

    def test_a_run_from_this_repos_manager_tab_leaves_a_live_manager_tab_named(self):
        self.b_registered_last()
        self.tabs.gone.discard('TB')  # TB, B's manager, is open
        self.live_lane_of_a()
        self.assertIsNone(self.adopt('TA', 'a'))
        self.assertEqual(self.queue()['manager_surface'], 'TB')
        self.assertFalse(supervisor.manager_missing())

    def test_a_dry_run_from_a_new_tab_names_the_file_a_lane_of_this_repo_hands_off_to(self):
        self.q['managers'][self.repos['b']]['handoff'] = self.plans['b']  # the top-level file stays plan A
        self.save_q()
        out = self.adopt('TC', 'b', dry=True)
        self.assertIn('would become the manager', out)
        self.assertIn(self.plans['b'], out)
        self.assertNotIn(self.plans['a'], out)
        self.assertEqual(self.queue(), self.q)  # dry: nothing changed

    def test_a_new_tab_that_becomes_the_manager_names_and_keeps_its_repos_plan(self):
        self.q['managers'][self.repos['b']]['handoff'] = self.plans['b']
        self.save_q()
        out = self.adopt('TC', 'b')
        self.assertIn('is now the manager', out)
        self.assertIn(self.plans['b'], out)
        q = self.queue()
        self.assertEqual(q['manager_surface'], 'TC')
        self.assertEqual(q['handoff'], self.plans['b'])  # this repo's plan is the top-level file, not dropped
        self.assertEqual(q['managers'][self.repos['a']], {'surface': 'TA', 'handoff': self.plans['a']})
        with mock.patch.object(handoff, '_queue', lambda d: q):
            self.assertEqual(handoff.target(self.lane('b', 'x')), self.plans['b'])  # the line names where it goes

    def test_a_new_tab_whose_repo_has_no_plan_names_the_state_handoff_file(self):
        out = self.adopt('TC', 'b', dry=True)  # B has no plan; the top-level file is plan A
        self.assertIn(os.path.join(self.state, 'handoff.md'), out)
        self.assertNotIn(self.plans['a'], out)

    def test_taking_over_from_a_live_manager_names_its_repos_plan(self):
        self.q['handoff'] = self.plans['b']  # left from B's registration; TA, A's manager, is the live one
        self.q['manager_surface'] = 'TA'
        self.save_q()
        out = self.adopt('TC', 'a', ask=lambda question: True)
        self.assertIn('instead of tab TA', out)
        self.assertIn(self.plans['a'], out)
        self.assertNotIn(self.plans['b'], out)
        self.assertEqual(self.queue()['managers'][self.repos['a']], {'surface': 'TC', 'handoff': self.plans['a']})


if __name__ == '__main__':
    unittest.main()
