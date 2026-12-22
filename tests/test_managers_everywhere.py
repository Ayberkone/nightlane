"""Every project's manager tab is a manager, not only the one registered last (`manager_surface`).

One temp state with three repos A, B, C, each with its own `managers` entry (tabs TA, TB, TC), and
`manager_surface` = TC (the one registered last). Every place that means "a manager" or "this repo's manager" must
ask the per-repo registry: tab roles and the talk-here line, doctor, crash recovery with each manager's own
session, the session hook, the close rules, the missing-manager warning, error alerts, `ask`, reminders, and the
status page / dashboard. Each area also has one single-manager case that pins today's output. The tab backend
is a FakeBackend and `cmux tree` is a fixture: no real tab, lane or ~/.nightlane is touched."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: never the real ~/.nightlane
import datetime as dt, importlib.util, io, json, os, shutil, subprocess, sys, tempfile, time, unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from _fsutil import _rj, _w, _wj  # noqa: E402

from nightlane import ask, backends, doctor, recover, remind, tabs  # noqa: E402
from nightlane import core as ap  # noqa: E402
from nightlane import supervisor as sup  # noqa: E402
from nightlane.backends import cmux_tile  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402


def _load_alone(name):
    """chain_status_page / dashboard_data run as lone copies too: load them by file, as their own tests do."""
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, 'nightlane', f'{name}.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


csp = _load_alone('chain_status_page')
dd = _load_alone('dashboard_data')

KEYS = ('a', 'b', 'c')
TAB = {'a': 'TA', 'b': 'TB', 'c': 'TC'}
TITLE = {'a': 'mgr-a', 'b': 'mgr-b', 'c': 'mgr-c'}
FUTURE = (dt.datetime.now() + dt.timedelta(hours=8)).replace(microsecond=0).isoformat()


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True,
                          env=dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t', GIT_COMMITTER_NAME='t',
                                   GIT_COMMITTER_EMAIL='t@t')).stdout.strip()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        sup_dir = os.path.join(self.state, 'supervisor')
        os.makedirs(sup_dir)
        self.queue = os.path.join(sup_dir, 'queue.json')
        for mod, name, val in ((ap, 'STATE_DIR', self.state), (sup, 'SUP_DIR', sup_dir), (sup, 'QUEUE', self.queue),
                               (sup, 'MEM', os.path.join(sup_dir, 'mem.json')), (sup, 'slog', lambda *a: None)):
            p = mock.patch.object(mod, name, val)
            p.start()
            self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {'NIGHTLANE_LANG': 'en'})
        env.start()
        self.addCleanup(env.stop)
        for k in ('CMUX_SURFACE_ID', 'CMUX_WORKSPACE_ID', 'TMUX', 'TMUX_PANE', 'HERDR_ENV', 'HERDR_PANE_ID'):
            os.environ.pop(k, None)
        self.addCleanup(backends.use, None)
        self.addCleanup(os.chdir, os.getcwd())
        self.repo, self.plan = {}, {}
        for k in KEYS + ('d',):  # d: a repo with no manager
            r = os.path.join(self.tmp, f'repo-{k}')
            os.makedirs(os.path.join(r, 'docs'))
            git(r, 'init', '-q', '-b', 'main')
            _w(os.path.join(r, 'docs', 'PLAN.md'), f'# plan {k}\n')
            git(r, 'add', '-A')
            git(r, 'commit', '-qm', 'init')
            self.repo[k], self.plan[k] = r, os.path.join(r, 'docs', 'PLAN.md')
        self.q = {'manager_surface': TAB['c'], 'handoff': self.plan['c'],
                  'managers': {self.repo[k]: {'surface': TAB[k], 'handoff': self.plan[k]} for k in KEYS}}
        self.save_q()

    def save_q(self, q=None):
        if q is not None:
            self.q = q
        _wj(self.queue, self.q)

    def single(self, k='a'):
        """One older single registration: only `manager_surface` (+ its hand-off file), no `managers`."""
        self.save_q({'manager_surface': TAB[k], 'handoff': self.plan[k]})

    def lane(self, sid, k, status='running', **kw):
        """A lane record of repo k in tab `sid`."""
        d = os.path.join(self.repo[k], '.claude', 'plans', 'active')
        os.makedirs(d, exist_ok=True)
        goal = os.path.join(d, f'NIGHTLANE-lane-{sid.lower()}.md')
        _w(goal, '# lane\n\n## Units\n\n- [ ] U1 first\n')
        prog = goal[:-3] + '-PROGRESS.md'
        _w(prog, '# progress\n')
        st = {'status': status, 'goal': goal, 'progress': prog, 'deadline': FUTURE, 'cycle': 1, 'max_cycles': 9,
              'backend': 'cmux', 'repo': self.repo[k]}
        st.update(kw)
        _wj(os.path.join(self.state, f'{sid}.json'), st)
        _w(os.path.join(self.state, f'{sid}.log'), '[x] START\n')
        return st

    def fake(self, **kw):
        b = FakeBackend(**kw)
        backends.use(b)
        return b


# ---------------------------------------------------------------- (a) nightlane tabs
def _surf(sid, title, tty):
    return {'id': sid, 'ref': 'surface:' + sid, 'title': title, 'tty': tty, 'type': 'terminal'}


def _ws(ref, uuid, title, *surfaces):
    return {'id': uuid, 'ref': ref, 'title': title, 'panes': [{'surfaces': list(surfaces)}]}


TREE = {'windows': [{'workspaces': [
    _ws('workspace:1', 'UUID-A', 'repo-a', _surf('TA', TITLE['a'], 'ttys001')),
    _ws('workspace:2', 'UUID-B', 'repo-b', _surf('TB', TITLE['b'], 'ttys002')),
    _ws('workspace:3', 'UUID-C', 'repo-c', _surf('TC', TITLE['c'], 'ttys003')),
    _ws('workspace:4', 'UUID-LA', 'lane-a', _surf('LA', 'lane-a', 'ttys004')),
    _ws('workspace:5', 'UUID-HLP', 'helper', _surf('HLP', '✳ quick question', 'ttys005'))]}]}
TTYS = {'ttys001', 'ttys002', 'ttys003', 'ttys004', 'ttys005'}


class Tabs(Base):
    def setUp(self):
        super().setUp()
        self.lanes = {'LA': self.lane('LA', 'a')}
        for target, name, val in ((tabs, '_tree', lambda b: TREE), (tabs.cmux_group, 'groups', lambda b: []),
                                  (tabs, 'claude_ttys', lambda: TTYS)):
            p = mock.patch.object(target, name, val)
            p.start()
            self.addCleanup(p.stop)

    def rows(self):
        return {r['surface']: r for r in tabs.classify(TREE, self.lanes, self.q, claude_ttys=TTYS)}

    def test_every_manager_tab_is_a_manager_none_a_helper(self):
        by = self.rows()
        for k in KEYS:
            self.assertEqual((by[TAB[k]]['role'], by[TAB[k]]['action']), (tabs.MANAGER, tabs.TALK_HERE), k)
        self.assertEqual(by['HLP']['role'], tabs.NOT_NIGHTLANE)  # not in a nightlane workspace
        self.assertEqual(by['LA']['role'], tabs.LANE_RUNNING)

    def test_each_manager_row_names_its_project(self):
        by = self.rows()
        for k in KEYS:
            self.assertIn(f'repo-{k}', by[TAB[k]]['why'], k)

    def test_collect_has_one_manager_row_per_project(self):
        rows, _gs = tabs.collect(None, self.state, TREE)
        got = {r['surface']: r['project_path'] for r in rows if r['manager']}
        self.assertEqual(got, {TAB[k]: self.repo[k] for k in KEYS})

    def run_cli(self, cwd):
        os.chdir(cwd)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(tabs.cli([], state_dir=self.state), 0)
        return [x for x in out.getvalue().splitlines() if x.startswith('talk here:')]

    def test_talk_here_names_the_manager_of_the_repo_you_run_it_in(self):
        talk = self.run_cli(os.path.join(self.repo['a'], 'docs'))
        self.assertEqual(len(talk), 1, talk)
        self.assertIn(TITLE['a'], talk[0])
        self.assertNotIn(TITLE['c'], talk[0])

    def test_outside_any_managed_repo_one_talk_here_line_per_project(self):
        talk = self.run_cli(self.repo['d'])
        self.assertEqual(len(talk), 3, talk)
        for k in KEYS:
            self.assertEqual(len([x for x in talk if TITLE[k] in x]), 1, (k, talk))

    def test_single_manager_pins_todays_roles_and_line(self):
        self.single('c')
        by = self.rows()
        self.assertEqual(by['TC']['role'], tabs.MANAGER)
        self.assertEqual(by['TA']['role'], tabs.NOT_NIGHTLANE)
        self.assertEqual(self.run_cli(self.repo['a']), [f"talk here: {TITLE['c']}"])


# ---------------------------------------------------------------- (b) doctor
class Doctor(Base):
    def test_ok_line_names_this_repos_manager_first_and_the_others(self):
        self.fake(tabs={TAB[k] for k in KEYS})
        os.chdir(os.path.join(self.repo['a'], 'docs'))
        r = doctor.c_manager()
        self.assertEqual(r['status'], doctor.OK, r)
        for k in KEYS:
            self.assertIn(TAB[k], r['detail'], k)
        self.assertLess(r['detail'].index(TAB['a']), r['detail'].index(TAB['c']), r['detail'])

    def test_ok_line_outside_every_managers_repo_names_no_one_tab_for_all_lanes(self):
        """R4: run in a repo with no manager, no tab is put first as the one finished lanes report to."""
        self.fake(tabs={TAB[k] for k in KEYS})
        os.chdir(self.repo['d'])
        r = doctor.c_manager()
        self.assertEqual(r['status'], doctor.OK, r)
        self.assertEqual(r['detail'], "manager tabs, one per project (each project's finished lanes report to its "
                         'own): TA (repo-a), TB (repo-b), TC (repo-c)')
        os.chdir(self.repo['a'])
        self.assertEqual(doctor.c_manager()['detail'], "manager tab TA (repo-a): this project's finished lanes "
                         "report there; other projects' manager tabs: TB (repo-b), TC (repo-c)")

    def test_single_manager_pins_todays_line(self):
        self.single('a')
        self.fake(tabs={'TA'})
        os.chdir(self.repo['a'])
        r = doctor.c_manager()
        self.assertEqual((r['status'], r['detail']), (doctor.OK, 'manager tab TA: finished lanes report there'))



class StatusHeader(Base):
    """`supervisor status`: the header names every manager tab, not only the one registered last."""
    def status(self):
        out = io.StringIO()
        with mock.patch.object(sup, 'running_pid', lambda: None), redirect_stdout(out):
            sup.cli(['status'])
        return out.getvalue().splitlines()[0]

    def test_header_names_every_manager_tab(self):
        self.fake(tabs={TAB[k] for k in KEYS})
        self.assertEqual(self.status(), 'supervisor: NOT running · manager tabs: TA, TB, TC')

    def test_single_manager_pins_todays_header(self):
        self.single('a')
        self.fake(tabs={'TA'})
        self.assertEqual(self.status(), 'supervisor: NOT running · manager tab: TA')

# ---------------------------------------------------------------- (c) recover, (d) the session hook
class Recover(Base):
    def setUp(self):
        super().setUp()
        self.q['managers'][self.repo['a']]['session'] = 'sid-a'
        self.q['manager_session'] = 'sid-c'  # the older single registration's own session
        self.save_q()
        self.fake(agents={TAB[k]: 'shell' for k in KEYS}, tabs={TAB[k] for k in KEYS})

    def test_every_manager_tab_is_a_manager_step_with_its_own_session(self):
        steps = {s['tab']: s for s in recover.plan(time.time())}
        for k in KEYS:
            self.assertIn(TAB[k], steps, k)
            self.assertEqual((steps[TAB[k]]['kind'], steps[TAB[k]]['action']), ('manager', 'relaunch'), k)
        self.assertIn('claude --resume sid-a', steps['TA']['line'])
        self.assertTrue(steps['TA']['resumed'])
        self.assertIn('claude --continue', steps['TB']['line'])
        self.assertNotIn('--resume', steps['TB']['line'])
        self.assertFalse(steps['TB']['resumed'])
        self.assertIn('claude --resume sid-c', steps['TC']['line'])
        self.assertNotIn('sid-c', steps['TA']['line'] + steps['TB']['line'])

    def test_nightlane_tabs_holds_every_manager(self):
        self.assertTrue({TAB[k] for k in KEYS} <= recover.nightlane_tabs())

    def test_single_manager_pins_todays_step(self):
        self.save_q({'manager_surface': 'TC', 'handoff': self.plan['c'], 'manager_session': 'sid-c'})
        steps = [s for s in recover.plan(time.time()) if s['kind'] == 'manager']
        self.assertEqual([(s['tab'], s['action'], s['line']) for s in steps],
                         [('TC', 'relaunch', 'claude --resume sid-c')])
        self.assertEqual(recover.nightlane_tabs(), {'TC'})


class SessionHook(Base):
    def test_a_managers_session_goes_into_its_own_entry(self):
        ap.manager_session('TA', {'session_id': 'sid-a'})
        q = _rj(self.queue)
        self.assertEqual(q['managers'][self.repo['a']].get('session'), 'sid-a')
        self.assertNotEqual(q.get('manager_session'), 'sid-a')  # not taken for the older registration's session

    def test_single_manager_pins_the_top_level_session(self):
        self.single('a')
        ap.manager_session('TA', {'session_id': 'sid-a'})
        self.assertEqual(_rj(self.queue).get('manager_session'), 'sid-a')



class SessionKept(Base):
    """U2: a manager's recorded session survives the registry being rewritten, and never follows another tab."""
    def test_managers_carries_the_session(self):
        self.q['managers'][self.repo['a']]['session'] = 'sid-a'
        self.assertEqual(sup.managers(self.q)[self.repo['a']].get('session'), 'sid-a')
        self.assertNotIn('session', sup.managers(self.q)[self.repo['b']])

    def test_the_same_tab_registered_again_keeps_its_session_another_tab_does_not(self):
        self.q['managers'][self.repo['a']]['session'] = 'sid-a'
        sup._register(self.q, self.repo['a'], 'TA', self.plan['a'])
        self.assertEqual(self.q['managers'][self.repo['a']].get('session'), 'sid-a')
        sup._register(self.q, self.repo['a'], 'TX', self.plan['a'])
        self.assertNotIn('session', self.q['managers'][self.repo['a']])

    def test_another_registration_keeps_every_managers_session(self):
        self.q['managers'][self.repo['a']]['session'] = 'sid-a'
        sup._set_manager(self.q, 'TB', 'cmux', cwd=self.repo['b'], path=self.plan['b'])
        self.assertEqual(self.q['managers'][self.repo['a']].get('session'), 'sid-a')

    def test_a_new_last_registered_tab_drops_the_previous_tabs_top_level_session(self):
        self.q['manager_session'] = 'sid-c'
        sup._set_manager(self.q, 'TC', 'cmux', cwd=self.repo['c'], path=self.plan['c'])
        self.assertEqual(self.q.get('manager_session'), 'sid-c')  # the same tab again: kept
        sup._set_manager(self.q, 'TB', 'cmux', cwd=self.repo['b'], path=self.plan['b'])
        self.assertNotIn('manager_session', self.q)  # TC's session must never resume in TB

    def test_an_older_single_registrations_session_survives_a_second_project(self):
        """R2: the upgrade path. Only `manager_surface` = TA with its top-level session, no `managers`; then B's
        manager registers. TA keeps its session in A's entry, so recover still resumes it (not `--continue`)."""
        self.single('a')
        self.q['manager_session'] = 'sid-a'
        self.assertEqual(sup.managers(self.q)[self.repo['a']].get('session'), 'sid-a')
        sup._set_manager(self.q, 'TB', 'cmux', cwd=self.repo['b'], path=self.plan['b'])
        self.assertEqual(self.q['managers'][self.repo['a']].get('session'), 'sid-a')
        self.assertNotIn('session', self.q['managers'][self.repo['b']])
        self.assertNotIn('manager_session', self.q)  # never resumed in TB
        self.assertEqual(recover.manager_line(self.q, 'TA'), (f"cd {self.repo['a']} && claude --resume sid-a", True))


