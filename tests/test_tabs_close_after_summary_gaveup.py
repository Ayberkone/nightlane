"""The humanize lane's finished tab stayed open. Its final summary spawn stalled, then gave up; the log
said "the resume prompt never reached" (it was the summary prompt) and nothing recorded the give-up, so
summary_at stayed None and the supervisor could never close the tab."""
import json, os, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _r, _w  # noqa: E402

CORE = os.path.join(ROOT, 'nightlane', 'core.py')


class SummaryStallIsNamed(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(('NIGHTLANE_', 'CMUX_', 'TMUX', 'HERDR_'))}
        # CMUX_BUNDLED_CLI_PATH → a missing program: the sidebar update fails quietly, nothing real is touched
        self.env.update(HOME=self.tmp, NIGHTLANE_STATE_DIR=self.tmp, NIGHTLANE_DASHBOARD_DIR=self.tmp,
                        NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_NO_CAFFEINATE='1', NIGHTLANE_SUP_NO_DAEMON='1',
                        CMUX_BUNDLED_CLI_PATH=os.path.join(self.tmp, 'no-cmux'), CMUX_SURFACE_ID='S1')
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-x.md'); _w(self.goal, '# goal\n- [x] U1 a\n')

    def put(self, status, tok):
        _w(os.path.join(self.tmp, 'S1.json'), json.dumps({
            'status': status, 'goal': self.goal, 'progress': self.goal[:-3] + '-PROGRESS.md', 'cycle': 4,
            'spawn': tok, 'ack': None, 'summary_at': None}))

    def core(self, *a):
        r = subprocess.run([sys.executable, CORE, *a], env=self.env, capture_output=True, text=True, cwd=self.tmp)
        self.assertEqual(r.returncode, 0, r.stderr)

    def state(self):
        return json.loads(_r(os.path.join(self.tmp, 'S1.json')))

    def logtext(self):
        p = os.path.join(self.tmp, 'S1.log')
        return _r(p) if os.path.exists(p) else ''

    def events(self):
        p = os.path.join(self.tmp, 'S1.events.jsonl')
        return [json.loads(x) for x in _r(p).splitlines()] if os.path.exists(p) else []

    def test_finished_lane_summary_stall_names_the_summary_prompt(self):
        tok = 'S1:4:finished:111'
        self.put('finished', tok)
        self.core('stalled', tok)
        self.assertIn('summary prompt never reached the session', self.logtext())
        self.assertNotIn('resume prompt', self.logtext())
        self.assertTrue(any('summary prompt' in e['detail'] for e in self.events() if e['kind'] == 'stall'))
        self.assertEqual(self.state()['status'], 'finished')  # a finished lane never turns "stalled"
        self.assertIsNone(self.state().get('summary_gaveup_at'))

    def test_finished_lane_summary_gaveup_is_recorded(self):
        tok = 'S1:4:finished:111'
        self.put('finished', tok)
        self.core('stalled', tok)
        self.core('gaveup', tok)
        st = self.state()
        self.assertIsInstance(st.get('summary_gaveup_at'), (int, float))
        self.assertIsNone(st.get('summary_at'))
        self.assertIn('summary', self.logtext().splitlines()[-1])
        self.assertNotIn('resume', self.logtext().splitlines()[-1])

    def test_running_lane_resume_stall_still_says_resume_prompt(self):
        tok = 'S1:4:running:222'
        self.put('running', tok)
        self.core('stalled', tok)
        self.core('gaveup', tok)
        self.assertIn('resume prompt never reached the session', self.logtext())
        self.assertNotIn('summary', self.logtext())
        st = self.state()
        self.assertEqual(st['status'], 'stalled')
        self.assertIsNone(st.get('summary_gaveup_at'))


# ---- U4: the supervisor closes a finished lane tab whose summary gave up (same grace, idle, empty prompt)
import test_nightlane_supervisor as tns  # noqa: E402  (module import: its TestCase is not collected twice)

GAVEUP_SCREEN = '⏺ All units done.\n❯ \n  ⏵⏵ bypass permissions on\n'


