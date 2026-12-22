"""A start copy written after its lane started is not always a new goal. 21 Dec, the first real run of the
start-copy sweep left 24 landed lanes' copies in the goal folder without a word: an older nightlane or a manager had
rewritten each start copy with the lane's final goal (most at the second it landed), so its mtime was after the
lane's start. Such a copy still moves when its bytes equal the archived copy or a version of that path in the base's
history (nothing is lost, and a goal written later for a new lane matches neither). A copy that matches neither
stays, and an older lane's copy left that way gets one line too (today only the landing lane's own are reported).
A name a lane that has not landed still uses stays, whatever its bytes."""
import os, sys, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (clean NIGHTLANE_* env)
import test_land_start_copy as sc  # noqa: E402
from nightlane import core  # noqa: E402

git, write, ACTIVE, TICKED = sc.git, sc.write, sc.ACTIVE, sc.TICKED


class Content(sc.StartCopy):
    def rewritten(self, path, text):
        """`path` rewritten with `text` an hour from now: well after its lane started (and landed)."""
        write(path, text)
        later = time.time() + 3600
        os.utime(path, (later, later))

    def moved(self, name, text):
        self.assertFalse(os.path.exists(self.main(name)), name)
        with open(os.path.join(self.starts(), f'NIGHTLANE-{name}.md')) as f:
            self.assertEqual(f.read(), text)

    # (a)
    def test_an_older_lanes_rewritten_copy_equal_to_its_archived_copy_moves(self):
        self.lane_from_start()
        self.landed_lane('lane-b', 'b')
        self.rewritten(self.main('b'), TICKED)  # = the archived copy
        self.rewritten(self.main('b', True), '# progress b\n\nU1 done\n')  # = the archived progress
        rc, out = self.land('a')
        self.assertEqual(rc, 0, out)
        self.moved('b', TICKED)
        self.assertFalse(os.path.exists(self.main('b', True)), out)
        self.assertNotIn('left', ' '.join(x for x in out.splitlines() if 'NIGHTLANE-b' in x))

    # (b)
    def test_an_older_lanes_rewritten_copy_equal_to_a_committed_version_moves(self):
        rel = os.path.join(ACTIVE, 'NIGHTLANE-b.md')
        committed = '# goal b as it once was in git\n'
        write(os.path.join(self.repo, rel), committed)
        git(self.repo, 'add', '--', rel)
        git(self.repo, 'commit', '-qm', 'goal b in git')
        git(self.repo, 'rm', '-q', '--', rel)
        git(self.repo, 'commit', '-qm', 'goal b out of git')
        self.lane_from_start()
        self.landed_lane('lane-b', 'b')
        self.rewritten(self.main('b'), committed)  # not the archived copy (TICKED), a version in base's history
        rc, out = self.land('a')
        self.assertEqual(rc, 0, out)
        self.moved('b', committed)
        with open(os.path.join(self.archive(), 'NIGHTLANE-b.md')) as f:
            self.assertEqual(f.read(), TICKED)  # the archived copy is untouched

    # (c)
    def test_the_landing_lanes_own_rewritten_copy_equal_to_the_archive_copy_moves(self):
        self.lane_from_start()
        self.rewritten(self.main('a'), TICKED)  # what `archive` writes from the lane's worktree copy
        self.rewritten(self.main('a', True), '# progress a\n\nU1 done\n')
        rc, out = self.land('a')
        self.assertEqual(rc, 0, out)
        self.moved('a', TICKED)
        self.assertFalse(os.path.exists(self.main('a', True)), out)
        self.assertNotIn('changed after the lane started', out)

    # (d)
    def left_lines(self, out, name):
        return [x for x in out.splitlines() if f'NIGHTLANE-{name}.md' in x and 'left' in x]

    def test_a_rewritten_copy_that_matches_nothing_stays_with_one_line(self):
        self.lane_from_start()
        self.landed_lane('lane-b', 'b')
        self.rewritten(self.main('b'), '# a new goal b\n')
        rc, out = self.land('a')
        self.assertEqual(rc, 0, out)
        with open(self.main('b')) as f:
            self.assertEqual(f.read(), '# a new goal b\n')
        self.assertFalse(os.path.exists(os.path.join(self.starts(), 'NIGHTLANE-b.md')), out)
        lines = self.left_lines(out, 'b')
        self.assertEqual(len(lines), 1, out)
        self.assertIn('changed after', lines[0])
        self.assertFalse(os.path.exists(self.main('b', True)), out)  # its old progress copy still moves

    def test_tidy_dry_run_names_a_rewritten_copy_that_matches_nothing(self):
        self.landed_lane('lane-b', 'b')
        self.rewritten(self.main('b'), '# a new goal b\n')
        rc, out = self.land('--tidy', '--dry-run')
        self.assertEqual(rc, 0, out)
        lines = self.left_lines(out, 'b')
        self.assertEqual(len(lines), 1, out)
        self.assertIn('changed after', lines[0])
        self.assertTrue(os.path.isfile(self.main('b')))
        self.assertTrue(os.path.isfile(self.main('b', True)))  # a dry run moves nothing

    # (e)
    def test_a_name_a_lane_that_has_not_landed_uses_stays_even_when_identical(self):
        self.lane_from_start()
        self.landed_lane('lane-b', 'b')
        self.rewritten(self.main('b'), TICKED)
        wt = os.path.join(self.tmp, 'wt-b2')
        core.save({'status': 'running', 'goal': os.path.join(wt, ACTIVE, 'NIGHTLANE-b.md'), 'worktree': wt,
                   'branch': 'nightlane/b2', 'repo': wt}, 'lane-b2')
        rc, out = self.land('a')
        self.assertEqual(rc, 0, out)
        self.assertLeft('b')
        self.assertFalse(os.path.exists(os.path.join(self.starts(), 'NIGHTLANE-b.md')), out)
        self.assertFalse(os.path.exists(self.main('a')), out)


    # review R3: `land --tidy` looks at the main checkout once per base checkout (`homes`)
    def two_base_checkouts(self):
        """The main checkout on another branch; `base` checked out in home1 and `base2` in home2. Lane b landed into
        base, lane c into base2. Left (matching nothing): b's goal in the main checkout, c's goal in home2."""
        git(self.repo, 'switch', '-q', '-c', 'other')
        git(self.repo, 'branch', 'base2', 'base')
        homes = [os.path.join(self.tmp, 'home1'), os.path.join(self.tmp, 'home2')]
        git(self.repo, 'worktree', 'add', '-q', homes[0], 'base')
        git(self.repo, 'worktree', 'add', '-q', homes[1], 'base2')
        self.landed_lane('lane-b', 'b')
        self.landed_lane('lane-c', 'c')
        st = core.load('lane-c')
        st['landed']['into'] = 'base2'
        core.save(st, 'lane-c')
        self.rewritten(self.main('b'), '# a new goal b\n')
        c2 = os.path.join(homes[1], ACTIVE, 'NIGHTLANE-c.md')
        self.rewritten(c2, '# a new goal c\n')
        return c2

    def test_tidy_with_two_base_checkouts_prints_one_summary_line(self):
        c2 = self.two_base_checkouts()
        for flags in (('--tidy', '--dry-run'), ('--tidy',)):
            rc, out = self.land(*flags)
            self.assertEqual(rc, 0, out)
            older = [x for x in out.splitlines() if 'older landed lanes where' in x]
            self.assertEqual(len(older), 1, out)
            self.assertEqual(older[0].count(self.main('b')), 1, out)
            self.assertEqual(older[0].count(c2), 1, out)
            self.assertIn('left 2 start copies', older[0])
            self.assertEqual(len([x for x in out.splitlines() if x.strip().startswith('start copies (')]), 1, out)
            self.assertTrue(os.path.isfile(self.main('b')) and os.path.isfile(c2), out)

# the inherited StartCopy tests run in test_land_start_copy; only this file's own cases run here
for _n in [n for n in vars(sc.StartCopy) if n.startswith('test_')]:
    setattr(Content, _n, None)


if __name__ == '__main__':
    unittest.main()
