"""Suggestions close when their work lands, and old ones show their age.

The inbox only ever grew: a manager finished a suggestion and wrote `CLOSED: s<n> — <sha>` in its hand-off file, but
the suggestion stayed open (a real repo had 50 of 73 open suggestions already done or out of date).
(a) `nightlane suggest done <id> [sha|reason]` closes one by hand; `--list --all` shows it with the sha/reason.
(b) The supervisor's tick reads each registered manager's hand-off file for `CLOSED: s<n>` lines (also inside a
    longer line) and closes those suggestions, once each, logged once.
(c) A suggestion of another project is never closed from this project's plan.
(d) `--list` shows each open suggestion's age and flags ones older than `suggest_stale_days` (default 7) as stale.
The manager's wake text tells it to run `nightlane suggest done`. Temp state, fake clock, fake terminal: no real tab.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import contextlib, datetime as dt, io, json, os, re, shutil, subprocess, sys, tempfile, unittest  # noqa: E401
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from _fsutil import _r, _w  # noqa: E402

from nightlane import ask, backends  # noqa: E402
from nightlane import core as ap  # noqa: E402
from nightlane import supervisor as sup  # noqa: E402
from nightlane.backends.cmux import CmuxBackend  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

AT = dt.datetime(2026, 12, 2, 11, 30)
LATER = dt.datetime(2026, 12, 2, 12, 5)
T0 = dt.datetime(2026, 12, 16, 9, 0).timestamp()


class Base(unittest.TestCase):
    """Temp state; suggestions of project A unless a test names another project."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        self.sup_dir = os.path.join(self.state, 'supervisor')
        os.makedirs(self.sup_dir)
        self.proj = {k: os.path.join(self.tmp, f'project-{k}') for k in ('a', 'b')}
        for p in self.proj.values():
            os.makedirs(p)
        envp = mock.patch.dict(os.environ, HOME=self.tmp, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_LANG='en',
                               NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_SUP_NO_DAEMON='1',
                               NIGHTLANE_SUP_WATCHDOG='0', NIGHTLANE_DRY_SPAWN='1')
        envp.start()
        self.addCleanup(envp.stop)
        os.environ.pop('NIGHTLANE_SUGGEST_STALE_DAYS', None)
        for p in (mock.patch.object(ap, 'STATE_DIR', self.state),
                  mock.patch.object(sup, 'SUP_DIR', self.sup_dir),
                  mock.patch.object(sup, 'QUEUE', os.path.join(self.sup_dir, 'queue.json')),
                  mock.patch.object(sup, 'MEM', os.path.join(self.sup_dir, 'mem.json')),
                  mock.patch.object(sup, 'PID', os.path.join(self.sup_dir, 'pid')),
                  mock.patch.object(sup, 'HEARTBEAT', os.path.join(self.sup_dir, 'heartbeat.json')),
                  mock.patch.object(sup, 'LOG', os.path.join(self.sup_dir, 'log')),
                  mock.patch.object(ap, 'notify', lambda *a, **k: None),
                  # never read or type into a real terminal tab: every cmux call answers "failed"
                  mock.patch.object(CmuxBackend, 'run',
                                    lambda self, *a, **k: subprocess.CompletedProcess(a, 1, '', '')),
                  mock.patch.object(ask, '_project', lambda project, cwd=None: project or self.proj['a'])):
            p.start()
            self.addCleanup(p.stop)
        backends.use(FakeBackend(tabs={'TA', 'TB'}))
        self.addCleanup(backends.use, None)

    def cli(self, argv, at=LATER):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = ask.suggest_cli(argv, at=at, run=lambda argv: (0, ''))
        return rc, out.getvalue(), err.getvalue()

    def item(self, sid):
        return next(x for x in ask.suggestions(all_=True) if x['id'] == sid)

    def line_of(self, out, sid):
        return next((ln for ln in out.splitlines() if ln.startswith(sid + ' ') or ln.startswith(sid + ':')), '')


