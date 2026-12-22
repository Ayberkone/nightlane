"""A finished lane writes its hand-off for the manager (nightlane itself, not the model).

One block per finish in the manager handoff file (queue.json `handoff`, else <state dir>/handoff.md); a second
tick adds nothing; a lane stopped by command writes nothing; the summary prompt points the owner at the file."""
import json, os, subprocess, sys, tempfile, time, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _r, _w, _wj  # noqa: E402
import test_nightlane_supervisor as base  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from nightlane import core, handoff  # noqa: E402

GOAL = ('# demo\n\n## Units\n\n- [x] U1 first done: {a}\n- [x] U2 second done: {b}\n- [ ] U3 third\n'
        '  - BLOCKED(owner): which colour should the button be? — since 2026-11-30\n')
PROGRESS = ('# progress\n\n### 2026-11-30 10:00 cycle 1 — U1\nResult: did U1\n**Next:** U2 — second\n\n'
            '### 2026-11-30 11:00 cycle 2 — U2\nResult: did U2\n**Next:** U3 — wait for the colour\n')


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True).stdout.strip()


class HandoffBlock(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.state = os.path.join(self.tmp, 'state'); os.makedirs(self.state)
        self.repo = os.path.join(self.tmp, 'repo'); os.makedirs(self.repo)
        git(self.repo, 'init', '-q', '-b', 'nightlane/demo')
        git(self.repo, 'config', 'user.email', 't@t'); git(self.repo, 'config', 'user.name', 't')
        git(self.repo, 'commit', '-q', '--allow-empty', '-m', 'base')
        start = git(self.repo, 'rev-parse', 'HEAD')
        shas = []
        for msg in ('feat: U1 first', 'feat: U2 second', 'progress: cycle 2'):
            git(self.repo, 'commit', '-q', '--allow-empty', '-m', msg); shas.append(git(self.repo, 'rev-parse', 'HEAD'))
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-demo.md'); _w(self.goal, GOAL.format(a=shas[0][:7], b=shas[1][:7]))
        self.progress = os.path.join(self.tmp, 'NIGHTLANE-demo-PROGRESS.md'); _w(self.progress, PROGRESS)
        self.st = {'status': 'finished', 'goal': self.goal, 'progress': self.progress, 'deadline': '2026-11-30T20:00:00',
                   'finished_at': '2026-11-30T12:00:00', 'finished_reason': 'model reported DONE', 'cycle': 2,
                   'repo': self.repo, 'start_sha': start, 'start_units': 0, 'branch': 'nightlane/demo',
                   'worktree': self.repo}

    def text(self, path=None):
        p = path or os.path.join(self.state, 'handoff.md')
        return _r(p) if os.path.exists(p) else ''

    def test_one_block_with_commits_question_and_next_and_a_second_write_adds_nothing(self):
        p = handoff.write('LANE', self.st, state_dir=self.state)
        self.assertEqual(p, os.path.join(self.state, 'handoff.md'))
        first = self.text()
        self.assertEqual(first.count('<!-- nightlane:handoff '), 1)
        for want in ('NIGHTLANE-demo.md finished', 'model reported DONE', 'nightlane/demo', self.repo,
                     '2 of 2 units ticked this run proven by git', '2/3 done', 'feat: U1 first', 'feat: U2 second', 'progress: cycle 2',
                     'U3: which colour should the button be?', 'U3 — wait for the colour', '2026-11-30 12:00'):
            self.assertIn(want, first)
        self.assertIsNone(handoff.write('LANE', self.st, state_dir=self.state))
        self.assertEqual(self.text(), first)

    def test_a_lane_stopped_by_command_writes_nothing(self):
        self.st['finished_reason'] = 'stopped by command'
        self.assertIsNone(handoff.write('LANE', self.st, state_dir=self.state))
        self.assertEqual(self.text(), '')

    def test_the_queue_handoff_file_wins(self):
        mine = os.path.join(self.tmp, 'mgr-handoff.md'); _w(mine, '# manager notes\n')
        os.makedirs(os.path.join(self.state, 'supervisor'))
        _wj(os.path.join(self.state, 'supervisor', 'queue.json'), {'handoff': mine})
        self.assertEqual(handoff.path(self.state), mine)
        handoff.write('LANE', self.st, state_dir=self.state)
        self.assertTrue(self.text(mine).startswith('# manager notes\n'))
        self.assertIn('feat: U1 first', self.text(mine))
        self.assertFalse(os.path.exists(os.path.join(self.state, 'handoff.md')))

    def test_more_than_ten_commits_are_cut_with_the_git_log_hint(self):
        for i in range(10):
            git(self.repo, 'commit', '-q', '--allow-empty', '-m', f'chore: extra {i}')
        handoff.write('LANE', self.st, state_dir=self.state)
        self.assertIn('… and 3 more (git log nightlane/demo)', self.text())

    def review_left_open(self):
        """Review round 2 left two must-fix findings open (the lane ends after MAX_ROUNDS) on an all-ticked goal."""
        self.all_ticked()
        must = [{'kind': 'must-fix', 'where': 'app/core.py:12', 'what': 'final_marker lets DONE through',
                 'why': 'a known regression lands'},
                {'kind': 'must-fix', 'where': '', 'what': 'no  test\n for the skip', 'why': 'w'}]
        self.st['review'] = {'rounds': [{'round': 1}, {'round': 2, 'must_fix': must}], 'done': True, 'open': must,
                             'nits': []}

    def all_ticked(self):
        git(self.repo, 'commit', '-q', '--allow-empty', '-m', 'feat: U3 third')
        sha = git(self.repo, 'rev-parse', '--short=7', 'HEAD')
        _w(self.goal, _r(self.goal).replace('- [ ] U3 third\n  - BLOCKED(owner): which colour should the button be? '
                                            '— since 2026-11-30\n', f'- [x] U3 third done: {sha}\n'))

    def test_open_review_findings_are_listed_in_the_handoff(self):
        self.review_left_open()
        handoff.write('LANE', self.st, state_dir=self.state)
        text = self.text()
        self.assertIn('- Open review findings:\n  - app/core.py:12 — final_marker lets DONE through\n'
                      '  - - — no test for the skip\n', text)
        self.assertLess(text.index('- Open review findings:'), text.index('- Next:'))

    def test_no_open_findings_no_line(self):
        self.st['review'] = {'rounds': [{'round': 1}], 'done': True, 'open': [], 'nits': []}
        handoff.write('LANE', self.st, state_dir=self.state)
        self.assertNotIn('Open review findings', self.text())

    def test_the_morning_report_says_the_lane_has_open_findings(self):
        from nightlane import report
        old = core.STATE_DIR
        core.STATE_DIR = self.state
        try:
            self.all_ticked()
            r = report.lane_report('LANE', self.st)
            self.assertEqual(r['outcome'], 'r_ready')  # without the findings: ready to merge
            self.assertFalse(report.needs_you(r))
            self.review_left_open()
            r = report.lane_report('LANE', self.st)
        finally:
            core.STATE_DIR = old
        self.assertEqual(r['outcome'], 'r_needs_review')
        self.assertTrue(report.needs_you(r))
        text = report.render([r], lang='en', width=200)
        self.assertIn('needs you: review findings left open: 2 (app/core.py:12 — final_marker lets DONE through)', text)
        self.assertIn('⚠ Open review findings (2):', text)
        self.assertIn('app/core.py:12 — final_marker lets DONE through', text)
        self.assertNotIn('Land it', text)
        self.assertIn('needs you', report.render([r], lang='en', width=200).split('\n')[0])

    def test_summary_prompt_names_the_handoff_file_and_gives_the_owner_no_to_dos(self):
        old = core.STATE_DIR
        core.STATE_DIR = self.state
        try:
            prompt = core.summary_prompt(self.st)
        finally:
            core.STATE_DIR = old
        self.assertTrue(prompt.startswith(core.SUMMARY_PREFIX))
        self.assertIn(os.path.join(self.state, 'handoff.md'), prompt)
        self.assertNotIn('what is left', prompt)
        self.assertIn('only', prompt.lower())


class HandoffFromTheSupervisor(unittest.TestCase):
    """The real hook + supervisor: the finish writes the block once; ticks never add a second one."""
    def setUp(self):
        base.Supervisor.setUp(self)
        _w(self.goal, '- [x] a\n- [x] b\n')  # the lane's DONE is real: a DONE with units open is refused

    for _n in ('mkgoal', 'screen', 'sup', 'ap', 'st', 'patch', 'calls', 'lane_log', 'suplog', 'mem', 'start', 'finish'):
        locals()[_n] = getattr(base.Supervisor, _n)
    del _n

    def handoff_text(self):
        p = os.path.join(self.state, 'handoff.md')
        return _r(p) if os.path.exists(p) else ''

    def test_finish_writes_one_block_and_two_ticks_add_nothing_and_the_wake_names_it(self):
        self.start(); self.sup('manager', 'MGR')
        self.finish()
        self.assertEqual(self.handoff_text().count('<!-- nightlane:handoff '), 1)
        self.sup('tick'); self.sup('tick')
        self.assertEqual(self.handoff_text().count('<!-- nightlane:handoff '), 1)
        self.assertIn('NIGHTLANE-one.md finished', self.calls().split('paste --surface MGR --submit SUPERVISOR EVENT')[-1])
        self.assertIn(os.path.join(self.state, 'handoff.md'), self.calls())

    def test_a_lost_block_is_written_by_the_next_tick_once(self):
        self.start(); self.finish()
        os.remove(os.path.join(self.state, 'handoff.md'))
        self.sup('tick'); self.sup('tick')
        self.assertEqual(self.handoff_text().count('<!-- nightlane:handoff '), 1)

    def test_a_stop_by_command_writes_no_block(self):
        self.start()
        r = self.ap('stop'); self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.sup('tick')
        self.assertEqual(self.handoff_text(), '')


class HandoffFromAHeadlessLane(unittest.TestCase):
    """The tick skipped headless lanes after the watchdog, so a finished one never woke the manager."""
    def setUp(self):
        base.Supervisor.setUp(self)
        _w(self.goal, '- [x] a\n- [x] b\n')  # the lane's DONE is real: a DONE with units open is refused

    for _n in ('mkgoal', 'screen', 'sup', 'ap', 'st', 'patch', 'calls', 'lane_log', 'suplog', 'mem', 'start', 'finish'):
        locals()[_n] = getattr(base.Supervisor, _n)
    del _n
    WAKE = 'paste --surface MGR --submit SUPERVISOR EVENT'

    def handoff_text(self):
        p = os.path.join(self.state, 'handoff.md')
        return _r(p) if os.path.exists(p) else ''

    def headless(self):
        self.patch(backend='headless', workspace=None)

    def test_a_finished_headless_lane_wakes_the_manager_once_with_its_block(self):
        self.start(); self.sup('manager', 'MGR')
        self.finish(); self.headless()
        for _ in range(3):
            self.sup('tick')
        self.assertEqual(self.handoff_text().count('<!-- nightlane:handoff '), 1)
        self.assertEqual(self.calls().count(self.WAKE), 1)
        wake = self.calls().split(self.WAKE)[-1]
        self.assertIn('NIGHTLANE-one.md finished', wake)
        self.assertIn('hand-off', wake)
        self.assertIn(os.path.join(self.state, 'handoff.md'), wake)
        self.assertNotIn('read-screen --surface LANE', self.calls())  # never reads a headless "tab"

    def test_a_lost_headless_block_is_written_by_the_next_tick_once(self):
        self.start(); self.finish(); self.headless()
        os.remove(os.path.join(self.state, 'handoff.md'))
        self.sup('tick'); self.sup('tick')
        self.assertEqual(self.handoff_text().count('<!-- nightlane:handoff '), 1)

    def test_a_headless_lane_stopped_by_command_wakes_nobody(self):
        self.start(); self.sup('manager', 'MGR')
        r = self.ap('stop'); self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.headless()
        for _ in range(3):
            self.sup('tick')
        self.assertNotIn(self.WAKE, self.calls())
        self.assertEqual(self.handoff_text(), '')


if __name__ == '__main__':
    unittest.main()
