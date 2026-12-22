"""21 Dec, move-one-agent: two ways a lane's own checks were undone while they ran.

1. Its cycle-6 tick check (Verify-all at load ~200) ran 82 min. The tab sat at an idle prompt and the lane's log was
   quiet, so at 21:08 (quiet 3048 s > SILENT) the supervisor typed `NIGHTLANE RESUME cycle 6` into it. The agent
   re-ran Verify-all beside the check; at 21:38 the check scheduled cycle 7 behind that reply, and a "142 min inside
   one reply" alert went to the manager. Now no resume is typed while nightlane's own check runs (`doing` says
   checking ticks / final check / review round), up to DOING_CAP; past it the stall rule applies as before.
2. `nightlane accept` ticked U3 at 19:42, mid-cycle. The cycle's end took U3 for a fresh tick (ticked now, not at the
   cycle's start), re-ran the judge at a394f12 and unticked it. Now a unit whose newest note is the owner's
   `ACCEPTED(owner) <sha>` at the sha its tick names is settled: the cycle end does not judge it again.

Fake terminal, injected clock, temp git repos; no real tab."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt, json, os, shutil, subprocess, sys, tempfile, unittest  # noqa: E401
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, ROOT)
from nightlane import backends, rules, supervisor as sup  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

T0 = 1_800_000_000.0
MIN = 60
PROMPT = '╭──────────────╮\n│ >            │\n╰──────────────╯\n  ? for shortcuts\n'


def iso(at):
    return dt.datetime.fromtimestamp(at).isoformat(timespec='seconds')


class NoResumeWhileChecking(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.state, True)
        sd = os.path.join(self.state, 'supervisor')
        for obj, name, val in ((sup.ap, 'STATE_DIR', self.state), (sup, 'SUP_DIR', sd),
                               (sup, 'LOG', os.path.join(sd, 'log')), (sup, 'MEM', os.path.join(sd, 'mem.json')),
                               (sup, 'QUEUE', os.path.join(sd, 'queue.json')), (sup, 'SILENT', 3000),
                               (sup, 'DOING_CAP', 10800)):
            p = mock.patch.object(obj, name, val)
            p.start()
            self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {'NIGHTLANE_LONG_TURN_MIN': ''})
        env.start()
        self.addCleanup(env.stop)
        self.fake = FakeBackend(ready={'LANE': 'idle'}, screens={'LANE': PROMPT}, agents={'LANE': 'agent'})
        backends.use(self.fake)
        self.addCleanup(backends.use, None)
        self.resumed = []
        for obj, name, kw in ((sup, 'run_resume', {'side_effect': lambda *a: self.resumed.append(a)}),
                              (sup.ap, 'notify', {})):
            p = mock.patch.object(obj, name, **kw)
            p.start()
            self.addCleanup(p.stop)
        self.m = {}

    def tick(self, quiet_min, doing=None):
        """One supervisor look at a running lane whose cycle ended `quiet_min` minutes ago (the agent's reply is over,
        the tab shows its idle prompt); `doing` = (short, minutes ago) of nightlane's own work, or None."""
        at = T0 + quiet_min * MIN
        st = {'status': 'running', 'goal': '/r/NIGHTLANE-a.md', 'cycle': 6, 'cycle_started': T0 - 60 * MIN,
              'heartbeat': int(T0), 'deadline': '2099-01-01T00:00:00', 'backend': 'cmux'}
        if doing:
            short, ago = doing
            st['doing'] = {'what': 'checking cycle 6 (all tests)', 'short': short, 'since': iso(at - ago * MIN)}
        with open(os.path.join(self.state, 'LANE.json'), 'w') as f:
            json.dump(st, f)
        with mock.patch.object(sup, 'last_activity', return_value=T0):
            sup.act('LANE', st, self.m, {}, at)
        return len(self.resumed)

    def test_a_quiet_lane_with_no_check_running_is_resumed_as_before(self):
        self.assertEqual(self.tick(51), 1)

    def test_no_resume_while_nightlane_checks_the_ticks(self):
        # the 21 Dec shape: the check began when the cycle ended, 51 min of quiet, idle prompt
        self.assertEqual(self.tick(51, ('checking ticks', 51)), 0)
        self.assertEqual(self.tick(82, ('checking ticks', 82)), 0)
        log = ''
        if os.path.exists(sup.LOG):
            with open(sup.LOG) as f:
                log = f.read()
        self.assertNotIn('RESUME', log)

    def test_no_resume_during_the_final_full_run_or_a_review_round(self):
        self.assertEqual(self.tick(60, ('final check', 60)), 0)
        self.assertEqual(self.tick(60, ('review round 2', 60)), 0)

    def test_a_check_past_the_cap_counts_as_dead_and_the_stall_rule_applies(self):
        self.assertEqual(self.tick(200, ('checking ticks', 181)), 1)

    def test_the_agent_working_label_does_not_hold_a_resume(self):
        self.assertEqual(self.tick(51, ('agent working', 51)), 1)