class AdoptSession(Base):
    """R1: TC (registered last, with its top-level `manager_session`) is closed, and TA, A's manager, starts a lane of
    A: TA takes TC's place as `manager_surface`. TC's session must go with it, or recover would type
    `claude --resume <TC's session>` into TA."""
    def adopt(self, tab, k):
        with mock.patch('nightlane.run.inside', return_value='cmux'), \
                mock.patch.object(backends, 'target_id', lambda here, env=None: tab), \
                mock.patch('os.getcwd', return_value=self.repo[k]):
            return sup.adopt_manager(env={'CMUX_SURFACE_ID': tab})

    def test_taking_a_gone_tabs_place_drops_its_session(self):
        self.q['manager_session'] = 'sid-c'
        self.save_q()
        self.fake(tabs={'TA', 'TB'})  # TC is closed
        self.assertIsNone(self.adopt('TA', 'a'))
        q = _rj(self.queue)
        self.assertEqual(q['manager_surface'], 'TA')
        self.assertNotIn('manager_session', q)
        self.assertEqual(recover.manager_line(q, 'TA'), (f"cd {self.repo['a']} && claude --continue", False))

    def test_a_live_last_registered_tab_keeps_its_session(self):
        self.q['manager_session'] = 'sid-c'
        self.save_q()
        self.fake(tabs={'TA', 'TB', 'TC'})
        self.assertIsNone(self.adopt('TA', 'a'))
        q = _rj(self.queue)
        self.assertEqual((q['manager_surface'], q.get('manager_session')), ('TC', 'sid-c'))


