"""v2 U11: nightlane/dashboard_page.py — the attention-first HTML page + in-place view fragments.
Run: python3 -m unittest tests/test_dashboard_page.py"""
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
from nightlane import dashboard_page as dp  # noqa: E402
from test_dashboard_data import Fixture, NOW, dd, iso  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
from _fsutil import _r  # noqa: E402

EVIL = '<script>alert(1)</script>'


def lane(sid='S1', state='running', **kw):
    base = {'surface': sid, 'goal_name': sid, 'goal': f'/g/{sid}.md', 'progress': f'/g/{sid}-P.md', 'status': 'running',
            'state': state, 'reason': '', 'live': state != 'finished',
            'units': {'total': 4, 'done': 1, 'open': 3, 'blocked': 0, 'actionable': 3},
            'unverified': [], 'ready': ['U2'], 'next_unit': 'U2', 'next': 'U2 do it', 'next_repeats': 1, 'asks': [],
            'owner_questions': [], 'cycle': 2, 'max_cycles': 10, 'deadline': iso(NOW + 8 * 3600), 'started': None,
            'finished_at': None, 'last_activity': NOW - 60, 'heartbeat': None, 'commits': None, 'diffstat': None,
            'tokens': None, 'log_tail': [], 'chain_queue': [], 'manager': False}
    base.update(kw)
    return base


def att(key, kind, sev, since, msg='m', lane_='S1'):
    return {'key': key, 'kind': kind, 'severity': sev, 'lane': lane_, 'goal': lane_, 'since': since, 'age': 1,
            'message': msg, 'command': f'CMUX_SURFACE_ID={lane_} python3 nightlane.py resume'}


def model(**kw):
    m = {'schema': 1, 'generated_at': iso(NOW), 'generated_ts': NOW, 'state_dir': '/x',
         'supervisor': {'health': 'ok', 'age': 5, 'ts': NOW - 5, 'pid': 1, 'pid_alive': True, 'version': 'v2-u10'},
         'limits': None, 'attention': [], 'lanes': [], 'hidden_lanes': 0, 'timeline': [], 'today': {}}
    m.update(kw)
    return m


class Escaping(unittest.TestCase):
    def test_lane_and_attention_text_is_escaped(self):
        m = model(lanes=[lane(goal_name=EVIL, next=EVIL, log_tail=[EVIL], reason=EVIL, state='needs-you',
                              owner_questions=[{'id': 'U1', 'question': EVIL}])],
                  attention=[att('S1:needs_input:', 'needs_input', 0, NOW, msg=EVIL)],
                  timeline=[{'ts': NOW, 'lane': 'S1', 'goal': EVIL, 'kind': 'stall', 'cycle': 1, 'detail': EVIL}])
        page = dp.page(m)
        self.assertNotIn(EVIL, page)
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', page)

    def test_command_in_attribute_is_escaped(self):
        a = att('k', 'blocked', 0, NOW)
        a['command'] = 'x" onclick="evil()'
        page = dp.page(model(attention=[a]))
        self.assertNotIn('onclick="evil()', page)
        self.assertIn('data-copy="x&quot; onclick=&quot;evil()"', page)

    def test_views_js_cannot_close_the_script(self):
        js = dp.to_js(dp.views(model(lanes=[lane(goal_name='</script><b>')])))
        self.assertTrue(js.startswith('window.__APV='))
        self.assertNotIn('</script>', js)
        v = json.loads(js[len('window.__APV='):].rstrip().rstrip(';').replace('<\\/', '</'))
        self.assertEqual(v['lanes'][0][0], 'S1')


class EmptyStates(unittest.TestCase):
    def test_nothing_needs_you(self):
        page = dp.page(model(lanes=[lane()]))
        self.assertIn('Seni bekleyen bir şey yok', page)
        self.assertIn('Nothing needs you', page)
        self.assertIn('1 hat kendi başına çalışıyor', page)
        self.assertIn('<title>Nightlane</title>', page)

    def test_no_lanes_and_no_events(self):
        page = dp.page(model(hidden_lanes=7))
        self.assertIn('No lanes in the last 48 h', page)
        self.assertIn('7 older lanes hidden', page)
        self.assertIn('No events in the last 48 h', page)
        self.assertIn('Şu an çalışan hat yok', page)

    def test_supervisor_without_heartbeat_is_calm(self):
        m = model(supervisor={'health': 'down', 'age': None, 'ts': None, 'pid': None, 'pid_alive': None, 'version': None})
        page = dp.page(m)
        self.assertIn('No supervisor heartbeat yet', page)
        self.assertEqual(dp.banner_html(m), '')
        self.assertIn('class="banner t-bad" id="sup-banner"', page)  # present but not .on

    def test_supervisor_down_raises_banner(self):
        m = model(supervisor={'health': 'down', 'age': 9999, 'ts': NOW - 9999, 'pid': 1, 'pid_alive': False, 'version': 'v'})
        self.assertIn('supervisor is down', dp.banner_html(m))
        self.assertIn('class="banner t-bad on" id="sup-banner"', dp.page(m))