class GaveUpSummaryTabCloses(unittest.TestCase):
    setUp = tns.Supervisor.setUp
    mkgoal, screen, sup, ap, st, patch, calls, suplog, finish = (
        tns.Supervisor.mkgoal, tns.Supervisor.screen, tns.Supervisor.sup, tns.Supervisor.ap, tns.Supervisor.st,
        tns.Supervisor.patch, tns.Supervisor.calls, tns.Supervisor.suplog, tns.Supervisor.finish)

    def start(self, goal=None, *extra):
        r = self.ap('start', goal or self.goal, *extra); self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def humanize(self, screen=GAVEUP_SCREEN):
        """1 Dec: finished, the summary spawn stalled and gave up → summary_at None, summary_gaveup_at set."""
        self.start(self.mkgoal('NIGHTLANE-full.md', '- [x] a\n')); self.finish()
        tok = self.st().get('spawn') or 'LANE:1:finished:1'
        self.patch(spawn=tok)
        self.assertEqual(self.ap('stalled', tok).returncode, 0)
        self.assertEqual(self.ap('gaveup', tok).returncode, 0)
        self.assertIsNone(self.st().get('summary_at'))
        self.assertTrue(self.st().get('summary_gaveup_at'))
        self.screen('LANE', screen)
        self.patch(launcher='run')  # only a tab `nightlane run` opened closes by itself
        self.env['NIGHTLANE_SUP_CLOSE_GRACE'] = '0'

    def test_humanize_case_closes_the_tab_once(self):
        self.humanize()
        self.sup('tick'); self.assertNotIn('close-surface', self.calls())  # first look only records the screen
        self.sup('tick'); self.sup('tick')
        self.assertEqual(self.calls().count('close-surface --surface LANE --force'), 1)
        self.assertIn('CLOSE finished tab LANE', self.suplog())

    def test_owner_typed_into_the_tab_keeps_it(self):
        self.humanize()
        self.ap('hook-prompt', stdin=json.dumps({'prompt': 'what happened here'}))
        self.assertTrue(self.st().get('human_at'))  # the give-up counts like a summary: a later prompt is the owner
        self.sup('tick'); self.sup('tick')
        self.assertNotIn('close-', self.calls())

    def test_human_at_set_keeps_it(self):
        self.humanize(); self.patch(human_at=1.0)
        self.sup('tick'); self.sup('tick')
        self.assertNotIn('close-', self.calls())

    def test_within_the_grace_keeps_it(self):
        self.humanize(); self.env['NIGHTLANE_SUP_CLOSE_GRACE'] = '3600'
        self.sup('tick'); self.sup('tick')
        self.assertNotIn('close-', self.calls())

    def test_refused_summary_left_in_the_prompt_keeps_it(self):
        self.humanize('⏺ All units done.\n❯ NIGHTLANE SUMMARY — nightlane finished\n  ⏵⏵ bypass permissions on\n')
        self.sup('tick'); self.sup('tick'); self.sup('tick')
        self.assertNotIn('close-', self.calls())

    def test_busy_tab_keeps_it(self):
        self.humanize(tns.BUSY)
        self.sup('tick'); self.sup('tick'); self.sup('tick')
        self.assertNotIn('close-', self.calls())

    def test_manager_tab_is_never_closed(self):
        self.humanize(); self.sup('manager', 'LANE')
        self.sup('tick'); self.sup('tick'); self.sup('tick')
        self.assertNotIn('close-', self.calls())

    def test_tabs_without_a_lane_state_are_never_closed(self):
        """The owner's Claude sessions, shells and other projects' tabs have no lane state: never touched."""
        self.humanize()
        for s in ('OWNER-CLAUDE', 'SHELL', 'OTHER-REPO'):
            self.screen(s, GAVEUP_SCREEN)
        self.sup('tick'); self.sup('tick'); self.sup('tick')
        closes = [c for c in self.calls().splitlines() if c.startswith(('close-surface', 'workspace close'))]
        self.assertEqual(closes, ['close-surface --surface LANE --force'])


if __name__ == '__main__':
    unittest.main()
