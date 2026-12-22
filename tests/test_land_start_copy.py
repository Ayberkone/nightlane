"""`nightlane run --worktree` copies the goal (and its progress file) from the checkout it was started in into the
lane's worktree; the lane ticks its own copy and the start copy is never updated again. After a green land, `land`
moves that untracked start copy out of the main checkout into the archive (`<archive>/start-copies/`), so landed
work no longer shows in `git status` there as an open goal. Older landed lanes of the same repo whose start copies
are still there are moved at the same time. Nothing is deleted, nothing git tracks is moved; `--keep`, a red check,
the dry run and the off switch (`NIGHTLANE_LAND_TIDY=0`) move nothing."""
import datetime as dt, glob, os, sys, time, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401
import test_land_merge as u1  # noqa: E402
from nightlane import core, land  # noqa: E402

git, write = u1.git, u1.write
ACTIVE = os.path.join('.claude', 'plans', 'active')
START = u1.GOAL.format(base='base')  # the goal as the lane was started: U1 unticked
TICKED = START.replace('- [ ] U1 a', '- [x] U1 a. done: abc1234')


class StartCopy(u1.LandCase):
    def archive(self):
        return os.path.join(self.state, 'landed', 'repo')

    def starts(self):
        return os.path.join(self.archive(), 'start-copies')

    def main(self, name, progress=False):
        return os.path.join(self.repo, ACTIVE, f'NIGHTLANE-{name}{"-PROGRESS" if progress else ""}.md')

    def lane_from_start(self, name='a', fail=False):
        """A lane made the way `run --worktree` makes it: the goal and progress written in the main checkout
        (untracked), copied into a new worktree on nightlane/<name>, where the lane ticks its own copy."""
        write(self.main(name), START)
        write(self.main(name, True), f'# progress {name}\n')
        wt = os.path.join(self.tmp, 'wt-' + name)
        git(self.repo, 'worktree', 'add', '-q', '-b', 'nightlane/' + name, wt, 'base')
        write(os.path.join(wt, ACTIVE, f'NIGHTLANE-{name}.md'), TICKED)
        write(os.path.join(wt, ACTIVE, f'NIGHTLANE-{name}-PROGRESS.md'), f'# progress {name}\n\nU1 done\n')
        write(os.path.join(wt, f'{name}.txt'), 'work\n')
        if fail:
            write(os.path.join(wt, 'check.py'), 'import sys\nprint("FAIL: test_thing broke")\nsys.exit(1)\n')
        git(wt, 'add', '--', f'{name}.txt', 'check.py')
        git(wt, 'commit', '-qm', f'feat: U1 {name} thing')
        return wt

    def untracked(self):
        return [r[3:] for r in git(self.repo, 'status', '--porcelain', '--untracked-files=all').splitlines()
                if r.startswith('??')]

    def landed_lane(self, sid, name, repo=None, archived=True, landed=True, goal_in_archive=False):
        """A state record of an older lane (its worktree gone) and its untracked start copy in the main checkout.
        goal_in_archive: the record's `goal` already points at the archived copy, as some older records have it."""
        wt = os.path.join(self.tmp, 'gone-' + name)
        goal = os.path.join(self.archive() if goal_in_archive else os.path.join(wt, ACTIVE), f'NIGHTLANE-{name}.md')
        st = {'status': 'finished', 'goal': goal, 'worktree': wt, 'branch': 'nightlane/' + name, 'repo': wt,
              'progress': os.path.join(self.archive(), f'NIGHTLANE-{name}-PROGRESS.md')}
        if landed:
            st['landed'] = {'into': 'base', 'sha': 'f' * 40, 'at': '2026-12-01T10:00:00',
                            'repo': os.path.abspath(repo or self.repo)}
        core.save(st, sid)
        write(self.main(name), START)
        write(self.main(name, True), f'# progress {name}\n')
        before = dt.datetime.fromisoformat('2026-11-30T10:00:00').timestamp()  # written before that lane started
        for p in (self.main(name), self.main(name, True)):
            os.utime(p, (before, before))
        if archived:
            write(os.path.join(self.archive(), f'NIGHTLANE-{name}.md'), TICKED)
            write(os.path.join(self.archive(), f'NIGHTLANE-{name}-PROGRESS.md'), f'# progress {name}\n\nU1 done\n')

    def assertLeft(self, name):
        for p in (self.main(name), self.main(name, True)):
            self.assertTrue(os.path.isfile(p), p)

    def assertMovedNothing(self, name='a'):
        self.assertLeft(name)
        self.assertFalse(os.path.exists(self.starts()), os.listdir(self.archive()) if os.path.isdir(self.archive())
                         else None)

    # (a)
    def test_land_moves_the_start_copies_into_the_archive(self):
        self.lane_from_start()
        rc, out = self.land('a')
        self.assertEqual(rc, 0, out)
        self.assertFalse(os.path.exists(self.main('a')), out)
        self.assertFalse(os.path.exists(self.main('a', True)), out)
        self.assertEqual([u for u in self.untracked() if 'NIGHTLANE-a' in u], [])
        with open(os.path.join(self.starts(), 'NIGHTLANE-a.md')) as f:
            self.assertEqual(f.read(), START)
        with open(os.path.join(self.starts(), 'NIGHTLANE-a-PROGRESS.md')) as f:
            self.assertEqual(f.read(), '# progress a\n')
        # the lane's own archived copy is not overwritten by the older start copy
        with open(os.path.join(self.archive(), 'NIGHTLANE-a.md')) as f:
            self.assertEqual(f.read(), TICKED)
        lines = [x for x in out.splitlines() if self.starts() in x]
        self.assertEqual(len(lines), 1, out)
        self.assertIn('NIGHTLANE-a.md', lines[0])

    # (b)
    def test_a_start_copy_git_tracks_stays(self):
        write(self.main('a'), START)
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'goal in git')
        wt = os.path.join(self.tmp, 'wt-a')
        git(self.repo, 'worktree', 'add', '-q', '-b', 'nightlane/a', wt, 'base')
        write(os.path.join(wt, 'a.txt'), 'work\n')
        git(wt, 'add', '-A')
        git(wt, 'commit', '-qm', 'feat: U1 a thing')
        rc, out = self.land('a')
        self.assertEqual(rc, 0, out)
        self.assertTrue(os.path.isfile(self.main('a')), out)
        self.assertIn(os.path.join(ACTIVE, 'NIGHTLANE-a.md'), git(self.repo, 'ls-files').splitlines())
        self.assertFalse(os.path.exists(os.path.join(self.starts(), 'NIGHTLANE-a.md')), out)

    # (c)
    def test_keep_moves_nothing(self):
        self.lane_from_start()
        rc, out = self.land('a', '--keep')
        self.assertEqual(rc, 0, out)
        self.assertMovedNothing()

    def test_keep_help_and_dry_run_name_the_start_copies(self):
        """Review R5: --keep now keeps the start copies too, so its help and its dry-run line say so."""
        import contextlib, io
        from nightlane import land
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), self.assertRaises(SystemExit):
            land.cli(['--help'])
        keep = ' '.join(buf.getvalue().rsplit('--keep', 1)[1].split())
        self.assertIn('start copies', keep.split('--repo', 1)[0])
        self.lane_from_start()
        rc, out = self.land('a', '--keep', '--dry-run')
        self.assertEqual(rc, 0, out)
        self.assertIn('start copies (--keep)', out)
        self.assertMovedNothing()

    # (d)
    def test_red_check_moves_nothing(self):
        self.lane_from_start(fail=True)
        rc, out = self.land('a')
        self.assertEqual(rc, 1, out)
        self.assertMovedNothing()

    def test_a_failing_tidy_still_finishes_the_land(self):
        """The base has already moved when the tidy runs: an error in it must not skip the cleanup and the
        landed record, it is one line and the start copies stay."""
        wt = self.lane_from_start()
        with mock.patch.object(land, 'start_copies', side_effect=RuntimeError('boom')):
            rc, out = self.land('a')
        self.assertEqual(rc, 0, out)
        self.assertIn('could not move the start copies', out)
        self.assertIn('boom', out)
        self.assertFalse(os.path.exists(wt), out)  # the cleanup after the tidy still ran
        self.assertMovedNothing()

    # (e)
    def test_off_switch_moves_nothing(self):
        self.lane_from_start()
        with mock.patch.dict(os.environ, {'NIGHTLANE_LAND_TIDY': '0'}):
            rc, out = self.land('a')
        self.assertEqual(rc, 0, out)
        self.assertMovedNothing()

    # (f)
    def test_dry_run_names_the_step_and_moves_nothing(self):
        self.lane_from_start()
        rc, out = self.land('a', '--dry-run')
        self.assertEqual(rc, 0, out)
        lines = [x for x in out.splitlines() if 'start cop' in x]
        self.assertTrue(lines, out)
        self.assertIn('NIGHTLANE-a.md', lines[0])
        self.assertIn(self.starts(), '\n'.join(lines))
        self.assertMovedNothing()

    # (g)
    def test_sweep_moves_older_landed_lanes_of_this_repo_only(self):
        self.lane_from_start()
        self.landed_lane('lane-b', 'b')
        self.landed_lane('lane-c', 'c', repo=os.path.join(self.tmp, 'other-repo'))
        self.landed_lane('lane-d', 'd', archived=False)
        self.landed_lane('lane-e', 'e', landed=False)
        rc, out = self.land('a')
        self.assertEqual(rc, 0, out)
        self.assertFalse(os.path.exists(self.main('b')), out)
        self.assertFalse(os.path.exists(self.main('b', True)), out)
        self.assertTrue(os.path.isfile(os.path.join(self.starts(), 'NIGHTLANE-b.md')), out)
        self.assertTrue(os.path.isfile(os.path.join(self.starts(), 'NIGHTLANE-b-PROGRESS.md')), out)
        for name in ('c', 'd', 'e'):
            self.assertLeft(name)
            self.assertFalse(glob.glob(os.path.join(self.starts(), f'NIGHTLANE-{name}*')), name)
        self.assertIn('NIGHTLANE-b.md', out)

    def test_sweep_finds_the_start_copy_of_a_record_whose_goal_points_at_the_archive(self):
        # the record's goal no longer says the rel path, so the start copy is looked for in the goal folder
        self.lane_from_start()
        self.landed_lane('lane-f', 'f', goal_in_archive=True)
        with mock.patch.object(core, 'GOAL_DIR', ACTIVE):
            rc, out = self.land('a')
        self.assertEqual(rc, 0, out)
        self.assertFalse(os.path.exists(self.main('f')), out)
        self.assertFalse(os.path.exists(self.main('f', True)), out)
        with open(os.path.join(self.starts(), 'NIGHTLANE-f.md')) as f:
            self.assertEqual(f.read(), START)
        self.assertTrue(os.path.isfile(os.path.join(self.starts(), 'NIGHTLANE-f-PROGRESS.md')), out)
        with open(os.path.join(self.archive(), 'NIGHTLANE-f.md')) as f:
            self.assertEqual(f.read(), TICKED)  # the archived copy the record points at stays as it was
        self.assertIn('NIGHTLANE-f.md', out)

    def test_sweep_leaves_a_goal_rewritten_after_the_lane_landed(self):
        # a new goal that reuses a landed lane's name, not started yet: no record guards it, only its age does
        self.lane_from_start()
        self.landed_lane('lane-b', 'b')
        write(self.main('b'), '# a new goal b\n')
        rc, out = self.land('a')
        self.assertEqual(rc, 0, out)
        with open(self.main('b')) as f:
            self.assertEqual(f.read(), '# a new goal b\n')
        self.assertFalse(os.path.exists(os.path.join(self.starts(), 'NIGHTLANE-b.md')), out)
        self.assertTrue(os.path.isfile(os.path.join(self.starts(), 'NIGHTLANE-b-PROGRESS.md')), out)

    def test_sweep_leaves_a_name_a_lane_that_has_not_landed_still_uses(self):
        # a new lane started from a goal that reuses landed lane b's name: its record (running, not landed) guards
        # the file even though the file is older than b's start, so the age check alone would move it
        self.lane_from_start()
        self.landed_lane('lane-b', 'b')
        wt = os.path.join(self.tmp, 'wt-b2')
        core.save({'status': 'running', 'goal': os.path.join(wt, ACTIVE, 'NIGHTLANE-b.md'), 'worktree': wt,
                   'branch': 'nightlane/b2', 'repo': wt}, 'lane-b2')
        rc, out = self.land('a')
        self.assertEqual(rc, 0, out)
        self.assertLeft('b')
        self.assertFalse(glob.glob(os.path.join(self.starts(), 'NIGHTLANE-b*')), out)
        self.assertFalse(os.path.exists(self.main('a')), out)  # this lane's own start copy still moves

    def test_own_start_copy_changed_after_the_lane_started_stays(self):
        self.lane_from_start()
        later = time.time() + 3600
        os.utime(self.main('a'), (later, later))
        rc, out = self.land('a')
        self.assertEqual(rc, 0, out)
        with open(self.main('a')) as f:
            self.assertEqual(f.read(), START)
        self.assertFalse(os.path.exists(os.path.join(self.starts(), 'NIGHTLANE-a.md')), out)
        self.assertTrue(os.path.isfile(os.path.join(self.starts(), 'NIGHTLANE-a-PROGRESS.md')), out)
        left = [x for x in out.splitlines() if 'left' in x and 'NIGHTLANE-a.md' in x]
        self.assertTrue(left, out)
        self.assertIn('changed after the lane started', left[0])

    def sweep_held_back(self, *flags, env=None):
        self.lane_from_start()
        self.landed_lane('lane-b', 'b')
        with mock.patch.dict(os.environ, env or {}):
            rc, out = self.land('a', *flags)
        self.assertEqual(rc, 0, out)
        self.assertLeft('b')
        self.assertFalse(os.path.exists(self.starts()), out)

    def test_sweep_off_switch_leaves_older_lanes(self):
        self.sweep_held_back(env={'NIGHTLANE_LAND_TIDY': '0'})

    def test_sweep_keep_leaves_older_lanes(self):
        self.sweep_held_back('--keep')

    # (h)
    def test_lane_that_ran_in_the_main_checkout_moves_nothing(self):
        git(self.repo, 'switch', '-q', '-c', 'nightlane/h')
        write(self.main('h'), START)
        write(self.main('h', True), '# progress h\n')
        write(os.path.join(self.repo, 'h.txt'), 'work\n')
        git(self.repo, 'add', '--', 'h.txt')
        git(self.repo, 'commit', '-qm', 'feat: U1 h thing')
        rc, out = self.land('h', '--into', 'base')
        self.assertEqual(rc, 0, out)
        self.assertLeft('h')
        self.assertFalse(os.path.exists(self.starts()), out)

    # (i)
    def test_second_move_of_the_same_name_keeps_the_earlier_one(self):
        earlier = '# an earlier start copy of a\n'
        write(os.path.join(self.starts(), 'NIGHTLANE-a.md'), earlier)
        self.lane_from_start()
        rc, out = self.land('a')
        self.assertEqual(rc, 0, out)
        self.assertFalse(os.path.exists(self.main('a')), out)
        with open(os.path.join(self.starts(), 'NIGHTLANE-a.md')) as f:
            self.assertEqual(f.read(), earlier)
        texts = []
        for p in glob.glob(os.path.join(self.starts(), 'NIGHTLANE-a*')):
            with open(p) as f:
                texts.append(f.read())
        self.assertIn(START, texts)

    def test_base_checked_out_in_another_checkout(self):
        """Review R7: the main checkout is on another branch and the base is checked out in a second checkout
        (`home`), where the lane was started. The untracked start goal there moves; the progress file, which git
        tracks there, stays; a stray untracked copy in the main checkout moves too (both are searched)."""
        git(self.repo, 'switch', '-q', '-c', 'other')
        home = os.path.join(self.tmp, 'home')
        git(self.repo, 'worktree', 'add', '-q', home, 'base')
        progress = os.path.join(ACTIVE, 'NIGHTLANE-a-PROGRESS.md')
        write(os.path.join(home, progress), '# progress a\n')
        git(home, 'add', '--', progress)
        git(home, 'commit', '-qm', 'progress in git')
        write(os.path.join(home, ACTIVE, 'NIGHTLANE-a.md'), START)
        write(self.main('a', True), '# a stray progress a in the main checkout\n')
        wt = os.path.join(self.tmp, 'wt-a')
        git(self.repo, 'worktree', 'add', '-q', '-b', 'nightlane/a', wt, 'base')
        write(os.path.join(wt, ACTIVE, 'NIGHTLANE-a.md'), TICKED)
        write(os.path.join(wt, 'a.txt'), 'work\n')
        git(wt, 'add', '--', 'a.txt')
        git(wt, 'commit', '-qm', 'feat: U1 a thing')
        rc, out = self.land('a')
        self.assertEqual(rc, 0, out)
        self.assertTrue(os.path.isfile(os.path.join(home, 'a.txt')), out)  # the base moved in `home`
        self.assertFalse(os.path.exists(os.path.join(home, ACTIVE, 'NIGHTLANE-a.md')), out)
        with open(os.path.join(self.starts(), 'NIGHTLANE-a.md')) as f:
            self.assertEqual(f.read(), START)
        self.assertTrue(os.path.isfile(os.path.join(home, progress)), out)
        self.assertIn(progress, git(home, 'ls-files').splitlines())
        self.assertFalse(os.path.exists(self.main('a', True)), out)
        with open(os.path.join(self.starts(), 'NIGHTLANE-a-PROGRESS.md')) as f:
            self.assertEqual(f.read(), '# a stray progress a in the main checkout\n')
        self.assertEqual(len(os.listdir(self.starts())), 2, os.listdir(self.starts()))
        self.assertEqual(git(home, 'status', '--porcelain', '--untracked-files=all'), '', out)