class Ordering(unittest.TestCase):
    def test_inbox_keeps_model_order_and_keys(self):
        items = [att('a:blocked:', 'blocked', 0, NOW - 50), att('b:owner_question:U1', 'owner_question', 1, NOW - 900),
                 att('c:stalled:', 'stalled', 2, NOW - 10), att('d:unverified:U3', 'unverified', 4, None)]
        page = dp.page(model(attention=items))
        pos = [page.index(f'data-key="{i["key"]}"') for i in items]
        self.assertEqual(pos, sorted(pos))
        self.assertIn('<title>(3) Nightlane</title>', page)   # unverified is not "needs you"
        self.assertIn('data-needs="3"', page)
        self.assertIn('item t-idle quiet', page)

    def test_attention_order_from_a_real_model(self):
        f = Fixture('setUp')
        f.setUp()
        f.lane('Q', 'quarantined', quarantined={'ts': NOW - 100, 'reason': 'restarts'})
        f.lane('B', 'blocked', blocked={'ts': NOW - 50, 'error': 'boom'})
        f.lane('U', 'running', goal='- [x] U1 a\n- [ ] U2 b\n')
        m = f.build()
        page = dp.page(m)
        keys = re.findall(r'<li class="item[^"]*" data-h="\w+" data-key="([^"]+)"', page)
        self.assertEqual(keys, [a['key'] for a in m['attention']])
        self.assertEqual([k.split(':')[1] for k in keys], ['blocked', 'quarantined', 'unverified'])

    def test_lanes_split_rows_and_keyed(self):
        m = model(lanes=[lane('A'), lane('Z', 'finished', live=False), lane('S', 'stalled')])
        v = dp.views(m)
        self.assertEqual([(x[0], x[2]) for x in v['lanes']], [('A', 'top'), ('Z', 'full'), ('S', 'top')])
        page = dp.page(m)
        top = page.split('id="deck-top">')[1].split('id="deck-full"')[0]
        self.assertIn('data-key="A"', top); self.assertIn('data-key="S"', top); self.assertNotIn('data-key="Z"', top)
        self.assertIn('data-g="need stalled"', page)

    def test_hash_changes_only_with_content(self):
        a, b = dp.views(model(lanes=[lane()])), dp.views(model(lanes=[lane()]))
        self.assertEqual(a['lanes'][0][1], b['lanes'][0][1])
        c = dp.views(model(lanes=[lane(cycle=3)]))
        self.assertNotEqual(a['lanes'][0][1], c['lanes'][0][1])


class Content(unittest.TestCase):
    def test_state_has_icon_word_and_color(self):
        for state in dp.STATE:
            card = dp.lane_card(lane(state=state), NOW)
            ic, tr, en, tone, _ = dp.STATE[state]
            self.assertIn(f'#i-{ic}', card); self.assertIn(tr, card); self.assertIn(en, card)
            self.assertIn(f'card t-{tone}', card)

    def test_stalled_card_says_how_long(self):
        card = dp.lane_card(lane(state='stalled', last_activity=NOW - 25 * 60), NOW)
        self.assertIn('no activity for', card)
        self.assertRegex(card, r'data-f="dur"[^>]*>25 dk</time>')

    def test_card_facts(self):
        card = dp.lane_card(lane(commits={'count': 3, 'last_ts': NOW - 120, 'recent': [{'sha': 'abc1234', 'subject': 'feat'}]},
                                 diffstat={'files': 2, 'insertions': 40, 'deletions': 5},
                                 tokens={'main': {'input': 1000, 'output': 500, 'cache_create': 500, 'cache_read': 9e9}},
                                 next_repeats=4, chain_queue=['NEXT'], manager=True), NOW)
        for want in ('<b>3</b>', '+40', '−5', '<b>2k</b>', 'same next step for 4 cycles', 'NEXT', 'manager tab', 'abc1234'):
            self.assertIn(want, card)

    def test_summary_chips_and_timeline_days(self):
        m = model(lanes=[lane('A'), lane('B', 'stalled'), lane('C', 'finished')], today={'units': 5, 'commits': 7},
                  attention=[att('B:stalled:', 'stalled', 2, NOW)],
                  timeline=[{'ts': NOW, 'lane': 'A', 'goal': 'A', 'kind': 'finish', 'cycle': 3, 'detail': 'DONE'},
                            {'ts': NOW - 86400, 'lane': 'A', 'goal': 'A', 'kind': 'start', 'cycle': 0, 'detail': ''}])
        s = dp.summary_html(m)
        self.assertIn('data-filter="need"', s); self.assertIn('data-filter="stalled"', s)
        self.assertNotIn('data-filter="limit"', s)   # zero-count optional chips are hidden
        self.assertIn('<b>5</b>', s); self.assertIn('<b>7</b>', s)
        tl = dp.timeline_html(m)
        self.assertIn('Bugün', tl); self.assertIn('Dün', tl); self.assertIn('c3', tl)

    def test_meters(self):
        m = model(limits={'five_hour': {'used_percentage': 93, 'resets_at': NOW + 3600},
                          'seven_day': {'used_percentage': 12}, 'ts': NOW, 'age': 0})
        f = dp.footer_html(m)
        self.assertIn('meter t-bad', f); self.assertIn('93%', f); self.assertIn('meter t-run', f)
        self.assertIn('No limit data', dp.footer_html(model()))

    def test_timeline_folds_long_history(self):
        ev = [{'ts': NOW - i, 'lane': 'A', 'goal': 'A', 'kind': 'cycle_end', 'cycle': i, 'detail': ''} for i in range(80)]
        tl = dp.timeline_html(model(timeline=ev))
        self.assertIn('20 older events', tl)
        self.assertEqual(tl.count('<li'), 80)