# ------------------------------------------------------------------------------------------------- (a) suggest done
class Done(Base):
    def setUp(self):
        super().setUp()
        for text in ('Start W130', 'Land fix-tidy', 'Prune the inbox'):
            ask.suggest(text, at=AT)

    def test_suggest_done_closes_one_with_its_sha(self):
        rc, out, err = self.cli(['done', 's3', 'abc1234'])
        self.assertEqual(rc, 0, err)
        self.assertIn('s3', out)
        x = self.item('s3')
        self.assertEqual(x['status'], 'closed')
        self.assertEqual(x.get('sha'), 'abc1234')
        self.assertEqual(x.get('decided'), LATER.isoformat())
        rc, out, _ = self.cli(['--list'])
        self.assertEqual(rc, 0)
        self.assertEqual(self.line_of(out, 's3'), '', out)
        self.assertIn('Start W130', out)
        rc, out, _ = self.cli(['--list', '--all'])
        line = self.line_of(out, 's3')
        self.assertIn('Prune the inbox', line)
        self.assertIn('closed', line)
        self.assertIn('abc1234', line)

    def test_suggest_done_with_a_reason(self):
        rc, out, err = self.cli(['done', 's1', 'already', 'done', 'on', 'the', 'base'])
        self.assertEqual(rc, 0, err)
        x = self.item('s1')
        self.assertEqual(x['status'], 'closed')
        self.assertEqual(x.get('reason'), 'already done on the base')
        self.assertFalse(x.get('sha'))
        rc, out, _ = self.cli(['--list', '--all'])
        self.assertIn('already done on the base', self.line_of(out, 's1'))

    def test_suggest_done_unknown_id_exits_1_with_a_message(self):
        rc, out, err = self.cli(['done', 's9', 'abc1234'])
        self.assertEqual(rc, 1)
        self.assertIn('s9', err)
        self.assertEqual([x['status'] for x in ask.suggestions(all_=True)], ['open'] * 3)

    def test_suggest_done_twice_says_it_is_closed_already(self):
        self.assertEqual(self.cli(['done', 's2', 'abc1234'])[0], 0)
        rc, _, err = self.cli(['done', 's2', 'def5678'])
        self.assertEqual(rc, 1)
        self.assertIn('already', err)
        self.assertEqual(self.item('s2').get('sha'), 'abc1234')


