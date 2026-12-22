"""Unit tests for the nightlane section of nightlane/chain_status_page.py.
Run: python3 -m unittest tests/test_chain_status_nightlane.py"""
import importlib.util, json, os, tempfile, time, unittest
from unittest import mock
import os, sys  # noqa: E401
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _w, _wj  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location('csp', os.path.join(HERE, '..', 'nightlane', 'chain_status_page.py'))
csp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(csp)
FUTURE = time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(time.time() + 8 * 3600))  # never a fixed date


class NightlaneSection(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.d, 'supervisor'))
        env = mock.patch.dict(os.environ, {'NIGHTLANE_LANG': 'en'})  # English is the default
        env.start()
        self.addCleanup(env.stop)

    def lane(self, sid, status, goal_body='', progress='', **extra):
        goal = os.path.join(self.d, f'NIGHTLANE-{sid}.md')
        prog = os.path.join(self.d, f'NIGHTLANE-{sid}-PROGRESS.md')
        _w(goal, goal_body)
        _w(prog, progress)
        st = dict(status=status, goal=goal, progress=prog, cycle=3, max_cycles=10,
                  deadline=FUTURE, **extra)
        _wj(os.path.join(self.d, f'{sid}.json'), st)
        _w(os.path.join(self.d, f'{sid}.log'), '[x] START\n[x] cycle 3 scheduled\n')
        return goal

    def test_empty_dir_renders_nothing(self):
        self.assertEqual(csp.nightlane_section(self.d)[0], '')

    def test_missing_dir_renders_nothing(self):
        self.assertEqual(csp.nightlane_section(os.path.join(self.d, 'nope'))[0], '')

    def test_running_lane_shows_cycle_units_next_and_log(self):
        self.lane('W10', 'running', '- [x] a\n- [x] b\n- [ ] c\n- [ ] d\n',
                  '**Next: W10.0** first\n- **Next: K1b** — <admin> routes\n')
        body, live, last = csp.nightlane_section(self.d)
        self.assertTrue(live)
        self.assertGreater(last, 0)
        for s in ('Running', '>W10<', 'cycle 3/10', 'Units: 2/4 done', 'K1b', 'cycle 3 scheduled', '1 running'):
            self.assertIn(s, body)
        self.assertNotIn('W10.0', body)  # only the LAST Next line
        self.assertIn('&lt;admin&gt;', body)  # escaped
        self.assertNotIn('<admin>', body)

    def test_stalled_is_red_and_counted(self):
        self.lane('S', 'stalled')
        body, live, _ = csp.nightlane_section(self.d)
        self.assertTrue(live)
        self.assertIn('Stalled', body)
        self.assertIn('class="card step blocked"', body)
        self.assertIn('1 stalled', body)

    def test_paused_is_labelled_paused_not_finished(self):
        self.lane('P', 'paused')
        body, live, _ = csp.nightlane_section(self.d)
        self.assertTrue(live)
        self.assertIn('Paused', body); self.assertNotIn('>Done<', body)
        self.assertIn('0 running · 1 paused', body)

    def test_blocked_is_labelled_blocked_not_finished(self):
        self.lane('B', 'blocked')
        body, live, _ = csp.nightlane_section(self.d)
        self.assertTrue(live)
        self.assertIn('Blocked', body); self.assertNotIn('>Done<', body)
        self.assertIn('0 running · 1 blocked', body)

    def test_quarantined_is_labelled_not_finished(self):
        self.lane('Q', 'quarantined')
        body, live, _ = csp.nightlane_section(self.d)
        self.assertTrue(live)
        self.assertIn('Quarantined', body); self.assertNotIn('>Done<', body)
        self.assertIn('0 running · 1 quarantined', body)

    def test_old_finished_hidden_recent_finished_shown_live_first(self):
        self.lane('OLD', 'finished', finished_at='2026-01-01T00:00:00', finished_reason='model reported DONE')
        self.lane('NEW', 'finished', finished_at=time.strftime('%Y-%m-%dT%H:%M:%S'), finished_reason='max cycles reached (10)')
        self.lane('RUN', 'running')
        body, live, _ = csp.nightlane_section(self.d)
        self.assertTrue(live)
        self.assertNotIn('>OLD<', body)
        self.assertIn('1 older hidden', body)
        self.assertIn('max cycles reached (10)', body)
        self.assertLess(body.index('>RUN<'), body.index('>NEW<'))

    def test_only_finished_is_not_live(self):
        self.lane('NEW', 'finished', finished_at=time.strftime('%Y-%m-%dT%H:%M:%S'))
        body, live, _ = csp.nightlane_section(self.d)
        self.assertIn('Done', body)
        self.assertFalse(live)

    def test_queue_and_manager_marker(self):
        self.lane('A', 'running')
        _wj(os.path.join(self.d, 'supervisor', 'queue.json'), {'chains': {'A': [{'goal': '/x/NIGHTLANE-product-W11.md'}]}, 'manager_surface': 'A'})
        body = csp.nightlane_section(self.d)[0]
        self.assertIn('Queued after: product-W11', body)
        self.assertIn('manager tab', body)

    def test_corrupt_json_and_non_lane_json_skipped(self):
        _w(os.path.join(self.d, 'bad.json'), '{not json')
        _wj(os.path.join(self.d, 'other.json'), {'x': 1})
        self.lane('OK', 'running')
        body = csp.nightlane_section(self.d)[0]
        self.assertIn('>OK<', body)
        self.assertIn('1 running', body)

    def test_missing_goal_and_progress_files_do_not_crash(self):
        _wj(os.path.join(self.d, 'g.json'), {'status': 'running', 'goal': '/nope/NIGHTLANE-gone.md', 'progress': '/nope/p.md', 'cycle': 1,
                   'max_cycles': 2, 'deadline': FUTURE})
        body = csp.nightlane_section(self.d)[0]
        self.assertIn('>gone<', body)
        self.assertNotIn('Birimler', body)

    def test_cards_are_keyboard_focusable_and_staggered(self):
        self.lane('A', 'running'); self.lane('B', 'running')
        body = csp.nightlane_section(self.d)[0]
        self.assertEqual(body.count('tabindex="0"'), 2)
        self.assertIn('--i:0', body); self.assertIn('--i:1', body)
        self.assertIn('<section class="deck">', body)

    def test_full_lanes_go_to_bottom_row(self):
        self.lane('A', 'running', '- [x] a\n- [ ] b\n'); self.lane('B', 'running', '- [x] a\n- [x] b\n')
        body = csp.nightlane_section(self.d)[0]
        top, bottom = body.split('<section class="deck full">')
        self.assertIn('>A<', top); self.assertNotIn('>B<', top); self.assertIn('>B<', bottom)

    def test_hover_never_moves_sibling_cards(self):
        page = csp.page(['x'], True)
        self.assertNotIn('~ .card', page)
        self.assertIn('.deck:has(.card.open){z-index:100}', page)
        # hover is a peek only: never scales/raises, so the next card stays hoverable
        peek = page.split('.card:hover,.card:focus-visible{')[1].split('}')[0]
        self.assertNotIn('scale', peek); self.assertNotIn('z-index', peek)
        self.assertIn('scale(1.32)', page.split('.card.open{')[1].split('}')[0])
        self.assertIn('"Escape"', page); self.assertIn('"ArrowRight"', page)
        self.assertIn('scrollbar-width:none', page)

    def test_reload_waits_while_a_card_is_hovered_and_no_meta_refresh(self):
        page = csp.page(['x'], True)
        self.assertIn('.card.open,.card:hover,.card:focus-within', page)
        self.assertIn('location.reload()', page)
        self.assertNotIn('http-equiv="refresh"', page)
        self.assertNotIn('location.reload()', csp.page(['x'], False))
        self.assertIn('prefers-reduced-motion', page)
        self.assertIn('@media (max-width:700px)', page)

    def test_render_all_puts_nightlane_first(self):
        self.lane('R', 'running')
        os.environ['NIGHTLANE_STATE_DIR'] = self.d
        try:
            page = csp.render_all()
        finally:
            os.environ.pop('NIGHTLANE_STATE_DIR')
        self.assertIn('<span class="brand"><i></i>Nightlane</span>', page)
        # One project at a time; a running lane sits under "Running now", keyed by its lane id
        self.assertLess(page.index('id="tabs"'), page.index('id="projects"'))
        self.assertIn('<section class="s-now">', page)
        self.assertIn('data-key="R"', page)


if __name__ == '__main__':
    unittest.main()
