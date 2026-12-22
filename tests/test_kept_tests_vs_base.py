"""kept-tests judges a lane's tests against the lane base: a test renamed in one commit and given its name back in a
later one is not a removed test; a test really gone from the lane, a new skip or fewer asserts still fail."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (clean NIGHTLANE_* env)
from nightlane import rules  # noqa: E402

TWO = ('import unittest\n\n\nclass A(unittest.TestCase):\n    def test_a(self):\n        self.assertTrue(1)\n\n'
       '    def test_b(self):\n        self.assertEqual(1, 1)\n        self.assertTrue(2)\n')
SKIP = '@unittest.' + 'skip("later")\n'      # built here, so this file holds no skip marker itself


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], check=True, capture_output=True, text=True).stdout.strip()


class Lane(unittest.TestCase):
    """A repo with a base commit holding t/test_x.py (test_a, test_b); lane commits go on top."""

    def setUp(self):
        self.repo = tempfile.mkdtemp(prefix='nl-kept-base-')
        self.addCleanup(shutil.rmtree, self.repo, True)
        git(self.repo, 'init', '-q', '-b', 'main')
        git(self.repo, 'config', 'user.email', 't@example.com')
        git(self.repo, 'config', 'user.name', 't')
        self.base = self.commit({'t/test_x.py': TWO}, 'chore: base')

    def commit(self, files, msg='feat: U1 work'):
        for rel, text in files.items():
            path = os.path.join(self.repo, rel)
            if text is None:
                os.remove(path)
                continue
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w') as f:
                f.write(text)
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '--allow-empty', '-m', msg)
        return git(self.repo, 'rev-parse', 'HEAD')

    def kept(self, sha, **kw):
        ok, rule, detail = rules.check_kept_tests(self.repo, sha, **kw)
        self.assertEqual(rule, 'kept-tests')
        self.assertNotIn('\n', detail)
        return ok, detail


class RenameAndBack(Lane):
    def setUp(self):
        super().setUp()
        self.c1 = self.commit({'t/test_x.py': TWO.replace('def test_a(', 'def test_a_x(')}, 'feat: U1 retitle')
        self.c2 = self.commit({'t/test_x.py': TWO}, 'feat: U2 name back')

    def test_per_commit_form_still_reports_the_rename(self):
        ok, detail = self.kept(self.c1)
        self.assertFalse(ok)
        self.assertIn('test_a', detail)

    def test_rename_put_back_at_the_lane_tip_passes(self):
        ok, detail = self.kept(self.c1, base=self.base, tip=self.c2)
        self.assertTrue(ok, detail)

    def test_rename_still_missing_at_the_tip_fails(self):
        ok, detail = self.kept(self.c1, base=self.base, tip=self.c1)
        self.assertFalse(ok)
        self.assertIn('test_a', detail)
        self.assertNotIn('test_b', detail)

    def test_commit_that_puts_the_name_back_passes(self):
        ok, detail = self.kept(self.c2, base=self.base, tip=self.c2)
        self.assertTrue(ok, detail)
        ok, detail = self.kept(self.c2, base=self.base)
        self.assertTrue(ok, detail)


class StillFails(Lane):
    def test_test_deleted_on_the_lane_fails(self):
        c1 = self.commit({'t/test_x.py': TWO.split('\n\n    def test_b')[0] + '\n'})
        c2 = self.commit({'notes.md': 'later\n'}, 'feat: U2 docs')
        ok, detail = self.kept(c1, base=self.base, tip=c2)
        self.assertFalse(ok)
        self.assertIn('test_b', detail)

    def test_test_file_deleted_on_the_lane_fails(self):
        c1 = self.commit({'t/test_x.py': None})
        ok, detail = self.kept(c1, base=self.base, tip=c1)
        self.assertFalse(ok)
        self.assertIn('test_a', detail)

    def test_skip_added_on_the_lane_fails(self):
        c1 = self.commit({'t/test_x.py': TWO.replace('    def test_b', '    ' + SKIP + '    def test_b')})
        ok, detail = self.kept(c1, base=self.base, tip=c1)
        self.assertFalse(ok)
        self.assertIn('skip', detail)

    def test_fewer_asserts_on_the_lane_fails(self):
        c1 = self.commit({'t/test_x.py': TWO.replace('        self.assertTrue(2)\n', '')})
        ok, detail = self.kept(c1, base=self.base, tip=c1)
        self.assertFalse(ok)
        self.assertIn('fewer asserts', detail)

    def test_unrelated_lane_commit_passes(self):
        c1 = self.commit({'app.md': 'x\n'}, 'feat: U1 docs')
        ok, detail = self.kept(c1, base=self.base, tip=c1)
        self.assertTrue(ok, detail)


class LaneAddedTests(Lane):
    """Tests the lane adds itself are kept too: judging against the base must not free them."""

    def setUp(self):
        super().setUp()
        self.c1 = self.commit({'t/test_y.py': TWO.replace('class A', 'class B')}, 'feat: U1 new tests')

    def test_lane_added_test_dropped_later_fails(self):
        c2 = self.commit({'t/test_y.py': TWO.replace('class A', 'class B').split('\n\n    def test_b')[0] + '\n'})
        ok, detail = self.kept(c2, base=self.base, tip=c2)
        self.assertFalse(ok)
        self.assertIn('test_b', detail)

    def test_lane_added_test_weakened_later_fails(self):
        c2 = self.commit({'t/test_y.py': TWO.replace('class A', 'class B').replace('        self.assertTrue(2)\n', '')})
        ok, detail = self.kept(c2, base=self.base, tip=c2)
        self.assertFalse(ok)
        self.assertIn('fewer asserts', detail)

    def test_lane_added_tests_alone_pass(self):
        ok, detail = self.kept(self.c1, base=self.base, tip=self.c1)
        self.assertTrue(ok, detail)


SHARED = ('import unittest\n\n\nclass A(unittest.TestCase):\n    def test_empty(self):\n        self.assertTrue(1)\n\n\n'
          'class C(unittest.TestCase):\n    def test_empty(self):\n        self.assertTrue(2)\n')
ONE_SHARED = SHARED.split('\n\n\nclass C')[0] + '\n'


class SharedNames(Lane):
    """Two TestCase classes share a test name: removing one copy is a removed test, as in the per-commit form."""

    def setUp(self):
        super().setUp()
        self.base = self.commit({'t/test_s.py': SHARED}, 'chore: base with shared names')

    def test_one_copy_deleted_on_the_lane_fails(self):
        c1 = self.commit({'t/test_s.py': ONE_SHARED.replace('assertTrue(1)', 'assertTrue(1)\n        self.assertTrue(2)')})
        ok, detail = self.kept(c1, base=self.base, tip=c1)
        self.assertFalse(ok)
        self.assertIn('test_empty', detail)

    def test_one_copy_renamed_and_put_back_passes(self):
        c1 = self.commit({'t/test_s.py': SHARED.replace('class C(unittest.TestCase):\n    def test_empty(',
                                                        'class C(unittest.TestCase):\n    def test_empty_x(')})
        c2 = self.commit({'t/test_s.py': SHARED}, 'feat: U2 name back')
        ok, detail = self.kept(c1, base=self.base, tip=c2)
        self.assertTrue(ok, detail)
        ok, detail = self.kept(c2, base=self.base, tip=c2)
        self.assertTrue(ok, detail)

    def test_lane_added_copy_dropped_later_fails(self):
        three = SHARED + '\n\nclass D(unittest.TestCase):\n    def test_empty(self):\n        self.assertTrue(3)\n'
        self.commit({'t/test_s.py': three}, 'feat: U1 third copy')
        c2 = self.commit({'t/test_s.py': SHARED.replace('assertTrue(1)', 'assertTrue(1)\n        self.assertTrue(3)')})
        ok, detail = self.kept(c2, base=self.base, tip=c2)
        self.assertFalse(ok)
        self.assertIn('test_empty', detail)


class LaneTip(Lane):
    def test_head_is_the_tip_when_the_commit_is_on_it(self):
        c1 = self.commit({'a.md': '1\n'})
        c2 = self.commit({'a.md': '2\n'})
        self.assertEqual(rules.lane_tip(self.repo, c1, self.base), c2)

    def test_no_tip_when_head_is_elsewhere(self):
        c1 = self.commit({'a.md': '1\n'})
        git(self.repo, 'checkout', '-q', self.base)
        self.assertIsNone(rules.lane_tip(self.repo, c1, self.base))


if __name__ == '__main__':
    unittest.main()
