"""An idle manager whose nudges change nothing rests until something real changes, whatever its reply says.

The evidence, 13 Dec: one manager answered every idle nudge with "NOT safe to /clear — nothing is executable by me;
next unblocks when the owner does s49" and a plan commit. Its reply never held the phrase "nothing can start", so it
was nudged at 42, 57, 87, 147, 267 and 387 min: six wasted turns. The rest keyed on the words; wording always varies.

Now the supervisor judges a nudge by what followed it: a lane of the manager's repo started, worked or ended, a commit
landed outside `.claude/` and `docs/private/` (plan-only commits do not count), or the owner decided a suggestion for
that project. Two nudges in a row with nothing following rest the manager until one of those happens or MGR_REST
passes. The "nothing can start" phrase still rests it after one nudge. Fake clock, fake tabs, a temp git repo; no
wall clock, no real tab, no real agent."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, unittest
from unittest import mock

import test_handoff_only_new_ends as h1  # noqa: E402  module import: its test classes must not run twice
import test_supervisor_busy_means_working as bm  # noqa: E402  same: its Base only, its classes run in their own file
from nightlane import ask, supervisor  # noqa: E402

T0 = h1.T0
NUDGE = bm.NUDGE
REST = 4 * 3600
FINISHED = bm.FINISHED
WORDINGS = ('⏺ NOT safe to /clear — nothing is executable by me; next unblocks when the owner does s49.\n\n❯ ',
            '⏺ No code is left in the plan or the backlog; the rest waits on the owner.\n\n❯ ',
            '⏺ All open items wait on owner decisions (pricing, demo date). Plan updated.\n\n❯ ')


class Base(bm.Base):
    """A manager of a real git repo. Its answer to each nudge: a reply (WORDINGS[0] unless set) and a plan-only
    commit, the way the 13 Dec manager answered."""

    def setUp(self):
        super().setUp()
        self.repo = os.path.join(self.tmp, 'proj')
        os.makedirs(os.path.join(self.repo, '.claude', 'plans', 'active'))
        g = lambda *a: h1.git(self.repo, *a)
        g('init', '-q', '-b', 'main'); g('config', 'user.email', 't@t'); g('config', 'user.name', 't')
        self.write('app.py', 'x = 1\n')
        self.write('.claude/plans/active/PLAN.md', '# plan\n')
        g('add', '-A'); g('commit', '-q', '-m', 'base')
        self.q = {'managers': {self.repo: {'surface': 'MGR'}}}
        # every lane here is the repo's own; route's git calls per lane per tick would make each test take seconds
        p = mock.patch.object(supervisor, 'route', lambda q, st: {'surface': 'MGR'})
        p.start(); self.addCleanup(p.stop)
        self.reply = WORDINGS[0]
        self.answer = lambda n: self.commit({'.claude/plans/active/PLAN.md': f'# plan\n\nnudge {n}: waits on owner\n'},
                                            'plan: waits on owner')

        def wake(mgr, text, q):
            self.wakes.append(text)
            self.at.append(self.now)
            self.answer(len(self.at))
            self.tabs.screens['MGR'] = self.reply  # it answered and idled
            return True
        supervisor.wake_manager.side_effect = wake

    def write(self, rel, text):
        p = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'w') as f:
            f.write(text)

    def commit(self, files, msg):
        for rel, text in files.items():
            self.write(rel, text)
        h1.git(self.repo, 'add', '-A')
        h1.git(self.repo, 'commit', '-q', '-m', msg)

    def rel(self):
        return [a - T0 for a in self.at]


class FruitlessNudgesRest(Base):
    """(a) two nudges in a row with nothing following either: no third while nothing changes."""

    def test_two_fruitless_nudges_then_no_third_while_nothing_changes_13_dec(self):
        self.run_for(T0, 3 * 60, FINISHED)  # the old backoff nudged at 15, 30, 60 and 120 min
        self.assertEqual(self.rel(), [NUDGE, 2 * NUDGE], self.rel())

    def test_plan_only_commits_after_each_nudge_count_as_nothing(self):
        self.answer = lambda n: self.commit({'.claude/plans/active/PLAN.md': f'# plan {n}\n',
                                             f'docs/private/notes-{n}.md': 'waits\n'}, 'plan: notes')
        self.run_for(T0, 3 * 60, FINISHED)
        self.assertEqual(len(self.at), 2, self.rel())

    def test_a_manager_without_a_git_repo_keeps_the_old_backoff(self):
        self.q = {'manager_surface': 'MGR'}  # nothing tells a code commit from a plan edit: never rested on a guess
        self.run_for(T0, 3 * 60, FINISHED)
        self.assertEqual(self.rel(), [NUDGE, 2 * NUDGE, 4 * NUDGE, 8 * NUDGE], self.rel())

    def test_the_phrase_still_rests_after_one_nudge(self):
        self.reply = bm.SAID_NOTHING
        self.run_for(T0, 3 * 60, FINISHED)
        self.assertEqual(self.rel(), [NUDGE], self.rel())


class OtherWordings(Base):
    """(c) a reply worded differently from "nothing can start", followed by no change, rests after the second."""

    def test_each_wording_rests_after_the_second_fruitless_nudge(self):
        for reply in WORDINGS:
            self.mem, self.at[:] = {}, []
            self.reply = reply
            self.run_for(T0, 3 * 60, FINISHED)
            self.assertEqual(self.rel(), [NUDGE, 2 * NUDGE], reply)


class RestLifts(Base):
    """(b) the rest lifts when a lane of the repo works or ends, a code commit lands, the owner decides a suggestion
    for the project, or MGR_REST passes."""

    def rested(self, lanes=FINISHED):
        self.run_for(T0, 90, lanes)  # nudged at 15 and 30 min; resting from the 60-min step on
        self.assertEqual(self.rel(), [NUDGE, 2 * NUDGE], self.rel())
        return T0 + 90 * 60

    def test_mgr_rest_lifts_it(self):
        self.run_for(T0, 6 * 60, FINISHED)
        self.assertEqual(len(self.at), 3, self.rel())
        self.assertGreaterEqual(self.at[2] - self.at[1], REST)

    def test_a_code_commit_lifts_it(self):
        t = self.rested()
        self.commit({'app.py': 'x = 2\n'}, 'feat: x')
        self.run_for(t, 20, FINISHED)
        self.assertEqual(len(self.at), 3, self.rel())
        self.assertLessEqual(self.at[2] - t, NUDGE + 60)

    def test_a_commit_touching_plan_and_code_lifts_it(self):
        t = self.rested()
        self.commit({'.claude/plans/active/PLAN.md': '# plan\n\nU3 done\n', 'app.py': 'x = 4\n'}, 'feat: U3')
        self.run_for(t, 20, FINISHED)
        self.assertEqual(len(self.at), 3, self.rel())

    def test_a_plan_commit_does_not_lift_it(self):
        t = self.rested()
        self.commit({'.claude/plans/active/PLAN.md': '# plan\n\nmore notes\n'}, 'plan: notes')
        self.run_for(t, 60, FINISHED)
        self.assertEqual(len(self.at), 2, self.rel())

    def test_a_lane_that_works_lifts_it(self):
        t = self.rested()
        self.tabs.ready['A'], self.tabs.turns['A'] = 'busy', 'busy'
        self.run_for(t, 5, self.running())
        self.tabs.ready['A'], self.tabs.turns['A'] = 'idle', False
        self.run_for(t + 300, 20, FINISHED)
        self.assertEqual(len(self.at), 3, self.rel())
        self.assertLessEqual(self.at[2] - (t + 300), NUDGE + 60)

    def test_a_lane_that_ends_lifts_it(self):
        t = self.rested(self.running())  # a quiet "running" lane does not count busy
        ended = [('A', dict(bm.RUNNING_GOAL, status='finished', finished_at=h1.iso(t)))]
        self.run_for(t, 20, ended)
        self.assertEqual(len(self.at), 3, self.rel())
        self.assertLessEqual(self.at[2] - t, NUDGE + 60)

    def _decided(self, project, at):
        ask._ssave({'next': 2, 'items': [{'id': 's1', 'text': 'build the pricing page', 'cmd': None,
                                          'project': project, 'status': 'approved', 'since': h1.iso(T0 - 3600),
                                          'decided': h1.iso(at)}]})

    def test_an_owner_decision_for_the_project_lifts_it(self):
        t = self.rested()
        self._decided(self.repo, t)
        self.run_for(t, 20, FINISHED)
        self.assertEqual(len(self.at), 3, self.rel())
        self.assertLessEqual(self.at[2] - t, NUDGE + 60)

    def test_an_owner_decision_for_another_project_does_not(self):
        t = self.rested()
        self._decided(os.path.join(self.tmp, 'other'), t)
        self.run_for(t, 60, FINISHED)
        self.assertEqual(len(self.at), 2, self.rel())

    def test_an_owner_decision_before_the_rest_does_not(self):
        self._decided(self.repo, T0 - 60)
        t = self.rested()
        self.run_for(t, 60, FINISHED)
        self.assertEqual(len(self.at), 2, self.rel())


class FruitfulNudge(Base):
    """(d) a nudge that led to something resets the count."""

    def test_a_nudge_that_led_to_a_lane_start_resets_the_count(self):
        self.run_for(T0, 35, FINISHED)  # nudged at 15 and 30 min; the second one led to a lane start
        self.assertEqual(self.rel(), [NUDGE, 2 * NUDGE], self.rel())
        self.mem['A'] = {'pending': {'goal': 'g'}}
        self.run_for(T0 + 35 * 60, 5, FINISHED)
        self.mem.pop('A')
        t = T0 + 40 * 60
        self.run_for(t, 3 * 60, FINISHED)  # a fresh spell: two more fruitless nudges, then rest
        self.assertEqual([a - t for a in self.at[2:]], [NUDGE, 2 * NUDGE], self.rel())

    def test_a_nudge_followed_by_a_code_commit_is_not_fruitless(self):
        def answer(n):
            if n == 2:
                self.commit({'app.py': 'x = 3\n'}, 'feat: the default behind an off switch')
            else:
                self.commit({'.claude/plans/active/PLAN.md': f'# plan {n}\n'}, 'plan: notes')
        self.answer = answer
        self.run_for(T0, 3 * 60, FINISHED)  # 15 (fruitless), 30 (led to code), 60 and 120: two fruitless in a row
        self.assertEqual(self.rel(), [NUDGE, 2 * NUDGE, 4 * NUDGE, 8 * NUDGE], self.rel())



class RefusedWakeJudgedOnce(Base):
    """R3: a nudge is judged once. When the next wake is refused (the owner's unsent text in the prompt, a busy tab)
    the same nudge is read again next tick, but must not count as a second fruitless nudge: one fruitless nudge and an
    owner draft rested a manager up to 4 h."""

    def refuse_between(self, lo, hi):
        accept = supervisor.wake_manager.side_effect

        def wake(mgr, text, q):
            if T0 + lo * 60 <= self.now < T0 + hi * 60:
                self.refused.append(self.now)
                return False  # the draft is never typed over
            return accept(mgr, text, q)
        self.refused = []
        supervisor.wake_manager.side_effect = wake

    def test_a_draft_over_the_second_nudge_does_not_rest_after_one_fruitless_nudge(self):
        self.refuse_between(2 * NUDGE // 60, 40)  # the owner types in the manager tab from 30 to 40 min
        self.run_for(T0, 60, FINISHED)
        self.assertGreater(len(self.refused), 1, self.refused)
        self.assertEqual(self.rel(), [NUDGE, 40 * 60], self.rel())  # the second nudge goes out once the draft is gone
        self.assertNotEqual(self.mem['~nudge']['MGR'].get('rest'), 'fruitless')

    def test_two_fruitless_nudges_still_rest_with_a_draft_in_between(self):
        self.refuse_between(2 * NUDGE // 60, 40)
        self.run_for(T0, 3 * 60, FINISHED)
        self.assertEqual(self.rel(), [NUDGE, 40 * 60], self.rel())  # 15, 40, then resting: no third
        self.assertEqual(self.mem['~nudge']['MGR'].get('rest'), 'fruitless')

    def test_a_lift_survives_a_refused_wake(self):
        self.run_for(T0, 90, FINISHED)  # nudged at 15 and 30 min; resting
        self.assertEqual(len(self.at), 2, self.rel())
        t = T0 + 90 * 60
        self.commit({'app.py': 'x = 6\n'}, 'feat: x')
        self.refuse_between(90, 90 + NUDGE // 60 + 10)  # the lifted nudge meets a draft for 10 min
        self.run_for(t, 40, FINISHED)
        self.assertTrue(self.refused)
        self.assertEqual(len(self.at), 3, self.rel())
        self.assertLessEqual(self.at[2] - t, NUDGE + 11 * 60)


class StatusSaysWhyItRests(Base):
    """U3: `nightlane supervisor status` says why a manager rests and what lifts it."""

    def hm(self, x):
        return supervisor.dt.datetime.fromtimestamp(x).strftime('%H:%M')

    def lines(self):
        return supervisor.nudge_lines(self.mem, self.now)

    def test_a_fruitless_rest_names_its_cause_what_lifts_it_and_when(self):
        self.run_for(T0, 90, FINISHED)
        self.assertEqual(len(self.at), 2, self.rel())
        line = self.lines()[0]
        self.assertIn(f'resting: 2 nudges changed nothing; lifts on a lane, a code commit, an owner decision or at '
                      f'{self.hm(self.at[1] + REST)}', line)
        self.assertNotIn('nothing can start', line)

    def test_a_phrase_rest_still_names_the_phrase(self):
        self.reply = bm.SAID_NOTHING
        self.run_for(T0, 40, FINISHED)
        line = self.lines()[0]
        self.assertIn('resting: said "nothing can start"', line)
        self.assertNotIn('changed nothing', line)

    def test_no_rest_line_before_the_second_fruitless_nudge_is_judged(self):
        self.run_for(T0, 20, FINISHED)  # one nudge out, not judged yet
        self.assertNotIn('resting', self.lines()[0])

    def test_a_lifted_rest_is_no_longer_shown(self):
        self.run_for(T0, 90, FINISHED)
        self.commit({'app.py': 'x = 5\n'}, 'feat: x')
        self.run_for(T0 + 90 * 60, 20, FINISHED)  # the commit lifted it: nudged a third time
        self.assertEqual(len(self.at), 3, self.rel())
        self.assertNotIn('resting', self.lines()[0])


if __name__ == '__main__':
    unittest.main()


class OneGitCallPerCheck(Base):
    """U5 review: U2 allows one git call per check. The tick that judges the second fruitless nudge asked
    `git log <head>..HEAD` twice: once to judge the nudge, once more to look for a lift."""

    def test_the_tick_that_rests_the_manager_asks_git_once(self):
        calls = []
        real = supervisor.code_commit_since

        def spy(repo, sha):
            calls.append(self.now)
            return real(repo, sha)
        with mock.patch.object(supervisor, 'code_commit_since', spy):
            self.run_for(T0, 3 * 60, FINISHED)
        self.assertEqual(self.mem['~nudge']['MGR'].get('rest'), 'fruitless')
        per_tick = {t: calls.count(t) for t in calls}
        self.assertLessEqual(max(per_tick.values()), 1, per_tick)
