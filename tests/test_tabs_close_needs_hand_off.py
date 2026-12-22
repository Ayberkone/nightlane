"""`nightlane tabs close` never offers a finished lane whose result the
owner has not seen (no hand-off yet, not landed), and the CHANGELOG says what changed. Fake data only."""
import os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (clean NIGHTLANE_* environment)
import _changelog  # noqa: E402
from nightlane import tabs  # noqa: E402
import test_tabs_roles as w89  # noqa: E402  (module alias: its tests are not collected twice)

FIN = '2026-12-01T05:00:00'
TREE = {'windows': [{'workspaces': [
    w89.ws('workspace:20', 'UUID-L', 'fix-l', w89.surf('S-L', 'fix-l · 4/4', 'ttys020')),
]}]}


def lane(**kw):
    return dict({'status': 'finished', 'goal': '/r/NIGHTLANE-fix-l.md', 'workspace': 'UUID-L', 'backend': 'cmux',
                 'launcher': 'run', 'finished_at': FIN}, **kw)


class HandOffFirst(unittest.TestCase):
    def row(self, st, mem):
        return {r['surface']: r for r in tabs.classify(TREE, {'S-L': st}, {}, set(), mem=mem)}['S-L']

    def test_no_hand_off_yet_stays(self):
        r = self.row(lane(), {})
        self.assertEqual(r['action'], tabs.LEAVE_IT)
        self.assertIn('hand-off is not written yet', r['why'])

    def test_a_hand_off_for_an_older_finish_does_not_count(self):
        r = self.row(lane(), {'S-L': {'handoff': '2026-11-30T05:00:00'}})
        self.assertEqual(r['action'], tabs.LEAVE_IT)

    def test_hand_off_written_can_close(self):
        r = self.row(lane(), {'S-L': {'handoff': FIN}})
        self.assertEqual(r['action'], tabs.CAN_CLOSE)

    def test_a_landed_lane_needs_no_hand_off(self):
        r = self.row(lane(landed={'into': 'main', 'sha': 'abc1234def'}), {})
        self.assertEqual(r['action'], tabs.CAN_CLOSE)

    def test_without_mem_it_is_not_checked(self):
        self.assertEqual(self.row(lane(), None)['action'], tabs.CAN_CLOSE)


class Changelog(unittest.TestCase):
    def test_every_item_has_a_line(self):
        with open(os.path.join(ROOT, 'CHANGELOG.md'), encoding='utf-8') as f:
            text = f.read()
        for needle in ('W125', 'W130: finished lane tabs close themselves', 'close_finished_tabs = false',
                       'W130: `nightlane tabs close` clears older nights', 'W131: nightlane never re-tiles',
                       'W131: your own cmux groups'):
            self.assertTrue(_changelog.has(text, needle), needle)

    def test_the_off_switch_is_documented(self):
        with open(os.path.join(ROOT, 'docs', 'reference', 'configuration.md'), encoding='utf-8') as f:
            self.assertIn('NIGHTLANE_CLOSE_FINISHED_TABS', f.read())


if __name__ == '__main__':
    unittest.main()