class RecoverLines(Base):
    """U2: with several managers each line goes to its manager's repo first and names its project."""
    def test_a_gone_managers_line_names_its_project_and_repo(self):
        self.fake(agents={'TA': 'agent', 'TB': 'gone', 'TC': 'agent'}, tabs={'TA', 'TC'})
        steps = {s['tab']: s for s in recover.plan(time.time())}
        self.assertEqual(steps['TB']['line'], f"cd {self.repo['b']} && claude --continue")
        self.assertEqual(recover.describe(steps['TB']),
                         f"manager (repo-b): tab is gone — open a tab and run `cd {self.repo['b']} && claude --continue`")
        self.assertEqual(recover.describe(steps['TA']), 'manager (repo-a): agent running, nothing to do')

# ---------------------------------------------------------------- (e) close rules and `live`
class CloseRules(Base):
    SCREEN = 'done.\n\n❯ \n'

    def finished(self, sid, k):
        at = time.time()
        return self.lane(sid, k, status='finished', finished_at=dt.datetime.fromtimestamp(at - 60).isoformat(),
                         summary_at=dt.datetime.fromtimestamp(at - 30).isoformat(), launcher='run')

    def test_closable_never_offers_a_managers_tab(self):
        st = self.finished('TA', 'a')
        self.assertFalse(sup.closable('TA', st, {}, self.q))

    def superseded(self, sid, k):
        st = self.finished(sid, k)
        at = time.time()
        self.fake(screens={sid: self.SCREEN}, ready={sid: 'idle'}, tabs={sid})
        closed = []
        for target, name, val in ((sup.config, 'close_finished_tabs', lambda: True),
                                  (sup, 'close_waits', lambda *a: False),
                                  (sup.backends, 'unsent', lambda *a: False),
                                  (sup, 'keep_screen', lambda *a: None),
                                  (sup, 'close_tab', lambda s, *a: closed.append(s) or True)):
            p = mock.patch.object(target, name, val)
            p.start()
            self.addCleanup(p.stop)
        m = {'close_h': sup.screen_hash(self.SCREEN), 'close_since': at - 99999}
        return sup.close_superseded(sid, st, m, self.q, at, 'NEWER'), closed

    def test_close_superseded_never_closes_a_managers_tab(self):
        self.assertEqual(self.superseded('TA', 'a'), (False, []))

    def test_live_does_not_count_a_managers_finished_tab(self):
        self.lane('TA', 'a', status='finished', finished_at=dt.datetime.now().replace(microsecond=0).isoformat())
        self.assertFalse(sup.live(time.time()))

    def test_single_manager_pins_a_lane_tab_still_closes(self):
        self.single('c')
        st = self.finished('L1', 'a')
        self.assertTrue(sup.closable('L1', st, {}, self.q))
        self.assertEqual(self.superseded('L1', 'a'), (True, ['L1']))


