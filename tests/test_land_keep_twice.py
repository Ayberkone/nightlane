"""A lane landed with `nightlane land --keep` can be landed again later. The first land left its goal and progress
files out of the base; the kept branch went on editing its progress file, so the second merge is a modify/delete
conflict on a file the land leaves out anyway. 21 Dec, a real repo: the second land refused on that progress file
and the manager had to land by hand. A conflict on such a left-out path is resolved by leaving it out again; a real
conflict anywhere else still refuses and names only the real files."""
import os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (clean NIGHTLANE_* env)
import test_land_merge as u1  # noqa: E402

git, write = u1.git, u1.write
PLANS = os.path.join('.claude', 'plans', 'active')


class KeepLanes(u1.LandCase):
    """Helpers for kept lanes, no tests (later tests subclass it)."""
    def run_lane(self, name='demo'):
        """A lane as `run --worktree` makes it: goal + progress committed on nightlane/<name>, plus one unit."""
        wt = os.path.join(self.tmp, 'wt-' + name)
        git(self.repo, 'worktree', 'add', '-q', '-b', 'nightlane/' + name, wt, 'base')
        write(os.path.join(wt, PLANS, f'NIGHTLANE-{name}.md'), u1.GOAL.format(base='base'))
        write(os.path.join(wt, PLANS, f'NIGHTLANE-{name}-PROGRESS.md'), f'# progress {name}\n\n## cycle 1\n')
        git(wt, 'add', '-A')
        git(wt, 'commit', '-qm', 'goal: start')
        write(os.path.join(wt, f'{name}.txt'), 'work\n')
        git(wt, 'add', '-A')
        git(wt, 'commit', '-qm', f'feat: U1 {name} thing')
        return wt

    def rel(self, name, progress=False):
        return os.path.join(PLANS, f'NIGHTLANE-{name}{"-PROGRESS" if progress else ""}.md')

    def go_on(self, wt, name='demo', code='more.txt'):
        """The kept lane goes on: a code change and a progress edit, committed."""
        write(os.path.join(wt, code), 'more work\n')
        with open(os.path.join(wt, self.rel(name, True)), 'a') as f:
            f.write('\n## cycle 2\nmore done\n')
        git(wt, 'add', '-A')
        git(wt, 'commit', '-qm', 'feat: U2 more')

    def kept_and_edited(self, name='demo'):
        wt = self.run_lane(name)
        rc, out = self.land(name, '--keep')
        self.assertEqual(rc, 0, out)
        self.assertNotIn(self.rel(name, True), git(self.repo, 'ls-files').splitlines())
        self.go_on(wt, name)
        return wt

    def archive(self):
        return os.path.join(self.state, 'landed', 'repo')

    def assert_left_out(self, name='demo'):
        files = git(self.repo, 'ls-files').splitlines()
        self.assertNotIn(self.rel(name), files)
        self.assertNotIn(self.rel(name, True), files)



