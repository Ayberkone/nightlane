"""A close that cmux refuses backs off, and a split lane alone in its workspace closes that workspace.

Since 14 Dec 23:51 the supervisor tried to close one finished tab every minute: 782 "CLOSE finished tab …: refused"
lines in its log. The tab was a split lane (cmux_split.json: layout 'own', moved True, workspace None) that a heal had
moved into a workspace of its own; for a split lane CmuxBackend.close_tab tried only close-surface, and cmux refuses
to close the last surface of a workspace.

(a) A refused close is tried again after 10 min, then after 1 h, then given up: never once a minute. The log names
cmux's own error text once, `supervisor status` (kept_lines) says "tab … could not be closed: <error>" and when the
next try is (or that it gave up), and a given-up tab no longer keeps the daemon up.
(b) A split lane whose surface is the only one left in its workspace closes that workspace, never one that holds
any other surface, the manager or the tab the lane started from, and never when the tree cannot be read. The
refusal's text is kept on the backend (`close_error`) for the supervisor's log and status line.

Temp state, a fake tab backend and a faked cmux `run`: no real tab, workspace or agent is touched."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt, json, os, shutil, subprocess, sys, tempfile, time, unittest  # noqa: E401,E402
from unittest import mock  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from _fsutil import _w, _wj  # noqa: E402

from nightlane import core, supervisor  # noqa: E402
from nightlane.backends import cmux_split  # noqa: E402
from nightlane.backends.cmux import CmuxBackend  # noqa: E402

ERR = 'Error: Cannot close the last surface'
SCREEN = '⏺ summary\n  Safe to /clear — next: nothing\n❯ \n  ⏵⏵ bypass permissions on\n'
GOAL = '# g\n\n## Units\n\n- [x] U1 first. done: a1b2c3d\n'


def iso(t):
    return dt.datetime.fromtimestamp(t).isoformat(timespec='seconds')


def hhmm(t):
    return f'{dt.datetime.fromtimestamp(t):%H:%M}'


class FakeTab:
    """A finished lane's tab: idle at an empty prompt, its summary unchanged; close_tab refuses while `error` is set."""
    name = 'cmux'

    def __init__(self):
        self.error, self.exists, self.now, self.closes, self.close_error = ERR, True, None, [], None

    def read_screen(self, s):
        return getattr(self, 'screen', SCREEN) if self.exists else None

    def readiness(self, s, ws=None):
        return 'idle' if self.exists else None

    def has_draft(self, s):
        return False

    def tab_exists(self, s):
        return self.exists

    def close_tab(self, s, ws=None):
        self.closes.append(self.now)
        self.close_error = self.error
        return not self.error


