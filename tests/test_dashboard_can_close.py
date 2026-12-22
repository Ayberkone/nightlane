"""The dashboard shows the "can close" tabs with their reason, as information only (no close button)."""
import os, sys, tempfile, time, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (clean NIGHTLANE_* environment, dashboard tabs off)
from _fsutil import _w, _wj  # noqa: E402
from nightlane import dashboard_data as dd, dashboard_page as dp, tabs  # noqa: E402
import test_tabs_roles as w89  # noqa: E402  (the fake cmux tree)

NOW = time.time()


class CanClose(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.d, 'supervisor'))
        _wj(os.path.join(self.d, 'supervisor', 'queue.json'), w89.Q)
        for sid, st in w89.LANES.items():
            g = os.path.join(self.d, os.path.basename(st['goal']))
            _w(g, '- [x] U1 a. done: abc1234\n')
            _wj(os.path.join(self.d, sid + '.json'), dict(st, goal=g, cycle=2, max_cycles=5,
                                                         finished_at=time.strftime('%Y-%m-%dT%H:%M:%S')))

    def build(self, tree=w89.TREE):
        with mock.patch.dict(os.environ, {'NIGHTLANE_DASH_TABS': 'on'}), \
                mock.patch.object(tabs, '_tree', return_value=tree) as t, \
                mock.patch.object(tabs, 'claude_ttys', side_effect=AssertionError('no ps')):
            m = dd.build(self.d, NOW)
        self.assertEqual(t.call_count, 1)
        return m

    def test_model_lists_only_the_can_close_tabs_with_why(self):
        cc = self.build()['can_close']
        self.assertEqual([r['surface'] for r in cc], ['S-FIN5'])
        self.assertEqual(cc[0]['title'], 'docs')
        self.assertIn('finished', cc[0]['why'])

    def test_page_shows_the_row_and_reason_without_a_close_action(self):
        m = self.build()
        html = dp.page(m)
        frag = dp.closable_html(m)
        self.assertIn('docs', frag)
        self.assertIn('finished', frag)
        self.assertIn(frag, html)
        self.assertNotIn('<button', frag)
        self.assertNotIn('onclick', frag)
        self.assertNotIn('data-cmd', frag)
        self.assertNotIn(w89.SECRET, html)
        self.assertNotIn(w89.SECRET, repr(m))
        self.assertIn(frag, dp.views(m)['footer'])  # the live-patched part carries it too

    def test_no_tree_no_rows(self):
        self.assertEqual(self.build(tree=None)['can_close'], [])
        self.assertEqual(dp.closable_html({'can_close': []}), '')

    def test_off_by_default_in_the_suite(self):
        with mock.patch.object(tabs, '_tree', side_effect=AssertionError('cmux read')):
            self.assertEqual(dd.build(self.d, NOW)['can_close'], [])


if __name__ == '__main__':
    unittest.main()