# ---------------------------------------------------------------- (f) manager_missing
class Missing(Base):
    def test_a_live_lane_whose_repos_manager_tab_is_gone_warns(self):
        self.lane('LA', 'a')
        self.fake(tabs={'TB', 'TC'})  # A's manager tab is gone; C's (manager_surface) lives
        self.assertTrue(sup.manager_missing())

    def test_every_live_lanes_manager_alive_is_quiet(self):
        self.lane('LA', 'a')
        self.fake(tabs={'TA', 'TC'})  # B's tab is gone but no lane of B is live
        self.assertFalse(sup.manager_missing())

    def test_single_manager_pins_today(self):
        self.single('a')
        self.lane('LA', 'a')
        self.fake(tabs={'TA'})
        self.assertFalse(sup.manager_missing())
        self.fake(tabs=set())
        self.assertTrue(sup.manager_missing())

    def status(self):
        out = io.StringIO()
        with mock.patch.object(sup, 'running_pid', lambda: None), redirect_stdout(out):
            sup.cli(['status'])
        return out.getvalue()

    def test_status_and_doctor_name_the_project_that_lost_its_manager(self):
        """R3: with several managers, the warning says whose tab is gone and which folder to fix it in."""
        self.lane('LA', 'a')
        self.fake(tabs={'TB', 'TC'})
        r = doctor.c_manager()
        self.assertEqual(r['status'], doctor.WARN, r)
        self.assertIn('TA', r['detail'])
        self.assertIn('repo-a', r['detail'])
        self.assertNotIn('TC', r['detail'])
        self.assertIn(self.repo['a'], r['fix'])
        self.assertIn('manager tab TA of repo-a is gone', self.status())
        self.assertIn(f"in {self.repo['a']}, run `nightlane supervisor manager <tab>`", self.status())

    def test_single_manager_pins_todays_warning(self):
        self.single('a')
        self.lane('LA', 'a')
        self.fake(tabs=set())
        r = doctor.c_manager()
        self.assertEqual((r['status'], r['detail'], r['fix']),
                         (doctor.WARN, 'no manager tab: finished lanes will report only to you',
                          'run `nightlane supervisor manager <tab>` in the tab that should take them'))
        self.assertIn('no manager tab: finished lanes will report only to you — run `nightlane supervisor manager '
                      '<tab>` in the tab that should take them', self.status())


