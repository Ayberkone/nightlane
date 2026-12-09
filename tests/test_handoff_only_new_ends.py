"""Only new lane ends are handed off. 30 Nov 18:26: a supervisor on new code wrote hand-off blocks for 8
lanes that had ended 15:23–17:50 (5 already merged, worktrees removed) and woke the manager 8 times.

An end is new when it is newer than the supervisor's last tick before this one and at most FRESH (2 h) old; older
unhandled ends, and lanes whose branch is merged into its base or whose worktree is gone, are marked handled
quietly. Fake clock passed in; no wall clock."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt
import json, os, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import core, supervisor  # noqa: E402

T0 = 1_800_000_000  # fixed fake clock
MARK = '<!-- nightlane:handoff '


def iso(at):
    return dt.datetime.fromtimestamp(at).isoformat(timespec='seconds')


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True).stdout.strip()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state'); os.makedirs(self.state)
        sup = os.path.join(self.state, 'supervisor'); os.makedirs(sup)
        envp = mock.patch.dict(os.environ, HOME=self.tmp, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_SUP_NO_DAEMON='1',
                               NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_LANG='en', NIGHTLANE_NO_NOTIFY='1')
        envp.start(); self.addCleanup(envp.stop)
        for p in (mock.patch.object(core, 'STATE_DIR', self.state), mock.patch.object(supervisor, 'SUP_DIR', sup),
                  mock.patch.object(supervisor, 'QUEUE', os.path.join(sup, 'queue.json')),
                  mock.patch.object(supervisor, 'MEM', os.path.join(sup, 'mem.json')),
                  mock.patch.object(supervisor, 'PID', os.path.join(sup, 'pid')),
                  mock.patch.object(supervisor, 'HEARTBEAT', os.path.join(sup, 'heartbeat.json')),
                  mock.patch.object(supervisor, 'LOG', os.path.join(sup, 'log')),
                  mock.patch.object(supervisor, 'SETTLE', 240), mock.patch.object(supervisor, 'INTERVAL', 60),
                  mock.patch.object(supervisor, 'MGR_NUDGE', 10**9),  # the idle-manager nudge has its own test
                  mock.patch.object(core, 'notify', lambda *a, **k: None)):
            p.start(); self.addCleanup(p.stop)
        with open(supervisor.QUEUE, 'w') as f:
            json.dump({'manager_surface': 'MGR'}, f)
        self.wakes = []
        p = mock.patch.object(supervisor, 'wake_manager', side_effect=lambda mgr, text, q: self.wakes.append(text) or True)
        p.start(); self.addCleanup(p.stop)

    def lane(self, s, finished_at, **kv):
        goal = os.path.join(self.tmp, f'NIGHTLANE-{s}.md')
        with open(goal, 'w') as f:
            f.write('# g\n\n## Units\n\n- [x] U1 a\n')
        st = {'status': 'finished', 'goal': goal, 'deadline': iso(finished_at + 3600), 'finished_at': iso(finished_at),
              'finished_reason': 'model reported DONE', 'cycle': 3, 'backend': 'headless', **kv}
        with open(os.path.join(self.state, f'{s}.json'), 'w') as f:
            json.dump(st, f)
        return st

    def blocks(self):
        p = os.path.join(self.state, 'handoff.md')
        if not os.path.exists(p):
            return 0
        with open(p) as f:
            return f.read().count(MARK)

    def log(self):
        try:
            with open(supervisor.LOG) as f:
                return f.read()
        except OSError:
            return ''

    def repo(self, name, merged):
        """A lane worktree on branch nightlane/<name> with one commit; merged into batch when `merged`."""
        r = os.path.join(self.tmp, name); os.makedirs(r)
        git(r, 'init', '-q', '-b', 'batch'); git(r, 'config', 'user.email', 't@t'); git(r, 'config', 'user.name', 't')
        git(r, 'commit', '-q', '--allow-empty', '-m', 'base')
        start = git(r, 'rev-parse', 'HEAD')
        git(r, 'checkout', '-q', '-b', f'nightlane/{name}')
        git(r, 'commit', '-q', '--allow-empty', '-m', 'feat: U1 a')
        if merged:
            git(r, 'checkout', '-q', 'batch'); git(r, 'merge', '-q', '--no-ff', '-m', 'merge', f'nightlane/{name}')
            git(r, 'checkout', '-q', f'nightlane/{name}')
        return {'repo': r, 'worktree': r, 'branch': f'nightlane/{name}', 'base': 'batch', 'start_sha': start}


class OldEnds(Base):
    def test_first_start_with_8_old_finished_lanes_hands_off_nothing_and_wakes_nobody(self):
        """No supervisor memory at all: only the 2 h limit applies."""
        for i in range(8):
            self.lane(f'L{i}', T0 - 5 * 3600 + i * 1200)  # 5 h … 2 h 40 min old
        supervisor.tick(at=T0)
        supervisor.tick(at=T0 + 60)
        self.assertEqual(self.blocks(), 0)
        self.assertEqual(self.wakes, [])
        self.assertEqual(self.log().count('skipped 8 old hand-offs'), 1, self.log())
        self.assertNotIn('skipped 0', self.log())

    def test_30_nov_a_restart_on_new_code_replays_none_of_8_ends_from_15_23_to_17_50(self):
        """The evidence: restart at 18:26, the previous supervisor ticked at 18:25; ends 36 min to 3 h old."""
        with open(supervisor.MEM, 'w') as f:
            json.dump({'~tick': {'at': T0 - 60, 'woke': 0}}, f)
        for i, ago in enumerate((183, 170, 150, 121, 95, 80, 61, 36)):
            self.lane(f'L{i}', T0 - ago * 60)
        for k in range(26):  # 18:26 → 18:52, one tick a minute
            supervisor.tick(at=T0 + 60 * k)
        self.assertEqual(self.blocks(), 0)
        self.assertEqual(self.wakes, [])
        self.assertEqual(self.log().count('skipped 8 old hand-offs'), 1, self.log())

    def test_an_end_before_the_last_tick_is_old_even_when_recent(self):
        """The supervisor that ran before this start already saw it (or its own finish wrote the block)."""
        with open(supervisor.MEM, 'w') as f:
            json.dump({'~tick': {'at': T0 - 60, 'woke': 0}}, f)
        self.lane('OLD', T0 - 1800)
        self.lane('NEW', T0 - 30)
        supervisor.tick(at=T0)
        supervisor.tick(at=T0 + 300)
        self.assertEqual(self.blocks(), 1)
        self.assertEqual(len(self.wakes), 1)
        self.assertIn('NIGHTLANE-NEW.md', self.wakes[0])
        self.assertIn('skipped 1 old hand-off', self.log())

    def test_a_first_start_still_hands_off_an_end_under_2_hours(self):
        self.lane('L', T0 - 3600)
        supervisor.tick(at=T0)
        self.assertEqual(self.blocks(), 1)
        self.assertEqual(len(self.wakes), 1)


class NewEnds(Base):
    def test_a_lane_ending_after_the_start_is_handed_off_once_and_wakes_once(self):
        supervisor.tick(at=T0)
        self.lane('L', T0 + 30)
        for at in (T0 + 60, T0 + 300, T0 + 360, T0 + 3 * 3600):
            supervisor.tick(at=at)
        self.assertEqual(self.blocks(), 1)
        self.assertEqual(len(self.wakes), 1)
        self.assertIn('NIGHTLANE-L.md finished', self.wakes[0])
        self.assertNotIn('old hand-off', self.log())

    def test_a_lane_with_no_commits_is_not_taken_for_merged(self):
        supervisor.tick(at=T0)
        kv = self.repo('empty', merged=False)
        kv['start_sha'] = git(kv['repo'], 'rev-parse', 'HEAD')  # its branch tip is where it started
        self.lane('L', T0 + 30, **kv)
        supervisor.tick(at=T0 + 60); supervisor.tick(at=T0 + 300)
        self.assertEqual(self.blocks(), 1)
        self.assertEqual(len(self.wakes), 1)


class GoneOrMerged(Base):
    def test_a_merged_branch_is_marked_handled_quietly(self):
        supervisor.tick(at=T0)
        self.lane('L', T0 + 30, **self.repo('m', merged=True))
        for at in (T0 + 60, T0 + 300, T0 + 360):
            supervisor.tick(at=at)
        self.assertEqual(self.blocks(), 0)
        self.assertEqual(self.wakes, [])
        self.assertEqual(self.log().count('NIGHTLANE-L.md: branch merged into batch'), 1, self.log())

    def test_a_merge_between_the_finish_and_the_wake_still_stops_the_wake(self):
        supervisor.tick(at=T0)
        kv = self.repo('late', merged=False)
        self.lane('L', T0 + 30, **kv)
        supervisor.tick(at=T0 + 60)  # first sight: new; the block is written, the wake waits SETTLE
        git(kv['repo'], 'checkout', '-q', 'batch'); git(kv['repo'], 'merge', '-q', '--no-ff', '-m', 'm', kv['branch'])
        supervisor.tick(at=T0 + 300)
        self.assertEqual(self.wakes, [])

    def test_a_removed_worktree_is_marked_handled_quietly(self):
        supervisor.tick(at=T0)
        self.lane('L', T0 + 30, repo=os.path.join(self.tmp, 'gone'), worktree=os.path.join(self.tmp, 'gone'),
                  branch='nightlane/gone')
        supervisor.tick(at=T0 + 60); supervisor.tick(at=T0 + 300)
        self.assertEqual(self.blocks(), 0)
        self.assertEqual(self.wakes, [])
        self.assertIn('NIGHTLANE-L.md: worktree removed', self.log())

    def test_an_unmerged_lane_in_a_live_worktree_is_handed_off(self):
        supervisor.tick(at=T0)
        self.lane('L', T0 + 30, **self.repo('live', merged=False))
        supervisor.tick(at=T0 + 60); supervisor.tick(at=T0 + 300)
        self.assertEqual(self.blocks(), 1)
        self.assertEqual(len(self.wakes), 1)


if __name__ == '__main__':
    unittest.main()
