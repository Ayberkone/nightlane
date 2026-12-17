"""16 Dec (owner ask): "is there a way you continue after an 'api error' or 'err connection refused' — internet dropped?"
Lanes are resumed within minutes after a failed reply (v3.5.0, test_stopfail_resumes_soon). A manager tab was not:
core.hook_stopfail returned at once in a tab with no lane record, so a manager whose reply died on
"API Error: Connection refused" sat idle until the idle-manager nudge (15 min, then 30, 60, 2 h; up to 4 h if it
rested). Now the failure is marked for the manager tab and the supervisor types one "continue" into it — never a
/clear (its context is its work), never over a draft or into a shell, not while the API is still unreachable, and
the idle nudge waits while the failure is open. Fake backend, fake clock, fake network."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, sys, unittest
from unittest import mock

import test_handoff_only_new_ends as h1  # noqa: E402  module import: its test classes must not run twice
from nightlane import core, supervisor as sup  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

T0 = h1.T0
MIN = 60
PROMPT = '╭──────────────╮\n│ >            │\n╰──────────────╯\n  ? for shortcuts\n'
REFUSED = 'API Error: Connection refused (ECONNREFUSED) — check your internet connection'


class Base(h1.Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, {'CMUX_SURFACE_ID': 'MGR'})
        p.start(); self.addCleanup(p.stop)
        self.fake = FakeBackend(ready={'MGR': 'idle'}, screens={'MGR': PROMPT}, agents={'MGR': 'agent'})
        p = mock.patch.object(sup, 'bk', lambda s=None: self.fake)
        p.start(); self.addCleanup(p.stop)
        self.notified = []
        p = mock.patch.object(sup.ap, 'notify', side_effect=lambda *a, **k: self.notified.append(a[0]))
        p.start(); self.addCleanup(p.stop)
        self.net = ('ok', 'api.anthropic.com:443 answers')
        p = mock.patch.object(sup.netcheck, 'probe', side_effect=lambda *a, **k: self.net)
        p.start(); self.addCleanup(p.stop)
        self.q = {'manager_surface': 'MGR'}
        self.mem = {}

    def stopfail(self, err='server_error', text=REFUSED):
        with mock.patch('time.time', return_value=T0):
            core.hook_stopfail({'error': err, 'last_assistant_message': text})
        return core.manager_fail('MGR')

    def run_hook(self, cmd, payload):
        with mock.patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))), \
                mock.patch.object(sys, 'stdout', io.StringIO()):
            core.cli([cmd])

    def tick(self, mins):
        sup.resume_failed_managers(self.q, self.mem, T0 + mins * MIN)

    def pasted(self):
        return [c[2] for c in self.fake.calls if c[0] == 'paste' and c[1] == 'MGR']

    def sent(self):
        return [c for c in self.fake.calls if c[0] in ('send_text', 'paste', 'send_key') and c[1] == 'MGR']

    def log(self):
        if not os.path.exists(sup.LOG):
            return ''
        with open(sup.LOG) as f:
            return f.read()


class Hook(Base):
    def test_the_failure_is_recorded_for_the_manager_tab(self):
        f = self.stopfail()
        self.assertEqual((f['error'], f['n']), ('server_error', 1))
        self.assertIn('ECONNREFUSED', f['raw'])
        self.assertEqual(self.stopfail()['n'], 2)

    def test_a_tool_use_ends_the_run_a_prompt_alone_does_not(self):
        self.assertTrue(self.stopfail())
        self.run_hook('hook-prompt', {'prompt': 'continue'})
        self.assertIsNotNone(core.manager_fail('MGR'))
        self.run_hook('hook-tool', {'tool_name': 'Bash'})
        self.assertIsNone(core.manager_fail('MGR'))

    def test_the_mark_keeps_the_network_path_and_flags_blocking_errors(self):
        with mock.patch.object(sup.netcheck, 'path_from_env', return_value={'proxy': None, 'host': 'api.anthropic.com'}):
            f = self.stopfail()
        self.assertEqual(f['net'], {'proxy': None, 'host': 'api.anthropic.com'})
        self.assertFalse(f['blocking'])
        self.assertTrue(self.stopfail('billing_error', 'Your credit balance is too low')['blocking'])

    def test_a_tab_that_is_neither_lane_nor_manager_records_nothing(self):
        with mock.patch.dict(os.environ, {'CMUX_SURFACE_ID': 'OTHER'}):
            core.hook_stopfail({'error': 'server_error', 'last_assistant_message': REFUSED})
        self.assertIsNone(core.manager_fail('OTHER'))


class Resume(Base):
    def test_resumed_after_the_short_grace_with_continue_and_no_clear(self):
        self.assertTrue(self.stopfail())
        self.tick(1)
        self.assertEqual(self.sent(), [])  # inside the grace
        self.tick(3)
        self.assertEqual(len(self.pasted()), 1, self.fake.calls)
        self.assertIn('Continue where you left off', self.pasted()[0])
        self.assertIn('server_error', self.pasted()[0])
        self.assertFalse(any('/clear' in str(c) for c in self.fake.calls))
        self.tick(4)
        self.assertEqual(len(self.pasted()), 1)  # one try, then the backoff
        self.assertEqual(self.notified, [])  # one failure is no news

    def test_not_while_the_api_is_unreachable_said_once_then_resumed_when_it_answers(self):
        self.assertTrue(self.stopfail())
        self.net = ('dns', 'api.anthropic.com does not resolve')
        self.tick(3)
        self.tick(5)
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.log().count('still unreachable'), 1)
        self.tick(12)
        self.assertEqual(len([x for x in self.notified if 'dns' in x]), 1)
        self.net = ('ok', 'answers')
        self.tick(13)
        self.assertEqual(len(self.pasted()), 1)

    def test_never_over_a_draft_or_into_a_shell(self):
        self.assertTrue(self.stopfail())
        self.fake.screens['MGR'] = '╭──────────────╮\n│ > half a thought │\n╰──────────────╯\n'
        self.tick(3)
        self.assertEqual(self.pasted(), [])
        self.fake.screens['MGR'] = PROMPT
        self.fake.agents['MGR'] = 'shell'
        self.tick(20)
        self.assertEqual(self.pasted(), [])

    def test_two_in_a_row_are_told_once_and_max_failures_stop_naming_the_error(self):
        self.assertTrue(self.stopfail()); self.assertTrue(self.stopfail())
        self.tick(3)
        self.tick(30)
        self.assertEqual(len([x for x in self.notified if 'ECONNREFUSED' in x]), 1)
        for _ in range(sup.MAX_RESUMES):
            self.assertTrue(self.stopfail())
        before = len(self.pasted())
        self.tick(60)
        self.tick(120)
        self.assertEqual(len(self.pasted()), before)
        self.assertIn('ECONNREFUSED', self.log())

    def test_billing_is_alerted_and_nothing_typed(self):
        self.assertTrue(self.stopfail('billing_error', 'Your credit balance is too low'))
        self.tick(3)
        self.tick(30)
        self.assertEqual(self.sent(), [])
        self.assertEqual(len([x for x in self.notified if 'billing_error' in x]), 1)

    def test_a_continue_answered_without_a_new_failure_ends_the_run(self):
        self.assertTrue(self.stopfail())
        self.tick(3)
        self.assertEqual(len(self.pasted()), 1)
        self.tick(4)
        self.assertIsNotNone(core.manager_fail('MGR'))  # the reply to the continue may still be running
        self.tick(6)
        self.assertIsNone(core.manager_fail('MGR'))
        self.assertIn('reply failures over', self.log())
        self.tick(60)
        self.assertEqual(len(self.pasted()), 1)

    def test_no_idle_nudge_while_the_failure_is_open(self):
        self.assertTrue(self.stopfail())
        p = mock.patch.object(sup, 'MGR_NUDGE', 900)
        p.start(); self.addCleanup(p.stop)
        finished = [('A', {'status': 'finished', 'goal': 'g'})]
        for k in range(40):
            sup.nudge_idle_managers(self.q, self.mem, T0 + 60 * k, finished)
        self.assertEqual([w for w in self.wakes if w.startswith('nothing has run')], [])



class Status(Base):
    """`nightlane supervisor status` shows a manager's open failure: the error, how many in a row, what is next."""
    def lines(self, mins):
        sup.nudge_idle_managers(self.q, self.mem, T0 + mins * MIN, [])
        return '\n'.join(sup.nudge_lines(self.mem, T0 + mins * MIN))

    def test_status_shows_the_error_the_count_and_the_next_try(self):
        self.assertTrue(self.stopfail()); self.assertTrue(self.stopfail())
        self.tick(1)
        out = self.lines(1)
        self.assertIn('reply failed: server_error (2 in a row)', out)
        self.assertIn('next try', out)
        self.assertNotIn('last nudge', out)  # no nudge is due while the failure owns the tab
        self.tick(3)
        self.assertIn('continue typed at', self.lines(3))

    def test_status_says_waiting_for_the_api_while_it_is_unreachable(self):
        self.assertTrue(self.stopfail())
        self.net = ('dns', 'api.anthropic.com does not resolve')
        self.tick(3)
        self.assertIn('waiting for the API', self.lines(3))
        self.net = ('ok', 'answers')
        self.tick(4)
        self.assertNotIn('waiting for the API', self.lines(4))

    def test_status_says_a_billing_error_needs_the_owner(self):
        self.assertTrue(self.stopfail('billing_error', 'Your credit balance is too low'))
        self.tick(3)
        self.assertIn('needs you', self.lines(3))

    def test_status_after_the_run_ends_is_the_nudge_line_again(self):
        self.assertTrue(self.stopfail())
        self.run_hook('hook-tool', {'tool_name': 'Bash'})
        out = self.lines(5)
        self.assertNotIn('reply failed', out)
        self.assertIn('last nudge', out)


if __name__ == '__main__':
    unittest.main()
