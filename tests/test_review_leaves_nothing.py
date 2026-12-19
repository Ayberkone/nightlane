"""A lane never ends with a review finding left open, its hand-off lists only its own commits, and its tab says
when nightlane is checking it. Three things seen on 17 Dec:

(a) A finished lane's review round answered 5 findings, all `nit`, and `REVIEW: CLEAN`: the Review unit was ticked
    and the lane ended DONE with all 5 open (two were real bugs). Every finding becomes an R unit now, nits too
    (`Review nit: …`), a round with only nits is not clean, and the hand-off lists a nit that is still open.
(b) The same lane merged its base mid-run: the hand-off listed 82 commits and a squash message with other lanes'
    units. The commit list, its count and the squash message read the lane's own commits only (`<base>..<branch>`,
    no merge commits).
(c) While nightlane itself checks a lane (tick checks, the final full run, a review round) the tab sits at an empty
    prompt and the pill said `running`. The pill says `checking` with what is checked, and a tiled lane's tab title
    ends ` · checking` for as long as it lasts.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt, json, os, shutil, subprocess, sys, tempfile, unittest  # noqa: E401,E402
from unittest import mock  # noqa: E402

from _fsutil import _w  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import core, handoff, review, rules, supervisor  # noqa: E402
from nightlane.backends import cmux_split, cmux_tile  # noqa: E402
import test_finish_tab_final_run as u2  # noqa: E402  module imports: their own tests are not run twice
import test_tile_tab_titles as u4  # noqa: E402

MUST = 'FINDING: must-fix | app.py:1 | x is never checked | a wrong x ships unnoticed'
NIT = 'FINDING: nit | app.py:7 | name x is vague | readers guess'
NIT2 = 'FINDING: nit | hints.txt:3 | a malformed row is skipped silently | the checks after it never run'
GOAL = ('# g\n\n## Units\n\n- [x] U1 a done: abc1234\n  - verify: `true`\n'
        '- [ ] U2 Review: self-review the whole diff after:U1\n  - verify: `true`\n')


def git(repo, *a):
    return subprocess.run(['git', '-C', repo, *a], capture_output=True, text=True, check=True).stdout.strip()


def read(path):
    with open(path) as f:
        return f.read()


# ---------------------------------------------------------------- (a) every review finding is fixed, nits too
class NitsBecomeUnits(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='nl-leaves-nothing-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.dict(os.environ)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop('NIGHTLANE_LANE_REVIEW', None)  # the sandbox turns the review off for older tests
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-g.md')
        self.progress = os.path.join(self.tmp, 'NIGHTLANE-g-PROGRESS.md')
        _w(self.goal, GOAL)
        _w(self.progress, '# progress\n')
        self.st = {'status': 'running', 'goal': self.goal, 'progress': self.progress, 'cycle': 3}

    def answer(self, text):
        with mock.patch.object(core, 'event'):
            return review.record(self.st, 'LANE', text)

    def test_a_round_with_only_nits_adds_units_and_the_lane_goes_on(self):
        marker = self.answer(f'{NIT}\n{NIT2}\nREVIEW: CLEAN\nNIGHTLANE: DONE\n')
        self.assertEqual(marker, 'CONTINUE')  # not DONE: two known problems are still open
        text = read(self.goal)
        self.assertIn('- [ ] R1 Review nit: name x is vague (app.py:7)\n', text)
        self.assertIn('- [ ] R2 Review nit: a malformed row is skipped silently (hints.txt:3)\n', text)
        self.assertRegex(text, r'- \[ \] R1 Review nit: [^\n]*\n  - AC: fixed, with a test that shows it — '
                               r'readers guess \(review round 1, \d{4}-\d\d-\d\d\)\n')
        self.assertIn('- [ ] U2 Review: self-review the whole diff', text)  # the Review unit is not ticked
        self.assertNotIn('reviewed by nightlane', text)
        r = self.st['review']
        self.assertFalse(r['done'])  # the round after the fixes still runs
        self.assertEqual(r['rounds'][-1]['units'], ['R1', 'R2'])

    def test_a_must_fix_and_a_nit_each_get_their_own_unit(self):
        self.assertEqual(self.answer(f'{MUST}\n{NIT}\nNIGHTLANE: DONE\n'), 'CONTINUE')
        text = read(self.goal)
        self.assertEqual(text.count('- [ ] R'), 2)
        self.assertIn('Review finding: x is never checked (app.py:1)\n', text)
        self.assertIn('Review nit: name x is vague (app.py:7)\n', text)
        self.assertEqual(sorted(review.open_lines(self.st)),
                         ['app.py:1 — x is never checked', 'app.py:7 — name x is vague'])

    def test_the_last_rounds_nits_become_units_with_no_further_round(self):
        self.st['review'] = {'rounds': [{'round': n} for n in range(1, review.MAX_ROUNDS)], 'done': False,
                             'open': [], 'nits': []}
        self.assertEqual(self.answer(f'{NIT}\nREVIEW: CLEAN\nNIGHTLANE: DONE\n'), 'CONTINUE')
        self.assertIn('- [ ] R1 Review nit: name x is vague (app.py:7)\n', read(self.goal))
        r = self.st['review']
        self.assertTrue(r['done'])  # the round limit still bounds it
        self.assertEqual(len(r['rounds']), review.MAX_ROUNDS)
        self.assertEqual(r['rounds'][-1]['units'], ['R1'])
        self.assertIn('- [ ] U2 Review:', read(self.goal))

    def test_an_open_nit_is_listed_until_its_unit_is_ticked(self):
        self.answer(f'{NIT}\nREVIEW: CLEAN\nNIGHTLANE: DONE\n')
        self.assertEqual(review.open_lines(self.st), ['app.py:7 — name x is vague'])
        _w(self.goal, read(self.goal).replace('- [ ] R1 ', '- [x] R1 '))
        self.assertEqual(review.open_lines(self.st), [])

    def test_the_hand_off_lists_an_open_nit(self):
        # the lane ran out of cycles before it fixed the nit: the manager still reads it
        self.answer(f'{NIT}\nREVIEW: CLEAN\nNIGHTLANE: DONE\n')
        self.st.update(status='finished', finished_at='2026-12-17T09:00:00', finished_reason='max cycles reached')
        block = handoff.block('LANE', self.st)
        self.assertIn('- Open review findings:\n  - app.py:7 — name x is vague\n', block)

    def test_no_finding_at_all_is_still_clean(self):
        self.assertEqual(self.answer('Read it all.\nREVIEW: CLEAN\nNIGHTLANE: DONE\n'), 'DONE')
        self.assertTrue(self.st['review']['done'])
        self.assertIn('- [x] U2 Review:', read(self.goal))
        self.assertNotIn('- [ ] R', read(self.goal))
        self.assertEqual(review.open_lines(self.st), [])

    def test_the_prompt_says_every_finding_is_fixed(self):
        text = review.prompt(self.st)
        self.assertNotIn('not blocking', text)  # a nit used to be "worth noting, not blocking"
        self.assertIn('every finding is fixed before the lane ends', ' '.join(text.split()))
        self.assertIn('FINDING: nit |', text)


# ---------------------------------------------------------------- (b) the hand-off lists the lane's own commits
PLAN = os.path.join('.claude', 'plans', 'active', 'NIGHTLANE-other.md')


class OwnCommits(unittest.TestCase):
    """A lane that merged its base mid-run: `<start>..<branch>` also holds what other lanes landed on the base."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='nl-own-commits-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = repo = os.path.join(self.tmp, 'repo')
        os.makedirs(repo)
        git(repo, 'init', '-q', '-b', 'main')
        for k, v in (('user.email', 't@example.invalid'), ('user.name', 'T'), ('commit.gpgsign', 'false')):
            git(repo, 'config', k, v)
        git(repo, 'commit', '-q', '--allow-empty', '-m', 'base')
        start = git(repo, 'rev-parse', 'HEAD')
        git(repo, 'checkout', '-q', '-b', 'nightlane/own')
        git(repo, 'commit', '-q', '--allow-empty', '-m', 'feat: U1 own first thing')
        a = git(repo, 'rev-parse', 'HEAD')
        git(repo, 'checkout', '-q', 'main')  # meanwhile two units of another lane land on the base, plan file and all
        os.makedirs(os.path.dirname(os.path.join(repo, PLAN)))
        _w(os.path.join(repo, PLAN), 'the other lane\'s goal\n')
        git(repo, 'add', '-A')
        git(repo, 'commit', '-q', '-m', 'feat: U1 other lane thing')
        git(repo, 'commit', '-q', '--allow-empty', '-m', 'feat: U2 other lane more')
        git(repo, 'checkout', '-q', 'nightlane/own')
        git(repo, 'merge', '-q', '--no-ff', '-m', "Merge branch 'main' into nightlane/own", 'main')
        git(repo, 'commit', '-q', '--allow-empty', '-m', 'feat: U2 own second thing')
        b = git(repo, 'rev-parse', 'HEAD')
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-own.md')
        self.progress = os.path.join(self.tmp, 'NIGHTLANE-own-PROGRESS.md')
        _w(self.progress, '# progress\n')
        self.st = {'status': 'finished', 'goal': self.goal, 'progress': self.progress,
                   'finished_at': '2026-12-17T09:00:00', 'finished_reason': 'model reported DONE', 'cycle': 2,
                   'repo': repo, 'start_sha': start, 'start_units': 0, 'branch': 'nightlane/own', 'worktree': repo}
        self.shas = (a, b)

    def lane(self, base):
        _w(self.goal, f'# Own work only\n\nBase: {base}\n\n## Units\n\n- [x] U1 first done: {self.shas[0][:7]}\n'
                      f'- [x] U2 second done: {self.shas[1][:7]}\n')
        self.st['base'] = base
        return handoff.block('LANE', self.st)

    def test_the_commit_list_and_count_hold_only_the_lanes_own(self):
        text = self.lane('main')
        self.assertIn('- Commits (2):\n', text)
        self.assertIn('own first thing', text)
        self.assertIn('own second thing', text)
        self.assertNotIn('other lane', text)
        self.assertNotIn('Merge branch', text)

    def test_the_squash_message_holds_only_the_lanes_own_units(self):
        text = self.lane('main')
        msg = text.split("git commit -F- <<'EOF'\n", 1)[1].split('\nEOF\n', 1)[0]
        self.assertEqual(msg.splitlines(), ['Own work only', '', '- Own first thing', '- Own second thing'])

    def test_a_plan_file_another_lane_landed_is_not_the_lanes_to_keep_out(self):
        self.assertNotIn('git reset', self.lane('main'))  # the merged plan file is the base's, not this lane's

    def test_a_base_that_is_gone_falls_back_to_the_start_range(self):
        text = self.lane('no-such-branch')
        self.assertIn('- Commits (5):\n', text)  # as before: everything since the lane started
        self.assertIn('own first thing', text)


    def test_the_report_counts_only_the_lanes_own_and_still_proves_its_ticks(self):
        from nightlane import report
        self.lane('main')
        r = report.lane_report('LANE', self.st)
        self.assertEqual(r['verified']['commits'], 2)
        self.assertEqual([c['subject'] for c in r['commits']], ['feat: U2 own second thing', 'feat: U1 own first thing'])
        self.assertEqual(len(r['verified']['units']), 2)  # both ticks are still proven by git
        self.assertEqual(r['claimed']['unproven'], [])

    def test_the_dashboard_counts_only_the_lanes_own(self):
        from nightlane import dashboard_data
        self.lane('main')
        facts, _ = dashboard_data.git_facts(self.st, 0)
        self.assertEqual(facts['count'], 2)
        self.assertEqual([c['subject'] for c in facts['recent']], ['feat: U2 own second thing', 'feat: U1 own first thing'])
        self.assertEqual(len(facts['rows']), 5)  # the proof of ticks still reads the whole run

    def test_a_lane_whose_branch_is_in_its_base_keeps_the_start_range(self):
        git(self.repo, 'checkout', '-q', 'main')  # landed with a merge: HEAD of the repo is in the base
        git(self.repo, 'merge', '-q', '--ff-only', 'nightlane/own')
        self.assertIn('- Commits (5):\n', self.lane('main'))