# ---------------------------------------------------------------- (g) error alerts
class ErrorAlert(Base):
    def alert(self, live, where='demo step'):
        self.fake(tabs=set(live))
        woken, told = [], []
        for target, name, val in ((sup, 'wake_manager', lambda mgr, text, q: woken.append(mgr) or mgr in live),
                                  (sup, 'draft_watch', lambda *a, **k: False),
                                  (sup.ap, 'notify', lambda text, *a, **k: told.append(text))):
            p = mock.patch.object(target, name, val)
            p.start()
            self.addCleanup(p.stop)
        at = time.time()
        for i in range(sup.ERR_ALERT_AFTER):
            sup.report_error(where, 'boom', at + i)
        q = _rj(self.queue)
        sup.deliver_error_wake(q, at + 10)
        sup.deliver_error_wake(q, at + 10 + sup.ERR_WAKE_WAIT + 5)
        return [w for w in woken if w in live], told

    def test_an_alert_reaches_a_live_manager_when_the_last_registered_tab_is_gone(self):
        typed, told = self.alert({'TA', 'TB'})
        self.assertEqual(len(typed), 1, typed)
        self.assertIn(typed[0], ('TA', 'TB'))
        self.assertEqual(told, [])  # not sent to the owner while a manager tab lives

    def test_single_manager_pins_the_alert_in_its_tab(self):
        self.single('a')
        typed, told = self.alert({'TA'})
        self.assertEqual((typed, told), (['TA'], []))

    def test_an_alert_naming_a_lane_goes_to_that_lanes_manager(self):
        self.lane('LB', 'b')
        typed, told = self.alert({'TA', 'TB', 'TC'}, where='watchdog LB')
        self.assertEqual((typed, told), (['TB'], []))
        self.assertNotIn('wake_lane', _rj(os.path.join(self.state, 'supervisor', 'errors.json')))

    def test_single_manager_whose_tab_is_gone_still_waits_then_tells_the_owner(self):
        self.single('a')
        typed, told = self.alert(set())
        self.assertEqual(typed, [])
        self.assertEqual(len(told), 1, told)

    def test_cli_docs_say_which_manager_gets_the_alert(self):
        """R5: the docs said "the manager tab gets one message", as if there were one. The order they give is
        error_tab's, pinned above: the named lane's manager, the one registered last, the others."""
        with open(os.path.join(ROOT, 'docs', 'reference', 'cli.md'), encoding='utf-8') as f:
            para = next(p for p in f.read().split('\n\n') if p.startswith('A supervisor error that repeats'))
        self.assertNotIn('the manager tab gets one message', para)
        self.assertIn('the manager of the project whose lane the error names, the manager registered last, then '
                      "the other projects' managers", para)
        self.assertIn('only when no manager tab is registered, or when none of them is open', para)


