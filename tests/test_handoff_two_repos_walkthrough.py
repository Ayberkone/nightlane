"""A walk-through of hand-off routing, kept tabs and landed copies together on a temp state with two repos.

Two repos share one state dir, each with its own manager. Lane A (repo-a) and lane B (repo-b) finish through
`core.finish`; the supervisor keeps A's tab open (a draft in its prompt); then `nightlane land --keep` lands A and archives its
goal to `<state>/landed/repo-a/`, and the owner removes A's worktree later by hand. After that, the four screens agree:
- the lane log names the hand-off file of the lane's own repo,
- `nightlane status --all` and `nightlane supervisor status` print the same "tab A … stays open" line,
- the report reads the landed copy, says so once, and counts what `status --all` counts.
And the CHANGELOG has a line for each under Unreleased. Never a real tab, claude or ~/.nightlane."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import _changelog  # noqa: E402
import contextlib, io, json, os, shutil, subprocess, tempfile, unittest  # noqa: E402
from unittest import mock  # noqa: E402

from nightlane import core, land, report, supervisor  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GOAL = ('# {k}\n\nVerify-all: `python3 check.py`\nBase: main\n\n## Units\n\n'
        '- [x] U1 first\n  - done: {sha}\n- [x] U2 second\n  - done: 0123abc\n- [ ] U3 third\n')
PROG = '# progress\n\n### 2026-12-04 cycle 2 — U2\nResult: did U2.\n**Next:** U3 — third\n'
WHY = 'draft in the prompt'


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True,
                          env=dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid',
                                   GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.invalid')).stdout.strip()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)


def read(path):
    with open(path) as f:
        return f.read()


class WalkThrough(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp())
        cls.state = os.path.join(cls.tmp, 'state')
        sup = os.path.join(cls.state, 'supervisor')
        os.makedirs(sup)
        cls.patches = [mock.patch.object(core, 'STATE_DIR', cls.state),
                       mock.patch.object(core, 'notify', lambda *a, **k: None),
                       mock.patch.object(core, 'release_awake', lambda *a, **k: None),
                       mock.patch.object(core, 'supervisor_down', lambda: None),
                       mock.patch.object(core, 'backends', None),
                       mock.patch.object(supervisor, 'running_pid', lambda: None),
                       mock.patch.object(supervisor, 'slog', lambda *a, **k: None)]
        for n in ('SUP_DIR', 'QUEUE', 'MEM', 'PID', 'LOG', 'HEARTBEAT', 'KICK'):
            v = sup if n == 'SUP_DIR' else os.path.join(sup, os.path.basename(getattr(supervisor, n)))
            cls.patches.append(mock.patch.object(supervisor, n, v))
        for p in cls.patches:
            p.start()
        cls.repos, cls.plans, cls.wts = {}, {}, {}
        for k in ('a', 'b'):
            r = os.path.join(cls.tmp, f'repo-{k}')
            os.makedirs(r)
            git(r, 'init', '-q', '-b', 'main')
            write(os.path.join(r, 'check.py'), 'import sys\nsys.exit(0)\n')
            write(os.path.join(r, 'docs', 'PLAN.md'), f'# plan {k}\n')
            git(r, 'add', '-A'); git(r, 'commit', '-qm', 'init')
            start = git(r, 'rev-parse', 'HEAD')
            wt = os.path.join(cls.tmp, f'wt-{k}')
            git(r, 'worktree', 'add', '-q', '-b', f'nightlane/{k}', wt)
            write(os.path.join(wt, f'{k}.txt'), 'work\n')
            git(wt, 'add', '-A'); git(wt, 'commit', '-qm', f'feat: U1 lane {k}')
            sha = git(wt, 'rev-parse', 'HEAD')
            goal = os.path.join(wt, f'NIGHTLANE-{k}.md')
            write(goal, GOAL.format(k=k, sha=sha[:7]))
            write(os.path.join(wt, f'NIGHTLANE-{k}-PROGRESS.md'), PROG)
            cls.repos[k], cls.plans[k], cls.wts[k] = r, os.path.join(r, 'docs', 'PLAN.md'), wt
            st = {'status': 'running', 'goal': goal, 'progress': os.path.join(wt, f'NIGHTLANE-{k}-PROGRESS.md'),
                  'deadline': '2026-12-04T20:00:00', 'cycle': 2, 'max_cycles': 25, 'repo': wt, 'worktree': wt,
                  'start_sha': start, 'start_units': 0, 'branch': f'nightlane/{k}'}
            core.save(st, k.upper())
        write(supervisor.QUEUE, json.dumps(
            {'manager_surface': 'MB', 'handoff': cls.plans['b'],
             'managers': {cls.repos['a']: {'surface': 'MA', 'handoff': cls.plans['a']},
                          cls.repos['b']: {'surface': 'MB', 'handoff': cls.plans['b']}}}))
        # both lanes finish the way a real lane does (state, units saved, hand-off block, lane log line)
        for s in ('A', 'B'):
            core.finish(core.load(s), s, 'model reported DONE')
        # the supervisor keeps A's tab open; B's tab closed
        write(supervisor.MEM, json.dumps({'A': {'close_kept': WHY},
                                          'B': {'close_kept': WHY, 'closed': core.load('B')['finished_at']}}))
        # then the owner lands A keeping its worktree (its goal is archived, the record keeps the worktree path),
        # and removes the worktree later by hand: the landed-copy case
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            cls.land_rc = land.cli(['nightlane/a', '--repo', cls.repos['a'], '--keep'])
        cls.land_out = out.getvalue()
        git(cls.repos['a'], 'worktree', 'remove', '--force', cls.wts['a'])

    @classmethod
    def tearDownClass(cls):
        for p in reversed(cls.patches):
            p.stop()
        shutil.rmtree(cls.tmp, True)

    def screen(self, fn, argv):
        out = io.StringIO()
        env = {k: v for k, v in os.environ.items() if k not in ('NIGHTLANE_LANE', 'CMUX_SURFACE_ID')}
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(out):
            self.assertEqual(fn(argv), 0)
        return out.getvalue()

    def report_a(self):
        return report.lane_report('A', core.load('A'), self.state)

    # --- the setting ---------------------------------------------------------------------------------------------
    def test_a_landed_and_its_goal_left_with_its_worktree(self):
        self.assertEqual(self.land_rc, 0, self.land_out)
        self.assertFalse(os.path.exists(self.wts['a']), self.land_out)
        st = core.load('A')
        self.assertEqual(st['landed']['into'], 'main')
        self.assertFalse(os.path.isfile(st['goal']))  # the record keeps the worktree path: the landed-copy case
        self.assertTrue(os.path.isfile(os.path.join(self.state, 'landed', 'repo-a', 'NIGHTLANE-a.md')))

    # --- the lane log ---------------------------------------------------------------------------------------------
    def test_lane_log_names_its_own_repos_handoff_file(self):
        self.assertIn(f"hand-off written to {self.plans['a']}", read(os.path.join(self.state, 'A.log')))
        self.assertIn(f"hand-off written to {self.plans['b']}", read(os.path.join(self.state, 'B.log')))
        self.assertIn('NIGHTLANE-a.md finished', read(self.plans['a']))
        self.assertNotIn('NIGHTLANE-a.md', read(self.plans['b']))
        self.assertNotIn('NIGHTLANE-b.md', read(self.plans['a']))

    # --- kept tab -------------------------------------------------------------------------------------------------
    def test_status_and_supervisor_status_print_the_same_kept_line(self):
        line = f'tab A (NIGHTLANE-a.md) stays open: {WHY}'
        sup = self.screen(supervisor.cli, ['status'])
        st = self.screen(core.cli, ['status', '--all'])
        self.assertIn(line, sup)
        self.assertIn(line, st)
        self.assertEqual([x for x in sup.splitlines() if 'stays open' in x],
                         [x for x in st.splitlines() if 'stays open' in x])
        self.assertNotIn('tab B', st)  # closed

    # --- report and status agree ------------------------------------------------------------------------------
    def test_report_reads_the_landed_copy_and_counts_what_status_counts(self):
        r = self.report_a()
        self.assertNotEqual(r['verdict'], 'goalmissing')
        self.assertEqual(r['goal_copy'], os.path.join(self.state, 'landed', 'repo-a', 'NIGHTLANE-a.md'))
        proven, total = len(r['verified']['units']), r['claimed']['total']
        claimed = len(r['claimed']['unproven'])
        self.assertEqual((proven, total, claimed), (1, 3, 1))
        label = f'{proven}/{total} proven · {claimed} claimed'
        st = self.screen(core.cli, ['status', '--all'])
        row = [x for x in st.splitlines() if 'NIGHTLANE-a.md' in x and 'stays open' not in x]
        self.assertTrue(row, st)
        self.assertIn(label, row[0])
        self.assertEqual(core.units_label(core.load('A')['goal'], core.load('A')), label)
        out = report.render([r], lang='en', width=140)
        self.assertEqual(out.count('goal from the landed copy'), 1, out)
        self.assertNotIn('moved or deleted', out)
        self.assertNotIn('goal file gone', st)

    def test_lane_b_still_reads_its_own_goal(self):
        r = report.lane_report('B', core.load('B'), self.state)
        self.assertIsNone(r['goal_copy'])
        self.assertEqual(r['claimed']['total'], 3)

    # --- CHANGELOG ----------------------------------------------------------------------------------------------
    def test_changelog_lines_under_unreleased(self):
        text = read(os.path.join(ROOT, 'CHANGELOG.md'))
        unreleased = _changelog.current(text)
        pats = (r'lane log names the file its hand-off really went to', r'R3[^\n]*`nightlane status`',
                r'W146[^\n]*landed copy', r'R2, R3 and W146: checked end to end')
        if _changelog.released(text):  # the cut strips the ids: the lines are still there, by what they say
            pats = (pats[0], r'`nightlane status` says which finished tabs stay open', r'landed copy',
                    r'Checked end to end')
        for pat in pats:
            self.assertRegex(unreleased, pat)


if __name__ == '__main__':
    unittest.main()
