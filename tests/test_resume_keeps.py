"""A chained lane keeps its run flags (`supervisor queue <tab> <goal> --allow-push --model m …`).

7 Dec, a real repo: a lane queued with `nightlane supervisor queue` was started by the chain without --allow-push
and blocked on push; `queue` took only --hours and --max-cycles. The chain starts the queued goal in the same tab
(/clear, then the start prompt): the tab's agent session goes on, so its model and permission mode carry over by
themselves; the flags `nightlane start` takes go on the typed start line; --model is typed as `/model m` first; a
permission mode the tab's agent does not run with cannot be switched in place, so that start goes to the manager
as a `nightlane run` line. --allow-push is never inherited.

Real supervisor.py and core.py in subprocesses, temp state, a fake cmux that records every call; no real tab."""
import os, shlex, stat, subprocess, sys, tempfile, time, unittest, json, re
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _r, _rj, _w, _wj  # noqa: E402  (before nightlane: it clears NIGHTLANE_* and terminal vars)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from nightlane import core  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
SUP = os.path.join(HERE, '..', 'nightlane', 'supervisor.py')
HOOK = os.path.join(HERE, '..', 'nightlane', 'core.py')
FAKE_CMUX = '''#!/bin/sh
echo "$@" >> "$FAKE_DIR/calls"
if [ "$1" = read-screen ]; then
  cat "$FAKE_DIR/screen-$3" 2>/dev/null; exit 0
fi
exit 0
'''
IDLE = '⏺ done\n❯ \n  ⏵⏵ auto mode on\n'
START_RE = re.compile(r'paste --surface LANE --submit Run this command: `([^`]*)`')


