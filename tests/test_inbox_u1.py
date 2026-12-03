"""fix-inbox U1 (W126): `nightlane ask` records a structured owner question in the lane state.

`st['questions']` = list of {id, question, options, recommended, since, answered?, answer?} (the contract shared with
fix-tidy); an item without `answered` is open. The cycle prompt and the goal template tell agents to ask this way and
carry on; the hand-off lists the open ones under "Questions for the owner"."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib, datetime as dt, io, os, shutil, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from _fsutil import _r, _w  # noqa: E402

from nightlane import ask, cli, handoff  # noqa: E402
from nightlane import core as ap  # noqa: E402

AT = dt.datetime(2026, 12, 2, 11, 30)
GOAL = '# demo\n\n## Units\n\n- [x] U1 first done: abc1234\n- [ ] U2 second\n'
PROGRESS = '# progress\n\n---\n## cycle 1\n**Next:** U2\n'


class Lanes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.state)
        p = mock.patch.object(ap, 'STATE_DIR', self.state)
        p.start()
        self.addCleanup(p.stop)
        n = mock.patch.object(ap, 'notify')  # U6: a new question sends a message; never a real one from a test
        n.start()
        self.addCleanup(n.stop)
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-demo.md')
        _w(self.goal, GOAL)
        self.progress = os.path.join(self.tmp, 'NIGHTLANE-demo-PROGRESS.md')
        _w(self.progress, PROGRESS)
        for lane in ('LANE-A', 'LANE-B'):
            ap.save({'status': 'running', 'goal': self.goal, 'progress': self.progress, 'cycle': 1,
                     'deadline': '2026-12-02T19:00:00'}, lane)

    def run_cli(self, argv, env=None):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env or {}), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = ask.cli(argv, at=AT)
        return rc, out.getvalue(), err.getvalue()


class AskRecords(Lanes):
    def test_options_and_recommendation_are_stored_and_the_id_printed(self):
        rc, out, _ = self.run_cli(['Blue or green start button?', '--option', 'blue', '--option', 'green',
                                   '--recommend', '2'], env={'NIGHTLANE_LANE': 'LANE-A'})
        self.assertEqual(rc, 0)
        qs = ap.load('LANE-A')['questions']
        self.assertEqual(len(qs), 1)
        q = qs[0]
        self.assertEqual(q['question'], 'Blue or green start button?')
        self.assertEqual(q['options'], ['blue', 'green'])
        self.assertEqual(q['recommended'], 2)
        self.assertEqual(q['since'], '2026-12-02T11:30:00')
        self.assertNotIn('answered', q)
        self.assertEqual(out.split()[0], q['id'])

    def test_without_options_it_is_a_free_text_question(self):
        rc, _, _ = self.run_cli(['Which port should the page use?', '--lane', 'LANE-B'])
        self.assertEqual(rc, 0)
        q = ap.load('LANE-B')['questions'][0]
        self.assertEqual(q['options'], [])
        self.assertIsNone(q['recommended'])

    def test_lane_flag_wins_over_the_env(self):
        self.run_cli(['q?', '--lane', 'LANE-B'], env={'NIGHTLANE_LANE': 'LANE-A'})
        self.assertFalse(ap.load('LANE-A').get('questions'))
        self.assertEqual(len(ap.load('LANE-B')['questions']), 1)

    def test_ids_are_unique_across_lanes(self):
        a = ask.ask('one?', lane='LANE-A', at=AT)
        b = ask.ask('two?', lane='LANE-B', at=AT)
        c = ask.ask('three?', lane='LANE-A', at=AT)
        self.assertEqual(len({a, b, c}), 3)

    def test_the_same_open_question_is_not_added_twice(self):
        a = ask.ask('Blue or green?', ['blue', 'green'], 1, lane='LANE-A', at=AT)
        b = ask.ask('Blue or green?', ['blue', 'green'], 1, lane='LANE-A', at=AT)
        self.assertEqual(a, b)
        self.assertEqual(len(ap.load('LANE-A')['questions']), 1)

    def test_an_answered_question_asked_again_is_a_new_one(self):
        a = ask.ask('Blue or green?', lane='LANE-A', at=AT)
        st = ap.load('LANE-A')
        st['questions'][0].update(answered='2026-12-02T12:00:00', answer='blue')
        ap.save(st, 'LANE-A')
        self.assertNotEqual(ask.ask('Blue or green?', lane='LANE-A', at=AT), a)

    def test_the_rest_of_the_state_is_kept(self):
        ask.ask('q?', lane='LANE-A', at=AT)
        st = ap.load('LANE-A')
        self.assertEqual(st['status'], 'running')
        self.assertEqual(st['goal'], self.goal)


class AskRefuses(Lanes):
    def assert_refused(self, argv, env=None):
        rc, out, err = self.run_cli(argv, env)
        self.assertEqual(rc, 2, (out, err))
        self.assertTrue(err.strip())
        for lane in ('LANE-A', 'LANE-B'):
            self.assertFalse(ap.load(lane).get('questions'))
        return err

    def test_recommend_outside_the_options(self):
        self.assert_refused(['q?', '--option', 'a', '--option', 'b', '--recommend', '3', '--lane', 'LANE-A'])
        self.assert_refused(['q?', '--option', 'a', '--option', 'b', '--recommend', '0', '--lane', 'LANE-A'])

    def test_recommend_without_options(self):
        self.assert_refused(['q?', '--recommend', '1', '--lane', 'LANE-A'])

    def test_a_single_option(self):
        self.assert_refused(['q?', '--option', 'a', '--lane', 'LANE-A'])

    def test_an_empty_question(self):
        self.assert_refused(['  ', '--lane', 'LANE-A'])

    def test_no_lane(self):
        err = self.assert_refused(['q?'])
        self.assertIn('--lane', err)

    def test_a_lane_with_no_state(self):
        self.assert_refused(['q?', '--lane', 'NOPE'])


class AgentsAreToldToAsk(unittest.TestCase):
    def test_the_cycle_prompt_says_how_to_ask(self):
        st = {'max_agents': 3, 'deadline': '2026-12-02T19:00:00', 'cycle': 1, 'max_cycles': 5}
        text = ap.rules(st, 'LANE')
        self.assertIn('nightlane ask', text)
        self.assertIn('--option', text)
        self.assertIn('--recommend', text)
        self.assertIn('carry on', text)

    def test_the_goal_templates_say_how_to_ask(self):
        for rel in ('nightlane/templates/goal-template.md', 'examples/goal-template.md'):
            hard = _r(os.path.join(ROOT, rel)).split('## HARD RULES', 1)[1].split('\n## ', 1)[0]
            self.assertIn('nightlane ask', hard, rel)
            self.assertIn('--recommend', hard, rel)

    def test_the_command_is_listed_and_has_help(self):
        self.assertIn('ask', cli.PUBLIC)
        self.assertIn('  ask "<question>"', cli.USAGE)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli.main(['ask', '--help'])
        self.assertEqual(rc, 0)
        self.assertIn('--option', out.getvalue())


class HandoffListsThem(Lanes):
    def test_open_questions_are_listed_for_the_owner_with_options(self):
        a = ask.ask('Blue or green start button?', ['blue', 'green'], 2, lane='LANE-A', at=AT)
        b = ask.ask('Which port?', lane='LANE-A', at=AT)
        st = ap.load('LANE-A')
        st.update(status='finished', finished_at='2026-12-02T12:00:00', finished_reason='model reported DONE')
        block = handoff.block('LANE-A', st)
        owner = block.split('- Questions for the owner:')[1].split('\n- ')[0]
        self.assertIn(f'{a}: Blue or green start button?', owner)
        self.assertIn('1) blue', owner)
        self.assertIn('2) green (recommended)', owner)
        self.assertIn(f'nightlane answer {a}', owner)
        self.assertIn(f'{b}: Which port?', owner)
        self.assertNotIn('Questions for the owner: none', block)

    def test_answered_questions_are_not_listed(self):
        ask.ask('Blue or green?', lane='LANE-A', at=AT)
        st = ap.load('LANE-A')
        st['questions'][0].update(answered='2026-12-02T12:00:00', answer='blue')
        st.update(status='finished', finished_at='2026-12-02T12:00:00', finished_reason='model reported DONE')
        self.assertIn('- Questions for the owner: none', handoff.block('LANE-A', st))


if __name__ == '__main__':
    unittest.main()
