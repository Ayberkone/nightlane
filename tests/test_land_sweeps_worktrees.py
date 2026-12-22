"""After a green land, `land` also removes the worktrees older finished lanes of the same repo left behind (merged by
hand, landed by an older nightlane, landed with `--keep`, kept dirty then cleaned), but only when nothing would be
lost: a `nightlane/*` worktree of this repo that a lane record names, no record naming it live or held, its branch
in the base (or squash-landed with no commit after the landing), no tab that may still be open, and nothing in it
but that lane's own goal/progress files with identical archived copies. Its branch goes only through
`delete_branch` (git must see it merged). `--keep`, `land_tidy = 0`, a red check and the dry run remove nothing."""
import io, os, re, subprocess, sys, unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (clean NIGHTLANE_* env, before nightlane)
import test_land_merge as u1  # noqa: E402
from nightlane import core, land, supervisor  # noqa: E402

git, write = u1.git, u1.write
ACTIVE = os.path.join('.claude', 'plans', 'active')
BEFORE = '2026-12-01T09:00:00'  # an older lane's commits
LANDED_AT = '2026-12-01T10:00:00'  # its squash landing
AFTER = '2026-12-01T11:00:00'  # a commit made after that landing


def git_at(cwd, when, *args):
    env = dict(os.environ, GIT_COMMITTER_DATE=when, GIT_AUTHOR_DATE=when)
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True,
                          env=env).stdout.strip()