# ------------------------------------------------------------------- (b)/(c) the supervisor reads the managers' plans
class PlanScan(Base):
    def setUp(self):
        super().setUp()
        self.plan = {k: os.path.join(p, 'PLAN.md') for k, p in self.proj.items()}
        for k, p in self.plan.items():
            _w(p, f'# plan {k}\n')
        with open(sup.QUEUE, 'w') as f:
            json.dump({'manager_surface': 'TA', 'handoff': self.plan['a'],
                       'managers': {self.proj['a']: {'surface': 'TA', 'handoff': self.plan['a']},
                                    self.proj['b']: {'surface': 'TB', 'handoff': self.plan['b']}}}, f)
        self.wakes = []
        for p in (mock.patch.object(sup, 'MGR_NUDGE', 10 ** 9),  # the idle-manager nudge has its own tests
                  mock.patch.object(sup, 'tab_exists', lambda s: True),
                  mock.patch.object(sup, 'wake_manager',
                                    side_effect=lambda mgr, text, q: self.wakes.append((mgr, text)) or True)):
            p.start()
            self.addCleanup(p.stop)

    def add(self, k, text):
        _w(self.plan[k], text, 'a')

    def tick(self, at):
        sup.tick(at=at)

    def log_lines(self, sid):
        log = _r(sup.LOG) if os.path.exists(sup.LOG) else ''
        return [ln for ln in log.splitlines() if re.search(rf'\b{sid}\b', ln)]

    def test_closed_lines_in_a_managers_plan_close_on_one_tick_logged_once(self):
        for n in range(1, 6):
            ask.suggest(f'proposal {n}', at=AT)
        self.add('a', '- 10:50 LANDED fix-x as abc1234.\n'
                      'CLOSED: s3 — abc1234\n'
                      '- CLOSED: s5 — already done (the page shows it since Monday)\n'
                      'CLOSED: W136 — e1ce548 (fix-finish U1+U2).\n'  # not a suggestion id
                      'The manager writes `CLOSED: s<n> — <sha>` lines.\n'  # the pattern itself, no id
                      's4 skipped in the inbox by hand.\n')  # not a CLOSED line
        self.tick(T0)
        s3, s5 = self.item('s3'), self.item('s5')
        self.assertEqual((s3['status'], s3.get('sha')), ('closed', 'abc1234'))
        self.assertEqual(s5['status'], 'closed')
        self.assertTrue(str(s5.get('reason') or '').startswith('already done'), s5)
        self.assertEqual([self.item(s)['status'] for s in ('s1', 's2', 's4')], ['open'] * 3)
        decided = (s3.get('decided'), s5.get('decided'))
        self.tick(T0 + 60)
        self.tick(T0 + 120)
        self.assertEqual(len(self.log_lines('s3')), 1, self.log_lines('s3'))
        self.assertEqual(len(self.log_lines('s5')), 1, self.log_lines('s5'))
        self.assertEqual((self.item('s3').get('decided'), self.item('s5').get('decided')), decided)
        self.assertEqual(self.log_lines('s4'), [])

    def test_a_closed_line_inside_a_longer_line(self):
        for n in range(1, 4):
            ask.suggest(f'proposal {n}', at=AT)
        self.add('a', '- 16 Dec ~10:50 manager: LANDED x as d2e6992 and y as 677ffc5, installed. '
                      'CLOSED: s1 — d2e6992; CLOSED: s2 — 677ffc5.\n'
                      '- CLOSED: s3 (long-turn limit per repo suite time) — 7ac0004. Note: done inline.\n')
        self.tick(T0)
        self.assertEqual([(self.item(s)['status'], self.item(s).get('sha')) for s in ('s1', 's2', 's3')],
                         [('closed', 'd2e6992'), ('closed', '677ffc5'), ('closed', '7ac0004')])

    def test_a_line_added_later_closes_on_a_later_tick(self):
        for n in range(1, 3):
            ask.suggest(f'proposal {n}', at=AT)
        self.add('a', 'CLOSED: s1 — abc1234\n')
        self.tick(T0)
        self.assertEqual(self.item('s2')['status'], 'open')
        self.add('a', 'CLOSED: s2 — def5678\n')
        self.tick(T0 + 60)
        self.assertEqual((self.item('s2')['status'], self.item('s2').get('sha')), ('closed', 'def5678'))
        self.assertEqual(len(self.log_lines('s1')), 1)

    def test_another_projects_suggestion_is_never_closed_from_this_plan(self):
        ask.suggest('B work', project=self.proj['b'], at=AT)   # s1, project B
        ask.suggest('A work', project=self.proj['a'], at=AT)   # s2, project A
        self.add('a', 'CLOSED: s1 — abc1234\nCLOSED: s2 — def5678\n')
        self.tick(T0)
        self.tick(T0 + 60)
        self.assertEqual(self.item('s1')['status'], 'open')
        self.assertEqual((self.item('s2')['status'], self.item('s2').get('sha')), ('closed', 'def5678'))
        self.assertFalse([ln for ln in self.log_lines('s1') if 'closed' in ln.lower()], self.log_lines('s1'))
        self.add('b', 'CLOSED: s1 — 1234abc\n')  # its own manager closes it
        self.tick(T0 + 120)
        self.assertEqual((self.item('s1')['status'], self.item('s1').get('sha')), ('closed', '1234abc'))

    def test_a_suggestion_the_owner_decided_is_left_as_it_is(self):
        ask.suggest('proposal 1', at=AT)
        self.assertEqual(self.cli(['skip', 's1'])[0], 0)
        self.add('a', 'CLOSED: s1 — abc1234\n')
        self.tick(T0)
        self.assertEqual(self.item('s1')['status'], 'skipped')
        self.assertEqual(self.log_lines('s1'), [])

    def test_a_closed_line_written_before_the_suggestion_existed_never_closes_it(self):
        ask.suggest('proposal 1', at=AT)
        self.add('a', 'CLOSED: s2 — abc1234\n')  # a typo: there is no s2 yet
        self.tick(T0)
        ask.suggest('proposal 2', at=AT)  # s2, a new proposal
        self.add('a', 'CLOSED: s1 — def5678\n')
        self.tick(T0 + 60)
        self.assertEqual((self.item('s1')['status'], self.item('s1').get('sha')), ('closed', 'def5678'))
        self.assertEqual(self.item('s2')['status'], 'open')
        self.assertEqual(self.log_lines('s2'), [])

    def test_an_unchanged_plan_is_not_read_again(self):
        ask.suggest('proposal 1', at=AT)
        self.add('a', 'CLOSED: s1 — abc1234\n')
        self.tick(T0)
        with mock.patch.object(sup, 'closed_lines', side_effect=AssertionError('read again')) as spy:
            self.tick(T0 + 60)
            self.tick(T0 + 120)
        spy.assert_not_called()
        self.assertEqual(self.item('s1')['status'], 'closed')

    def test_a_close_that_failed_is_tried_again_on_the_next_tick(self):
        ask.suggest('proposal 1', at=AT)
        self.add('a', 'CLOSED: s1 — abc1234\n')
        with mock.patch.object(ask, 'close', side_effect=OSError('disk full')):
            self.tick(T0)
        self.assertEqual(self.item('s1')['status'], 'open')
        self.tick(T0 + 60)  # the plan file did not change
        self.assertEqual((self.item('s1')['status'], self.item('s1').get('sha')), ('closed', 'abc1234'))
        self.assertEqual(len([ln for ln in self.log_lines('s1') if 'closed' in ln]), 1, self.log_lines('s1'))

    def test_markdown_around_a_closed_line(self):
        for n in range(1, 3):
            ask.suggest(f'proposal {n}', at=AT)
        self.add('a', '- **CLOSED:** s1 — `abc1234`\n- CLOSED: **s2** — out of date (the page replaced it)\n')
        self.tick(T0)
        self.assertEqual((self.item('s1')['status'], self.item('s1').get('sha')), ('closed', 'abc1234'))
        self.assertEqual((self.item('s2')['status'], self.item('s2').get('reason')),
                         ('closed', 'out of date (the page replaced it)'))

    def test_a_suggestion_with_no_project_is_not_closed_from_a_plan(self):
        ask.suggest('proposal 1', at=AT)
        data = ask._sload()
        data['items'][0]['project'] = None
        ask._ssave(data)
        self.add('a', 'CLOSED: s1 — abc1234\n')
        here = os.getcwd()
        os.chdir(self.proj['a'])  # an empty path's real path is the current folder: it must not count as a match
        self.addCleanup(os.chdir, here)
        self.tick(T0)
        self.assertEqual(self.item('s1')['status'], 'open')


