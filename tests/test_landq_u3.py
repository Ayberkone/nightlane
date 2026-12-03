"""W142 U3: a dead queued chain no longer blocks the morning report, and `nightlane doctor` names it with the exact
drop command (`nightlane supervisor queue <tab> --drop`)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, shutil, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import core, doctor, i18n, report, supervisor  # noqa: E402

FIN = '2026-12-03T00:40:00'
AT = supervisor.ts(FIN) + 3600  # an hour after the finish: settled, still recent


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.tmp, True)
        sup = os.path.join(self.tmp, 'supervisor')
        os.makedirs(sup)
        envp = mock.patch.dict(os.environ, HOME=self.tmp, NIGHTLANE_STATE_DIR=self.tmp, NIGHTLANE_SUP_NO_DAEMON='1',
                               NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_LANG='en')
        envp.start(); self.addCleanup(envp.stop)
        self.sent = []
        for p in (mock.patch.object(core, 'STATE_DIR', self.tmp), mock.patch.object(supervisor, 'SUP_DIR', sup),
                  mock.patch.object(supervisor, 'QUEUE', os.path.join(sup, 'queue.json')),
                  mock.patch.object(supervisor, 'MEM', os.path.join(sup, 'mem.json')),
                  mock.patch.object(supervisor, 'LOG', os.path.join(sup, 'log')),
                  mock.patch.object(supervisor, 'tab_exists', side_effect=AssertionError('no terminal calls')),
                  mock.patch.object(report, 'build', return_value={}),
                  mock.patch.object(report, 'render', return_value='REPORT TEXT'),
                  mock.patch.object(report, 'send', side_effect=lambda text, lang: self.sent.append(text))):
            p.start(); self.addCleanup(p.stop)
        self.open_goal = self.goal('NIGHTLANE-sales.md', '- [ ] a\n')
        self.done_goal = self.goal('NIGHTLANE-release.md', '- [x] a\n')

    def goal(self, name, body):
        p = os.path.join(self.tmp, name)
        with open(p, 'w') as f:
            f.write(body)
        return p

    def lane(self, s, status='finished'):
        with open(os.path.join(self.tmp, f'{s}.json'), 'w') as f:
            json.dump({'status': status, 'goal': self.open_goal, 'deadline': '23:59', 'finished_at': FIN}, f)

    def q(self, **chains):
        return {'chains': {s: [{'goal': g, 'hours': 12, 'max_cycles': 30} for g in goals]
                           for s, goals in chains.items()}}


class MorningReport(Base):
    def test_handled_finished_lanes_chain_does_not_block_the_report(self):
        self.lane('F70F45FB')
        mem = {'F70F45FB': {'handled': FIN}}
        self.assertTrue(supervisor.morning_report(self.q(F70F45FB=[self.open_goal]), mem, AT))
        self.assertEqual(self.sent, ['REPORT TEXT'])

    def test_a_chain_of_ticked_goals_does_not_block_the_report(self):
        self.lane('A')
        mem = {'A': {'handled': FIN}}
        self.assertTrue(supervisor.morning_report(self.q(OTHER=[self.done_goal]), mem, AT))

    def test_a_chain_that_still_waits_for_a_finish_blocks_it(self):
        self.lane('A')
        mem = {'A': {'handled': FIN}}  # the lane in B has not finished: its chain is real pending work
        self.assertFalse(supervisor.morning_report(self.q(B=[self.open_goal]), mem, AT))
        self.assertEqual(self.sent, [])

    def test_a_finished_lane_not_yet_handled_keeps_blocking(self):
        self.lane('F70F45FB')
        self.assertFalse(supervisor.morning_report(self.q(F70F45FB=[self.open_goal]), {'F70F45FB': {}}, AT))


class Doctor(Base):
    def save(self, q, mem):
        supervisor.jsave(supervisor.QUEUE, q)
        supervisor.jsave(supervisor.MEM, mem)

    def test_names_a_dead_chain_with_the_exact_drop_command(self):
        self.lane('F70F45FB')
        self.save(self.q(F70F45FB=[self.open_goal]), {'F70F45FB': {'handled': FIN}})
        [r] = doctor.c_queue(exists=lambda s: False)
        self.assertEqual((r['name'], r['status']), ('queue', doctor.WARN))
        self.assertIn('F70F45FB', r['detail'])
        self.assertIn('tab is gone', r['detail'])
        self.assertIn('nightlane supervisor queue F70F45FB --drop', r['fix'])

    def test_ticked_chain_named_too(self):
        self.save(self.q(T=[self.done_goal]), {})
        [r] = doctor.c_queue(exists=lambda s: True)
        self.assertIn('ticked', r['detail'])
        self.assertIn('nightlane supervisor queue T --drop', r['fix'])

    def test_live_chain_or_tab_still_open_says_nothing(self):
        self.lane('F70F45FB')
        self.save(self.q(F70F45FB=[self.open_goal], B=[self.open_goal]), {'F70F45FB': {'handled': FIN}})
        self.assertEqual(doctor.c_queue(exists=lambda s: True), [])
        self.assertEqual(doctor.c_queue(exists=lambda s: None), [])

    def test_doctor_is_read_only(self):
        self.lane('F70F45FB')
        self.save(self.q(F70F45FB=[self.open_goal]), {'F70F45FB': {'handled': FIN}})
        before = self.read()
        doctor.c_queue(exists=lambda s: False)
        self.assertEqual(self.read(), before)

    def read(self):
        with open(supervisor.QUEUE) as f:
            return f.read()

    def test_diagnose_runs_the_queue_check(self):
        self.lane('F70F45FB')
        self.save(self.q(F70F45FB=[self.open_goal]), {'F70F45FB': {'handled': FIN}})
        with mock.patch.object(doctor, 'c_queue', return_value=[doctor.check('queue', doctor.WARN, 'X')]) as c:
            names = [r['name'] for r in doctor.diagnose(cwd=self.tmp, which=lambda _n: None)]
        c.assert_called_once_with()
        self.assertIn('queue', names)

    def test_strings_exist_in_both_languages(self):
        for lang in ('en', 'tr'):
            for k in ('sup.doctor_dead_chain', 'sup.doctor_dead_chain_fix'):
                self.assertIn(k, i18n.STRINGS[lang])


if __name__ == '__main__':
    unittest.main()
