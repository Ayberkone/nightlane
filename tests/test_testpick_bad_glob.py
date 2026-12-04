import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401
import os, sys, unittest  # noqa: E402

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
from nightlane import testpick  # noqa: E402


class BadGlob(unittest.TestCase):
    """A pytest id such as `test_p[a-1]` is not a valid glob: Python < 3.12 raises re.error on its range."""

    def test_an_invalid_glob_is_no_match(self):
        self.assertFalse(testpick._glob_match('CHANGELOG.md', 'test_x.py::TestK::test_p[a-1]'))

    def test_a_doc_read_through_a_bad_pattern_does_not_crash(self):
        self.assertFalse(testpick._reads_doc(['test_x.py::TestK::test_p[a-1]'], 'CHANGELOG.md'))
        self.assertTrue(testpick._reads_doc(['*.md'], 'CHANGELOG.md'))


if __name__ == '__main__':
    unittest.main()