# ---------------------------------------------------------------- (h) ask
class Ask(Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(cmux_tile, '_queues', lambda: [_rj(self.queue)])
        p.start()
        self.addCleanup(p.stop)

    def test_a_project_with_no_manager_gets_none(self):
        self.assertIsNone(ask.manager_tab(self.repo['d']))

    def test_a_project_with_a_manager_gets_its_tab(self):
        for k in KEYS:
            self.assertEqual(ask.manager_tab(self.repo[k]), TAB[k], k)


# ---------------------------------------------------------------- (i) reminders
class Remind(Base):
    NOW = dt.datetime(2026, 12, 21, 10, 0).timestamp()

    def deliver(self):
        woken, told = [], []
        remind.deliver(_rj(self.queue), at=self.NOW + 2 * 86400, wake=lambda tab, text, q: woken.append(tab) or True,
                       notify=told.append, exists=lambda tab: True)
        return woken, told

    def test_a_reminder_set_in_repo_a_goes_to_as_manager(self):
        os.chdir(os.path.join(self.repo['a'], 'docs'))
        with redirect_stdout(io.StringIO()):
            self.assertEqual(remind.cli(['add', '08:00', 'check the lanes'], now=self.NOW), 0)
        self.assertEqual(self.deliver(), (['TA'], []))

    def test_an_old_reminder_without_a_repo_goes_to_the_older_registration(self):
        _wj(remind.path(), {'next': 2, 'items': [{'id': 1, 'at': self.NOW + 60, 'text': 'x', 'tab': None,
                                                  'added': self.NOW}]})
        self.assertEqual(self.deliver(), (['TC'], []))

    def test_no_warning_when_the_repos_own_manager_takes_it(self):
        self.save_q({'managers': {self.repo['a']: {'surface': 'TA', 'handoff': self.plan['a']}}})
        os.chdir(self.repo['a'])
        out = io.StringIO()
        with redirect_stdout(out):
            remind.cli(['add', '08:00', 'check the lanes'], now=self.NOW)
        self.assertNotIn('no manager tab', out.getvalue())
        self.assertEqual(self.deliver(), (['TA'], []))

    def test_list_and_added_name_which_projects_manager_gets_it(self):
        os.chdir(self.repo['a'])
        out = io.StringIO()
        with redirect_stdout(out):
            remind.cli(['add', '08:00', 'check the lanes'], now=self.NOW)
        self.assertIn("→ TA (repo-a's manager)", out.getvalue())
        with open(remind.path()) as f:
            data = json.load(f)
        data['items'].append({'id': 9, 'at': self.NOW + 120, 'text': 'old one', 'tab': None, 'added': self.NOW})
        _wj(remind.path(), data)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(remind.cli(['list'], now=self.NOW), 0)
        lines = out.getvalue().splitlines()
        self.assertIn("→ TA (repo-a's manager)  check the lanes", lines[1])
        self.assertIn('→ TC (the manager registered last)  old one', lines[0])

    def test_single_registration_pins_todays_list_and_added_lines(self):
        self.single('c')
        os.chdir(self.repo['a'])
        out = io.StringIO()
        with redirect_stdout(out):
            remind.cli(['add', '08:00', 'check the lanes'], now=self.NOW)
            remind.cli(['list'], now=self.NOW)
        self.assertIn('→ the manager tab (kept by the supervisor', out.getvalue())
        self.assertIn('→ the manager tab  check the lanes', out.getvalue())

    def test_single_registration_pins_todays_target(self):
        self.single('c')
        os.chdir(self.repo['a'])  # set in another repo: the one manager still gets it, as before
        with redirect_stdout(io.StringIO()):
            remind.cli(['add', '08:00', 'check the lanes'], now=self.NOW)
        self.assertEqual(self.deliver(), (['TC'], []))


# ---------------------------------------------------------------- (j) status page and dashboard
class Pages(Base):
    def setUp(self):
        super().setUp()
        for k in KEYS:  # a lane run in each manager's own tab
            self.lane(TAB[k], k)
        self.lane('LA', 'a')

    def test_chain_status_page_marks_every_manager(self):
        body = csp.nightlane_section(self.state)[0]
        self.assertEqual(body.count('manager tab'), 3, body)

    def test_dashboard_marks_every_manager(self):
        by = {lane['surface']: lane['manager'] for lane in dd.build(self.state, time.time())['lanes']}
        self.assertEqual(by, {'TA': True, 'TB': True, 'TC': True, 'LA': False})

    def test_single_manager_pins_one_mark(self):
        self.single('c')
        self.assertEqual(csp.nightlane_section(self.state)[0].count('manager tab'), 1)
        by = {lane['surface']: lane['manager'] for lane in dd.build(self.state, time.time())['lanes']}
        self.assertEqual(by, {'TA': False, 'TB': False, 'TC': True, 'LA': False})

    def test_pages_manager_tabs_has_two_blank_lines_each_side(self):
        """PEP 8 E302/E305: the new helper sits between two top-level defs with two blank lines on each side."""
        for mod in (csp, dd):
            with open(mod.__file__, encoding='utf-8') as f:
                lines = f.read().split('\n')
            at = lines.index('def manager_tabs(queue):')
            self.assertEqual(lines[at - 2:at], ['', ''], f'{mod.__file__}: fewer than two blank lines before manager_tabs')
            self.assertNotEqual(lines[at - 3], '', f'{mod.__file__}: three blank lines before manager_tabs')
            end = next(i for i in range(at + 1, len(lines)) if lines[i].startswith('def '))
            self.assertEqual(lines[end - 2:end], ['', ''], f'{mod.__file__}: fewer than two blank lines after manager_tabs')
            self.assertNotEqual(lines[end - 3], '', f'{mod.__file__}: three blank lines after manager_tabs')


if __name__ == '__main__':
    unittest.main()
