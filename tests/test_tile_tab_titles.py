"""A tiled lane's tab title starts `<short name> · d/t` and is put back on the supervisor
tick when Claude retitles it — lane tabs only."""
import json, os, subprocess, sys, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _w  # noqa: E402
from nightlane import core, supervisor  # noqa: E402
from nightlane.backends import cmux_split, cmux_tile  # noqa: E402
import test_tile_not_stack as u2  # noqa: E402


class TitledCmux(u2.FakeCmux):
    """FakeCmux that also keeps surface titles and answers `rename-tab --surface S -- title`."""

    def run(self, *a, timeout=None):
        a = list(a)
        if a[0] == 'rename-tab':
            self.calls.append(a)
            s = a[a.index('--surface') + 1]
            for w in self.wss():
                for p in w['panes']:
                    for x in p['surfaces']:
                        if s in (x['id'], x['ref']):
                            x['title'] = a[-1]
                            return subprocess.CompletedProcess(a, 0, 'OK', '')
            return subprocess.CompletedProcess(a, 1, '', 'Error: no such tab')
        if a[0] in ('set-status', 'set-progress', 'clear-progress', 'clear-status'):
            self.calls.append(a)
            return subprocess.CompletedProcess(a, 0, 'OK', '')
        return super().run(*a, timeout=timeout)

    def title(self, sid):
        for w in self.wss():
            for p in w['panes']:
                for x in p['surfaces']:
                    if sid in (x['id'], x['ref']):
                        return x.get('title')

    def retitle(self, sid, title):  # what Claude does when it names the tab after its topic
        for w in self.wss():
            for p in w['panes']:
                for x in p['surfaces']:
                    if sid in (x['id'], x['ref']):
                        x['title'] = title


class Titles(u2.Tile):
    def fake(self, *extra):
        ws = u2.ws_node('workspace:1', 'UUID-WS1', [u2.pane(1, 'MGR')], u2.leaf(1))
        self.cm = TitledCmux([ws, *extra])
        self.cm.retitle('UUID-MGR', 'manager chat')
        from nightlane.backends.cmux import CmuxBackend
        self.b = CmuxBackend(); self.b.run = self.cm.run
        return self.cm

    def lane(self, name='mailtester-4'):
        self.manager()
        if not hasattr(self, 'cm'):
            self.fake()
        return self.open(name=name)

    def paint(self, s, done, total):
        self.b.set_status('UUID-WS1', f'running · x · U {done}/{total} · c 8/20', progress=done / total,
                          label=f'{done}/{total} units', target=s)

    def renames(self):
        return self.cm.verbs('rename-tab')

    # ---- the title
    def test_lane_title(self):
        rec = {'key': 'nightlane:mailtester-4', 'ids': ['UUID-1', 'surface:1']}
        self.assertEqual(cmux_tile.lane_title(rec), 'mailtester-4')
        self.assertEqual(cmux_tile.lane_title(dict(rec, units=[5, 8])), 'mailtester-4 · 5/8')
        self.assertEqual(cmux_tile.lane_title(dict(rec, units=[0, 0])), 'mailtester-4')
        self.assertIsNone(cmux_tile.lane_title({'key': 'nightlane:UUID-1', 'ids': ['UUID-1']}))  # no name given
        self.assertIsNone(cmux_tile.lane_title({'key': 'nightlane:surface:7', 'ids': ['UUID-1']}))

    def test_a_new_tile_is_named_at_once(self):
        s = self.lane()
        self.assertEqual(self.cm.title(s), 'mailtester-4')
        self.assertEqual(self.renames()[0][-2:], ['--', 'mailtester-4'])

    # ---- put back on the tick
    def test_claude_retitle_is_put_back_with_units(self):
        s = self.lane()
        self.paint(s, 5, 8)
        self.cm.retitle(s, '✳ Nightlane tile fix')
        self.assertEqual(cmux_tile.keep_titles(self.b), [s])
        self.assertEqual(self.cm.title(s), 'mailtester-4 · 5/8')

    def test_a_right_title_is_left_alone(self):
        s = self.lane()
        self.paint(s, 5, 8)
        cmux_tile.keep_titles(self.b)
        n = len(self.renames())
        self.assertEqual(cmux_tile.keep_titles(self.b), [])
        self.cm.retitle(s, 'mailtester-4 · 5/8 · something')  # starts with it → fine
        self.assertEqual(cmux_tile.keep_titles(self.b), [])
        self.assertEqual(len(self.renames()), n)

    def test_new_units_rename_once(self):
        s = self.lane()
        self.paint(s, 5, 8)
        cmux_tile.keep_titles(self.b)
        self.paint(s, 6, 8)
        self.assertEqual(cmux_tile.keep_titles(self.b), [s])
        self.assertEqual(self.cm.title(s), 'mailtester-4 · 6/8')
        self.assertEqual(cmux_tile.keep_titles(self.b), [])

    def test_only_lane_tabs_are_renamed(self):
        other = u2.ws_node('workspace:2', 'UUID-WS2', [u2.pane(2, 'CHAT', 'SHELL')], u2.leaf(2))
        self.fake(other)
        self.cm.retitle('UUID-CHAT', 'owner chat')
        a = self.lane('lane-a')
        b = self.lane('lane-b')
        for s in (a, b):
            self.cm.retitle(s, 'Nightlane …')
        cmux_tile.keep_titles(self.b)
        touched = {c[c.index('--surface') + 1] for c in self.renames()}
        self.assertEqual(touched, {a, b})
        self.assertEqual(self.cm.title('UUID-MGR'), 'manager chat')
        self.assertEqual(self.cm.title('UUID-CHAT'), 'owner chat')

    def test_a_finished_lane_is_not_renamed(self):
        s = self.lane()
        self.cm.retitle(s, 'done topic')
        rec = cmux_split.lane(s)
        for i in rec['ids']:
            _w(os.path.join(self.sd, f'{i}.json'), json.dumps({'status': 'done'}))
        self.assertEqual(cmux_tile.keep_titles(self.b), [])

    def test_stacked_lanes_are_not_touched(self):
        self.fake()
        d = cmux_split.load()
        d['lanes']['UUID-MGR'] = {'key': 'nightlane:old', 'ids': ['UUID-MGR'], 'workspace': 'workspace:1'}
        cmux_split.save(d)
        self.assertEqual(cmux_tile.keep_titles(self.b), [])
        self.assertEqual(self.cm.verbs('tree'), [])  # no tiled lane → not even a tree read

    def test_a_tab_gone_from_the_tree_is_skipped(self):
        s = self.lane()
        self.b.close_tab(s)
        self.assertEqual(cmux_tile.keep_titles(self.b), [])