def git(repo, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.com', GIT_COMMITTER_NAME='t',
               GIT_COMMITTER_EMAIL='t@example.com')
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True,
                          env=env).stdout.strip()


class AcceptedMidCycle(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp(prefix='nl-accept-mid-')
        self.addCleanup(shutil.rmtree, self.repo, True)
        git(self.repo, 'init', '-q', '-b', 'nightlane/a')
        self.since = self.commit('base', 'start')
        self.u1 = self.commit('u1.py', 'U1 first')
        self.u2 = self.commit('u2.py', 'U2 second')
        self.u2b = self.commit('u2b.py', 'U2 second, again')
        self.goal = os.path.join(self.repo, 'G.md')
        self.judged = []
        p = mock.patch.object(rules, 'check_tick', side_effect=self.fake_check)
        p.start()
        self.addCleanup(p.stop)

    def commit(self, name, msg):
        with open(os.path.join(self.repo, name), 'w') as f:
            f.write(msg + '\n')
        git(self.repo, 'add', name)
        git(self.repo, 'commit', '-q', '-m', msg)
        return git(self.repo, 'rev-parse', '--short=7', 'HEAD')

    def fake_check(self, repo, goal, u, *a, **k):
        self.judged.append(rules._key(u))
        return [(False, 'judge', 'edits what judges the tick')]

    def end_of_cycle(self, u2_body, u2_sha=None):
        with open(self.goal, 'w') as f:
            f.write(f'# g\n\n## Units\n\n- [x] U1 First. done: {self.u1}\n'
                    f'- [x] U2 Second. done: {u2_sha or self.u2}\n{u2_body}- [ ] U3 Third.\n')
        return rules.check_cycle(self.goal, self.repo, {'U1'}, since=self.since)

    def rejected(self, sha):
        return f'  - REJECTED(nightlane): judge: edits what judges the tick (at {sha}) — 2026-12-21\n'

    def accepted(self, sha):
        return f'  - ACCEPTED(owner) {sha}: checked by the owner; the rejections above are settled — 2026-12-21\n'

    def test_a_unit_accepted_during_the_cycle_is_not_judged_again(self):
        # 21 Dec shape: REJECTED, the owner's ACCEPTED at the same sha, and the lane's stale BLOCKED(manager) ask
        body = (self.rejected(self.u2) + self.accepted(self.u2)
                + '  - BLOCKED(manager): the judge rejects it; see the progress file — since 2026-12-21\n')
        self.assertEqual(self.end_of_cycle(body), [])
        self.assertEqual(self.judged, [])

    def test_a_full_sha_tick_matches_a_short_accepted_sha(self):
        full = git(self.repo, 'rev-parse', self.u2)
        self.assertEqual(self.end_of_cycle(self.rejected(self.u2) + self.accepted(self.u2), u2_sha=full), [])

    def test_a_tick_at_another_commit_than_the_accepted_one_is_judged(self):
        self.end_of_cycle(self.rejected(self.u2) + self.accepted(self.u2), u2_sha=self.u2b)
        self.assertEqual(self.judged, ['U2'])

    def test_a_rejection_after_the_accept_makes_the_next_tick_fresh(self):
        self.end_of_cycle(self.rejected(self.u2) + self.accepted(self.u2) + self.rejected(self.u2b), u2_sha=self.u2b)
        self.assertEqual(self.judged, ['U2'])

    def test_a_plain_fresh_tick_is_judged(self):
        rows = self.end_of_cycle('')
        self.assertEqual(self.judged, ['U2'])
        self.assertEqual([r['unit'] for r in rows if not r['ok']], ['U2'])

    def test_an_accepted_sha_in_code_does_not_count(self):
        self.end_of_cycle(self.rejected(self.u2) + f'  - note: `ACCEPTED(owner) {self.u2}` is how accept writes it\n')
        self.assertEqual(self.judged, ['U2'])


if __name__ == '__main__':
    unittest.main()