class Backoff(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(os.path.join(self.state, 'supervisor'))
        self.tab, self.log = FakeTab(), []
        for p in (mock.patch.object(core, 'STATE_DIR', self.state),
                  mock.patch.dict(os.environ, {'NIGHTLANE_CLOSE_FINISHED_TABS': 'on', 'NIGHTLANE_LANG': 'en'}),
                  mock.patch.object(supervisor, 'CLOSE_GRACE', 600),
                  mock.patch.object(supervisor, 'bk', lambda s=None: self.tab),
                  mock.patch.object(supervisor, 'slog', lambda msg: self.log.append(msg)),
                  mock.patch.object(supervisor, 'MEM', os.path.join(self.state, 'supervisor', 'mem.json')),
                  mock.patch.object(supervisor, 'QUEUE', os.path.join(self.state, 'supervisor', 'queue.json'))):
            p.start()
            self.addCleanup(p.stop)
        self.t0 = float(int(time.time()))
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-x.md')
        _w(self.goal, GOAL)
        self.st = self.lane(self.t0 - 300)
        self.m = {'handoff': self.st['finished_at'], 'handled': self.st['finished_at']}

    def lane(self, finished):
        st = {'status': 'finished', 'goal': self.goal, 'progress': None, 'finished_reason': 'model reported DONE',
              'cycle': 3, 'max_cycles': 9, 'started': iso(finished - 900), 'finished_at': iso(finished),
              'summary_at': iso(finished + 60), 'deadline': iso(finished + 3600), 'branch': 'nightlane/x',
              'launcher': 'run', 'workspace': 'UUID-L', 'backend': 'cmux'}
        _wj(os.path.join(self.state, 'L1.json'), st)
        return st

    def drive(self, start, minutes, newer=None):
        """One supervisor tick a minute, from `start` s after t0, for `minutes` minutes."""
        for i in range(minutes + 1):
            at = self.t0 + start + 60 * i
            self.tab.now = at
            supervisor.close_finished('L1', self.st, self.m, {}, at, newer=newer)

    def status_lines(self):
        """What `supervisor status` prints about finished tabs (it prints kept_lines() as they are)."""
        return [x for x in supervisor.kept_lines({'L1': self.m}) if 'L1' in x]

    def gaps(self):
        c = self.tab.closes
        return [b - a for a, b in zip(c, c[1:])]

    # ---- (a) retried after 10 min, then 1 h, then given up
    def test_a_refused_close_backs_off_ten_minutes_then_an_hour_then_gives_up(self):
        self.drive(0, 180)
        self.assertEqual(len(self.tab.closes), 3, f'close tried at {[c - self.t0 for c in self.tab.closes][:12]}')
        g1, g2 = self.gaps()
        self.assertTrue(600 <= g1 <= 720, g1)
        self.assertTrue(3600 <= g2 <= 3720, g2)
        self.drive(181 * 60, 600)  # ten more hours: given up stays given up
        self.assertEqual(len(self.tab.closes), 3)

    def test_a_superseded_tab_backs_off_the_same_way(self):
        self.drive(0, 180, newer='L2')
        self.assertEqual(len(self.tab.closes), 3, f'close tried at {[c - self.t0 for c in self.tab.closes][:12]}')
        g1, g2 = self.gaps()
        self.assertTrue(600 <= g1 <= 720, g1)
        self.assertTrue(3600 <= g2 <= 3720, g2)

    def test_the_log_names_cmuxs_error_once(self):
        self.drive(0, 180)
        said = [x for x in self.log if ERR in x]
        self.assertEqual(len(said), 1, self.log)
        self.assertIn('L1', said[0])
        self.assertLessEqual(len([x for x in self.log if 'L1' in x]), 3, self.log)

    def test_the_give_up_is_logged_once(self):
        self.drive(0, 180)
        gave = [x for x in self.log if 'gave up' in x]
        self.assertEqual(len(gave), 1, self.log)
        self.assertIn('L1', gave[0])
        self.assertIn('by hand', gave[0])

    def test_a_new_error_text_is_logged_again(self):
        self.drive(0, 11)
        self.tab.error = 'Error: workspace busy'
        self.drive(12 * 60, 10)
        self.assertEqual(len(self.tab.closes), 2)
        self.assertEqual(len([x for x in self.log if 'Error: workspace busy' in x]), 1, self.log)
        self.assertIn('could not be closed: Error: workspace busy', self.status_lines()[0])

    def test_supervisor_status_says_why_and_when_the_next_try_is(self):
        self.drive(0, 11)  # the first close (at 10 min) was refused
        self.assertEqual(len(self.tab.closes), 1)
        lines = self.status_lines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn(f'tab L1 (NIGHTLANE-x.md) could not be closed: {ERR}', lines[0])
        self.assertIn('next try', lines[0])
        self.assertIn(hhmm(self.tab.closes[0] + 600), lines[0])

    def test_supervisor_status_says_it_gave_up(self):
        self.drive(0, 180)
        lines = self.status_lines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn(f'could not be closed: {ERR}', lines[0])
        self.assertIn('gave up', lines[0])
        self.assertNotIn('next try', lines[0])

    def test_a_given_up_tab_no_longer_keeps_the_daemon_up(self):
        _wj(supervisor.MEM, {'L1': self.m})
        self.assertTrue(supervisor.live(self.t0))  # a closable tab keeps it up, to close it
        self.drive(0, 11)
        _wj(supervisor.MEM, {'L1': self.m})
        self.assertTrue(supervisor.live(self.t0 + 660))  # waiting to try again
        self.drive(12 * 60, 168)
        _wj(supervisor.MEM, {'L1': self.m})
        self.assertFalse(supervisor.live(self.t0 + 180 * 60))

    def test_a_retry_that_works_closes_it_and_clears_the_record(self):
        self.drive(0, 11)
        self.tab.error = None
        self.drive(12 * 60, 30)
        self.assertEqual(len(self.tab.closes), 2)
        self.assertGreaterEqual(self.gaps()[0], 600)
        self.assertEqual(self.m.get('closed'), self.st['finished_at'])
        self.assertEqual(self.status_lines(), [])

    def test_a_new_finish_in_the_same_tab_starts_over(self):
        self.drive(0, 180)
        self.assertEqual(len(self.tab.closes), 3)
        self.st = self.lane(self.t0 + 181 * 60)  # the tab ran a new goal and finished again
        self.m['handoff'] = self.m['handled'] = self.st['finished_at']
        self.drive(182 * 60, 11)
        self.assertEqual(len(self.tab.closes), 4)

    def test_a_backed_off_tab_closed_by_hand_is_noticed(self):
        self.drive(0, 11)
        self.tab.exists = False
        self.drive(12 * 60, 20)
        self.assertEqual(self.m.get('closed'), self.st['finished_at'])
        self.assertEqual(len(self.tab.closes), 1)
        self.assertEqual(self.status_lines(), [])

    # ---- review nits (U6)
    def test_a_backend_with_no_error_text_says_no_reason_given(self):
        """tmux and herdr keep no close_error: the log read "refused: refused", status "could not be closed: refused"."""
        self.tab.close_tab = lambda s, ws=None: (self.tab.closes.append(self.tab.now), False)[1]
        self.drive(0, 11)
        self.assertEqual(len(self.tab.closes), 1)
        self.assertEqual([x for x in self.log if 'refused: refused' in x], [], self.log)
        self.assertEqual(len([x for x in self.log if 'refused: no reason given' in x]), 1, self.log)
        self.assertIn('could not be closed: no reason given', self.status_lines()[0])

    def test_someone_typing_in_a_given_up_tab_is_what_status_says(self):
        """Status said "could not be closed … gave up" for a tab someone typed in later: the newer reason wins."""
        self.drive(0, 180)
        self.assertIn('gave up', self.status_lines()[0])
        self.st['human_at'] = iso(self.t0 + 181 * 60)
        _wj(os.path.join(self.state, 'L1.json'), self.st)
        self.drive(182 * 60, 2)
        lines = self.status_lines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn('stays open: someone typed in it after it finished', lines[0])
        self.assertEqual(len(self.tab.closes), 3)

    def test_a_refusal_after_a_kept_reason_is_what_status_says(self):
        """The other order: a tab kept for a draft, then closed and refused, shows the refusal, not the old draft."""
        self.m['close_kept'] = 'draft in the prompt'
        self.drive(0, 11)
        self.assertEqual(len(self.tab.closes), 1)
        lines = self.status_lines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn(f'could not be closed: {ERR}', lines[0])

    def not_safe(self, landed):
        self.tab.screen = '⏺ summary\n  NOT safe to /clear — U3 waits on your key\n❯ \n'
        if landed:
            self.st['landed'] = {'into': 'main', 'sha': 'c3d4e5f6a7b8'}
        _wj(os.path.join(self.state, 'L1.json'), self.st)
        self.drive(0, 15)
        self.assertEqual(self.tab.closes, [])  # a "NOT safe to /clear" summary still keeps the tab (cycle 2)
        lines = self.status_lines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn('stays open: ', lines[0])
        self.assertIn('its summary says "NOT safe to /clear"', lines[0])
        return lines[0]

    def test_a_landed_lanes_not_safe_summary_is_not_called_needs_you(self):
        """s63: `supervisor status` read "needs you: its summary says …" for a landed lane."""
        self.assertNotIn('needs you', self.not_safe(landed=True))

    def test_a_lanes_not_safe_summary_still_needs_you_before_it_lands(self):
        self.assertIn('stays open: needs you: its summary says', self.not_safe(landed=False))


def tree(*workspaces):
    return {'windows': [{'workspaces': [
        {'id': f'UUID-WS{n}', 'ref': f'workspace:{n}',
         'panes': [{'id': f'UUID-P{n}{i}', 'ref': f'pane:{n}{i}', 'surfaces': [{'id': sid, 'ref': ref}]}
                   for i, (sid, ref) in enumerate(surfaces)]}
        for n, surfaces in workspaces]}]}


MGR = ('UUID-MGR', 'surface:1')
LANE = ('UUID-LANE', 'surface:9')


class SplitFallback(unittest.TestCase):
    """(b) CmuxBackend.close_tab for a split lane (a cmux_split.json record), cmux faked at `run`."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.object(core, 'STATE_DIR', self.tmp)
        p.start()
        self.addCleanup(p.stop)
        rec = {'start': 'UUID-MGR', 'pane': None, 'workspace': None, 'key': 'nightlane:eval',
               'ids': list(LANE), 'layout': 'own', 'moved': True}  # the record the refused lane had
        cmux_split.save({'panes': {}, 'lanes': {i: dict(rec) for i in LANE}})
        self.tree, self.calls = tree((1, [MGR]), (9, [LANE])), []
        self.b = CmuxBackend()
        self.b.run = self.cmux

    def cmux(self, *args, timeout=None):
        self.calls.append(list(args))
        if args[0] == 'close-surface':
            return subprocess.CompletedProcess(args, 1, '', ERR + '\n')
        if args[0] == 'tree':
            ok = self.tree is not None
            return subprocess.CompletedProcess(args, 0 if ok else 1, json.dumps(self.tree) if ok else '',
                                               '' if ok else 'Error: socket not found')
        return subprocess.CompletedProcess(args, 0, 'OK\n', '')

    def ws_closes(self):
        return [c[3] for c in self.calls if c[:3] == ['workspace', 'close', '--workspace']]

    def assert_kept(self, target='UUID-LANE'):
        self.assertFalse(self.b.close_tab(target, 'UUID-WS1'))
        self.assertEqual(self.ws_closes(), [], self.calls)
        self.assertIsNotNone(cmux_split.lane(target))  # still known: nothing was closed

    def test_a_split_lane_alone_in_its_workspace_closes_that_workspace(self):
        for target in LANE:
            with self.subTest(target=target):
                self.setUp()
                self.assertTrue(self.b.close_tab(target, 'UUID-WS1'))  # its saved workspace is the manager's
                self.assertEqual(len(self.ws_closes()), 1, self.calls)
                self.assertIn(self.ws_closes()[0], ('UUID-WS9', 'workspace:9'))
                self.assertIsNone(cmux_split.lane('UUID-LANE'))  # forgotten once closed
                self.assertIsNone(cmux_split.lane('surface:9'))
                self.assertIsNone(self.b.close_error)

    def test_never_when_its_workspace_holds_another_surface(self):
        self.tree = tree((1, [MGR]), (9, [LANE, ('UUID-OTHER', 'surface:12')]))
        self.assert_kept()

    def test_never_when_its_workspace_holds_the_manager(self):
        self.tree = tree((9, [LANE, MGR]))
        self.assert_kept()

    def test_never_when_its_workspace_holds_the_tab_it_started_from(self):
        d = cmux_split.load()
        for i in LANE:
            d['lanes'][i]['start'] = 'UUID-START'
        cmux_split.save(d)
        self.tree = tree((1, [MGR]), (9, [('UUID-START', 'surface:5'), LANE]))
        self.assert_kept()

    def start_elsewhere(self):
        """The lane started from another tab, so the manager is caught by no start-tab guard."""
        d = cmux_split.load()
        for i in LANE:
            d['lanes'][i]['start'] = 'UUID-START'
        cmux_split.save(d)

    def test_never_when_the_manager_shares_the_lanes_old_ref(self):
        """R1: cmux handed refs out again after a restart. The lane is now surface:12 and the manager, in the lane's
        workspace, got surface:9, the ref in the lane's record. Neither the ref nor a second surface may pass."""
        for target in LANE:
            with self.subTest(target=target):
                self.setUp()
                self.start_elsewhere()
                self.tree = tree((9, [('UUID-LANE', 'surface:12'), ('UUID-MGR', 'surface:9')]))
                self.assert_kept(target)

    def test_never_when_an_old_ref_names_a_manager_alone_in_its_workspace(self):
        """R1: the lane's old ref surface:9 now names the manager, alone in its own workspace: only the UUID in the
        record proves a surface is the lane's."""
        self.start_elsewhere()
        self.tree = tree((1, [('UUID-MGR', 'surface:9')]), (4, [('UUID-LANE', 'surface:12')]))
        self.assert_kept('surface:9')

    def test_never_when_the_record_has_no_uuid(self):
        """R1: a record that only knows a ref (the tree never showed the new split) proves nothing."""
        cmux_split.save({'panes': {}, 'lanes': {'surface:9': {'start': 'UUID-START', 'ids': ['surface:9'],
                                                              'layout': 'own', 'moved': True}}})
        self.tree = tree((1, [MGR]), (9, [LANE]))
        self.assert_kept('surface:9')

    def test_never_when_the_tree_cannot_be_read(self):
        self.tree = None
        self.assert_kept()

    def test_never_when_the_tree_does_not_show_the_lane(self):
        self.tree = tree((1, [MGR]), (9, [('UUID-OTHER', 'surface:12')]))
        self.assert_kept()

    def test_the_refusal_keeps_cmuxs_error_text(self):
        self.tree = tree((9, [LANE, MGR]))
        self.assertFalse(self.b.close_tab('UUID-LANE', 'UUID-WS1'))
        self.assertEqual(self.b.close_error, ERR)
        self.tree = tree((1, [MGR]), (9, [LANE]))
        self.assertTrue(self.b.close_tab('UUID-LANE', 'UUID-WS1'))
        self.assertIsNone(self.b.close_error)

    def test_a_lane_with_its_own_workspace_keeps_the_refusal_text_too(self):
        cmux_split.save({'panes': {}, 'lanes': {}})  # not a split lane: close-surface, then its workspace
        self.b.run = lambda *a, timeout=None: (self.calls.append(list(a)) or subprocess.CompletedProcess(
            a, 1, '', ERR + '\n' if a[0] == 'close-surface' else 'Error: workspace busy\n'))
        self.assertFalse(self.b.close_tab('UUID-LANE', 'UUID-WS9'))
        self.assertEqual(self.ws_closes(), ['UUID-WS9'])
        self.assertIn(self.b.close_error, (ERR, 'Error: workspace busy'))

    def own_workspace(self, *surfaces):
        """Not a split lane: `nightlane run` opened it in workspace 9, which now holds `surfaces`."""
        cmux_split.save({'panes': {}, 'lanes': {}})
        self.tree = tree((1, [MGR]), (9, list(surfaces)))

    def test_a_lane_with_its_own_workspace_never_closes_it_when_it_holds_another_tab(self):
        """SAFETY (review round 2): someone split another pane into the lane's own workspace and close-surface failed
        on something else: the saved workspace must not close with that tab in it."""
        self.own_workspace(LANE, ('UUID-OTHER', 'surface:12'))
        for target in LANE:
            with self.subTest(target=target):
                self.calls = []
                self.assertFalse(self.b.close_tab(target, 'UUID-WS9'))
                self.assertEqual(self.ws_closes(), [], self.calls)
                self.assertIn('holds another tab', self.b.close_error)

    def test_a_lane_alone_in_its_own_workspace_still_closes_it(self):
        self.own_workspace(LANE)
        self.assertTrue(self.b.close_tab('UUID-LANE', 'UUID-WS9'))
        self.assertEqual(self.ws_closes(), ['UUID-WS9'])
        self.assertIsNone(self.b.close_error)
        self.calls = []
        self.assertTrue(self.b.close_tab('surface:9', 'workspace:9'))  # the saved workspace by its ref
        self.assertEqual(self.ws_closes(), ['workspace:9'])


if __name__ == '__main__':
    unittest.main()