class Sweep(u1.LandCase):
    def setUp(self):
        super().setUp()
        self.tabs = {}  # lane id -> what the stubbed tab_exists says (default False: the tab is gone)
        p = mock.patch.object(supervisor, 'tab_exists', side_effect=lambda s: self.tabs.get(s, False))
        p.start()
        self.addCleanup(p.stop)

    # --- building lanes --------------------------------------------------------------------------------------------
    def archive(self):
        return os.path.join(self.state, 'landed', 'repo')

    def older(self, name, merge='hand', status='finished', record=True, commit_goal=True, when=None, repo=None,
              tab=False, landed=None):
        """An older lane made the way `run --worktree` makes it: a worktree on nightlane/<name> from the base, its
        goal and progress in the goal folder, one unit commit. merge: 'hand' (git merge --no-ff into the base),
        'squash' (git merge --squash + commit on the base; the record says landed at LANDED_AT) or None.
        commit_goal: False leaves the goal/progress files untracked in the worktree. tab: what tab_exists says."""
        repo = repo or self.repo
        wt = os.path.join(self.tmp, 'wt-' + name)
        git(repo, 'worktree', 'add', '-q', '-b', 'nightlane/' + name, wt, 'base')
        goal = os.path.join(wt, ACTIVE, f'NIGHTLANE-{name}.md')
        write(goal, f'# goal {name}\n\n- [x] U1 {name}. done: abc1234\n')
        write(os.path.join(wt, ACTIVE, f'NIGHTLANE-{name}-PROGRESS.md'), f'# progress {name}\n')
        write(os.path.join(wt, f'{name}.txt'), 'work\n')
        git(wt, 'add', '--', f'{name}.txt', *([ACTIVE] if commit_goal else []))
        when = when or (BEFORE if merge == 'squash' else None)
        if when:
            git_at(wt, when, 'commit', '-qm', f'feat: U1 {name} thing')
        else:
            git(wt, 'commit', '-qm', f'feat: U1 {name} thing')
        st = {'status': status, 'goal': goal, 'worktree': wt, 'branch': 'nightlane/' + name, 'repo': wt,
              'progress': os.path.join(wt, ACTIVE, f'NIGHTLANE-{name}-PROGRESS.md'), 'started': BEFORE,
              'backend': 'cmux', 'surface': 'surface:' + name, 'workspace': 'workspace:1'}
        if merge == 'hand':
            git(repo, 'merge', '-q', '--no-ff', '-m', f'merge {name} by hand', 'nightlane/' + name)
        elif merge == 'squash':
            git(repo, 'merge', '-q', '--squash', 'nightlane/' + name)
            git_at(repo, LANDED_AT, 'commit', '-qm', f'{name} squashed')
            st['landed'] = {'into': 'base', 'sha': self.sha('base', repo), 'at': LANDED_AT,
                            'repo': os.path.abspath(repo)}
        if landed:
            st['landed'] = landed
        if record:
            core.save(st, 'lane-' + name)
        self.tabs['lane-' + name] = tab
        return wt

    def archived(self, name, goal_same=True, progress_same=True):
        """The archive's copies of an older lane's goal/progress files (as `land` would have made them)."""
        wt = os.path.join(self.tmp, 'wt-' + name)
        for rel, same in ((f'NIGHTLANE-{name}.md', goal_same), (f'NIGHTLANE-{name}-PROGRESS.md', progress_same)):
            with open(os.path.join(wt, ACTIVE, rel)) as f:
                text = f.read()
            write(os.path.join(self.archive(), rel), text if same else text + 'more\n')

    def landing(self, fail=False):
        """Lane a, the one landed now, with its own state record."""
        wt = self.lane('a', fail=fail)
        core.save({'status': 'finished', 'goal': os.path.join(wt, 'NIGHTLANE-a.md'), 'worktree': wt,
                   'branch': 'nightlane/a', 'repo': wt, 'started': BEFORE}, 'lane-a')
        return wt

    def all_cases(self):
        """(removed: {name: path}, kept: {name: path}) for every case below, lane a ready to land."""
        removed = {
            'b': self.older('b'),  # merged by hand, no landed key, clean, tab gone
            'c': self.older('c', merge='squash'),  # squash landed, branch not an ancestor, nothing after landing
            'arch': self.older('arch', commit_goal=False),  # only its own goal/progress, archived identically
        }
        self.archived('arch')
        kept = {
            'live': self.older('live', status='running'),
            'held': self.older('held', status='blocked'),
            'ahead': self.older('ahead', merge=None),  # a commit the base does not have
            'sqahead': self.older('sqahead', merge='squash'),
            'untr': self.older('untr'),
            'chg': self.older('chg'),
            'archdiff': self.older('archdiff', commit_goal=False),
            'tabopen': self.older('tabopen', tab=True),
            'tabunknown': self.older('tabunknown', tab=None),
            'norec': self.older('norec', record=False),
        }
        git_at(kept['sqahead'], AFTER, 'commit', '-q', '--allow-empty', '-m', 'fix: later work')
        write(os.path.join(kept['untr'], 'notes.txt'), 'mine\n')
        write(os.path.join(kept['chg'], 'chg.txt'), 'more work\n')
        self.archived('archdiff', progress_same=False)
        self.landing()
        return removed, kept

    # --- reading the result ----------------------------------------------------------------------------------------
    def branches(self, repo=None):
        return git(repo or self.repo, 'branch', '--list', '--format=%(refname:short)').splitlines()

    def worktrees(self, repo=None):
        rows = git(repo or self.repo, 'worktree', 'list', '--porcelain').splitlines()
        return [r[len('worktree '):] for r in rows if r.startswith('worktree ')]

    @staticmethod
    def naming(out, path):
        pat = re.compile(re.escape(path) + r'(?![\w-])')
        return [x for x in out.splitlines() if pat.search(x)]

    def assertKept(self, path, branch=None):
        self.assertTrue(os.path.isdir(path), path)
        self.assertIn(path, self.worktrees())
        if branch:
            self.assertIn(branch, self.branches())

    def assertGone(self, path):
        self.assertFalse(os.path.exists(path), path)
        self.assertNotIn(path, self.worktrees())

    def assertRemovedNothing(self, removed, kept):
        for name, path in {**removed, **kept}.items():
            self.assertKept(path, 'nightlane/' + name)

    # --- (a) (b) (c) ------------------------------------------------------------------------------------------------
    def test_land_removes_older_finished_worktrees_that_lose_nothing(self):
        removed, kept = self.all_cases()
        rc, out = self.land('a')
        self.assertEqual(rc, 0, out)
        # (a) merged by hand: worktree and branch gone, one line naming it
        self.assertGone(removed['b'])
        self.assertNotIn('nightlane/b', self.branches())
        lines = self.naming(out, removed['b'])
        self.assertEqual(len(lines), 1, out)
        self.assertIn('removed', lines[0])
        # (b) squash landed: worktree gone, branch kept (git does not see it merged), the line says why
        self.assertGone(removed['c'])
        self.assertIn('nightlane/c', self.branches())
        lines = self.naming(out, removed['c'])
        self.assertEqual(len(lines), 1, out)
        self.assertIn('removed', lines[0])
        self.assertRegex(lines[0], r'kept the branch nightlane/c: \S')
        # only its own goal/progress files were in it, and the archive has identical copies
        self.assertGone(removed['arch'])
        self.assertNotIn('nightlane/arch', self.branches())
        # (c) everything that would lose something, or may still be in use, stays
        for name, path in kept.items():
            with self.subTest(name):
                self.assertKept(path, 'nightlane/' + name)
        self.assertTrue(os.path.isfile(os.path.join(kept['untr'], 'notes.txt')))
        with open(os.path.join(kept['chg'], 'chg.txt')) as f:
            self.assertEqual(f.read(), 'more work\n')
        # the land itself still finished: its own worktree went and its record says landed
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'wt-a')), out)
        self.assertEqual(core.load('lane-a')['landed']['into'], 'base')

    def test_a_worktree_of_another_repo_is_left_alone(self):
        other = os.path.join(self.tmp, 'other')
        os.makedirs(other)
        git(other, 'init', '-q', '-b', 'base')
        for k, v in (('user.email', 't@example.invalid'), ('user.name', 'T'), ('commit.gpgsign', 'false')):
            git(other, 'config', k, v)
        write(os.path.join(other, 'README'), 'y\n')
        git(other, 'add', '-A')
        git(other, 'commit', '-qm', 'first')
        wt = self.older('x', repo=other)  # merged by hand into the other repo's base, clean, tab gone
        self.landing()
        rc, out = self.land('a')
        self.assertEqual(rc, 0, out)
        self.assertTrue(os.path.isdir(wt), out)
        self.assertIn(wt, self.worktrees(other))
        self.assertIn('nightlane/x', self.branches(other))
        self.assertEqual(self.naming(out, wt), [], out)

    def test_a_tab_that_may_still_be_open_keeps_the_worktree(self):
        # an owner chat may still run there (18 Dec: a lane landed with --keep for exactly that reason)
        open_ = self.older('tabopen', tab=True)
        unknown = self.older('tabunknown', tab=None)
        self.landing()
        rc, out = self.land('a')
        self.assertEqual(rc, 0, out)
        self.assertKept(open_, 'nightlane/tabopen')
        self.assertKept(unknown, 'nightlane/tabunknown')
        asked = {c.args[0] for c in supervisor.tab_exists.call_args_list}
        self.assertTrue({'lane-tabopen', 'lane-tabunknown'} <= asked, asked)

    def test_a_headless_lane_is_judged_by_its_agent_pid_not_a_tab(self):
        # a headless lane has no tab: its agent process (a session leader, as `run --headless` starts it) is what may
        # still run in the worktree, so asking tab_exists would give an answer that depends on the environment
        agent = subprocess.Popen(['sleep', '60'], start_new_session=True)
        self.addCleanup(agent.wait)
        self.addCleanup(agent.kill)
        gone = subprocess.Popen(['true'], start_new_session=True)
        gone.wait()
        wts = {}
        for name, pid in (('hlive', agent.pid), ('hdead', gone.pid), ('hnopid', None)):
            # tab True would keep a tab lane: a headless one must not be judged by it
            wts[name] = self.older(name, tab=True)
            st = core.load('lane-' + name)
            for k in ('surface', 'workspace'):
                st.pop(k)
            st.update(backend='headless', agent_pid=pid)
            core.save(st, 'lane-' + name)
        self.landing()
        rc, out = self.land('a')
        self.assertEqual(rc, 0, out)
        self.assertKept(wts['hlive'], 'nightlane/hlive')
        self.assertGone(wts['hdead'])
        self.assertGone(wts['hnopid'])
        asked = {c.args[0] for c in supervisor.tab_exists.call_args_list}
        self.assertFalse(asked & {'lane-hlive', 'lane-hdead', 'lane-hnopid'}, asked)
        rows = {r['branch']: r for r in land.judge_worktrees(self.repo, 'base')}
        self.assertIn(f'pid {agent.pid}', rows['nightlane/hlive']['why'])

    # --- (d) ------------------------------------------------------------------------------------------------------
    def test_keep_removes_nothing(self):
        removed, kept = self.all_cases()
        rc, out = self.land('a', '--keep')
        self.assertEqual(rc, 0, out)
        self.assertRemovedNothing(removed, kept)

    def test_off_switch_removes_nothing(self):
        removed, kept = self.all_cases()
        with mock.patch.dict(os.environ, {'NIGHTLANE_LAND_TIDY': '0'}):
            rc, out = self.land('a')
        self.assertEqual(rc, 0, out)
        self.assertRemovedNothing(removed, kept)

    def test_red_check_removes_nothing(self):
        removed = {'b': self.older('b'), 'c': self.older('c', merge='squash')}
        wt = self.landing(fail=True)
        rc, out = self.land('a')
        self.assertEqual(rc, 1, out)
        self.assertRemovedNothing(removed, {'a': wt})

    def test_dry_run_names_each_worktree_it_would_remove_and_removes_nothing(self):
        removed, kept = self.all_cases()
        rc, out = self.land('a', '--dry-run')
        self.assertEqual(rc, 0, out)
        self.assertRemovedNothing(removed, kept)
        for name, path in removed.items():
            with self.subTest(name):
                self.assertTrue(self.naming(out, path), out)
        for name, path in kept.items():
            with self.subTest(name):
                self.assertEqual([x for x in self.naming(out, path) if 'remove' in x], [], out)

    def test_landing_several_lanes_spares_the_ones_still_queued(self):
        # `land a b`: b is already in the base (nothing to land), clean, tab gone, so the sweep after a would
        # remove it; it must wait for b's own turn, which says "nothing to land" as before
        b = self.older('b')
        c = self.older('c')  # not queued: swept as usual
        self.landing()
        rc, out = self.land('a', 'nightlane/b', '--dry-run')
        self.assertEqual(rc, 0, out)
        self.assertEqual([x for x in self.naming(out, b) if 'remove' in x], [], out)
        self.assertTrue([x for x in self.naming(out, c) if 'remove' in x], out)
        rc, out = self.land('a', 'nightlane/b')
        self.assertEqual(rc, 0, out)
        self.assertIn('nothing to land: base already has every commit of nightlane/b', out)
        self.assertKept(b, 'nightlane/b')
        self.assertGone(c)
        self.assertEqual(core.load('lane-a')['landed']['into'], 'base')

    # --- (e) ------------------------------------------------------------------------------------------------------
    def test_git_refusing_one_worktree_still_sweeps_the_others_and_finishes_the_land(self):
        b, c = self.older('b'), self.older('c', merge='squash')
        git(self.repo, 'worktree', 'lock', '--reason', 'test', b)  # `git worktree remove --force` refuses it
        self.landing()
        rc, out = self.land('a')
        self.assertEqual(rc, 0, out)
        self.assertKept(b, 'nightlane/b')
        self.assertTrue(self.naming(out, b), out)
        self.assertGone(c)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'wt-a')), out)
        self.assertEqual(core.load('lane-a')['landed']['into'], 'base')

    def test_an_error_in_the_sweep_never_skips_the_cleanup_and_the_landed_record(self):
        b = self.older('b')
        self.landing()
        with mock.patch.object(land, 'sweep_worktrees', side_effect=RuntimeError('boom')):
            rc, out = self.land('a')
        self.assertEqual(rc, 0, out)
        self.assertIn('boom', out)
        self.assertKept(b, 'nightlane/b')
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'wt-a')), out)
        self.assertEqual(core.load('lane-a')['landed']['into'], 'base')


