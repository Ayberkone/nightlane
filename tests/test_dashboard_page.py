"""Wave 6: nightlane/dashboard_page.py — Needs you and Suggested next for every project, then one project at a time:
running, done, activity (fix-inbox U4 reordered it; tests/test_inbox_u4.py covers the new sections).
Run: python3 -m unittest tests/test_dashboard_page.py"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
from nightlane import dashboard_page as dp  # noqa: E402
from test_dashboard_data import Fixture, NOW, dd, iso  # noqa: E402
from _fsutil import _r  # noqa: E402

EVIL = '<script>alert(1)</script>'
SHOP = {'key': '/r/shop', 'name': 'shop', 'path': '/r/shop'}
API = {'key': '/r/api', 'name': 'api', 'path': '/r/api'}


def lane(sid='S1', state='running', **kw):
    phase = kw.pop('phase', 'now' if state != 'finished' else 'done')
    base = {'surface': sid, 'goal_name': sid, 'goal': f'/g/{sid}.md', 'progress': f'/g/{sid}-P.md',
            'status': 'running' if phase == 'now' else 'finished', 'state': state, 'reason': '', 'live': phase == 'now',
            'units': {'total': 4, 'done': 1, 'open': 3, 'blocked': 0, 'actionable': 3},
            'unverified': [], 'ready': ['U2'], 'next_unit': 'U2', 'next': 'U2 do it', 'next_repeats': 1, 'asks': [],
            'owner_questions': [], 'cycle': 2, 'max_cycles': 10, 'deadline': iso(NOW + 8 * 3600), 'started': None,
            'finished_at': None, 'last_activity': NOW - 60, 'heartbeat': None, 'commits': None, 'diffstat': None,
            'tokens': None, 'log_tail': [], 'chain_queue': [], 'manager': False, 'claimed': [], 'claimed_sha': {},
            'project': SHOP, 'branch': f'nightlane/{sid}', 'main_branch': 'main', 'worktree': True, 'merged': None,
            'repo': f'/r/shop-{sid}', 'run_units': [], 'superseded': False, 'phase': phase}
    base.update(kw)
    return base


def unit(uid, ok=True, sha='4e865a1', title='Do the thing'):
    return {'id': uid, 'title': f'{uid} {title}', 'status': 'VERIFIED' if ok else 'CLAIMED', 'sha': sha if ok else '',
            'subject': title, 'size': {'files': 2, 'insertions': 12, 'deletions': 3} if ok else None,
            'missing': None if ok else 'deadbee is not a commit of this run'}


def model(**kw):
    m = {'schema': 1, 'generated_at': iso(NOW), 'generated_ts': NOW, 'state_dir': '/x',
         'supervisor': {'health': 'ok', 'age': 5, 'ts': NOW - 5, 'pid': 1, 'pid_alive': True, 'version': 'v2-u10'},
         'limits': None, 'attention': [], 'lanes': [], 'hidden_lanes': 0, 'timeline': [], 'today': {},
         'projects': [dict(SHOP, now=0, review=0, done=0, last=NOW)]}
    m.update(kw)
    return m


def section(html, cls):
    """The HTML of one <section class="cls"> ('' when absent)."""
    m = re.search(rf'<section class="{cls}">(.*?)</section>', html, re.S)
    return m.group(1) if m else ''


class Escaping(unittest.TestCase):
    def test_lane_text_is_escaped_everywhere(self):
        lanes = [lane('A', goal_name=EVIL, next=EVIL, reason=EVIL, state='blocked'),
                 lane('B', 'finished', phase='review', goal_name=EVIL, asks=[EVIL], merged=False,
                      run_units=[unit('U1', title=EVIL)]),
                 lane('C', 'finished', goal_name=EVIL, run_units=[unit('U1', title=EVIL)])]
        m = model(lanes=lanes, timeline=[{'ts': NOW, 'lane': 'A', 'goal': EVIL, 'project': SHOP['key'], 'kind': 'stall',
                                          'cycle': 1, 'detail': EVIL}])
        page = dp.page(m)
        self.assertNotIn(EVIL, page)
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', page)

    def test_command_in_attribute_is_escaped(self):
        html = dp.copy_cmd('x" onclick="evil()')
        self.assertNotIn('onclick="evil()', html)
        self.assertIn('data-copy="x&quot; onclick=&quot;evil()"', html)

    def test_views_js_cannot_close_the_script(self):
        js = dp.to_js(dp.views(model(lanes=[lane(goal_name='</script><b>')])))
        self.assertTrue(js.startswith('window.__APV='))
        self.assertNotIn('</script>', js)
        v = json.loads(js[len('window.__APV='):].rstrip().rstrip(';').replace('<\\/', '</'))
        self.assertEqual(v['projects'][0][0], 'shop')

    def test_inline_code_in_titles(self):
        html = dp.units_html(lane(run_units=[unit('U1', title='Add `greet()` <b>')]))
        self.assertIn('<code>greet()</code> &lt;b&gt;', html)


class Projects(unittest.TestCase):
    def test_lanes_of_two_projects_never_mix(self):
        m = model(lanes=[lane('A'), lane('B', project=API)],
                  projects=[dict(SHOP, now=1, review=0, done=0, last=NOW), dict(API, now=1, review=0, done=0, last=NOW)])
        v = dp.views(m)
        self.assertEqual([p[0] for p in v['projects']], ['shop', 'api'])
        shop, api = v['projects'][0][2], v['projects'][1][2]
        self.assertIn('>A<', shop); self.assertNotIn('>B<', shop)
        self.assertIn('>B<', api); self.assertNotIn('>A<', api)
        self.assertEqual(v['tabs'].count('class="tab"'), 2)
        page = dp.page(m)
        self.assertIn('<div class="proj" data-p="shop"', page)
        self.assertIn('<div class="proj" data-p="api" data-h=', page)
        self.assertRegex(page, r'data-p="api" data-h="\w+" hidden>')  # only the first is shown before the JS runs

    def test_one_project_has_no_tabs(self):
        self.assertEqual(dp.views(model(lanes=[lane()]))['tabs'], '')

    def test_tab_counts_what_needs_you(self):
        # fix-inbox U4: the count is the Needs-you cards (a branch left to merge is "ready to land" in Done, not a card)
        att = [{'key': 'A:stalled:', 'kind': 'stalled', 'lane': 'A', 'goal': 'A', 'project': SHOP['key'], 'since': NOW,
                'message': 'm', 'command': 'x'},
               {'key': 'A:limit:', 'kind': 'limit', 'lane': 'A', 'goal': 'A', 'project': SHOP['key'], 'since': NOW,
                'message': 'm', 'command': 'x'}]
        m = model(lanes=[lane('A', 'stalled'), lane('B', 'finished', phase='review', merged=False), lane('C')],
                  attention=att,
                  projects=[dict(SHOP, now=2, review=1, done=0, last=NOW), dict(API, now=0, review=0, done=0, last=NOW)])
        self.assertEqual(dp.needs_you(m), 2)
        self.assertEqual(dp.needs_you(m, API['key']), 0)
        self.assertIn('<span class="n">2</span>', dp.tabs_html(m))
        self.assertIn('class="live"', dp.tabs_html(m))

    def test_timeline_is_per_project(self):
        ev = [{'ts': NOW, 'lane': 'A', 'goal': 'a-goal', 'project': SHOP['key'], 'kind': 'stall', 'cycle': 1, 'detail': ''},
              {'ts': NOW, 'lane': 'B', 'goal': 'b-goal', 'project': API['key'], 'kind': 'stall', 'cycle': 1, 'detail': ''}]
        html = dp.timeline_html(model(timeline=ev), SHOP['key'])
        self.assertIn('a-goal', html)
        self.assertNotIn('b-goal', html)

    def test_no_lanes_at_all(self):
        v = dp.views(model(projects=[]))
        self.assertEqual(v['projects'], [])
        self.assertIn('nightlane &quot;&lt;task&gt;&quot;', v['empty'])  # fix-first-run U8: the task form
        self.assertIn('nightlane &quot;&lt;task&gt;&quot;', dp.page(model(projects=[])))  # U8


class Sections(unittest.TestCase):
    def html(self, *lanes, **kw):
        return dp.project_html(model(lanes=list(lanes), **kw), SHOP)

    def test_order_and_all_clear(self):
        # fix-inbox U4: kept on purpose. The old "All clear" line is now one empty line per section: Needs you (for
        # every project, in #inbox) and Running (per project); a busy project shows neither.
        h = self.html(lane('A'), lane('B', 'finished', phase='review', merged=False), lane('C', 'finished'))
        idx = [h.index(x) for x in ('class="s-now"', 'class="s-done"', 'class="act"')]
        self.assertEqual(idx, sorted(idx))
        self.assertNotIn('Nothing is running in this project.', h)
        self.assertNotIn('All clear', h)
        clear = self.html(lane('C', 'finished'))
        self.assertIn('Nothing is running in this project.', clear)
        self.assertIn('Nothing needs you.', dp.inbox_html(model(lanes=[lane('C', 'finished')])))
        a = {'key': 'A:stalled:', 'kind': 'stalled', 'lane': 'A', 'goal': 'A', 'project': SHOP['key'], 'since': NOW,
             'message': 'm', 'command': 'x'}
        busy = dp.inbox_html(model(lanes=[lane('A', 'stalled')], attention=[a]))
        self.assertNotIn('Nothing needs you.', busy)

    def test_order_and_empty_sections(self):
        h = self.html(lane('A'), lane('B', 'finished', phase='review', merged=False), lane('C', 'finished'))
        idx = [h.index(x) for x in ('class="s-now"', 'class="s-done"', 'class="act"')]
        self.assertEqual(idx, sorted(idx))
        done = h[h.index('class="s-done"'):]
        self.assertLess(done.index('data-key="B"'), done.index('data-key="C"'))  # ready to land first
        clear = self.html(lane('C', 'finished'))
        self.assertIn('Nothing is running in this project.', clear)  # fix-inbox U4: an empty section says so

    def test_stuck_lanes_come_first(self):
        h = section(self.html(lane('A', last_activity=NOW - 5), lane('B', 'stalled', last_activity=NOW - 1800)), 's-now')
        self.assertLess(h.index('>B<'), h.index('>A<'))
        self.assertIn('Stuck', h)
        self.assertIn('no activity for', h)

    def test_running_card(self):  # fix-inbox U4: one row, the rest when opened
        h = dp.now_card(model(), lane(next='U2 — add `x`', units={'total': 4, 'done': 2},
                                      commits={'count': 2, 'last_ts': NOW - 300}), NOW)
        self.assertIn('working on', h); self.assertIn('<code>x</code>', h)
        self.assertIn('2 of 4 units proven by git', h)
        self.assertIn('aria-valuenow="50"', h)
        self.assertIn('until ', h); self.assertIn('last commit', h)
        self.assertIn('no commit yet', dp.now_card(model(), lane(), NOW))

    def test_problem_card_shows_its_fix(self):
        a = {'key': 'A:stalled:', 'kind': 'stalled', 'severity': 2, 'lane': 'A', 'goal': 'A', 'since': NOW,
             'message': 'm', 'command': 'NIGHTLANE_LANE=A nightlane resume'}
        m = model(attention=[a], lanes=[lane('A', 'stalled')])
        self.assertIn('t-warn', dp.now_card(m, lane('A', 'stalled'), NOW))
        card = dp.need_card(m, a, NOW)  # fix-inbox U4: the fix sits in Needs you, once
        self.assertIn('NIGHTLANE_LANE=A nightlane resume', card)
        self.assertIn('t-warn', card)
        self.assertNotIn('nightlane resume', dp.now_card(m, lane('A', 'stalled'), NOW))

    def test_review_card_units_and_steps(self):
        l = lane('B', 'claimed', phase='review', merged=False, units={'total': 3, 'done': 3}, claimed=['U3'],
                 run_units=[unit('U1'), unit('U2', sha='46b29bf'), unit('U3', ok=False)],
                 diffstat={'files': 4, 'insertions': 30, 'deletions': 2}, finished_at=iso(NOW - 3600))
        h = dp.review_card(l, NOW)
        self.assertIn('1 unit is ticked, but git does not prove it', h)
        self.assertIn('its work is not merged yet', h)
        self.assertIn('2 of 3 units proven by git', h)
        self.assertIn('data-copy="git -C /r/shop show 4e865a1"', h)
        self.assertIn('+12', h)
        self.assertIn('not proven', h); self.assertIn('deadbee is not a commit of this run', h)
        steps = h[h.index('class="steps"'):]
        self.assertLess(steps.index('nightlane verify /g/B.md'), steps.index('nightlane reject /g/B.md U3'))
        self.assertLess(steps.index('nightlane reject'), steps.index('merge --no-ff nightlane/B'))
        self.assertIn('git -C /r/shop worktree remove /r/shop-B &amp;&amp; git -C /r/shop branch -D nightlane/B', h)

    def test_questions_until_merged(self):
        l = lane('B', 'finished', phase='review', merged=False, asks=['Before or after payment?'])
        h = dp.review_card(l, NOW)
        self.assertIn('1 question for you', h)
        self.assertNotIn('Before or after payment?', h)  # fix-inbox U4: answered in Needs you, not here
        merged = dp.review_card(dict(l, merged=True, claimed=['U1']), NOW)
        self.assertNotIn('question for you', merged)

    def test_more_than_ten_units(self):
        h = dp.units_html(lane(run_units=[unit(f'U{i}') for i in range(13)]))
        self.assertEqual(h.count('class="u ok"'), 10)
        self.assertIn('and 3 more: nightlane verify /g/S1.md', h)
        self.assertIn('No unit was ticked', dp.units_html(lane()))

    def test_done_rows(self):
        h = dp.done_row(lane('C', 'finished', merged=True, run_units=[unit('U1'), unit('U2')]), NOW)
        self.assertIn('2 units', h); self.assertIn('merged into main', h)
        self.assertIn('<details class="done" data-key="C"', h)
        self.assertIn('ran again later', dp.done_row(lane('C', 'finished', superseded=True), NOW))
        self.assertIn('committed on main', dp.done_row(lane('C', 'finished', worktree=False, branch='main'), NOW))

    def test_spend_only_when_there_is_some(self):
        h = dp.now_card(model(), lane(tokens={'main': {'input': 1500000}}, max_tokens=2000000), NOW)
        self.assertIn('<b>1.5M</b> / 2M', h)
        self.assertNotIn('tokens', dp.now_card(model(), lane(), NOW))


class Footer(unittest.TestCase):
    def test_meters(self):
        m = model(limits={'five_hour': {'used_percentage': 93, 'resets_at': NOW + 3600},
                          'seven_day': {'used_percentage': 12}, 'ts': NOW, 'age': 0})
        f = dp.footer_html(m)
        self.assertIn('meter t-bad', f); self.assertIn('93%', f); self.assertIn('meter t-run', f)
        self.assertEqual(dp.footer_html(model()), '')  # no data, no words

    def test_supervisor_only_when_a_tab_lane_could_stick(self):
        down = {'health': 'down', 'ts': None}
        self.assertIn('nightlane supervisor ensure', dp.footer_html(model(supervisor=down, lanes=[lane('TAB')])))
        self.assertEqual(dp.footer_html(model(supervisor=down, lanes=[lane('headless-x')])), '')  # runs by itself
        self.assertEqual(dp.footer_html(model(supervisor=down, lanes=[lane('TAB', 'finished')])), '')
        self.assertEqual(dp.footer_html(model(lanes=[lane('TAB')])), '')  # healthy: nothing to say


class Activity(unittest.TestCase):
    def test_timeline_folds_long_history(self):
        ev = [{'ts': NOW - i, 'lane': 'A', 'goal': 'A', 'kind': 'stall', 'cycle': i, 'detail': ''} for i in range(80)]
        tl = dp.timeline_html(model(timeline=ev))
        self.assertIn('20 older events', tl)
        self.assertEqual(tl.count('<li'), 60)


class Shell(unittest.TestCase):
    def setUp(self):
        self.page = dp.page(model(lanes=[lane()]))

    def test_offline_system_fonts_only(self):
        self.assertNotIn('fonts.googleapis', self.page)
        self.assertIsNone(re.search(r'(src|href)="https?://', self.page))

    def test_update_in_place_and_preferences(self):
        p = self.page
        self.assertIn('"status.js?t="+Date.now()', p)
        self.assertIn('setInterval(load,15000)', p)
        self.assertIn('openKeys(s)', p)              # an open details stays open across updates
        self.assertIn('nl.project', p)               # the chosen project is remembered
        self.assertIn('#p=', p)                      # and can be linked
        self.assertIn('try{return localStorage.getItem(k)}catch(e){return null}', p)
        self.assertIn('html[data-lang=tr] .en', p)
        self.assertIn('prefers-reduced-motion:reduce', p)
        self.assertIn('prefers-color-scheme:dark', p)
        self.assertIn(':root[data-theme=dark]', p); self.assertIn(':root:not([data-theme=light])', p)
        self.assertIn('@media (max-width:640px)', p)
        self.assertIn('min-height:44px', p)
        self.assertIn('age>180', p)
        self.assertNotIn('location.reload', p)

    def test_page_order(self):
        p = self.page
        idx = [p.index(x) for x in ('class="top"', 'id="tabs"', 'id="inbox"', 'id="projects"', '<footer')]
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
        self.assertIn('id="projects"', page); self.assertIn('data-key="X"', page)
        self.assertIn('<title>(1) Nightlane</title>', page)
        self.assertNotIn(EVIL, page)
        js = _r(os.path.join(out, 'status.js')).splitlines()
        self.assertTrue(js[0].startswith('window.__AP=') and js[1].startswith('window.__APV='))
        self.assertNotIn('</script>', ''.join(js))


class RealModel(Fixture):
    """The model → page path on a real git repo: a merged worktree lane is done, an unmerged one waits for you."""

    def git(self, repo, *a):
        return subprocess.run(['git', '-C', repo, *a], capture_output=True, text=True, check=True).stdout.strip()

    def test_worktree_lane_moves_to_done_once_merged(self):
        repo = os.path.join(self.d, 'proj')
        os.makedirs(repo)
        self.git(repo, 'init', '-q', '-b', 'main')
        self.git(repo, 'config', 'user.email', 't@t'); self.git(repo, 'config', 'user.name', 't')
        with open(os.path.join(repo, 'a'), 'w') as f:
            f.write('a\n')
        self.git(repo, 'add', '.'); self.git(repo, 'commit', '-qm', 'base')
        start = self.git(repo, 'rev-parse', 'HEAD')
        wt = os.path.join(self.d, 'proj-lane')
        self.git(repo, 'worktree', 'add', '-q', '-b', 'nightlane/x', wt)
        with open(os.path.join(wt, 'b'), 'w') as f:
            f.write('b\n')
        self.git(wt, 'add', '.'); self.git(wt, 'commit', '-qm', 'feat: U1 b')
        sha = self.git(wt, 'rev-parse', 'HEAD')
        goal = self.lane('L', 'finished', goal=f'- [x] U1 b done: {sha[:7]}\n', repo=wt, start_sha=start, start_units=0,
                         branch='nightlane/x', head_sha=sha, finished_at=iso(NOW - 60))
        lane_ = self.build()['lanes'][0]
        self.assertEqual((lane_['project']['name'], lane_['merged'], lane_['phase']), ('proj', False, 'review'))
        self.assertEqual(lane_['run_units'][0]['status'], 'VERIFIED')
        self.git(repo, 'merge', '-q', '--no-ff', '-m', 'merge', 'nightlane/x')
        m = self.build()
        self.assertEqual((m['lanes'][0]['merged'], m['lanes'][0]['phase']), (True, 'done'))
        self.assertEqual(m['projects'][0]['name'], 'proj')
        self.assertEqual(m['attention'], [])
        self.assertTrue(goal)


if __name__ == '__main__':
    unittest.main()