class HowItWorksSteps(unittest.TestCase):
    """docs/how-it-works.md numbers what `land` does; the start-copy move is one of those steps, between the
    archive step and the clean-up, as it runs in land.py."""

    def test_land_steps_name_the_start_copy_move_in_order(self):
        with open(os.path.join(HERE, '..', 'docs', 'how-it-works.md')) as f:
            doc = f.read()
        section = doc.split('## Landing a finished lane', 1)[1].split('\n## ', 1)[0]
        steps = [line for line in section.splitlines() if line[:1].isdigit() and '. **' in line]
        self.assertEqual([s.split('.', 1)[0] for s in steps], [str(n) for n in range(1, len(steps) + 1)])
        at = lambda word: next(i for i, s in enumerate(steps) if word in s.lower())  # noqa: E731
        archive, move, cleanup = at('copies them to'), at('start cop'), at('cleans up')
        self.assertLess(archive, move)
        self.assertLess(move, cleanup)
        self.assertIn('land_tidy', steps[move])
        self.assertIn('--keep', steps[move])


class MoveAcrossFileSystems(unittest.TestCase):
    """When the hard link fails (another file system), `_move` copies, checks and only then removes the start copy.
    A copy that fails partway, or that differs, is not left in start-copies/ looking like a real start copy."""

    def setUp(self):
        import errno, tempfile
        from nightlane import land
        self.land = land
        self.tmp = tempfile.mkdtemp()
        self.src = os.path.join(self.tmp, 'NIGHTLANE-a.md')
        write(self.src, START)
        self.folder = os.path.join(self.tmp, 'archive', 'start-copies')
        self.no_link = mock.patch('os.link', side_effect=OSError(errno.EXDEV, 'cross-device link'))
        self.no_link.start()
        self.addCleanup(self.no_link.stop)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def left(self):
        return sorted(os.listdir(self.folder)) if os.path.isdir(self.folder) else []

    def test_copy_moves_the_file(self):
        target = self.land._move(self.src, self.folder)
        self.assertFalse(os.path.exists(self.src))
        with open(target) as f:
            self.assertEqual(f.read(), START)

    def test_a_copy_that_differs_leaves_nothing_in_the_archive(self):
        with mock.patch('filecmp.cmp', return_value=False):
            with self.assertRaises(OSError):
                self.land._move(self.src, self.folder)
        self.assertEqual(self.left(), [])
        with open(self.src) as f:
            self.assertEqual(f.read(), START)

    def test_a_write_error_partway_leaves_nothing_in_the_archive(self):
        def half(fi, fo):
            fo.write(fi.read(10))
            raise OSError(28, 'No space left on device')
        with mock.patch('shutil.copyfileobj', side_effect=half):
            with self.assertRaises(OSError):
                self.land._move(self.src, self.folder)
        self.assertEqual(self.left(), [])
        with open(self.src) as f:
            self.assertEqual(f.read(), START)

    def test_an_earlier_start_copy_of_the_name_is_never_removed(self):
        write(os.path.join(self.folder, 'NIGHTLANE-a.md'), 'earlier')
        with mock.patch('filecmp.cmp', return_value=False):
            with self.assertRaises(OSError):
                self.land._move(self.src, self.folder)
        self.assertEqual(self.left(), ['NIGHTLANE-a.md'])
        with open(os.path.join(self.folder, 'NIGHTLANE-a.md')) as f:
            self.assertEqual(f.read(), 'earlier')


if __name__ == '__main__':
    unittest.main()