class Tidy(Sweep):
    """`nightlane land --tidy` with no lane runs only the two sweeps, for a repo with nothing to land right now."""

    def test_tidy_with_no_lane_removes_what_loses_nothing_and_says_what_stays(self):
        removed, kept = self.all_cases()
        rc, out = self.land('--tidy')
        self.assertEqual(rc, 0, out)
        self.assertGone(removed['b'])
        self.assertNotIn('nightlane/b', self.branches())
        self.assertGone(removed['arch'])
        self.assertNotIn('nightlane/arch', self.branches())
        self.assertGone(removed['c'])
        self.assertIn('nightlane/c', self.branches())  # squash landed: git does not see it merged
        self.assertRegex(out, r'kept the branch nightlane/c: \S')
        for name, path in kept.items():
            with self.subTest(name):
                self.assertKept(path, 'nightlane/' + name)
                lines = self.naming(out, path)
                self.assertEqual(len(lines), 1, out)  # each kept one is named once, with why
                self.assertIn('kept', lines[0])
                self.assertNotIn('remove', lines[0])
        # lane a was not landed: --tidy never lands, and its worktree has commits the base does not have
        self.assertKept(os.path.join(self.tmp, 'wt-a'), 'nightlane/a')
        self.assertNotIn('landed', core.load('lane-a'))

    def test_tidy_dry_run_removes_nothing_and_names_what_it_would_remove(self):
        removed, kept = self.all_cases()
        rc, out = self.land('--tidy', '--dry-run')
        self.assertEqual(rc, 0, out)
        self.assertRemovedNothing(removed, kept)
        for name, path in removed.items():
            with self.subTest(name):
                self.assertTrue([x for x in self.naming(out, path) if 'remove' in x], out)
        for name, path in kept.items():
            with self.subTest(name):
                self.assertEqual([x for x in self.naming(out, path) if 'remove' in x], [], out)

    def test_tidy_judges_against_into_when_given(self):
        # b is merged into base only; judged against another branch it has commits that branch lacks
        b = self.older('b')
        git(self.repo, 'branch', 'other', 'base~1')
        rc, out = self.land('--tidy', '--into', 'other')
        self.assertEqual(rc, 0, out)
        self.assertKept(b, 'nightlane/b')
        self.assertIn('other does not have', ''.join(self.naming(out, b)))
        rc, out = self.land('--tidy', '--into', 'nope')
        self.assertEqual(rc, 2, out)
        self.assertKept(b, 'nightlane/b')

    def test_cli_docs_list_a_missing_into_branch_under_exit_2(self):
        # `land --tidy --into <missing>` exits 2 (test above); the reference's exit-code line must say so
        with open(os.path.join(HERE, '..', 'docs', 'reference', 'cli.md'), encoding='utf-8') as f:
            line = next(x for x in f if x.startswith('- Exit codes:') and '`--tidy` done' in x)
        two = line.split('`2`', 1)[1]
        self.assertIn('a missing `--into` branch', two)
        self.assertIn('`--tidy --keep` with no lane', two)

    def test_how_it_works_step_names_the_squash_case_and_held_lanes(self):
        # the sweep also removes a squash-landed worktree (branch kept) and keeps one whose record is held
        with open(os.path.join(HERE, '..', 'docs', 'how-it-works.md'), encoding='utf-8') as f:
            step = next(x for x in f if x.startswith('7. **It removes older landed worktrees**'))
        self.assertIn('landed squashed', step)
        self.assertIn('branch stays', step)
        self.assertIn('live or held', step)

    def test_tidy_moves_older_landed_start_copies(self):
        rel = os.path.join(ACTIVE, 'NIGHTLANE-old.md')
        write(os.path.join(self.repo, rel), '# goal old\n')  # the untracked start copy in the main checkout
        before = 1764583200  # 2026-12-01: written before that lane started
        os.utime(os.path.join(self.repo, rel), (before, before))
        write(os.path.join(self.archive(), 'NIGHTLANE-old.md'), '# goal old\n\n- [x] U1 old. done: abc1234\n')
        wt = os.path.join(self.tmp, 'gone-old')
        core.save({'status': 'finished', 'goal': os.path.join(wt, rel), 'worktree': wt, 'branch': 'nightlane/old',
                   'repo': wt, 'started': '2026-12-02T09:00:00',
                   'landed': {'into': 'base', 'sha': 'f' * 40, 'at': '2026-12-02T10:00:00',
                              'repo': self.repo}}, 'lane-old')
        rc, out = self.land('--tidy', '--dry-run')
        self.assertEqual(rc, 0, out)
        self.assertTrue(os.path.isfile(os.path.join(self.repo, rel)), out)
        self.assertIn('NIGHTLANE-old.md', out)
        rc, out = self.land('--tidy')
        self.assertEqual(rc, 0, out)
        self.assertFalse(os.path.exists(os.path.join(self.repo, rel)), out)
        self.assertTrue(os.path.isfile(os.path.join(self.archive(), 'start-copies', 'NIGHTLANE-old.md')), out)

    def test_tidy_with_a_lane_lands_it_and_sweeps_as_usual(self):
        b = self.older('b')
        self.landing()
        rc, out = self.land('a', '--tidy')
        self.assertEqual(rc, 0, out)
        self.assertEqual(core.load('lane-a')['landed']['into'], 'base')
        self.assertGone(b)

    def test_without_tidy_a_lane_is_still_required(self):
        for argv in ([], ['--dry-run']):
            with self.subTest(argv):
                err = io.StringIO()
                with redirect_stderr(err), self.assertRaises(SystemExit) as e:
                    land.cli(argv + ['--repo', self.repo])
                self.assertEqual(e.exception.code, 2)
                self.assertIn('the following arguments are required: lane', err.getvalue())

    def test_help_says_a_lane_is_required_unless_tidy(self):
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit) as e:
            land.cli(['--help'])
        self.assertEqual(e.exception.code, 0)
        self.assertIn('(required unless --tidy)', ' '.join(out.getvalue().split()))

    def test_tidy_with_keep_and_no_lane_is_refused(self):
        b = self.older('b')
        with self.assertRaises(SystemExit) as e:
            self.land('--tidy', '--keep')
        self.assertEqual(e.exception.code, 2)
        self.assertKept(b, 'nightlane/b')