class ChainKeepsFlags(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.fake = os.path.join(self.tmp, 'fake'); os.makedirs(self.fake)
        exe = os.path.join(self.fake, 'cmux'); _w(exe, FAKE_CMUX); os.chmod(exe, os.stat(exe).st_mode | stat.S_IEXEC)
        self.state = os.path.join(self.tmp, 'state'); os.makedirs(self.state)
        self.env = dict(os.environ, NIGHTLANE_STATE_DIR=self.state, CMUX_BUNDLED_CLI_PATH=exe, FAKE_DIR=self.fake,
                        NIGHTLANE_DRY_SPAWN='1', NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_SUP_NO_DAEMON='1',
                        NIGHTLANE_SUP_SNAP_WAIT='0', NIGHTLANE_SUP_CLEAR_WAIT='0', NIGHTLANE_SUP_SETTLE='0',
                        NIGHTLANE_SUP_STALL_GRACE='0', NIGHTLANE_SUP_BACKOFF='0', NIGHTLANE_SUP_SILENT='3000',
                        NIGHTLANE_SUP_START_WAIT='0', NIGHTLANE_CONFIG=os.devnull)
        for k in ('CMUX_SURFACE_ID', 'TMUX_PANE', 'TMUX', 'HERDR_PANE_ID'):
            self.env.pop(k, None)
        self.first = self.mkgoal('NIGHTLANE-first.md', '- [x] a\n')
        self.next = self.mkgoal('NIGHTLANE-next.md', '- [ ] z\n')
        _w(os.path.join(self.fake, 'screen-LANE'), IDLE); _w(os.path.join(self.fake, 'screen-MGR'), IDLE)

    # ---- helpers (never a TestCase method name: see LESSONS)
    def mkgoal(self, name, body):
        p = os.path.join(self.tmp, name); _w(p, body); return p

    def sup(self, *args, rc=0):
        r = subprocess.run([sys.executable, SUP, *args], capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, rc, r.stdout + r.stderr); return r.stdout

    def hook(self, *args, stdin=''):
        return subprocess.run([sys.executable, HOOK, *args], input=stdin, capture_output=True, text=True,
                              env=dict(self.env, CMUX_SURFACE_ID='LANE'))

    def st(self):
        return _rj(os.path.join(self.state, 'LANE.json'))

    def patch(self, **kv):
        d = self.st(); d.update(kv); _wj(os.path.join(self.state, 'LANE.json'), d)

    def calls(self):
        p = os.path.join(self.fake, 'calls'); return _r(p) if os.path.exists(p) else ''

    def chain(self):
        return (_rj(os.path.join(self.state, 'supervisor', 'queue.json')).get('chains') or {}).get('LANE')

    def first_lane(self, *extra, **state):
        """The lane the chain follows: started in LANE, then finished with every unit ticked."""
        r = self.hook('start', self.first, *extra); self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        if state:
            self.patch(**state)
        time.sleep(0.01); _w(self.st()['progress'], '- unit\n', 'a')
        self.hook('hook-stop', stdin=json.dumps({'last_assistant_message': 'NIGHTLANE: DONE'}))
        self.assertEqual(self.st()['status'], 'finished')

    def started(self):
        """The `nightlane start` arguments typed into LANE, parsed the way `start` parses them."""
        m = START_RE.findall(self.calls())
        self.assertEqual(len(m), 1, self.calls())
        words = shlex.split(m[0])
        self.assertEqual(words[2], 'start', m[0])
        return core.start_parser().parse_args(words[3:])

    # ---- the queue stores the flags
    def test_queue_stores_the_run_flags(self):
        self.sup('queue', 'LANE', self.next, '--allow-push', '--model', 'm', '--permission-mode', 'auto',
                 '--max-agents', '2', '--no-review')
        e = self.chain()[0]
        self.assertEqual((e['goal'], e.get('allow_push'), e.get('model'), e.get('permission_mode'),
                          e.get('max_agents'), e.get('no_review')),
                         (os.path.abspath(self.next), True, 'm', 'auto', 2, True))

    def test_queue_without_flags_stores_no_push(self):
        self.sup('queue', 'LANE', self.next)
        self.assertFalse(self.chain()[0].get('allow_push'))

    def test_status_shows_the_queued_flags(self):
        self.sup('queue', 'LANE', self.next, '--allow-push', '--model', 'm')
        line = [x for x in self.sup('status').splitlines() if x.startswith('chain LANE')]
        self.assertEqual(len(line), 1, self.sup('status'))
        self.assertIn('NIGHTLANE-next.md', line[0])
        self.assertIn('--allow-push', line[0])
        self.assertIn('--model m', line[0])

    # ---- the chained start gets them
    def test_chained_start_gets_allow_push_and_the_model(self):
        self.first_lane()
        self.sup('queue', 'LANE', self.next, '--allow-push', '--model', 'm')
        self.sup('tick')
        a = self.started()
        self.assertEqual(os.path.basename(a.goal), 'NIGHTLANE-next.md')
        self.assertTrue(a.allow_push)
        c = self.calls()
        self.assertIn('send --surface LANE /model m', c)
        self.assertLess(c.index('send --surface LANE /clear'), c.index('send --surface LANE /model m'))
        self.assertLess(c.index('send --surface LANE /model m'), c.index('paste --surface LANE --submit Run'))

    def test_chained_start_gets_max_agents_and_no_review(self):
        self.first_lane()
        self.sup('queue', 'LANE', self.next, '--max-agents', '2', '--no-review')
        self.sup('tick')
        a = self.started()
        self.assertEqual(a.max_agents, 2)
        self.assertTrue(a.no_review)

    def test_without_flags_the_tab_keeps_its_agent_and_never_gets_push(self):
        # the earlier lane could push and ran with --max-agents 2 in auto mode; the chained one keeps the tab's
        # agent (same session: model and permission mode go on), its max agents, but never --allow-push
        self.first_lane('--allow-push', '--max-agents', '2', permission_mode='auto', launcher='run')
        self.sup('queue', 'LANE', self.next)
        self.sup('tick')
        a = self.started()
        self.assertFalse(a.allow_push)
        self.assertEqual(a.max_agents, 2)
        self.assertFalse(a.no_review)
        c = self.calls()
        self.assertNotIn('/model', c)
        self.assertNotIn('--permission-mode', c)

    def test_the_same_permission_mode_starts_in_the_tab(self):
        self.first_lane(permission_mode='auto', launcher='run')
        self.sup('queue', 'LANE', self.next, '--permission-mode', 'auto')
        self.sup('tick')
        self.assertEqual(os.path.basename(self.started().goal), 'NIGHTLANE-next.md')

    def test_another_permission_mode_goes_to_the_manager_as_a_run_line_once(self):
        self.first_lane(permission_mode='auto', launcher='run')
        self.sup('manager', 'MGR')
        self.sup('queue', 'LANE', self.next, '--permission-mode', 'acceptEdits', '--allow-push')
        self.sup('tick'); self.sup('tick')
        c = self.calls()
        self.assertNotIn('paste --surface LANE', c)
        self.assertEqual(c.count('paste --surface MGR --submit SUPERVISOR EVENT'), 1, c)
        ev = c[c.index('paste --surface MGR --submit SUPERVISOR EVENT'):]
        self.assertIn('nightlane run', ev)
        self.assertIn('NIGHTLANE-next.md', ev)
        self.assertIn('--permission-mode acceptEdits', ev)
        self.assertIn('--allow-push', ev)
        self.assertEqual(self.chain(), [])

    def test_the_mode_hand_off_line_runs_in_the_tabs_repo(self):
        # review round 1: the line had no --cwd, so a manager that copies it from its own checkout starts the goal in
        # the wrong repo (or is refused on a protected branch); the repo was only prose next to it
        repo = os.path.join(self.tmp, 'my repo'); os.makedirs(repo)
        self.first_lane(permission_mode='auto', launcher='run', repo=repo, worktree=repo)  # a linked worktree: both
        self.sup('manager', 'MGR')
        self.sup('queue', 'LANE', self.next, '--permission-mode', 'acceptEdits')
        self.sup('tick')
        c = self.calls()
        self.assertEqual(c.count('paste --surface MGR --submit SUPERVISOR EVENT'), 1, c)
        line = re.search(r'Start it with `([^`]*)`', c[c.index('paste --surface MGR --submit SUPERVISOR EVENT'):])
        self.assertIsNotNone(line, c)
        w = shlex.split(line.group(1))
        self.assertEqual(w[:3], ['nightlane', 'run', os.path.abspath(self.next)], w)
        self.assertIn(['--cwd', repo], [w[i:i + 2] for i in range(len(w) - 1)], w)
        self.assertIn(['--permission-mode', 'acceptEdits'], [w[i:i + 2] for i in range(len(w) - 1)], w)

    def test_the_goals_queued_after_a_mode_hand_off_go_to_the_manager_with_it(self):
        # review round 2: only the mismatched goal left the chain; the ones queued after it stayed behind a tab
        # that never starts them, silently. They leave with it, named in the same event with a working queue line.
        third = self.mkgoal('NIGHTLANE-third.md', '- [ ] y\n')
        fourth = self.mkgoal('NIGHTLANE-fourth.md', '- [ ] x\n')
        self.first_lane(permission_mode='auto', launcher='run')
        self.sup('manager', 'MGR')
        self.sup('queue', 'LANE', self.next, '--permission-mode', 'acceptEdits')
        self.sup('queue', 'LANE', third, '--allow-push', '--hours', '3')
        self.sup('queue', 'LANE', fourth)
        self.sup('tick'); self.sup('tick')
        c = self.calls()
        self.assertNotIn('paste --surface LANE', c)
        self.assertEqual(c.count('paste --surface MGR --submit SUPERVISOR EVENT'), 1, c)
        self.assertFalse(self.chain(), self.chain())  # nothing is left behind the tab
        ev = c[c.index('paste --surface MGR --submit SUPERVISOR EVENT'):]
        lines = [shlex.split(x) for x in re.findall(r'`(nightlane supervisor queue [^`]*)`', ev)]
        self.assertEqual([os.path.basename(w[4]) for w in lines], ['NIGHTLANE-third.md', 'NIGHTLANE-fourth.md'], ev)
        # each line works as typed once TAB is the new lane's tab, and the chain there is the old one, in order
        for w in lines:
            self.assertEqual(w[:4], ['nightlane', 'supervisor', 'queue', 'TAB'], w)
            self.sup(*w[2:3], 'NEW', *w[4:])
        new = (_rj(os.path.join(self.state, 'supervisor', 'queue.json')).get('chains') or {}).get('NEW')
        self.assertEqual([(e['goal'], e['hours'], bool(e.get('allow_push')), e.get('permission_mode')) for e in new],
                         [(os.path.abspath(third), 3, True, None), (os.path.abspath(fourth), 12, False, None)])

    # ---- a budget restart is the same lane again: it keeps its own flags, --allow-push included
    def test_a_budget_restart_keeps_the_lanes_own_flags(self):
        r = self.hook('start', self.next, '--allow-push', '--max-agents', '2', '--no-review', '--max-cycles', '1')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        time.sleep(0.01); _w(self.st()['progress'], '- unit\n', 'a')
        self.hook('hook-stop', stdin=json.dumps({'last_assistant_message': 'NIGHTLANE: CONTINUE'}))
        self.assertEqual(self.st()['status'], 'finished', self.st())
        self.sup('queue', 'LANE', self.mkgoal('NIGHTLANE-later.md', '- [ ] y\n'))  # a budget restart is a chain's
        self.sup('tick')
        a = self.started()
        self.assertEqual(os.path.basename(a.goal), 'NIGHTLANE-next.md')
        self.assertTrue(a.allow_push)
        self.assertEqual(a.max_agents, 2)
        self.assertTrue(a.no_review)


# ---------------------------------------------------------------- (2) a lane parked on a date wakes on that date
# A unit marked `BLOCKED(wait): until <date>` (or `not before <date>`) parks the lane (`parked: waiting on U<n>: …`).
# On the first tick on or after that date the supervisor tells the lane's manager ONCE which unit waited until when
# and how to go on (it never resumes the lane itself: see the progress file's Decided line). A wait on an event (no
# date) never wakes on its own. In-process supervisor, fake clock passed to tick(), fake manager (wake_manager mocked).
from test_handoff_only_new_ends import Base, T0, iso  # noqa: E402  temp state, fake clock, fake manager
from nightlane import decide, goalfile, supervisor  # noqa: E402
import contextlib, io, shutil  # noqa: E402
import datetime as dt  # noqa: E402
from unittest import mock  # noqa: E402

DAY = dt.date.fromtimestamp(T0) + dt.timedelta(days=2)  # the date the unit waits for
MIDNIGHT = dt.datetime.combine(DAY, dt.time()).timestamp()  # its start, local time
DAY_SAID = f'{DAY.day} {DAY:%b}'  # "17 Jan", as the manager reads it


def wait_goal(path, wait):
    _w(path, f'# g\n\n## Units\n\n- [x] U1 a\n- [ ] U2 b\n  - BLOCKED(wait): {wait}\n')
    return path


class ParkedOnADate(Base):
    def setUp(self):
        super().setUp()
        # goalfile judges a wait's date against today: pin it to the fake clock's day, so a run of this test after
        # DAY still sees the lane as parked (the supervisor judges the date by tick's `at`)
        p = mock.patch.object(goalfile, 'today', lambda: dt.date.fromtimestamp(T0)); p.start(); self.addCleanup(p.stop)

    def parked(self, s, wait, finished_at=T0 - 5 * 3600, goal=None, **kv):
        """A lane that ended parked on U2's wait (its end reason written the way the lane's own end writes it)."""
        goal = goal or wait_goal(os.path.join(self.tmp, f'NIGHTLANE-{s}.md'), wait)
        why = decide.waiting_end(goal)
        self.assertTrue(str(why).startswith(decide.PARKED), why)
        st = {'status': 'finished', 'goal': goal, 'deadline': iso(finished_at + 3600), 'finished_at': iso(finished_at),
              'started': iso(finished_at - 3600), 'finished_reason': why, 'cycle': 3, 'backend': 'headless', **kv}
        _wj(os.path.join(self.state, f'{s}.json'), st)
        return st

    def told(self):
        """The manager wakes that say a wait is over."""
        return [w for w in self.wakes if 'waited until' in w]

    def test_a_dated_wait_tells_the_manager_once_on_the_first_tick_after_its_date(self):
        self.parked('P', f'until {DAY.isoformat()} (date gate)')
        for at in (T0, T0 + 60, MIDNIGHT - 120, MIDNIGHT - 60):
            supervisor.tick(at=at)
        self.assertEqual(self.told(), [], self.wakes)  # never before the date
        supervisor.tick(at=MIDNIGHT + 60)
        self.assertEqual(len(self.told()), 1, self.wakes)
        w = self.told()[0]
        for part in ('U2', 'NIGHTLANE-P.md', f'waited until {DAY_SAID}', 're-plan', 'nightlane '):
            self.assertIn(part, w)
        for at in (MIDNIGHT + 120, MIDNIGHT + 180, MIDNIGHT + 86400, MIDNIGHT + 86460):
            supervisor.tick(at=at)
        self.assertEqual(len(self.told()), 1, self.wakes)  # never twice
        self.assertEqual(_rj(os.path.join(self.state, 'P.json'))['status'], 'finished')  # told, not resumed

    def test_not_before_a_date_wakes_the_same(self):
        self.parked('P', f'not before {DAY.isoformat()}')
        supervisor.tick(at=T0); supervisor.tick(at=MIDNIGHT - 60)
        self.assertEqual(self.told(), [], self.wakes)
        supervisor.tick(at=MIDNIGHT + 60); supervisor.tick(at=MIDNIGHT + 120)
        self.assertEqual(len(self.told()), 1, self.wakes)
        self.assertIn(f'waited until {DAY_SAID}', self.told()[0])

    def test_the_first_tick_after_a_sleep_past_the_date_tells_it(self):
        self.parked('P', f'until {DAY.isoformat()}')
        supervisor.tick(at=T0)
        supervisor.tick(at=MIDNIGHT + 3 * 3600)  # the Mac slept through midnight: this is the first tick after it
        self.assertEqual(len(self.told()), 1, self.wakes)

    def test_a_wait_on_an_event_never_wakes(self):
        self.parked('P', 'until the staff traffic drops')
        for at in (T0, MIDNIGHT + 60, MIDNIGHT + 120, MIDNIGHT + 30 * 86400, MIDNIGHT + 30 * 86400 + 60):
            supervisor.tick(at=at)
        self.assertEqual(self.told(), [], self.wakes)
        self.assertNotIn('waited until', self.log())

    def test_a_landed_lane_is_never_woken(self):
        self.parked('P', f'until {DAY.isoformat()}', landed={'into': 'wave6', 'sha': 'abc1234'})
        supervisor.tick(at=T0); supervisor.tick(at=MIDNIGHT + 60); supervisor.tick(at=MIDNIGHT + 120)
        self.assertEqual(self.told(), [], self.wakes)
        self.assertNotIn('waited until', self.log())

    def test_two_records_of_one_goal_are_told_once(self):
        # the manager re-ran the goal and that run parked too: one goal, one wait, one message
        st = self.parked('P', f'until {DAY.isoformat()}', finished_at=T0 - 6 * 3600)
        self.parked('Q', '', finished_at=T0 - 5 * 3600, goal=st['goal'])
        supervisor.tick(at=T0); supervisor.tick(at=MIDNIGHT + 60); supervisor.tick(at=MIDNIGHT + 120)
        self.assertEqual(len(self.told()), 1, self.wakes)
        self.assertEqual(self.log().count('waited until'), 1, self.log())

    def test_the_wake_line_keeps_the_lanes_own_flags(self):
        # review round 1: the line dropped the lane's --permission-mode (a restarted lane stops at the first
        # permission prompt) and its --allow-push (the 7 Dec push block again). It is the same lane: it keeps them.
        self.parked('P', f'until {DAY.isoformat()}', worktree=self.tmp, model='m', permission_mode='auto',
                    allow_push=True, max_agents=2, pr=True, no_review=True, agent='codex', fallback_model='f')
        supervisor.tick(at=MIDNIGHT + 60)
        self.assertEqual(len(self.told()), 1, self.wakes)
        w = shlex.split(re.search(r'resume it with `([^`]*)`', self.told()[0]).group(1))
        self.assertEqual(w[:3], ['nightlane', 'run', os.path.join(self.tmp, 'NIGHTLANE-P.md')], w)
        for pair in (['--backend', 'headless'], ['--cwd', self.tmp], ['--model', 'm'], ['--permission-mode', 'auto'],
                     ['--max-agents', '2'], ['--agent', 'codex'], ['--fallback-model', 'f']):
            self.assertIn(pair, [w[i:i + 2] for i in range(len(w) - 1)], w)
        for flag in ('--allow-push', '--pr', '--no-review'):
            self.assertIn(flag, w)

    def test_a_tab_lanes_wake_line_keeps_its_permission_mode(self):
        # a tab lane records its mode from `nightlane run` (NIGHTLANE_PERMISSION_MODE, in its launch record too)
        st = {'goal': '/r/g x.md', 'backend': 'cmux', 'repo': '/r', 'launch': {'permission_mode': 'acceptEdits'},
              'max_agents': 3}
        w = shlex.split(supervisor.parked_cmd(st))
        self.assertEqual(w, ['nightlane', 'run', '/r/g x.md', '--cwd', '/r', '--permission-mode', 'acceptEdits'])
        self.assertNotIn('--allow-push', supervisor.parked_cmd(dict(st, allow_push=False)))

    def test_status_all_keeps_a_parked_lane_listed_with_its_date(self):
        # parked 3 days ago on a date still ahead (real clock: status --all reads the wall clock); a finished lane
        # that old folds into "+N older", a lane still waiting on a date must not
        day = goalfile.today() + dt.timedelta(days=5)
        st = self.parked('P', f'until {day.isoformat()} (date gate)', finished_at=time.time() - 3 * 86400)
        old = time.time() - 3 * 86400
        os.utime(os.path.join(self.state, 'P.json'), (old, old))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(core.cli(['status', '--all']), 0)
        rows = [x for x in out.getvalue().splitlines() if os.path.basename(st['goal']) in x]
        self.assertEqual(len(rows), 1, out.getvalue())
        self.assertIn(day.isoformat(), rows[0])


class WaitDates(unittest.TestCase):
    """goalfile reads the date of a `BLOCKED(wait)` line; a wait whose date has come no longer blocks the unit."""
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.tmp, True)
        self.today = dt.date.today()

    def goal(self, wait):
        return wait_goal(os.path.join(self.tmp, 'NIGHTLANE-w.md'), wait)

    def test_a_wait_until_a_date_carries_the_date(self):
        day = self.today + dt.timedelta(days=7)
        g = goalfile.parse_goal(self.goal(f'until {day.isoformat()} (date gate)'))
        self.assertEqual(g['actionable'], 0)
        self.assertEqual([(w['id'], w['date']) for w in g['waits']], [('U2', day.isoformat())])

    def test_not_before_a_date_carries_the_date_too(self):
        day = self.today + dt.timedelta(days=7)
        g = goalfile.parse_goal(self.goal(f'not before {day.isoformat()}'))
        self.assertEqual([(w['id'], w['date']) for w in g['waits']], [('U2', day.isoformat())])

    def test_a_wait_on_an_event_has_no_date(self):
        g = goalfile.parse_goal(self.goal('until the staff traffic drops'))
        self.assertEqual(g['actionable'], 0)
        self.assertEqual([(w['id'], w['date']) for w in g['waits']], [('U2', None)])

    def test_a_wait_whose_date_has_come_is_workable_again(self):
        # resumed after its date, the lane must work the unit, not park on it again at the first cycle end
        for day in (self.today, self.today - dt.timedelta(days=1)):
            path = self.goal(f'until {day.isoformat()}')
            g = goalfile.parse_goal(path)
            self.assertEqual((g['actionable'], g['waits']), (1, []), day)
            self.assertIsNone(decide.waiting_end(path), day)


if __name__ == '__main__':
    unittest.main()
