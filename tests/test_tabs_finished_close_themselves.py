"""A finished lane's tab closes itself.

The evidence, 2 Dec: 7 of the owner's 9 panes were finished lanes, open for hours, and the supervisor log had no
CLOSE line at all — its memory said `closed` for five of them. One screen read that failed (None) was taken as "the
tab is already gone" and the lane was never looked at again. Now a failed read counts as gone only when the backend
says the tab is not there, and a tick closes a finished tab when its hand-off is written, no question is open, its
screen sat unchanged at an idle prompt for 10 min, nightlane opened it (`launcher: run`), nobody typed in it, and the
config switch is on. One log line per close (and one per reason a tab stays open). Fake clock; fake backend."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, unittest  # noqa: E402
from unittest import mock  # noqa: E402

import test_handoff_only_new_ends as h1  # noqa: E402  module import: its test classes must not run twice
from nightlane import supervisor  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

T0 = h1.T0
SAFE = 'Summary: all units done.\nSafe to /clear\n\n> \n'
GRACE = supervisor.CLOSE_GRACE


class Base(h1.Base):
    def setUp(self):
        super().setUp()
        self.b = FakeBackend(screens={'A': SAFE}, ready={'A': 'idle'}, tabs={'A', 'MGR'})
        self.b.has_draft = lambda s: False
        p = mock.patch.object(supervisor, 'bk', return_value=self.b)
        p.start(); self.addCleanup(p.stop)

    def tab_lane(self, s='A', **kv):
        kw = dict(backend='cmux', launcher='run', summary_at=T0 + 20, workspace='WS1')
        kw.update(kv)
        return self.lane(s, T0, **kw)

    def needs_you_lane(self, s='A', **kv):
        """A tab lane that ended needing the owner and whose goal still waits on it: U2's BLOCKED(owner) question
        (a "needs you" end over a goal that no longer waits was settled another way and keeps no tab)."""
        st = self.tab_lane(s, finished_reason='needs you: U2: which port?', **kv)
        with open(st['goal'], 'w') as f:
            f.write('# g\n\n## Units\n\n- [x] U1 a\n- [ ] U2 b\n  - BLOCKED(owner): which port? — since 2027-01-15\n')
        return st

    def mem(self, st, **kv):
        return dict({'handoff': st['finished_at']}, **kv)

    def run_close(self, st, m, start=T0 + 600):
        """Two looks: the first stamps the screen, the second (after the grace) decides."""
        q = {'manager_surface': 'MGR'}
        first = supervisor.close_finished('A', st, m, q, start)
        return first or supervisor.close_finished('A', st, m, q, start + GRACE)

    def closes(self):
        return [c for c in self.b.calls if c[0] == 'close_tab']


class Closes(Base):
    def test_a_finished_tab_with_its_hand_off_out_and_nothing_open_closes_after_ten_quiet_minutes(self):
        st = self.tab_lane()
        m = self.mem(st)
        self.assertTrue(self.run_close(st, m))
        self.assertEqual(self.closes(), [('close_tab', 'A', 'WS1')])
        self.assertEqual(m['closed'], st['finished_at'])
        self.assertEqual(self.log().count('CLOSE finished tab A (NIGHTLANE-A.md): done'), 1, self.log())
        with open(os.path.join(self.state, 'A.screen.txt')) as f:
            self.assertIn('Safe to /clear', f.read())  # what the tab said is kept

    def test_not_before_ten_minutes(self):
        st = self.tab_lane()
        m = self.mem(st)
        q = {'manager_surface': 'MGR'}
        supervisor.close_finished('A', st, m, q, T0 + 600)
        self.assertFalse(supervisor.close_finished('A', st, m, q, T0 + 600 + GRACE - 1))
        self.assertEqual(self.closes(), [])

    def test_a_screen_that_changed_restarts_the_ten_minutes(self):
        st = self.tab_lane()
        m = self.mem(st)
        q = {'manager_surface': 'MGR'}
        supervisor.close_finished('A', st, m, q, T0 + 600)
        self.b.screens['A'] = SAFE + 'x'
        self.assertFalse(supervisor.close_finished('A', st, m, q, T0 + 600 + GRACE))
        self.assertEqual(self.closes(), [])

    def test_a_busy_agent_is_not_closed(self):
        st = self.tab_lane()
        self.b.ready['A'] = 'busy'
        self.assertFalse(self.run_close(st, self.mem(st)))
        self.assertEqual(self.closes(), [])


class StaysOpen(Base):
    def kept(self, st, m, why):
        self.assertFalse(self.run_close(st, m))
        self.assertEqual(self.closes(), [])
        self.assertIn(why, self.log())

    def test_hand_off_not_written(self):
        st = self.tab_lane()
        self.kept(st, {}, 'stays open: hand-off not written yet')

    def test_an_open_structured_question(self):
        st = self.tab_lane(questions=[{'id': 'q1', 'question': 'Which port?', 'since': h1.iso(T0)}])
        self.kept(st, self.mem(st), 'stays open: open question: Which port?')

    def test_an_answered_structured_question_does_not_hold_it(self):
        st = self.tab_lane(questions=[{'id': 'q1', 'question': 'Which port?', 'answered': '8080'}])
        self.assertTrue(self.run_close(st, self.mem(st)))

    def test_owner_questions_in_state(self):
        st = self.tab_lane(owner_questions=['Keep the old flag?'])
        self.kept(st, self.mem(st), 'open question: Keep the old flag?')

    def test_a_blocked_owner_unit_in_the_goal(self):
        st = self.tab_lane()
        with open(st['goal'], 'w') as f:
            f.write('# g\n\n## Units\n\n- [x] U1 a\n- [ ] U2 b\n  - BLOCKED(owner): which API key? — since 2026-12-02\n')
        self.kept(st, self.mem(st), 'open question: which API key?')

    def test_an_ask_in_the_last_progress_block(self):
        st = self.tab_lane()
        with open(st['goal'][:-3] + '-PROGRESS.md', 'w') as f:
            f.write('# p\n\n## 2026-12-02 cycle 3 — U1 done\n- What: x\n- **Ask:** ship it today? (recommended: yes)\n')
        self.kept(st, self.mem(st), 'open question: ship it today?')

    def test_a_tab_nightlane_did_not_open(self):
        st = self.tab_lane(launcher=None)
        self.kept(st, self.mem(st), 'stays open: not a tab nightlane opened')

    def test_the_owner_typed_in_it(self):
        st = self.tab_lane(human_at=T0 + 100)
        self.assertFalse(self.run_close(st, self.mem(st)))
        self.assertEqual(self.closes(), [])

    def test_the_manager_tab(self):
        st = self.tab_lane()
        q = {'manager_surface': 'A'}
        m = self.mem(st)
        supervisor.close_finished('A', st, m, q, T0 + 600)
        self.assertFalse(supervisor.close_finished('A', st, m, q, T0 + 600 + GRACE))
        self.assertEqual(self.closes(), [])

    def test_a_not_safe_summary(self):
        st = self.tab_lane()
        self.b.screens['A'] = 'Summary\nNOT safe to /clear: U3 needs you\n> \n'
        self.kept(st, self.mem(st), 'its summary says "NOT safe to /clear"')

    def test_the_config_switch(self):
        st = self.tab_lane()
        with mock.patch.dict(os.environ, NIGHTLANE_CLOSE_FINISHED_TABS='off'):
            self.kept(st, self.mem(st), 'stays open: close_finished_tabs is off')

    def test_the_config_file_switch(self):
        cfg = os.path.join(self.tmp, 'config.toml')
        with open(cfg, 'w') as f:
            f.write('close_finished_tabs = false\n')
        st = self.tab_lane()
        with mock.patch.dict(os.environ, NIGHTLANE_CONFIG=cfg):
            self.kept(st, self.mem(st), 'close_finished_tabs is off')

    def test_one_log_line_per_reason_not_per_tick(self):
        st = self.tab_lane()
        q = {'manager_surface': 'MGR'}
        m = {}
        for k in range(5):
            supervisor.close_finished('A', st, m, q, T0 + 600 + 60 * k)
        self.assertEqual(self.log().count('stays open: hand-off not written yet'), 1, self.log())


class UnreadableIsNotGone(Base):
    def test_2_dec_one_failed_read_no_longer_marks_a_live_tab_closed(self):
        st = self.tab_lane()
        m = self.mem(st)
        self.b.screens['A'] = None  # read-screen failed this tick, the tab is still listed
        self.assertFalse(supervisor.close_finished('A', st, m, {'manager_surface': 'MGR'}, T0 + 600))
        self.assertNotIn('closed', m)
        self.b.screens['A'] = SAFE  # it reads again: the normal close follows
        self.assertTrue(self.run_close(st, m, start=T0 + 660))

    def test_a_tab_the_backend_no_longer_lists_is_gone(self):
        st = self.tab_lane()
        m = self.mem(st)
        self.b.screens['A'] = None
        self.b.tabs = {'MGR'}
        supervisor.close_finished('A', st, m, {'manager_surface': 'MGR'}, T0 + 600)
        self.assertEqual(m['closed'], st['finished_at'])
        self.assertIn('finished tab A (NIGHTLANE-A.md) is already gone', self.log())
        self.assertEqual(self.closes(), [])

    def test_unknown_tab_list_waits(self):
        st = self.tab_lane()
        m = self.mem(st)
        self.b.screens['A'] = None
        self.b.tabs = None
        supervisor.close_finished('A', st, m, {'manager_surface': 'MGR'}, T0 + 600)
        self.assertNotIn('closed', m)


class Live(Base):
    def test_the_daemon_does_not_stay_up_for_a_tab_it_will_never_close(self):
        self.tab_lane(launcher=None)
        with open(supervisor.MEM, 'w') as f:
            json.dump({'A': {'handoff': h1.iso(T0), 'handled': h1.iso(T0)}}, f)
        self.assertFalse(supervisor.live(at=T0 + 600))
        self.tab_lane()
        self.assertTrue(supervisor.live(at=T0 + 600))


class Tick(Base):
    """Through the real tick: the close happens, then the layout re-tiles at once."""
    def test_a_tick_closes_it_and_re_tiles(self):
        st = self.tab_lane()
        with open(os.path.join(self.state, 'supervisor', 'mem.json'), 'w') as f:
            json.dump({'A': {'handoff': st['finished_at'], 'handled': st['finished_at'], 'end_seen': st['finished_at'],
                             'alerts': [f"end:NIGHTLANE-A.md:{st['finished_at']}"]},
                       '~tiles': {'sig': 'old'}}, f)
        tiles = []
        with mock.patch.object(supervisor, 'handle'), mock.patch.object(supervisor, 'refresh_sidebar'), \
                mock.patch.object(supervisor, 'tend_lane_tabs', side_effect=lambda lanes, mem: tiles.append(
                    dict(mem.get('~tiles') or {})) or []), \
                mock.patch.object(supervisor, 'tend_home'), mock.patch.object(supervisor, 'tidy_manager'), \
                mock.patch.object(supervisor, 'morning_report'), mock.patch.object(supervisor, 'watch_backends',
                                                                                return_value=set()), \
                mock.patch.object(supervisor, 'auto_recover', return_value=set()):
            supervisor.tick(at=T0 + 600)
            self.assertEqual(self.closes(), [])
            n = len(tiles)
            supervisor.tick(at=T0 + 600 + GRACE)
        self.assertEqual(self.closes(), [('close_tab', 'A', 'WS1')])
        self.assertEqual(len(tiles), n + 2, tiles)  # the usual one, then one right after the close
        self.assertNotIn('sig', tiles[-1])  # the old layout signature is dropped so heal looks again


if __name__ == '__main__':
    unittest.main()