class KeepTwice(KeepLanes):
    def test_a_second_keep_land_merges_and_leaves_goal_files_out(self):
        wt = self.kept_and_edited()
        rc, out = self.land('demo', '--keep')
        self.assertEqual(rc, 0, out)
        self.assertNotIn('does not merge cleanly', out)
        self.assertIn('more.txt', git(self.repo, 'ls-files').splitlines())
        self.assert_left_out()
        with open(os.path.join(self.archive(), 'NIGHTLANE-demo-PROGRESS.md')) as f:
            self.assertIn('## cycle 2', f.read())  # the archive holds the newer progress copy
        self.assertTrue(os.path.isdir(wt))  # still kept
        self.assertIn('nightlane/demo', git(self.repo, 'branch', '--list', 'nightlane/demo'))
        self.assertNotIn('kept both sides in', out)  # nothing was union-merged
        self.assertEqual(self.temp_worktrees(), [])

    def test_a_second_land_without_keep_cleans_up(self):
        wt = self.kept_and_edited()
        rc, out = self.land('demo')
        self.assertEqual(rc, 0, out)
        self.assertIn('more.txt', git(self.repo, 'ls-files').splitlines())
        self.assert_left_out()
        self.assertFalse(os.path.isdir(wt))
        self.assertEqual(git(self.repo, 'branch', '--list', 'nightlane/demo'), '')

    def test_a_real_conflict_still_refuses_and_names_only_the_real_file(self):
        wt = self.run_lane()
        rc, out = self.land('demo', '--keep')
        self.assertEqual(rc, 0, out)
        write(os.path.join(self.repo, 'README'), 'base side\n')
        git(self.repo, 'commit', '-qam', 'base edits README')
        write(os.path.join(wt, 'README'), 'lane side\n')
        self.go_on(wt)
        old = self.sha('base')
        rc, out = self.land('demo', '--keep')
        self.assertEqual(rc, 1, out)
        line = next(x for x in out.splitlines() if 'Conflicts in:' in x)
        self.assertEqual(line.split('Conflicts in: ', 1)[1], 'README')
        self.assertNotIn('PROGRESS', line)
        self.assertEqual(self.sha('base'), old)
        self.assertEqual(self.temp_worktrees(), [])

    def test_the_left_out_line_names_the_file_and_says_it_or_they(self):
        wt = self.kept_and_edited()
        rc, out = self.land('demo', '--keep')
        self.assertEqual(rc, 0, out)
        self.assertIn(f'left out {self.rel("demo", True)} again (it changed on the kept branch)', out)
        with open(os.path.join(wt, self.rel('demo')), 'a') as f:  # now the goal changes too
            f.write('\n- [ ] U2 one more unit\n')
        self.go_on(wt, code='third.txt')
        rc, out = self.land('demo', '--keep')
        self.assertEqual(rc, 0, out)
        self.assertIn(f'left out {self.rel("demo", True)}, {self.rel("demo")} again (they changed on the kept branch)',
                      out)
        self.assertIn('third.txt', git(self.repo, 'ls-files').splitlines())
        self.assert_left_out()

    def test_a_changelog_and_a_progress_conflict_in_one_land_are_each_named_once(self):
        changelog = '# Changelog\n\n## Unreleased\n\n- old line\n'
        write(os.path.join(self.repo, 'CHANGELOG.md'), changelog)
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'changelog')
        wt = self.run_lane()
        rc, out = self.land('demo', '--keep')
        self.assertEqual(rc, 0, out)
        write(os.path.join(self.repo, 'CHANGELOG.md'), changelog.replace('\n\n- old', '\n\n- from base\n- old'))
        git(self.repo, 'commit', '-qam', 'base adds a changelog line')
        write(os.path.join(wt, 'CHANGELOG.md'), changelog.replace('\n\n- old', '\n\n- from demo\n- old'))
        self.go_on(wt)
        rc, out = self.land('demo', '--keep')
        self.assertEqual(rc, 0, out)
        kept = next(x for x in out.splitlines() if 'kept both sides in' in x)
        self.assertEqual(kept.split('kept both sides in ', 1)[1].split(' (', 1)[0], 'CHANGELOG.md')  # not the progress
        self.assertIn(f'left out {self.rel("demo", True)} again (it changed on the kept branch)', out)
        with open(os.path.join(self.repo, 'CHANGELOG.md')) as f:
            self.assertIn('- from base\n- from demo\n- old line\n', f.read())
        self.assertIn('more.txt', git(self.repo, 'ls-files').splitlines())
        self.assert_left_out()
        self.assertEqual(self.temp_worktrees(), [])

    def test_land_two_lanes_where_the_first_is_kept_and_edited(self):
        self.kept_and_edited('a')
        self.run_lane('b')
        rc, out = self.land('a', 'b')
        self.assertEqual(rc, 0, out)
        self.assertIn('landed: nightlane/a, nightlane/b', out)
        files = git(self.repo, 'ls-files').splitlines()
        self.assertIn('more.txt', files)
        self.assertIn('b.txt', files)
        self.assert_left_out('a')
        self.assert_left_out('b')


if __name__ == '__main__':
    unittest.main()
