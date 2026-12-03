"""W142 U2: a queued chain can be removed. `nightlane supervisor queue --drop <tab> [goal]` drops the chain (or one
goal of it) under queue_locked and says what is left. A chain that can never usefully start — every queued goal is
ticked, or its lane finished, was handled (mem `handled` == finished_at) and the tab is gone — is dropped by the
tick on its own."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib, io, json, os, shutil, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import core, supervisor  # noqa: E402

FIN = '2026-12-03T00:40:00'


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.tmp, True)
        sup = os.path.join(self.tmp, 'supervisor')
        os.makedirs(sup)
        envp = mock.patch.dict(os.environ, HOME=self.tmp, NIGHTLANE_STATE_DIR=self.tmp, NIGHTLANE_SUP_NO_DAEMON='1',
                               NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_LANG='en')
        envp.start(); self.addCleanup(envp.stop)
        for p in (mock.patch.object(core, 'STATE_DIR', self.tmp), mock.patch.object(supervisor, 'SUP_DIR', sup),
                  mock.patch.object(supervisor, 'QUEUE', os.path.join(sup, 'queue.json')),
                  mock.patch.object(supervisor, 'MEM', os.path.join(sup, 'mem.json')),
                  mock.patch.object(supervisor, 'LOG', os.path.join(sup, 'log')),
                  mock.patch.object(supervisor, 'ensure', return_value=0)):
            p.start(); self.addCleanup(p.stop)
        self.open_goal = self.goal('NIGHTLANE-sales.md', '- [ ] a\n')
        self.open_goal2 = self.goal('NIGHTLANE-foundation.md', '- [x] a\n- [ ] b\n')
        self.done_goal = self.goal('NIGHTLANE-release.md', '- [x] a\n')

    def goal(self, name, body):
        p = os.path.join(self.tmp, name)
        with open(p, 'w') as f:
            f.write(body)
        return p

    def queue(self, s, *goals):
        with supervisor.queue_locked() as q:
            q['chains'][s] = [{'goal': g, 'hours': 12, 'max_cycles': 30} for g in goals]

    def chains(self):
        with open(supervisor.QUEUE) as f:
            return json.load(f)['chains']

    def lane(self, s, status='finished', fin=FIN):
        with open(os.path.join(self.tmp, f'{s}.json'), 'w') as f:
            json.dump({'status': status, 'goal': self.open_goal, 'deadline': '23:59', 'finished_at': fin}, f)

    def cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = supervisor.cli(['queue', *args])
        return rc, out.getvalue()


class Drop(Base):
    def test_drop_removes_the_whole_chain_and_says_none_left(self):
        self.queue('F70F45FB', self.open_goal, self.open_goal2)
        self.queue('OTHER', self.open_goal)
        rc, out = self.cli('F70F45FB', '--drop')
        self.assertEqual(rc, 0)
        self.assertNotIn('F70F45FB', self.chains())
        self.assertIn('OTHER', self.chains())
        self.assertIn('NIGHTLANE-sales.md', out)
        self.assertIn('NIGHTLANE-foundation.md', out)
        self.assertIn('chain F70F45FB: (none left)', out)

    def test_drop_one_goal_by_file_name_keeps_the_rest_and_prints_it(self):
        self.queue('T', self.open_goal, self.open_goal2)
        rc, out = self.cli('T', 'NIGHTLANE-sales.md', '--drop')
        self.assertEqual(rc, 0)
        self.assertEqual([e['goal'] for e in self.chains()['T']], [self.open_goal2])
        self.assertIn('chain T: NIGHTLANE-foundation.md', out)

    def test_drop_one_goal_by_path(self):
        self.queue('T', self.open_goal, self.open_goal2)
        self.assertEqual(self.cli('T', self.open_goal2, '--drop')[0], 0)
        self.assertEqual([e['goal'] for e in self.chains()['T']], [self.open_goal])

    def test_nothing_to_drop_says_so_and_fails(self):
        self.queue('T', self.open_goal)
        rc, out = self.cli('T', 'NIGHTLANE-nope.md', '--drop')
        self.assertEqual(rc, 1)
        self.assertIn('nothing queued for T matches NIGHTLANE-nope.md', out)
        self.assertEqual(len(self.chains()['T']), 1)
        rc, out = self.cli('GONE', '--drop')
        self.assertEqual(rc, 1)
        self.assertIn('nothing queued for GONE', out)

    def test_queue_without_goal_or_drop_is_a_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as e:
            self.cli('T')
        self.assertEqual(e.exception.code, 2)

    def test_queue_still_appends(self):
        rc, out = self.cli('T', self.open_goal, '--max-cycles', '7')
        self.assertEqual(rc, 0)
        self.assertEqual(self.chains()['T'], [{'goal': self.open_goal, 'hours': 12, 'max_cycles': 7}])


class AutoDrop(Base):
    def test_a_chain_of_ticked_goals_is_dead(self):
        self.queue('T', self.done_goal)
        self.assertEqual(supervisor.dead_chains(supervisor.jload(supervisor.QUEUE, {}), {}, lambda s: True),
                         {'T': 'every queued goal is ticked or missing'})

    def test_one_open_goal_keeps_the_chain(self):
        self.queue('T', self.done_goal, self.open_goal)
        self.assertEqual(supervisor.dead_chains(supervisor.jload(supervisor.QUEUE, {}), {}, lambda s: True), {})

    def test_handled_finished_lane_with_its_tab_gone_is_dead(self):
        self.queue('F70F45FB', self.open_goal, self.open_goal2)
        self.lane('F70F45FB')
        mem = {'F70F45FB': {'handled': FIN}}
        q = supervisor.jload(supervisor.QUEUE, {})
        self.assertIn('tab is gone', supervisor.dead_chains(q, mem, lambda s: False)['F70F45FB'])
        # tab still there, cannot be read, not handled yet, or the lane is live → not dead
        self.assertEqual(supervisor.dead_chains(q, mem, lambda s: True), {})
        self.assertEqual(supervisor.dead_chains(q, mem, lambda s: None), {})
        self.assertEqual(supervisor.dead_chains(q, {'F70F45FB': {'handled': 'older'}}, lambda s: False), {})
        self.lane('F70F45FB', status='running')
        self.assertEqual(supervisor.dead_chains(q, mem, lambda s: False), {})

    def test_no_lane_file_is_not_dead(self):
        self.queue('NEW', self.open_goal)
        self.assertEqual(supervisor.dead_chains(supervisor.jload(supervisor.QUEUE, {}), {}, lambda s: False), {})

    def test_drop_dead_drops_only_dead_chains_and_logs_them(self):
        self.queue('F70F45FB', self.open_goal)
        self.lane('F70F45FB')
        self.queue('DONE', self.done_goal)
        self.queue('LIVE', self.open_goal)
        dropped = supervisor.drop_dead({'F70F45FB': {'handled': FIN}}, lambda s: s != 'F70F45FB')
        self.assertEqual(sorted(dropped), ['DONE', 'F70F45FB'])
        self.assertEqual(list(self.chains()), ['LIVE'])
        with open(supervisor.LOG) as f:
            log = f.read()
        self.assertIn('chain F70F45FB dropped', log)
        self.assertIn('chain DONE dropped', log)

    def test_tick_drops_dead_chains(self):
        self.queue('DONE', self.done_goal)
        with mock.patch.object(supervisor, 'lanes', return_value=iter(())), \
                mock.patch.object(supervisor, 'morning_report', return_value=False), \
                mock.patch.object(supervisor, 'write_heartbeat'):
            supervisor.tick(at=1_800_000_000)
        self.assertNotIn('DONE', self.chains())


if __name__ == '__main__':
    unittest.main()