# ----------------------------------------------------------------------------------------------- (d) age and stale
class Age(Base):
    def setUp(self):
        super().setUp()
        ask.suggest('young one', at=LATER - dt.timedelta(days=3))   # s1
        ask.suggest('old one', at=LATER - dt.timedelta(days=9))     # s2

    def test_list_shows_each_open_suggestions_age_and_flags_old_ones_stale(self):
        rc, out, err = self.cli(['--list'])
        self.assertEqual(rc, 0, err)
        young, old = self.line_of(out, 's1'), self.line_of(out, 's2')
        self.assertIn('3 d', young)
        self.assertNotIn('stale', young)
        self.assertIn('9 d', old)
        self.assertIn('stale', old)
        self.assertIn('nightlane suggest done', out)  # the hint: close it (or approve it)

    def test_stale_days_comes_from_the_config(self):
        with mock.patch.dict(os.environ, NIGHTLANE_SUGGEST_STALE_DAYS='2'):
            rc, out, _ = self.cli(['--list'])
        self.assertIn('stale', self.line_of(out, 's1'))


class AgeOnThePage(Base):
    """The page's Suggested next: each card shows its age; a stale one is flagged, with the command to close it."""

    def setUp(self):
        super().setUp()
        ask.suggest('young one', at=LATER - dt.timedelta(days=3))   # s1
        ask.suggest('old one', at=LATER - dt.timedelta(days=9))     # s2

    def cards(self):
        from nightlane import dashboard_data as dd, dashboard_page as dp
        at = LATER.timestamp()
        items = {x['id']: x for x in dd.suggestions(self.state, at)}
        return items, {sid: dp.suggestion_card({}, x, at) for sid, x in items.items()}

    def test_the_page_flags_a_stale_suggestion_with_a_hint_to_close_it(self):
        items, card = self.cards()
        self.assertEqual((items['s1']['stale'], items['s2']['stale']), (False, True))
        self.assertEqual(items['s2']['age'], 9 * 86400)
        for sid in ('s1', 's2'):  # the age, ticking in the browser
            self.assertIn(f'<time data-ts="{items[sid]["since"]:.0f}"', card[sid])
        self.assertIn('class="sug old"', card['s2'])
        self.assertIn('<span class="en">stale</span>', card['s2'])
        self.assertIn('nightlane suggest done s2', card['s2'])
        self.assertIn('data-cmd="nightlane suggest approve s2"', card['s2'])  # approve / skip stay
        self.assertNotIn('stale', card['s1'])
        self.assertNotIn('nightlane suggest done', card['s1'])

    def test_the_page_stale_days_comes_from_the_config(self):
        with mock.patch.dict(os.environ, NIGHTLANE_SUGGEST_STALE_DAYS='2'):
            items, card = self.cards()
        self.assertTrue(items['s1']['stale'])
        self.assertIn('nightlane suggest done s1', card['s1'])

    def test_a_closed_suggestion_leaves_the_page(self):
        self.assertEqual(self.cli(['done', 's2', 'abc1234'])[0], 0)
        items, _ = self.cards()
        self.assertEqual(list(items), ['s1'])