for _n in dir(u2.Tile):  # Titles borrows Tile's sandbox only; U2's own tests run in test_tile_not_stack
    if _n.startswith('test_') and _n not in Titles.__dict__:
        setattr(Titles, _n, None)


class Tick(unittest.TestCase):
    """supervisor.tend_lane_tabs (titles + the self-heal, one tree read)."""

    def test_no_shared_lane_reads_nothing(self):
        with mock.patch.object(supervisor, 'bk') as bk, mock.patch.object(cmux_split, 'lane', return_value=None):
            self.assertEqual(supervisor.tend_lane_tabs([('S1', {'status': 'running'})], {}), [])
        bk.assert_not_called()

    def test_no_tiled_lane_reads_nothing(self):
        # stack/workspace layout and no tiled lane: no titles to keep, no healing → no backend, no tree read
        with mock.patch.object(supervisor, 'bk') as bk, \
                mock.patch.object(cmux_split, 'lane', return_value={'surface': 'surface:1'}), \
                mock.patch.object(cmux_split, 'layout', return_value='stack'), \
                mock.patch.object(cmux_split, '_tree') as tr:
            self.assertEqual(supervisor.tend_lane_tabs([('S1', {'status': 'running'})], {}), [])
        bk.assert_not_called()
        tr.assert_not_called()

    def test_a_tiled_running_lane_keeps_titles_once(self):
        b = mock.Mock(); b.name = 'cmux'
        tree = {'windows': []}
        with mock.patch.object(supervisor, 'bk', return_value=b), \
                mock.patch.object(cmux_split, 'lane', return_value={'layout': 'tile'}), \
                mock.patch.object(cmux_split, '_tree', return_value=tree) as tr, \
                mock.patch.object(cmux_tile, 'heal', return_value=[]), \
                mock.patch.object(cmux_tile, 'keep_titles', return_value=['S1']) as kt:
            self.assertEqual(supervisor.tend_lane_tabs([('S1', {'status': 'running'}),
                                                        ('S2', {'status': 'running'})], {}), ['S1'])
        kt.assert_called_once_with(b, tree)
        tr.assert_called_once()

    def test_finished_lane_or_other_backend_does_nothing(self):
        b = mock.Mock(); b.name = 'tmux'
        with mock.patch.object(supervisor, 'bk', return_value=b), \
                mock.patch.object(cmux_split, 'lane', return_value={'layout': 'tile'}), \
                mock.patch.object(cmux_tile, 'keep_titles') as kt:
            self.assertEqual(supervisor.tend_lane_tabs([('S1', {'status': 'done'})], {}), [])
            self.assertEqual(supervisor.tend_lane_tabs([('S1', {'status': 'running'})], {}), [])
        kt.assert_not_called()

    def test_tick_calls_it_after_the_pills(self):
        import inspect
        src = inspect.getsource(supervisor.tick)
        self.assertLess(src.index('refresh_sidebar('), src.index('tend_lane_tabs('))


if __name__ == '__main__':
    unittest.main()
