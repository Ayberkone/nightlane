"""`nightlane selfcheck` checks nightlane's guesses about its tabs against Claude Code's transcripts, and the
supervisor hands new findings to the nightlane manager.

The evidence, 9 Dec: a lane's own review subagents reporting back (`<agent-message …>[Subagent hand-back]`) were taken
for the owner typing and paused two lanes 7 times; the owner was the only one who noticed. The transcripts said all
along who sent each turn (`origin.kind`). Fake transcripts and state in a temp dir."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import datetime as dt, json, os, shutil, sys, tempfile, time, unittest  # noqa: E402
from unittest import mock  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, ROOT)
from nightlane import core, selfcheck, supervisor  # noqa: E402

HANDBACK = ('<agent-message from="a1527cc1434010b52">\n[Subagent hand-back] The text below is the final report of a '
            'subagent this session delegated to.\n  U8 review: 3H/3M/7L\n</agent-message>')


def iso(at):
    return dt.datetime.fromtimestamp(at, dt.timezone.utc).isoformat().replace('+00:00', 'Z')


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        self.projects = os.path.join(self.tmp, 'projects')
        self.wt = os.path.join(self.tmp, 'wt', 'lane-a')
        os.makedirs(self.state)
        os.makedirs(self.wt)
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
            json.dump({'goal': '/x/AUTOPILOT-a.md', 'status': 'running', 'worktree': self.wt}, f)
        self.tdir = selfcheck.project_dir(self.wt)
        os.makedirs(self.tdir)
        self.rows = []

    def turn(self, text, origin, ago=60, queued=False):
        at = self.now - ago
        if queued:
            row = {'type': 'attachment', 'timestamp': iso(at),
                   'attachment': {'type': 'queued_command', 'prompt': text, 'origin': {'kind': origin}}}
        else:
            row = {'type': 'user', 'timestamp': iso(at), 'origin': {'kind': origin},
                   'message': {'role': 'user', 'content': text}}
        self.rows.append(row)
        with open(os.path.join(self.tdir, 's1.jsonl'), 'w') as f:
            f.write('\n'.join(json.dumps(r) for r in self.rows) + '\n')
        return at

    def pause_line(self, at):
        with open(os.path.join(self.state, 'LANE-A.log'), 'a') as f:
            f.write(f'[{dt.datetime.fromtimestamp(at):%Y-%m-%d %H:%M:%S}] PAUSED at cycle 3 (was running): '
                    'the owner typed in the tab ("x")\n')

    def scan(self):
        return selfcheck.scan(self.state, at=self.now)


class OwnerTyped(Base):
    def test_a_turn_no_person_sent_taken_for_the_owner_is_found(self):
        self.turn('looks like a person', 'peer', queued=True)
        found = self.scan()
        self.assertEqual([x['kind'] for x in found], ['owner-typed'])
        self.assertEqual(found[0]['origin'], 'peer')

    def test_the_9_dec_handback_is_clean_now(self):
        self.turn(HANDBACK, 'peer', queued=True)
        self.turn('Another Claude session sent a message:\n' + HANDBACK, 'peer')
        self.turn('<task-notification>\n<task-id>b8k2</task-id>', 'task-notification')
        self.assertEqual(self.scan(), [])

    def test_the_20_dec_limit_reset_is_clean_now(self):
        self.turn('Your claude.ai usage limit has reset. Continue the task you were working on when the limit was '
                  'reached; do not repeat work that is already complete.', 'auto-continuation')
        self.assertEqual(self.scan(), [])

    def test_the_9_dec_handback_is_found_with_the_old_rule(self):
        self.turn(HANDBACK, 'peer', queued=True)
        old = lambda p: not core.prompt_kind(p) and '<task-notification>' not in p  # noqa: E731  (551b511's blind spot)
        with mock.patch.object(core, 'owner_typed', old):
            self.assertEqual([x['kind'] for x in self.scan()], ['owner-typed'])

    def test_a_person_typing_is_no_finding(self):
        self.turn('what is left?', 'human')
        self.assertEqual(self.scan(), [])

    def test_one_shape_is_one_finding(self):
        for i in range(3):
            self.turn(f'hello from task {i}0000000', 'peer', ago=100 + i)
        self.assertEqual(len(self.scan()), 1)


class FalsePause(Base):
    def test_a_pause_with_no_person_near_it_is_found(self):
        self.turn(HANDBACK, 'peer', ago=120, queued=True)
        self.pause_line(self.now - 120)
        found = self.scan()
        self.assertEqual([x['kind'] for x in found], ['false-pause'])
        self.assertEqual(found[0]['goal'], 'AUTOPILOT-a.md')

    def test_a_pause_the_owner_caused_is_fine(self):
        self.turn('stop', 'human', ago=120)
        self.pause_line(self.now - 118)
        self.assertEqual(self.scan(), [])

    def test_a_pause_from_before_this_install_is_not_judged(self):
        self.turn(HANDBACK, 'peer', ago=120, queued=True)
        self.pause_line(self.now - 120)
        with mock.patch.object(selfcheck, 'installed_at', lambda: self.now - 60):
            self.assertEqual([x for x in self.scan() if x['kind'] == 'false-pause'], [])


class Record(Base):
    def test_new_once_then_told_once(self):
        self.turn('looks like a person', 'peer', queued=True)
        self.assertEqual(len(selfcheck.record(self.scan())), 1)
        self.assertEqual(selfcheck.record(self.scan()), [])
        self.assertEqual(len(selfcheck.untold()), 1)
        selfcheck.mark_told([x['id'] for x in selfcheck.untold()])
        self.assertEqual(selfcheck.untold(), [])

    def test_cli_exit_code(self):
        with mock.patch.object(core, 'STATE_DIR', self.state), mock.patch('sys.stdout'):
            self.assertEqual(selfcheck.cli([]), 0)
            self.turn('looks like a person', 'peer', queued=True)
            self.now = time.time()
            self.assertEqual(selfcheck.cli([]), 1)


class SupervisorRound(Base):
    def setUp(self):
        super().setUp()
        self.src = os.path.join(self.tmp, 'nightlane-src')
        os.makedirs(os.path.join(self.src, 'nightlane'))
        for n in ('core.py', 'selfcheck.py'):
            open(os.path.join(self.src, 'nightlane', n), 'w').close()
        self.turn('looks like a person', 'peer', queued=True)
        p = mock.patch.object(core, 'STATE_DIR', self.state)
        p.start()
        self.addCleanup(p.stop)

    def q(self, repo):  # the manager's plan is inside its repo: a prompt never names a file outside it (16 Dec)
        return {'manager_surface': 'M-OTHER',
                'managers': {repo: {'surface': 'M-SRC', 'handoff': os.path.join(repo, 'PLAN.md')}}}

    def test_findings_go_to_the_nightlane_manager_once(self):
        mem = {}
        with mock.patch.object(supervisor, 'wake_manager', return_value=True) as wake:
            supervisor.selfcheck_round(self.q(self.src), mem, self.now)
            supervisor.selfcheck_round(self.q(self.src), mem, self.now + 10)
        self.assertEqual(wake.call_count, 1)
        surface, text, q = wake.call_args[0]
        self.assertEqual((surface, q['handoff']), ('M-SRC', os.path.join(self.src, 'PLAN.md')))
        self.assertIn('owner-typed', text)
        self.assertEqual(selfcheck.untold(), [])

    def test_an_idle_less_manager_gets_it_on_a_later_tick(self):
        mem = {}
        with mock.patch.object(supervisor, 'wake_manager', return_value=False):
            supervisor.selfcheck_round(self.q(self.src), mem, self.now)
        self.assertEqual(len(selfcheck.untold()), 1)
        with mock.patch.object(supervisor, 'wake_manager', return_value=True) as wake:
            supervisor.selfcheck_round(self.q(self.src), mem, self.now + 10)
        self.assertEqual(wake.call_count, 1)

    def test_no_nightlane_manager_means_no_wake(self):
        other = os.path.join(self.tmp, 'some-app')
        os.makedirs(other)
        with mock.patch.object(supervisor, 'wake_manager', return_value=True) as wake:
            supervisor.selfcheck_round(self.q(other), {}, self.now)
        wake.assert_not_called()
        self.assertEqual(len(selfcheck.untold()), 1)  # kept for `nightlane selfcheck`

    def test_scans_at_most_hourly(self):
        mem = {}
        with mock.patch.object(selfcheck, 'scan', return_value=[]) as scan:
            supervisor.selfcheck_round({}, mem, self.now)
            supervisor.selfcheck_round({}, mem, self.now + 60)
            supervisor.selfcheck_round({}, mem, self.now + supervisor.SELFCHECK_EVERY + 1)
        self.assertEqual(scan.call_count, 2)

    def test_its_memory_entry_keeps_live_working(self):
        # 9 Dec: a bare number in mem made supervisor.live() crash on `.get` (every mem entry is read as a dict)
        mem = {}
        with mock.patch.object(selfcheck, 'scan', return_value=[]):
            supervisor.selfcheck_round({}, mem, self.now)
        self.assertTrue(all(isinstance(m, dict) for m in mem.values()), mem)
        with mock.patch.object(supervisor, 'jload', side_effect=lambda p, d: mem if p == supervisor.MEM else d), \
                mock.patch.object(supervisor, 'lanes', return_value=[]):
            self.assertFalse(supervisor.live(self.now))


if __name__ == '__main__':
    unittest.main()
