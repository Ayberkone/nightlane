"""fix-inbox U4 (W128): the page in four sections, in this order: Needs you (count in the title; each question with
its option buttons, the recommended one marked, a free-text box and its age), Suggested next (Approve / Skip),
Running (one row per lane: name, n/m units, progress bar, last activity; log only when opened), Done (folded; per lane
the hand-off summary, units, landed sha or "ready to land"). Empty sections say so in one line; what an agent wrote is
escaped everywhere. The model is built from a real state dir: `nightlane ask` / `nightlane suggest` / `nightlane answer`.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt, json, os, re, shutil, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from _fsutil import _w  # noqa: E402

from nightlane import ask, backends  # noqa: E402
from nightlane import core as ap  # noqa: E402
from nightlane import dashboard_data as dd  # noqa: E402
from nightlane import dashboard_page as dp  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

AT = dt.datetime(2026, 12, 2, 11, 30)
NOW = dt.datetime(2026, 12, 2, 12, 0).timestamp()
EVIL = '<img src=x onerror=alert(1)>'
GOAL = ('# demo\n\n## Units\n\n- [x] U1 first done: abc1234\n- [ ] U2 second\n'
        '- [ ] U3 third\n  - BLOCKED(owner): Keep the old flag name? — since 2026-12-02\n')
PROGRESS = ('# progress\n\n### cycle 1 — U1\n**Ask:** Ship the docs today?\n**Ask:** q1: Blue or green?\n'
            '**Next:** U2\n')
ENV = {'NIGHTLANE_DRY_SPAWN': '1', 'NIGHTLANE_LANG': 'en', 'NIGHTLANE_DASH_TABS': 'off'}


def section(html, cls):
    m = re.search(rf'<section class="{cls}">(.*?)</section>', html, re.S)
    return m.group(1) if m else ''


class Inbox(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.state)
        for p in (mock.patch.object(ap, 'STATE_DIR', self.state), mock.patch.dict(os.environ, ENV),
                  mock.patch.object(ap, 'keep_awake', lambda st: None)):
            p.start()
            self.addCleanup(p.stop)
        for k in ('NIGHTLANE_LANE', 'NIGHTLANE_SPAWN'):
            os.environ.pop(k, None)
        backends.use(FakeBackend(ready={'LANE-A': 'busy'}, agents={'LANE-A': 'agent'}, tabs={'LANE-A'}))
        self.addCleanup(backends.use, None)
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-demo.md')
        self.progress = os.path.join(self.tmp, 'NIGHTLANE-demo-PROGRESS.md')
        _w(self.goal, GOAL)
        _w(self.progress, PROGRESS)
        self.lane('LANE-A')

    def lane(self, s, goal=None, progress=None, **kw):
        st = {'status': 'running', 'goal': goal or self.goal, 'progress': progress or self.progress, 'cycle': 2,
              'max_cycles': 9, 'deadline': '2026-12-02T19:00:00', 'backend': 'fake', 'heartbeat': AT.isoformat()}
        st.update(kw)
        ap.save(st, s)
        _w(os.path.join(self.state, s + '.log'), 'line one\n' + EVIL + '\n')
        return st

    def model(self):
        return dd.build(self.state, at=NOW)

    def page(self):
        return dp.page(self.model())

    # ── the model ─────────────────────────────────────────────────────────────────────────────────────────────────
    def test_asked_question_is_a_card_with_options_and_its_answer_key(self):
        qid = ask.ask('Blue or green?', ['blue', 'green'], 2, lane='LANE-A', at=AT)
        m = self.model()
        q = [a for a in m['attention'] if a['kind'] == 'question']
        self.assertEqual(len(q), 1)
        self.assertEqual((q[0]['qid'], q[0]['question'], q[0]['options'], q[0]['recommended']),
                         (qid, 'Blue or green?', ['blue', 'green'], 2))
        self.assertEqual(q[0]['command'], f'nightlane answer {qid} <n|text>')
        self.assertEqual(q[0]['since'], AT.timestamp())
        # the **Ask:** line that repeats it (`q1: …`) is not a second card; the other prose questions are
        prose = [a for a in m['attention'] if a['kind'] == 'owner_question']
        self.assertEqual(sorted(a['qid'] for a in prose), ['LANE-A:U3', 'LANE-A:ask0'])
        self.assertTrue(all(a['command'].startswith('nightlane answer LANE-A:') for a in prose))

    def test_every_card_key_is_one_nightlane_answer_takes(self):
        ask.ask('Blue or green?', ['blue', 'green'], 1, lane='LANE-A', at=AT)
        for a in self.model()['attention']:
            if a.get('qid'):
                lane, q = ask.find(a['qid'])
                self.assertEqual(lane, 'LANE-A')
                self.assertEqual(ask._norm(q['question']), ask._norm(a['question']))

    def test_answered_questions_leave_needs_you(self):
        qid = ask.ask('Blue or green?', ['blue', 'green'], 1, lane='LANE-A', at=AT)
        ask.answer(qid, '1', at=AT)
        ask.answer('LANE-A:U3', 'yes, keep it', at=AT)
        ask.answer('LANE-A:ask0', 'not today', at=AT)
        m = self.model()
        self.assertEqual([a for a in m['attention'] if a['kind'] in ('question', 'owner_question')], [])
        self.assertIn('Nothing needs you.', dp.inbox_html(m))

    def test_finished_lane_with_an_open_question_still_needs_you(self):
        self.lane('LANE-A', status='finished', finished_at=AT.isoformat(), finished_reason='model reported DONE')
        _w(self.progress, '# progress\n')
        _w(self.goal, '# demo\n\n## Units\n\n- [x] U1 first done: abc1234\n')
        ask.ask('Merge now?', lane='LANE-A', at=AT)
        m = self.model()
        self.assertEqual(m['lanes'][0]['phase'], 'review')
        self.assertEqual([a['kind'] for a in m['attention']], ['question'])

    def test_suggestions_come_from_the_inbox_not_the_state_root(self):
        with mock.patch.object(ask, '_project', lambda project, cwd=None: '/r/shop'):
            s1 = ask.suggest('Land fix-inbox into wave6', cmd='nightlane status', at=AT)
            s2 = ask.suggest('Start the docs lane', at=AT)
            s3 = ask.suggest('Old idea', at=AT)
        ask.decide(s3, False, at=AT)
        m = self.model()
        self.assertEqual([x['id'] for x in m['suggestions']], [s1, s2])
        self.assertEqual(m['suggestions'][0]['cmd'], 'nightlane status')
        self.assertEqual(m['suggestions'][0]['project_name'], 'shop')
        self.assertEqual([l['surface'] for l in m['lanes']], ['LANE-A'])  # suggestions.json is not a lane

    # ── the page ──────────────────────────────────────────────────────────────────────────────────────────────────
    def test_four_sections_in_order_with_the_count_in_the_title(self):
        ask.ask('Blue or green?', ['blue', 'green'], 2, lane='LANE-A', at=AT)
        p = self.page()
        idx = [p.index(f'<section class="{c}">') for c in ('s-needs', 's-sug', 's-now', 's-done')]
        self.assertEqual(idx, sorted(idx))
        self.assertIn('<title>(3) Nightlane</title>', p)  # the asked question + 2 prose ones
        self.assertIn('Needs you</span><span class="n">3</span>', p)

    def test_question_card(self):
        ask.ask('Blue or green?', ['blue', 'green', 'red'], 2, lane='LANE-A', at=AT)
        need = section(self.page(), 's-needs')
        card = re.search(r'<article class="need t-bad" data-key="LANE-A:question:q1">.*?</article>', need, re.S).group(0)
        self.assertIn('<b>demo</b>', card)  # the lane
        self.assertIn('Blue or green?', card)
        self.assertEqual(card.count('<button type="button" class="opt'), 3)
        self.assertEqual(card.count('class="opt rec"'), 1)
        rec = re.search(r'<button type="button" class="opt rec" data-n="(\d)">.*?</button>', card).group(0)
        self.assertIn('green', rec); self.assertIn('recommended', rec)
        self.assertIn('<textarea name="text"', card)
        self.assertIn('data-f="ago"', card)  # its age
        self.assertIn('data-q="q1"', card)
        self.assertIn('nightlane answer q1 &lt;n|text&gt;', card)  # the same answer from a terminal

    def test_free_text_question_has_no_option_buttons(self):
        ask.ask('What should the button say?', lane='LANE-A', at=AT)
        card = re.search(r'data-key="LANE-A:question:q1">.*?</article>', section(self.page(), 's-needs'), re.S).group(0)
        self.assertNotIn('class="opt', card.replace('class="opts', ''))
        self.assertIn('<textarea', card)

    def test_other_attention_kinds_sit_in_needs_you_with_their_command(self):
        self.lane('LANE-A', status='stalled')
        need = section(self.page(), 's-needs')
        self.assertIn('Stuck', need)
        self.assertIn('NIGHTLANE_LANE=LANE-A nightlane resume', need)

    def test_suggestion_card(self):
        with mock.patch.object(ask, '_project', lambda project, cwd=None: '/r/shop'):
            ask.suggest('Land fix-inbox into wave6', cmd='nightlane status', at=AT)
        sug = section(self.page(), 's-sug')
        self.assertIn('Land fix-inbox into wave6', sug)
        self.assertIn('<code>nightlane status</code>', sug)
        self.assertIn('data-cmd="nightlane suggest approve s1"', sug)
        self.assertIn('data-cmd="nightlane suggest skip s1"', sug)
        self.assertIn('Approve', sug); self.assertIn('Skip', sug)

    def test_running_row_shows_log_only_when_opened(self):
        _w(self.goal, '# demo\n\n## Units\n\n- [x] U1 a done: abc1234\n- [ ] U2 b\n')
        run = section(self.page(), 's-now')
        self.assertEqual(run.count('<details class="run'), 1)
        summary = run[run.index('<summary>'):run.index('</summary>')]
        self.assertIn('demo', summary)
        self.assertIn('role="meter"', summary)
        self.assertRegex(summary, r'class="pn">\d/2<')
        self.assertIn('data-f="ago"', summary)  # last activity
        self.assertNotIn('line one', summary)
        body = run[run.index('</summary>'):]
        self.assertIn('line one', body)
        self.assertNotIn(' open', run[:run.index('<summary>')])  # folded

    def test_done_is_folded_with_landed_sha_or_ready_to_land(self):
        at = NOW - 600
        base = dict(status='finished', finished_at=dt.datetime.fromtimestamp(at).isoformat(),
                    finished_reason='model reported DONE')
        self.lane('LANE-A', **base)
        _w(self.progress, '# progress\n')
        m = self.model()
        landed = dict(m['lanes'][0], surface='L1', goal_name='landed-one', merged=True, worktree=True, head_sha='1a2b3c4',
                      phase='done')
        ready = dict(m['lanes'][0], surface='L2', goal_name='ready-one', merged=False, worktree=True, phase='review')
        m['lanes'] = [landed, ready]
        m['attention'] = []
        done = section(dp.page(m), 's-done')
        self.assertIn('<details class="dsec" data-key="done">', done)  # collapsed by default
        self.assertIn('landed 1a2b3c4', done)
        self.assertIn('ready to land', done)
        self.assertLess(done.index('ready-one'), done.index('landed-one'))
        self.assertIn('Next', dp.done_row(dict(landed, next='U9 polish'), NOW))  # the hand-off summary
        self.assertIn('model reported DONE', dp.done_row(dict(landed, reason='model reported DONE'), NOW))

    def test_empty_sections_say_so(self):
        os.remove(os.path.join(self.state, 'LANE-A.json'))
        self.lane('LANE-B', status='finished', finished_at=AT.isoformat(), goal=self.goal,
                  progress=os.path.join(self.tmp, 'empty-P.md'))
        _w(os.path.join(self.tmp, 'empty-P.md'), '')
        _w(self.goal, '# demo\n\n## Units\n\n- [x] U1 a done: abc1234\n')
        p = self.page()
        for line in ('Nothing needs you.', 'No suggestions from the manager.', 'Nothing is running in this project.'):
            self.assertIn(line, p)
        m = self.model()
        m['lanes'] = [l for l in m['lanes'] if l['phase'] == 'now']
        self.assertIn('Nothing finished in the last 48 h.', dp.page(m))

    def test_agent_text_is_escaped_everywhere(self):
        ask.ask(EVIL, [EVIL, 'b'], 1, lane='LANE-A', at=AT)
        with mock.patch.object(ask, '_project', lambda project, cwd=None: '/r/' + EVIL):
            ask.suggest(EVIL, cmd='nightlane status ' + EVIL.replace(' ', ''), at=AT)
        p = self.page()
        self.assertNotIn(EVIL, p)
        self.assertNotIn('<img', p)
        self.assertIn('&lt;img src=x onerror=alert(1)&gt;', p)
        v = dp.views(self.model())
        self.assertNotIn('<img', json.dumps(v))

    def test_two_projects_tag_their_cards(self):
        ask.ask('Blue or green?', ['blue', 'green'], 1, lane='LANE-A', at=AT)
        m = self.model()
        m['projects'] = [{'key': '/r/shop', 'name': 'shop', 'path': '/r/shop'}, {'key': '/r/api', 'name': 'api',
                                                                                 'path': '/r/api'}]
        for a in m['attention']:
            a['project'] = '/r/api'
        need = section(dp.page(m), 's-needs')
        self.assertIn('<span class="ptag">api</span>', need)
        self.assertEqual(dp.needs_you(m, '/r/api'), len(m['attention']))
        self.assertEqual(dp.needs_you(m, '/r/shop'), 0)

    def test_page_keeps_a_half_typed_answer_and_fits_a_phone(self):
        p = self.page()
        self.assertIn('id="inbox" data-h=', p)
        self.assertIn('keep[q]=t.value', p)       # a refresh never wipes what the owner is typing
        self.assertIn('@media (max-width:640px)', p)
        self.assertIn('.opt{width:100%}', p)
        self.assertIn('"nightlane answer "+sh(fm.dataset.q)', p)  # until U5, a button copies the command
        self.assertNotIn('innerHTML=fm', p)
        v = dp.views(self.model())
        self.assertEqual(v['inbox'][0], dp._h(v['inbox'][1]))


if __name__ == '__main__':
    unittest.main()
