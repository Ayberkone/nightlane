"""fix-inbox U2 (W127): `nightlane answer <id> "<text>"` / `<id> <n>` records the answer and gets it to the agent.

An idle agent mid-cycle → typed as "Owner answered <id> (<question>): <answer>" through core's `type` (its shell
guard included); a busy (or stalled / paused) lane → queued and handed over with the next resume prompt by the prompt
hook; a finished lane → the answer is written into its progress file and the lane resumed. Old prose questions
(BLOCKED(owner) in the goal, **Ask:** in the progress) are answered by the keys the page uses (<lane>:U3, <lane>:ask0).
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib, datetime as dt, io, json, os, shutil, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from _fsutil import _r, _w  # noqa: E402

from nightlane import ask, backends, cli  # noqa: E402
from nightlane import core as ap  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

AT = dt.datetime(2026, 12, 2, 11, 30)
LATER = dt.datetime(2026, 12, 2, 12, 5)
GOAL = ('# demo\n\n## Units\n\n- [x] U1 first done: abc1234\n- [ ] U2 second\n'
        '- [ ] U3 third\n  - BLOCKED(owner): Keep the old flag name? — since 2026-12-02\n')
PROGRESS = '# progress\n\n### cycle 1 — U1\n**Ask:** Ship the docs today? (recommended: yes)\n**Next:** U2\n'
ENV = {'NIGHTLANE_DRY_SPAWN': '1', 'NIGHTLANE_LANG': 'en'}


class Lanes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.state)
        for p in (mock.patch.object(ap, 'STATE_DIR', self.state), mock.patch.dict(os.environ, ENV),
                  mock.patch.object(ap, 'keep_awake', lambda st: None)):
            p.start()
            self.addCleanup(p.stop)
        for k in ('NIGHTLANE_LANE', 'NIGHTLANE_SPAWN', 'NIGHTLANE_CRASH_AT'):
            os.environ.pop(k, None)
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-demo.md')
        _w(self.goal, GOAL)
        self.progress = os.path.join(self.tmp, 'NIGHTLANE-demo-PROGRESS.md')
        _w(self.progress, PROGRESS)
        self.fake = FakeBackend(ready={'LANE-A': 'idle'}, agents={'LANE-A': 'agent'}, tabs={'LANE-A'})
        backends.use(self.fake)
        self.addCleanup(backends.use, None)
        self.lane('LANE-A', status='running', cycle_started=100.0, ended_cycle_started=None)

    def lane(self, s, **kw):
        st = dict(ap.load(s) or {}, **{'status': 'running', 'goal': self.goal, 'progress': self.progress, 'cycle': 2, 'max_cycles': 9,
              'max_agents': 3, 'deadline': '2026-12-02T19:00:00', 'backend': 'fake'})
        st.update(kw)
        ap.save(st, s)
        return st

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = ask.answer_cli(argv, at=LATER)
        return rc, out.getvalue(), err.getvalue()

    def q(self, s, qid):
        return next(q for q in ap.load(s)['questions'] if q['id'] == qid)

    def pastes(self):
        return [c[2] for c in self.fake.sent() if c[0] == 'paste']


class Records(Lanes):
    def test_an_option_number_picks_that_option(self):
        qid = ask.ask('Blue or green?', ['blue', 'green'], 2, lane='LANE-A', at=AT)
        rc, out, err = self.run_cli([qid, '2'])
        self.assertEqual(rc, 0, err)
        q = self.q('LANE-A', qid)
        self.assertEqual(q['answer'], 'green')
        self.assertEqual(q['answered'], '2026-12-02T12:05:00')
        self.assertNotIn(qid, [x['id'] for x in ask.open_questions(ap.load('LANE-A'))])

    def test_free_text_is_kept_as_typed(self):
        qid = ask.ask('Which port?', lane='LANE-A', at=AT)
        rc, _, _ = self.run_cli([qid, 'use', '8123,', 'not 80'])
        self.assertEqual(rc, 0)
        self.assertEqual(self.q('LANE-A', qid)['answer'], 'use 8123, not 80')

    def test_a_number_without_options_is_text(self):
        qid = ask.ask('How many retries?', lane='LANE-A', at=AT)
        self.run_cli([qid, '3'])
        self.assertEqual(self.q('LANE-A', qid)['answer'], '3')

    def test_the_id_is_found_in_any_lane(self):
        self.lane('LANE-B', status='running')
        qid = ask.ask('Which port?', lane='LANE-B', at=AT)
        rc, out, _ = self.run_cli([qid.upper(), '8123'])
        self.assertEqual(rc, 0)
        self.assertEqual(self.q('LANE-B', qid)['answer'], '8123')

    def test_refuses_unknown_answered_empty_and_out_of_range(self):
        qid = ask.ask('Blue or green?', ['blue', 'green'], 1, lane='LANE-A', at=AT)
        self.assertEqual(self.run_cli(['q999', 'x'])[0], 2)
        self.assertEqual(self.run_cli([qid])[0], 2)
        self.assertEqual(self.run_cli([qid, '   '])[0], 2)
        rc, _, err = self.run_cli([qid, '3'])
        self.assertEqual(rc, 2)
        self.assertIn('1', err)
        self.assertNotIn('answered', self.q('LANE-A', qid))
        self.assertEqual(self.run_cli([qid, '1'])[0], 0)
        rc, _, err = self.run_cli([qid, '2'])
        self.assertEqual(rc, 1)
        self.assertIn('already answered', err)
        self.assertEqual(self.q('LANE-A', qid)['answer'], 'blue')


class IdleAgentGetsItTyped(Lanes):
    def test_idle_mid_cycle_agent_gets_the_answer_typed(self):
        qid = ask.ask('Blue or green?', ['blue', 'green'], 2, lane='LANE-A', at=AT)
        rc, out, _ = self.run_cli([qid, '2'])
        self.assertEqual(rc, 0)
        self.assertEqual(self.pastes(), [f'Owner answered {qid} (Blue or green?): green'])
        self.assertEqual(self.q('LANE-A', qid)['delivered'], 'typed')
        self.assertFalse(ap.load('LANE-A').get('answers_pending'))
        self.assertIn('typed', out)

    def test_never_into_a_shell(self):
        self.fake.agents['LANE-A'] = 'shell'
        qid = ask.ask('Which port?', lane='LANE-A', at=AT)
        self.run_cli([qid, '8123'])
        self.assertEqual(self.pastes(), [])
        self.assertEqual([p['id'] for p in ap.load('LANE-A')['answers_pending']], [qid])

    def test_a_busy_agent_gets_it_queued(self):
        self.fake.ready['LANE-A'] = 'busy'
        qid = ask.ask('Which port?', lane='LANE-A', at=AT)
        rc, out, _ = self.run_cli([qid, '8123'])
        self.assertEqual(rc, 0)
        self.assertEqual(self.pastes(), [])
        st = ap.load('LANE-A')
        self.assertEqual(st['answers_pending'], [{'id': qid, 'text': f'Owner answered {qid} (Which port?): 8123'}])
        self.assertEqual(self.q('LANE-A', qid)['delivered'], 'queued')
        self.assertIn('next', out)

    def test_between_cycles_it_is_queued_not_typed(self):
        # the cycle ended: the spawn script is about to /clear + paste the resume prompt — typing now would race it
        self.lane('LANE-A', status='running', cycle_started=100.0, ended_cycle_started=100.0)
        qid = ask.ask('Which port?', lane='LANE-A', at=AT)
        self.run_cli([qid, '8123'])
        self.assertEqual(self.pastes(), [])
        self.assertEqual(len(ap.load('LANE-A')['answers_pending']), 1)

    def test_a_paused_or_stalled_lane_gets_it_queued(self):
        for status in ('paused', 'stalled'):
            self.lane('LANE-A', status=status, cycle_started=100.0)
            qid = ask.ask(f'{status}?', lane='LANE-A', at=AT)
            self.run_cli([qid, 'yes'])
            self.assertEqual(self.pastes(), [], status)
            self.assertIn(qid, [p['id'] for p in ap.load('LANE-A')['answers_pending']])


class HeadlessLane(Lanes):
    def test_a_running_headless_lane_reads_it_from_the_progress_file(self):
        self.lane('LANE-A', backend='headless')
        qid = ask.ask('Which port?', lane='LANE-A', at=AT)
        rc, _, _ = self.run_cli([qid, '8123'])
        self.assertEqual(rc, 0)
        self.assertIn(f'Owner answered {qid} (Which port?): 8123', _r(self.progress))
        self.assertFalse(ap.load('LANE-A').get('answers_pending'))
        self.assertEqual(self.q('LANE-A', qid)['delivered'], 'progress')
        self.assertEqual(self.pastes(), [])


class QueuedAnswersRideTheResumePrompt(Lanes):
    def hook(self, prompt):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {'NIGHTLANE_LANE': 'LANE-A'}), contextlib.redirect_stdout(out):
            ap.hook_prompt({'prompt': prompt})
        return out.getvalue()

    def test_the_next_resume_prompt_carries_the_answer_once(self):
        self.fake.ready['LANE-A'] = 'busy'
        qid = ask.ask('Which port?', lane='LANE-A', at=AT)
        self.run_cli([qid, '8123'])
        ctx = json.loads(self.hook(ap.RESUME_PREFIX + ' cycle 3/9'))['hookSpecificOutput']['additionalContext']
        self.assertIn(f'Owner answered {qid} (Which port?): 8123', ctx)
        st = ap.load('LANE-A')
        self.assertFalse(st.get('answers_pending'))
        self.assertEqual(self.q('LANE-A', qid)['delivered'], 'resume prompt')
        ctx2 = json.loads(self.hook(ap.RESUME_PREFIX + ' cycle 4/9'))['hookSpecificOutput']['additionalContext']
        self.assertNotIn('Owner answered', ctx2)

    def test_an_owner_prompt_does_not_take_the_queue(self):
        self.fake.ready['LANE-A'] = 'busy'
        qid = ask.ask('Which port?', lane='LANE-A', at=AT)
        self.run_cli([qid, '8123'])
        self.hook('how is it going?')
        self.assertEqual(len(ap.load('LANE-A')['answers_pending']), 1)


class FinishedLaneIsResumed(Lanes):
    def finished(self, **kw):
        self.lane('LANE-A', status='finished', finished_reason='needs you: U3', finished_at='2026-12-02T11:40:00',
                  summary_at=1.0, **kw)

    def test_the_answer_goes_into_the_progress_file_and_the_lane_resumes(self):
        qid = ask.ask('Blue or green?', ['blue', 'green'], 2, lane='LANE-A', at=AT)
        self.finished()
        with mock.patch.object(ap, 'spawn_next_cycle') as spawn:
            rc, out, err = self.run_cli([qid, '1'])
        self.assertEqual(rc, 0, err)
        self.assertIn(f'Owner answered {qid} (Blue or green?): blue', _r(self.progress))
        st = ap.load('LANE-A')
        self.assertEqual(st['status'], 'running')
        self.assertNotIn('summary_at', st)  # the supervisor must not close the tab as a finished one
        self.assertEqual(st['reopened']['was'], 'needs you: U3')
        spawn.assert_called_once()
        self.assertEqual(self.q('LANE-A', qid)['delivered'], 'progress')
        self.assertEqual(self.pastes(), [])  # nothing typed directly: the resume prompt says read the progress file

    def test_a_closed_tab_gets_the_progress_line_and_a_hint(self):
        qid = ask.ask('Which port?', lane='LANE-A', at=AT)
        self.finished()
        self.fake.agents['LANE-A'] = 'gone'
        with mock.patch.object(ap, 'spawn_next_cycle') as spawn:
            rc, out, _ = self.run_cli([qid, '8123'])
        self.assertEqual(rc, 0)
        spawn.assert_not_called()
        self.assertEqual(ap.load('LANE-A')['status'], 'finished')
        self.assertIn('8123', _r(self.progress))
        self.assertIn('nightlane run', out)

    def test_a_shell_tab_is_not_resumed(self):
        qid = ask.ask('Which port?', lane='LANE-A', at=AT)
        self.finished()
        self.fake.agents['LANE-A'] = 'shell'
        with mock.patch.object(ap, 'spawn_next_cycle') as spawn:
            self.run_cli([qid, '8123'])
        spawn.assert_not_called()
        self.assertEqual(ap.load('LANE-A')['status'], 'finished')


class ProseQuestions(Lanes):
    def test_a_blocked_owner_unit_is_answered_by_lane_and_unit(self):
        self.fake.ready['LANE-A'] = 'busy'
        rc, out, err = self.run_cli(['LANE-A:U3', 'yes, keep it'])
        self.assertEqual(rc, 0, err)
        q = self.q('LANE-A', 'U3')
        self.assertEqual(q['question'], 'Keep the old flag name?')
        self.assertEqual(q['answer'], 'yes, keep it')
        self.assertEqual(q['prose'], 'blocked')
        text = ap.load('LANE-A')['answers_pending'][0]['text']
        self.assertIn('Owner answered U3', text)
        self.assertIn('BLOCKED(owner)', text)  # tells the agent to drop the marker

    def test_the_page_key_and_a_bare_unit_id_work_too(self):
        self.fake.ready['LANE-A'] = 'busy'
        self.assertEqual(self.run_cli(['U3', 'yes'])[0], 0)
        self.assertEqual(self.run_cli(['LANE-A:owner_question:ask0', 'yes'])[0], 0)
        self.assertEqual(self.q('LANE-A', 'ask0')['question'], 'Ship the docs today? (recommended: yes)')

    def test_a_bare_unit_id_in_two_lanes_is_ambiguous(self):
        self.lane('LANE-B')
        rc, _, err = self.run_cli(['U3', 'yes'])
        self.assertEqual(rc, 2)
        self.assertIn('LANE-A:U3', err)

    def test_a_prose_question_is_answered_once(self):
        self.fake.ready['LANE-A'] = 'busy'
        self.run_cli(['LANE-A:U3', 'yes'])
        self.assertEqual(self.run_cli(['LANE-A:U3', 'no'])[0], 1)


class Wired(unittest.TestCase):
    def test_the_command_is_listed_and_has_help(self):
        self.assertIn('answer', cli.PUBLIC)
        self.assertIn('  answer <id>', cli.USAGE)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli.main(['answer', '--help'])
        self.assertEqual(rc, 0)
        self.assertIn('<id>', out.getvalue())

    def test_tr_strings_match_en(self):
        from nightlane import i18n
        en = {k for k in i18n.STRINGS['en'] if k.startswith('answer.')}
        self.assertTrue(en)
        self.assertEqual(en, {k for k in i18n.STRINGS['tr'] if k.startswith('answer.')})


if __name__ == '__main__':
    unittest.main()
