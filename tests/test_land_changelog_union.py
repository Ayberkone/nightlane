"""`land` keeps both sides when both added lines to CHANGELOG.md (config `land_union`), stops on any other
conflict with the file list, and lands several lanes in order, stopping at the first that fails."""
import os, sys, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401
import test_land_merge as u1  # noqa: E402
from nightlane import land  # noqa: E402

git, write = u1.git, u1.write
CHANGELOG = '# Changelog\n\n## Unreleased\n\n- old line\n'


class LandUnion(u1.LandCase):
    def setUp(self):
        super().setUp()
        write(os.path.join(self.repo, 'CHANGELOG.md'), CHANGELOG)
        write(os.path.join(self.repo, 'code.py'), 'x = 1\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'changelog')

    def edit(self, name, rel, text, subject=None):
        """Commit `text` as `rel` on lane `name` (made by self.lane on first use)."""
        wt = os.path.join(self.tmp, 'wt-' + name)
        if not os.path.isdir(wt):
            self.lane(name)
        write(os.path.join(wt, rel), text)
        git(wt, 'add', '-A')
        git(wt, 'commit', '-qm', subject or f'feat: U2 {name} {rel}')
        return wt

    def add_changelog(self, name, line):
        return self.edit(name, 'CHANGELOG.md', CHANGELOG.replace('## Unreleased\n\n', f'## Unreleased\n\n- {line}\n'))

    def read(self, rel):
        with open(os.path.join(self.repo, rel)) as f:
            return f.read()

    def test_both_added_changelog_lines_keeps_both(self):
        self.add_changelog('a', 'from a')
        self.add_changelog('b', 'from b')
        rc, out = self.land('a')
        self.assertEqual(rc, 0, out)
        rc, out = self.land('b')
        self.assertEqual(rc, 0, out)
        text = self.read('CHANGELOG.md')
        self.assertIn('- from a\n- from b\n- old line\n', text)  # ours (the base) first
        self.assertNotIn('<<<<<<<', text)
        self.assertIn('kept both sides', out)
        self.assertIn('CHANGELOG.md', out)
        self.assertEqual(git(self.repo, 'log', '-1', '--format=%s', 'base'), 'Merge nightlane/b: U1 b thing, U2 b CHANGELOG.md')
        self.assertEqual(self.temp_worktrees(), [])

    def test_code_conflict_stops_with_file_list(self):
        self.edit('a', 'code.py', 'x = 2\n')
        self.edit('b', 'code.py', 'x = 3\n')
        self.add_changelog('b', 'from b')
        self.assertEqual(self.land('a')[0], 0)
        old = self.sha('base')
        rc, out = self.land('b')
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.sha('base'), old)
        self.assertIn('code.py', out)
        self.assertIn('merge it by hand: git merge nightlane/b', out)
        self.assertEqual(self.temp_worktrees(), [])
        self.assertEqual(git(self.repo, 'status', '--porcelain', '--untracked-files=no'), '')

    def test_changelog_edit_not_only_additions_stops(self):
        self.edit('a', 'CHANGELOG.md', CHANGELOG.replace('old line', 'old line, said by a'))
        self.edit('b', 'CHANGELOG.md', CHANGELOG.replace('old line', 'old line, said by b'))
        self.assertEqual(self.land('a')[0], 0)
        old = self.sha('base')
        rc, out = self.land('b')
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.sha('base'), old)
        self.assertIn('CHANGELOG.md', out)
        self.assertIn('merge it by hand', out)

    def test_land_union_config_names_other_files(self):
        write(os.path.join(self.repo, 'NOTES.md'), 'notes\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'notes')
        self.edit('a', 'NOTES.md', 'notes\nfrom a\n')
        self.edit('b', 'NOTES.md', 'notes\nfrom b\n')
        self.assertEqual(self.land('a')[0], 0)
        with mock.patch.dict(os.environ, {'NIGHTLANE_LAND_UNION': 'NOTES.md'}):
            rc, out = self.land('b')
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.read('NOTES.md'), 'notes\nfrom a\nfrom b\n')

    def test_changelog_not_union_when_config_drops_it(self):
        self.add_changelog('a', 'from a')
        self.add_changelog('b', 'from b')
        self.assertEqual(self.land('a')[0], 0)
        with mock.patch.dict(os.environ, {'NIGHTLANE_LAND_UNION': 'NOTES.md'}):
            rc, out = self.land('b')
        self.assertEqual(rc, 1, out)

    def test_many_lanes_in_order_stop_at_first_failure(self):
        self.edit('a', 'code.py', 'x = 2\n')
        self.edit('b', 'code.py', 'x = 3\n')
        self.lane('c')
        rc, out = self.land('a', 'b', 'c')
        self.assertEqual(rc, 1, out)
        self.assertIn('x = 2', self.read('code.py'))
        self.assertNotIn('c.txt', git(self.repo, 'ls-files'))
        self.assertIn('landed: nightlane/a', out)
        self.assertIn('not landed: nightlane/b', out)
        self.assertIn('not tried: nightlane/c', out)

    def test_many_lanes_all_land(self):
        self.add_changelog('a', 'from a')
        self.add_changelog('b', 'from b')
        rc, out = self.land('a', 'b')
        self.assertEqual(rc, 0, out)
        self.assertIn('- from a\n- from b\n', self.read('CHANGELOG.md'))
        self.assertIn('landed: nightlane/a, nightlane/b', out)


if __name__ == '__main__':
    unittest.main()