class OwnCommitsSecondRun(unittest.TestCase):
    """A lane started a second time on its branch, base never merged: the fork point lies before the first run."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='nl-own-second-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = repo = os.path.join(self.tmp, 'repo')
        os.makedirs(repo)
        git(repo, 'init', '-q', '-b', 'main')
        for k, v in (('user.email', 't@example.invalid'), ('user.name', 'T'), ('commit.gpgsign', 'false')):
            git(repo, 'config', k, v)
        git(repo, 'commit', '-q', '--allow-empty', '-m', 'base')
        git(repo, 'checkout', '-q', '-b', 'nightlane/own')
        _w(os.path.join(repo, 'first.txt'), 'line\n' * 50)  # the first run's work, and a plan file it brought
        os.makedirs(os.path.dirname(os.path.join(repo, PLAN)))
        _w(os.path.join(repo, PLAN), 'an older goal\n')
        git(repo, 'add', '-A')
        git(repo, 'commit', '-q', '-m', 'feat: U1 first run')
        start = git(repo, 'rev-parse', 'HEAD')  # the second run starts here
        _w(os.path.join(repo, 'second.txt'), 'line\n')
        git(repo, 'add', '-A')
        git(repo, 'commit', '-q', '-m', 'feat: U1 second run')
        sha = git(repo, 'rev-parse', 'HEAD')
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-own.md')
        self.progress = os.path.join(self.tmp, 'NIGHTLANE-own-PROGRESS.md')
        _w(self.goal, f'# Second run\n\nBase: main\n\n## Units\n\n- [x] U1 second done: {sha[:7]}\n')
        _w(self.progress, '# progress\n')
        self.st = {'status': 'finished', 'goal': self.goal, 'progress': self.progress, 'base': 'main',
                   'finished_at': '2026-12-17T09:00:00', 'finished_reason': 'model reported DONE', 'cycle': 1,
                   'repo': repo, 'start_sha': start, 'start_units': 0, 'branch': 'nightlane/own', 'worktree': repo}

    def test_the_diff_of_a_second_run_starts_where_it_started(self):
        from nightlane import report
        r = report.lane_report('LANE', self.st)
        self.assertEqual([c['subject'] for c in r['commits']], ['feat: U1 second run'])
        self.assertIsNone(r['own_from'])  # no merge of the base: the range as it was
        self.assertEqual(r['verified']['diffstat'], {'files': 1, 'insertions': 1, 'deletions': 0})  # not 2 and 51

    def test_the_hand_off_of_a_second_run_holds_only_that_run(self):
        text = handoff.block('LANE', self.st)
        self.assertIn('- Commits (1):\n', text)
        self.assertNotIn('first run', text)
        self.assertNotIn('51 insertion', text)
        self.assertNotIn('git reset', text)  # the plan file came with the first run, before this start

    def test_a_merge_of_the_base_after_a_second_start_still_moves_the_diff(self):
        from nightlane import report
        git(self.repo, 'checkout', '-q', 'main')
        git(self.repo, 'commit', '-q', '--allow-empty', '-m', 'feat: U1 other lane thing')
        git(self.repo, 'checkout', '-q', 'nightlane/own')
        git(self.repo, 'merge', '-q', '--no-ff', '-m', "Merge branch 'main' into nightlane/own", 'main')
        r = report.lane_report('LANE', self.st)
        self.assertEqual([c['subject'] for c in r['commits']], ['feat: U1 second run'])
        self.assertEqual(r['own_from'], git(self.repo, 'rev-parse', 'main'))


# ---------------------------------------------------------------- (c) the pill and the tab title say `checking`
def doing(short, what=None):
    return {'what': what or short, 'short': short, 'since': '2026-12-17T10:00:00', 'mono': 1.0}


class FakeBar:
    """A backend that only keeps what the sidebar was told."""
    name = 'fake'

    def __init__(self):
        self.pills, self.cleared = [], 0

    def set_status(self, ws, text, icon=None, color=None, progress=None, label=None, target=None):
        self.pills.append((text, icon, color))
        return True

    def clear_status(self, ws, target=None):
        self.cleared += 1

    def log_line(self, *a, **kw):
        pass


class CheckingPill(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='nl-checking-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-g.md')
        _w(self.goal, '# g\n\n- [x] U1 a\n- [ ] U2 b\n- [ ] U3 c\n')
        self.st = {'status': 'running', 'goal': self.goal, 'workspace': 'WS', 'cycle': 2, 'max_cycles': 9}

    def pill(self):
        bar = FakeBar()
        with mock.patch.object(core, 'backend', return_value=bar), mock.patch.object(core, 'sidebar_on', lambda: True):
            self.assertTrue(core.sidebar(self.st, 'LANE'))
        self.assertEqual(len(bar.pills), 1)
        return bar.pills[0]

    def test_state_is_checking_while_nightlane_works_on_a_running_lane(self):
        for short in supervisor.CHECKING + ('review round 2',):
            self.assertEqual(core.sidebar_state({'status': 'running', 'doing': doing(short)}), 'checking', short)

    def test_the_agents_own_work_stays_running(self):
        self.assertEqual(core.sidebar_state({'status': 'running', 'doing': doing('agent at work')}), 'running')
        self.assertEqual(core.sidebar_state({'status': 'running'}), 'running')  # the next cycle: doing is gone

    def test_attention_and_the_end_outrank_checking(self):
        d = doing('final check')
        self.assertEqual(core.sidebar_state({'status': 'running', 'doing': d, 'attention': {'kind': 'k'}}), 'attention')
        self.assertEqual(core.sidebar_state({'status': 'finished', 'doing': d}), 'finished')  # a stale doing
        self.assertEqual(core.sidebar_state({'status': 'paused', 'doing': d}), 'paused')

    def test_checking_has_its_own_look(self):
        self.assertIn('checking', core.SIDEBAR_LOOK)
        icon, color, word = core.SIDEBAR_LOOK['checking']
        self.assertEqual(word, 'checking')
        self.assertNotIn((icon, color), [v[:2] for k, v in core.SIDEBAR_LOOK.items() if k != 'checking'])
        self.assertNotEqual(color, core.SIDEBAR_LOOK['running'][1])

    def test_the_pill_says_checking_and_what_is_checked(self):
        self.st['doing'] = doing('final check', 'final check: the whole test suite at 1acc205')
        text, icon, color = self.pill()
        self.assertTrue(text.startswith('checking · '), text)
        self.assertIn('final check', text)
        self.assertIn('U 1/3', text)
        self.assertEqual((icon, color), core.SIDEBAR_LOOK['checking'][:2])
        self.st['doing'] = doing('review round 2', 'review round 2 of the whole diff by claude')
        self.assertIn('review round 2', self.pill()[0])

    def test_the_pill_goes_back_when_the_next_cycle_starts(self):
        self.st['doing'] = doing('checking ticks', 'checking cycle 2 (picked tests)')
        self.assertTrue(self.pill()[0].startswith('checking · '))
        self.st.pop('doing')  # what the end of the checks does, right before the next cycle is typed
        text, icon, color = self.pill()
        self.assertTrue(text.startswith('running · '), text)
        self.assertNotIn('checking', text)
        self.assertEqual((icon, color), core.SIDEBAR_LOOK['running'][:2])


class CheckingPillWords(CheckingPill):
    """U4: the words of the pill, and which lanes never read `checking`."""

    def test_tick_checks_read_checking_ticks_not_checking_twice(self):
        self.st['doing'] = doing('checking ticks', 'checking cycle 2 (picked tests)')
        text = self.pill()[0]
        self.assertTrue(text.startswith('checking · ticks · NIGHTLANE-g · U 1/3'), text)
        self.assertEqual(text.count('checking'), 1, text)

    def test_a_stalled_or_limited_lane_keeps_its_own_word(self):
        d = doing('final check')
        self.assertEqual(core.sidebar_state({'status': 'stalled', 'doing': d}), 'stalled')
        self.assertEqual(core.sidebar_state({'status': 'blocked', 'doing': d}), 'blocked')
        at = dt.datetime(2026, 12, 17, 10, 0)
        lim = {'until': '2026-12-17T11:00:00'}
        self.assertEqual(core.sidebar_state({'status': 'running', 'doing': d, 'limit': lim}, at), 'limit')

    def test_the_supervisor_reads_the_same_labels(self):
        self.assertIs(supervisor.CHECKING, core.CHECKING)
        self.assertEqual(core.checking_short({'status': 'running', 'doing': doing('review round 2')}), 'review round 2')
        self.assertEqual(core.checking_short({'status': 'running', 'doing': 'x'}), '')
        self.assertEqual(core.checking_short(None), '')


for _n in dir(CheckingPill):  # the words class borrows setUp/pill only; CheckingPill's tests run once
    if _n.startswith('test_') and _n not in CheckingPillWords.__dict__:
        setattr(CheckingPillWords, _n, None)


class CheckingPillRulesEnd(unittest.TestCase):
    """R3: the detached `rules-end` painted `checking` and never painted again once its checks were over, so the pill
    said `checking · ticks` until the next supervisor tick (through the agent's whole next cycle with no supervisor)."""
    setUp, stale_full_run = u2.FinalRun.setUp, u2.FinalRun.stale_full_run  # the tab lane, not its tests

    def rules_end(self, marker, final_gate=None, status=None):
        """The state hook_stop leaves (rules_end pending), then `rules-end` itself; the pills painted, and the ones
        already painted when the next cycle was typed."""
        st = core.load(self.s)
        st.update(workspace='WS', rules_end={'marker': marker, 'streak': 0, 'cycle': 3})
        core.save(st, self.s)
        bar, at_spawn = FakeBar(), []

        def ticks(st, sid):
            if status:  # the owner pauses the lane while its ticks are checked
                core.save(dict(core.load(sid), status=status), sid)
            return []
        with mock.patch.object(core, 'backend', return_value=bar), mock.patch.object(core, 'sidebar_on', lambda: True), \
                mock.patch.object(core, 'finish'), mock.patch.object(core, 'check_ticks', ticks), \
                mock.patch.object(core, 'spawn_next_cycle', lambda *a, **k: at_spawn.append(list(bar.pills))), \
                mock.patch.object(rules, 'final_gate', side_effect=final_gate or (lambda *a, **k: (u2.PASS, []))):
            core.cli(['rules-end', self.s])
        return [p[0] for p in bar.pills], at_spawn

    def test_the_pill_is_back_to_running_when_the_next_cycle_is_typed(self):
        pills, at_spawn = self.rules_end('CONTINUE')
        self.assertTrue(pills[0].startswith('checking · ticks · '), pills)
        self.assertEqual(len(at_spawn), 1, 'the next cycle was not started')
        text, icon, color = at_spawn[0][-1]
        self.assertTrue(text.startswith('running · '), text)
        self.assertEqual((icon, color), core.SIDEBAR_LOOK['running'][:2])
        self.assertIsNone(core.load(self.s).get('doing'))

    def test_the_pill_leaves_checking_after_the_final_check(self):
        self.stale_full_run()
        seen = []

        def gate(st, lane, state_dir, head=None):
            seen.append(core.sidebar_state(st))
            return u2.PASS, []
        pills, _ = self.rules_end('DONE', final_gate=gate)  # finish is faked: it would clear the pill next
        self.assertEqual(seen, ['checking'])
        self.assertTrue(any(p.startswith('checking · final check · ') for p in pills), pills)
        self.assertTrue(pills[-1].startswith('running · '), pills)

    def test_a_lane_paused_during_the_checks_reads_paused_not_checking(self):
        pills, at_spawn = self.rules_end('CONTINUE', status='paused')
        self.assertEqual(at_spawn, [])  # nothing is typed into a paused lane
        self.assertTrue(pills[0].startswith('checking · '), pills)
        self.assertNotIn('checking', pills[-1])
        self.assertTrue(pills[-1].startswith(core.SIDEBAR_LOOK['paused'][2]), pills)


class CheckingTitle(u4.Titles):
    """A tiled lane's tab title reads `name · d/t · checking` while nightlane checks it (fake cmux throughout)."""

    def paint_lane(self, s, st):
        for i in {s, *cmux_split.lane(s)['ids']}:  # the lane's record, as the supervisor tick finds it
            _w(os.path.join(self.sd, f'{i}.json'), json.dumps(st))
        with mock.patch.object(core, 'backend', return_value=self.b), mock.patch.object(core, 'sidebar_on', lambda: True):
            self.assertTrue(core.sidebar(st, s))
        cmux_tile.keep_titles(self.b)  # the supervisor tick
        return self.cm.title(s)

    def test_title_says_checking_while_it_lasts_and_goes_back(self):
        s = self.lane()
        goal = os.path.join(self.tmp, 'NIGHTLANE-g.md')
        _w(goal, '# g\n\n- [x] U1 a\n- [ ] U2 b\n- [ ] U3 c\n')
        st = {'status': 'running', 'goal': goal, 'workspace': 'UUID-WS1', 'cycle': 2, 'max_cycles': 9,
              'doing': doing('agent at work')}
        self.assertEqual(self.paint_lane(s, st), 'mailtester-4 · 1/3')
        st['doing'] = doing('checking ticks', 'checking cycle 2 (all tests)')
        self.assertEqual(self.paint_lane(s, st), 'mailtester-4 · 1/3 · checking')
        self.cm.retitle(s, '✳ some topic')  # Claude retitles the tab mid-check: put back, still checking
        cmux_tile.keep_titles(self.b)
        self.assertEqual(self.cm.title(s), 'mailtester-4 · 1/3 · checking')
        st.pop('doing')  # the checks are over, the agent's next cycle starts
        self.assertEqual(self.paint_lane(s, st), 'mailtester-4 · 1/3')

    def test_a_checking_title_is_renamed_once_not_every_tick(self):
        s = self.lane()
        goal = os.path.join(self.tmp, 'NIGHTLANE-g.md')
        _w(goal, '# g\n\n- [x] U1 a\n- [ ] U2 b\n')
        st = {'status': 'running', 'goal': goal, 'workspace': 'UUID-WS1', 'cycle': 2, 'max_cycles': 9,
              'doing': doing('review round 1')}
        self.assertEqual(self.paint_lane(s, st), 'mailtester-4 · 1/2 · checking')
        n = len(self.renames())
        self.assertEqual(cmux_tile.keep_titles(self.b), [])
        self.assertEqual(len(self.renames()), n)
        st.pop('doing')
        self.assertEqual(self.paint_lane(s, st), 'mailtester-4 · 1/2')
        self.assertEqual(cmux_tile.keep_titles(self.b), [])  # and back only once
        self.assertEqual(len(self.renames()), n + 1)

    def test_a_finished_title_stays_done(self):
        s = self.lane()
        goal = os.path.join(self.tmp, 'NIGHTLANE-g.md')
        _w(goal, '# g\n\n- [x] U1 a\n- [x] U2 b\n')
        st = {'status': 'running', 'goal': goal, 'workspace': 'UUID-WS1', 'cycle': 2, 'max_cycles': 9,
              'doing': doing('final check')}
        self.assertEqual(self.paint_lane(s, st), 'mailtester-4 · 2/2 · checking')
        st.update(status='finished', finished_at='2026-12-17T09:00:00')  # a stale doing left behind does not show
        self.assertEqual(self.paint_lane(s, st), 'mailtester-4 · 2/2 done')


for _n in dir(u4.Titles):  # CheckingTitle borrows the Titles sandbox only; its tests run in test_tile_tab_titles
    if _n.startswith('test_') and _n not in CheckingTitle.__dict__:
        setattr(CheckingTitle, _n, None)


if __name__ == '__main__':
    unittest.main()