class Shell(unittest.TestCase):
    def setUp(self):
        self.page = dp.page(model(lanes=[lane()]))

    def test_offline_system_fonts_only(self):
        self.assertNotIn('fonts.googleapis', self.page)
        self.assertIsNone(re.search(r'(src|href)="https?://', self.page))
        self.assertNotIn('Orbitron', self.page)

    def test_deck_interaction_kept(self):
        p = self.page
        self.assertIn('.deck:has(.card.open){z-index:100}', p)
        peek = p.split('.card:hover,.card:focus-visible{')[1].split('}')[0]
        self.assertNotIn('scale', peek); self.assertNotIn('z-index', peek)
        self.assertIn('scale(1.32)', p.split('.card.open{')[1].split('}')[0])
        for k in ('"Escape"', '"ArrowRight"', '"ArrowLeft"', '"Enter"'):
            self.assertIn(k, p)
        self.assertNotIn('location.reload', p)

    def test_update_in_place_and_preferences(self):
        p = self.page
        self.assertIn('"status.js?t="+Date.now()', p)
        self.assertIn('setInterval(load,15000)', p)
        self.assertIn('classList.add("open")', p.split('function patch')[1])   # an open card stays open
        self.assertIn('try{return localStorage.getItem(k)}catch(e){return null}', p)
        self.assertIn('html[data-lang=tr] .en', p)
        self.assertIn('prefers-reduced-motion:reduce', p)
        self.assertIn('prefers-color-scheme:light', p)
        self.assertIn(':root[data-theme=light]', p)
        self.assertIn('@media (max-width:700px)', p)
        self.assertIn('min-height:48px', p)
        self.assertIn('age>180', p)

    def test_page_order(self):
        p = self.page
        idx = [p.index(x) for x in ('class="strip"', 'id="needs"', 'id="lanes"', 'id="timeline"', '<footer')]
        self.assertEqual(idx, sorted(idx))


class EndToEnd(Fixture):
    def test_chain_status_page_writes_the_new_page_and_views(self):
        self.lane('X', 'blocked', blocked={'ts': NOW - 5, 'error': EVIL})
        out = tempfile.mkdtemp()
        env = dict(os.environ, NIGHTLANE_STATE_DIR=self.d, NIGHTLANE_DASHBOARD_DIR=out)
        env.pop('NIGHTLANE_CHAINS_ROOT', None)
        r = subprocess.run([sys.executable, os.path.join(ROOT, 'nightlane', 'chain_status_page.py'), '--all'],
                           env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        page = _r(os.path.join(out, 'index.html'))
        self.assertIn('id="inbox"', page); self.assertIn('data-key="X:blocked:"', page)
        self.assertIn('<title>(1) Nightlane</title>', page)
        self.assertNotIn(EVIL, page)
        js = _r(os.path.join(out, 'status.js')).splitlines()
        self.assertTrue(js[0].startswith('window.__AP=') and js[1].startswith('window.__APV='))
        self.assertNotIn('</script>', ''.join(js))


if __name__ == '__main__':
    unittest.main()