class Doctor(Sweep):
    """`nightlane doctor` tells the landed-and-clean worktrees (the sweep's own rules, read-only) apart from the ones
    that still need a review, and never calls a running lane's worktree one to review."""

    def rows(self):
        from nightlane import doctor
        c = doctor.c_worktrees(self.repo)
        return c if isinstance(c, list) else [c]

    def test_doctor_splits_landed_and_clean_from_review_and_running(self):
        removed, kept = self.all_cases()
        rows = self.rows()
        before = self.worktrees()
        landed = [r for r in rows if 'landed and clean' in r['detail']]
        review = [r for r in rows if 'review with' in r['detail']]
        self.assertEqual(len(landed), 1, rows)
        self.assertEqual(len(review), 1, rows)
        line = landed[0]['detail']
        self.assertTrue(line.startswith(f'{len(removed)} landed and clean'), line)
        self.assertIn(f'nightlane land --tidy --repo {self.repo}', line)
        for name, path in removed.items():
            with self.subTest(landed=name):
                self.assertRegex(line, rf'nightlane/{name}(?![\w-])')
                self.assertNotIn(path, line)  # branch names only
                self.assertNotRegex(review[0]['detail'], rf'nightlane/{name}(?![\w-])')
        for name in ('live', 'held'):  # a running (or held) lane is in neither line
            with self.subTest(running=name):
                for r in landed + review:
                    self.assertNotRegex(r['detail'], rf'nightlane/{name}(?![\w-])')
                self.assertTrue([r for r in rows if f'nightlane/{name} at {kept[name]}' in r['detail']], rows)
        for name in set(kept) - {'live', 'held'}:  # the rest keep today's line and hint
            with self.subTest(review=name):
                self.assertIn(f'nightlane/{name} at {kept[name]}', review[0]['detail'])
                self.assertNotRegex(line, rf'nightlane/{name}(?![\w-])')
        self.assertIn('nightlane/a at ', review[0]['detail'])  # not landed yet: its commits are not in the base
        self.assertEqual(self.worktrees(), before)  # doctor only reads
        from nightlane import doctor
        self.assertEqual({r['status'] for r in rows}, {doctor.OK})

    def test_with_land_tidy_off_doctor_does_not_promise_the_next_land(self):
        removed, _ = self.all_cases()
        with mock.patch.dict(os.environ, {'NIGHTLANE_LAND_TIDY': '0'}):
            rows = self.rows()
        landed = [r['detail'] for r in rows if 'landed and clean' in r['detail']]
        self.assertEqual(len(landed), 1, rows)
        self.assertNotIn('next `nightlane land`', landed[0])  # land sweeps nothing with the switch off
        self.assertIn(f'`nightlane land --tidy --repo {self.repo}`', landed[0])
        for name in removed:
            self.assertRegex(landed[0], rf'nightlane/{name}(?![\w-])')


for _n in [n for n in vars(Sweep) if n.startswith('test_')]:  # Tidy and Doctor reuse Sweep's lanes, not its tests
    setattr(Tidy, _n, None)
    setattr(Doctor, _n, None)


if __name__ == '__main__':
    unittest.main()
