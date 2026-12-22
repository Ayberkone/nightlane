"""The progress bar is back — the manager workspace's bar is the combined units of the
project's tiled lanes; each tiled lane's pill carries a text bar."""
import json, os, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _w  # noqa: E402
from nightlane import backends, core  # noqa: E402
from nightlane.backends import cmux_split, cmux_tile  # noqa: E402
from nightlane.backends.cmux import CmuxBackend  # noqa: E402
import subprocess  # noqa: E402


class Bar(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.sd = os.path.join(self.tmp, '.nightlane', 'state')
        os.makedirs(self.sd)
        p = mock.patch.dict(os.environ, {'HOME': self.tmp, 'NIGHTLANE_STATE_DIR': self.sd}); p.start()
        self.addCleanup(p.stop)
        os.environ.pop('NIGHTLANE_CMUX_LAYOUT', None)
        p = mock.patch.object(core, 'STATE_DIR', self.sd); p.start(); self.addCleanup(p.stop)
        self.argv = []
        self.b = CmuxBackend()
        self.b.run = lambda *a, timeout=None: (self.argv.append(list(a)), subprocess.CompletedProcess(a, 0, 'OK', ''))[1]
        self.n = 0

    def lane(self, name, ws='workspace:1', layout='tile'):
        """Record a lane the way cmux_tile/_open does → its UUID surface."""
        self.n += 1
        d = cmux_split.load()
        ids = [f'UUID-{name}', f'surface:{10 + self.n}']
        rec = {'start': 'UUID-MGR', 'pane': f'pane:{self.n}', 'workspace': ws, 'key': f'nightlane:{name}',
               'ids': ids, 'n': self.n}
        if layout:
            rec['layout'] = layout
        for i in ids:
            d['lanes'][i] = dict(rec)
        cmux_split.save(d)
        return ids[0]

    def verbs(self, *v):
        return [c for c in self.argv if c[0] in v]

    def paint(self, s, done, total, ws='UUID-WS1'):
        return self.b.set_status(ws, f'running · {s} · U {done}/{total} · c 8/20', progress=done / total,
                                 label=f'{done}/{total} units', target=s)

    # ---- the text bar
    def test_text_bar(self):
        self.assertEqual(cmux_tile.text_bar(0, 8), '▱▱▱▱▱')
        self.assertEqual(cmux_tile.text_bar(3, 8), '▰▰▱▱▱')
        self.assertEqual(cmux_tile.text_bar(5, 8), '▰▰▰▱▱')
        self.assertEqual(cmux_tile.text_bar(8, 8), '▰▰▰▰▰')
        self.assertEqual(cmux_tile.text_bar(1, 0), '')

    def test_pill_of_a_tiled_lane_carries_the_text_bar(self):
        for done, want in ((0, '▱▱▱▱▱ U 0/8'), (3, '▰▰▱▱▱ U 3/8'), (8, '▰▰▰▰▰ U 8/8')):
            self.argv.clear()
            s = self.lane(f'l{done}')
            self.paint(s, done, 8)
            st = self.verbs('set-status')[0]
            self.assertEqual(st[1], f'nightlane:l{done}')
            self.assertEqual(st[2], f'running · {s} · {want} · c 8/20')

    def test_pill_without_units_has_no_bar(self):
        s = self.lane('a')
        self.b.set_status('UUID-WS1', 'running · a · c 1/20', target=s)
        self.assertEqual(self.verbs('set-status')[0][2], 'running · a · c 1/20')
        self.assertEqual(self.verbs('set-progress'), [])

    # ---- the manager workspace's combined bar
    def progress(self):
        c = self.verbs('set-progress', 'clear-progress')[-1]
        if c[0] == 'clear-progress':
            return ('clear', c[c.index('--workspace') + 1])
        return (c[1], c[c.index('--label') + 1], c[c.index('--workspace') + 1])

    def test_one_lane_bar_is_its_units(self):
        s = self.lane('a')
        self.paint(s, 5, 8)
        self.assertEqual(self.progress(), ('0.625', '5/8 units', 'UUID-WS1'))

    def test_three_lanes_bar_is_the_sum(self):
        a, b, c = self.lane('a'), self.lane('b'), self.lane('c')
        self.paint(a, 5, 8); self.paint(b, 4, 7); self.paint(c, 5, 10)
        self.assertEqual(self.progress(), ('0.560', '3 lanes · 14/25 units', 'UUID-WS1'))
        self.paint(a, 6, 8)  # a later paint replaces that lane's units, never adds twice
        self.assertEqual(self.progress()[1], '3 lanes · 15/25 units')

    def test_lanes_of_another_workspace_do_not_count(self):
        a, other = self.lane('a'), self.lane('o', ws='workspace:7')
        self.paint(other, 1, 4, ws='UUID-WS7')
        self.paint(a, 5, 8)
        self.assertEqual(self.progress(), ('0.625', '5/8 units', 'UUID-WS1'))

    def test_clear_drops_the_lane_and_clears_the_bar_when_none_run(self):
        a, b = self.lane('a'), self.lane('b')
        self.paint(a, 5, 8); self.paint(b, 1, 2)
        self.argv.clear()
        self.b.clear_status('UUID-WS1', target=a)
        self.assertEqual([c[1] for c in self.verbs('clear-status')], ['nightlane:a'])  # the manager's pill stays
        self.assertEqual(self.progress(), ('0.500', '1/2 units', 'UUID-WS1'))
        self.b.clear_status('UUID-WS1', target=b)
        self.assertEqual(self.progress(), ('clear', 'UUID-WS1'))
        self.assertEqual(len(self.verbs('set-progress')), 1)

    def test_finished_lane_state_never_counts(self):
        a, b = self.lane('a'), self.lane('b')
        self.paint(a, 5, 8)
        _w(os.path.join(self.sd, 'UUID-a.json'), json.dumps({'status': 'done'}))  # finished, pill never cleared
        self.paint(b, 1, 2)
        self.assertEqual(self.progress(), ('0.500', '1/2 units', 'UUID-WS1'))

    def test_zero_lanes_clear_the_bar(self):
        s = self.lane('a')
        self.b.clear_status('UUID-WS1', target=s)
        self.assertEqual(self.progress(), ('clear', 'UUID-WS1'))

    # ---- other layouts unchanged
    def test_stack_lane_keeps_no_bar_and_no_text_bar(self):
        s = self.lane('a', layout=None)
        self.paint(s, 5, 8)
        self.assertEqual(self.verbs('set-progress', 'clear-progress'), [])
        self.assertNotIn('▰', self.verbs('set-status')[0][2])

    def test_workspace_lane_keeps_a_real_bar(self):
        self.b.set_status('UUID-WS9', 'running · own · U 5/8 · c 1/20', progress=5 / 8, label='5/8 units',
                          target='UUID-OWN')
        st = self.verbs('set-status')[0]
        self.assertEqual(st[1], self.b.status_key)
        self.assertNotIn('▰', st[2])
        self.assertEqual(self.progress(), ('0.625', '5/8 units', 'UUID-WS9'))

    def test_core_sidebar_paints_a_tiled_lane(self):
        s = self.lane('batch-tabs')
        goal = os.path.join(self.tmp, 'NIGHTLANE-batch-tabs.md'); _w(goal, '- [x] U1 a\n- [ ] U2 b\n')
        backends.use(self.b); self.addCleanup(backends.use, None)
        with mock.patch.dict(os.environ, NIGHTLANE_CMUX_SIDEBAR='1'):
            st = {'goal': goal, 'status': 'running', 'cycle': 3, 'max_cycles': 20, 'workspace': 'UUID-WS1',
                  'backend': 'cmux'}
            self.assertTrue(core.sidebar(st, s))
        self.assertIn('▰▰▰▱▱ U 1/2 · c 3/20', self.verbs('set-status')[0][2])
        self.assertEqual(self.progress(), ('0.500', '1/2 units', 'UUID-WS1'))


if __name__ == '__main__':
    unittest.main()