# ------------------------------------------------------------- a close is housekeeping, not an owner decision (R1)
class ClosingIsNotAnOwnerDecision(Base):
    """The idle-manager nudge counts an owner decision (approve/skip) for the project as a nudge that led somewhere,
    and lifts a resting manager on one. A manager closing its own suggestions (`suggest done`, a CLOSED line) must
    count as neither: else it never rests, and the first scan after install lifts every resting manager at once
    (review round 1, 16 Dec)."""

    def setUp(self):
        super().setUp()
        for text in ('proposal 1', 'proposal 2'):
            ask.suggest(text, at=AT)
        self.repo = self.proj['a']
        self.nudge = {'since': AT.timestamp() - 7200, 'last': AT.timestamp() - 3600, 'tab': 'TA'}

    def test_a_close_does_not_make_a_nudge_fruitful(self):
        self.assertEqual(self.cli(['done', 's1', 'abc1234'])[0], 0)
        ask.close('s2', reason='out of date', at=LATER, project=self.repo)  # a CLOSED line's path
        self.assertEqual(sup.owner_decided(self.repo), 0)
        self.assertFalse(sup.fruitful(self.nudge, self.repo, 0, lambda: False))

    def test_a_close_does_not_lift_a_resting_manager(self):
        e = dict(self.nudge, rest='fruitless', rest_at=AT.timestamp() - 1800)
        self.assertEqual(self.cli(['done', 's1', 'abc1234'])[0], 0)
        self.assertEqual(sup.nudge_due(e, self.repo, 0, LATER.timestamp()), e['last'] + sup.MGR_REST)

    def test_an_owner_skip_still_counts(self):
        self.assertEqual(self.cli(['done', 's1', 'abc1234'])[0], 0)
        self.assertEqual(self.cli(['skip', 's2'])[0], 0)
        self.assertEqual(sup.owner_decided(self.repo), LATER.timestamp())
        self.assertTrue(sup.fruitful(self.nudge, self.repo, 0, lambda: False))
        e = dict(self.nudge, rest='fruitless', rest_at=AT.timestamp() - 1800)
        self.assertEqual(sup.nudge_due(e, self.repo, 0, LATER.timestamp()), LATER.timestamp() + sup.MGR_NUDGE)


# --------------------------------------------------------------------------------- the manager is told how to close
class WakeText(Base):
    def test_the_wake_tells_the_manager_to_run_suggest_done(self):
        pasted = []

        class B:
            name = 'fake'

            def paste(self, tab, text):
                pasted.append((tab, text))
                return True
        with mock.patch.object(sup, 'agent_state', lambda s: 'agent'), \
                mock.patch.object(sup, 'draft_watch', lambda *a, **k: False), \
                mock.patch.object(sup, 'idle', lambda s: True), \
                mock.patch.object(sup, 'safe_to_clear', lambda s: False), \
                mock.patch.object(sup, '_draft_seen', lambda *a, **k: None), \
                mock.patch.object(sup, 'bk', lambda s=None: B()):
            self.assertTrue(sup.wake_manager('TA', 'lane x finished.', {'handoff': '/p/PLAN.md'}))
        self.assertEqual(len(pasted), 1)
        self.assertIn('nightlane suggest done', pasted[0][1])


if __name__ == '__main__':
    unittest.main()
