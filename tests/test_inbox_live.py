"""The Answer button sends (2 Dec): the supervisor keeps the loopback inbox server up while lanes run, and the static
file hands off to it. And an **Ask:** the owner answered closes once a later `##` block follows it."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, sys, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from nightlane import dashboard_page, dashboard_serve as ds, goalfile  # noqa: E402
import test_inbox_serve_and_notify as u6  # noqa: E402

ASK = 'may the win-back mail go to the 106 buyers? (recommended: yes, 50/day)'
TWO = f'''# sales progress

## Cycle 1 — 1 Dec 2026 — S0 measure
- Result: measured
### Plan for the next cycles
- S1 first

## Run 2 cycle 1 — 2 Dec 2026 — S4 mail-tester 10/10
- **Ask:** {ASK}
**Next:** send batch 1 when the owner says yes
'''
ANSWERED = TWO + '''
## 2 Dec 11:56 — manager tab: S4 batch 1 SENT (50/50)
- Owner said yes; sent 50, failed 0.
**Next:** batch 2 on 3 Dec
'''


class Blocks(unittest.TestCase):
    def test_a_double_hash_file_has_one_block_per_heading(self):
        p = goalfile.parse_progress_text(TWO)
        self.assertEqual([e['head'][:12] for e in p['entries']], ['Cycle 1 — 1 ', 'Run 2 cycle '])
        self.assertEqual(p['asks'], [ASK])

    def test_an_answered_ask_closes_when_a_later_block_follows(self):
        p = goalfile.parse_progress_text(ANSWERED)
        self.assertEqual(p['asks'], [])
        self.assertEqual(p['entries'][-1]['head'][:6], '2 Dec ')

    def test_triple_hash_files_parse_as_before(self):
        text = '# p\n\n## Progress\n\n### 1 Dec cycle 1 — U1\n- **Ask:** old?\n\n### 1 Dec cycle 2 — U2\n- **Ask:** new?\n'
        p = goalfile.parse_progress_text(text)
        self.assertEqual(len(p['entries']), 2)
        self.assertEqual(p['asks'], ['new?'])

    def test_ask_none_is_no_question(self):
        for empty in ('none.', 'None', 'n/a', '-', '— none (all decided)', 'nothing for the owner'):
            self.assertEqual(goalfile.parse_progress_text(f'### 1 Dec cycle 1 — U1\n**Ask:** {empty}\n')['asks'], [])
        self.assertEqual(goalfile.parse_progress_text('### 1 Dec cycle 1 — U1\n**Ask:** no coupon, or 10%?\n')['asks'],
                         ['no coupon, or 10%?'])


class KeepUp(u6.State):
    def setUp(self):
        super().setUp()
        ds._KEPT['tried'] = 0.0
        p = mock.patch.dict(os.environ, {'NIGHTLANE_INBOX_SERVER': '1'})
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(ds._KEPT.__setitem__, 'tried', 0.0)
        self.started = []

    def start(self, port):
        self.started.append(port)
        return 4242

    def test_starts_once_then_waits_before_trying_again(self):
        with mock.patch.object(ds, '_port_free', lambda p: True):
            self.assertIsNone(ds.keep_up(at=1000.0, starter=self.start))
            ds.keep_up(at=1010.0, starter=self.start)
            self.assertEqual(self.started, [ds.DEFAULT_PORT])
            ds.keep_up(at=1000.0 + ds.KEEP_UP_RETRY + 1, starter=self.start)
        self.assertEqual(len(self.started), 2)

    def test_a_running_server_is_left_alone(self):
        ds.record('127.0.0.1', 8765, pid=4242)
        info = ds.keep_up(at=1000.0, starter=self.start, alive=lambda pid: True, probe=lambda i: True)
        self.assertEqual(info['port'], 8765)
        self.assertEqual(self.started, [])

    def test_port_taken_picks_any_free_port(self):
        with mock.patch.object(ds, '_port_free', lambda p: False):
            ds.keep_up(at=1000.0, starter=self.start)
        self.assertEqual(self.started, [0])

    def test_off_switch(self):
        with mock.patch.dict(os.environ, {'NIGHTLANE_INBOX_SERVER': '0'}):
            self.assertIsNone(ds.keep_up(at=1000.0, starter=self.start))
        self.assertEqual(self.started, [])

    def test_live_url_needs_a_live_pid(self):
        ds.record('127.0.0.1', 8765, pid=4242)
        self.assertEqual(ds.live_url(alive=lambda pid: False), '')
        self.assertTrue(ds.live_url(alive=lambda pid: True).startswith('http://127.0.0.1:8765'))


class HandOff(unittest.TestCase):
    MODEL = {'generated_ts': 1796200000, 'lanes': [], 'live_url': 'http://127.0.0.1:8765/'}

    def test_the_static_file_carries_the_live_link(self):
        html = dashboard_page.page(dict(self.MODEL))
        self.assertIn('data-live="http://127.0.0.1:8765/"', html)
        self.assertIn('hop(R.dataset.live)', html)
        self.assertEqual(dashboard_page.views(dict(self.MODEL))['live'], 'http://127.0.0.1:8765/')

    def test_a_served_page_never_hands_off(self):
        for mode in ('write', 'read'):
            self.assertIn('data-live=""', dashboard_page.page(dict(self.MODEL), mode=mode, write_token='t'))


if __name__ == '__main__':
    unittest.main()
