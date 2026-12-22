"""Review against the SAFETY rule. Nearly every unit commit also adds a CHANGELOG or docs line, and any
non-Python file sent the picker to the full run, so a lane almost never got picked tests. A documentation file outside
the Python packages and the test folders now picks the tests that may read it (they name its path, file name, folder,
suffix or a matching glob); every other non-Python file still runs everything. The config keys are documented and the
CHANGELOG says what changed."""
import os, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (clean NIGHTLANE_* env)
import _changelog  # noqa: E402
from _fsutil import _w  # noqa: E402
from nightlane import testpick  # noqa: E402

UT = "python3 -m unittest discover -s tests -p 'test_*.py'"

FILES = {
    'pkg/__init__.py': '',
    'pkg/util.py': 'def two():\n    return 2\n',
    'pkg/notes.md': '# read by pkg code\n',
    'tests/test_util.py': ('import unittest\nimport pkg.util\n\nclass T(unittest.TestCase):\n'
                           '    def test_two(self):\n        pass\n'),
    'tests/test_changelog.py': ("import os, unittest\n\nclass T(unittest.TestCase):\n    def test_c(self):\n"
                                "        open(os.path.join('..', 'CHANGELOG.md')).read()\n"),
    'tests/test_docs_folder.py': ("import os, unittest\n\nclass T(unittest.TestCase):\n    def test_d(self):\n"
                                  "        os.listdir(os.path.join('..', 'docs', 'guides'))\n"),
    'tests/test_any_md.py': ("import glob, unittest\n\nclass T(unittest.TestCase):\n    def test_g(self):\n"
                             "        glob.glob('**/*.md')\n"),
    'tests/test_suffix.py': ("import os, unittest\n\nclass T(unittest.TestCase):\n    def test_s(self):\n"
                             "        [f for f in os.listdir('..') if f.endswith('.rst')]\n"),
    'tests/test_lonely.py': 'import unittest\n\nclass T(unittest.TestCase):\n    pass\n',
    'tests/fixture.md': 'x\n',
}


class DocsPickTheirReaders(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = self.tmp.name
        for rel, text in FILES.items():
            path = os.path.join(self.repo, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            _w(path, text)

    def pick(self, changed):
        return testpick.pick_for(self.repo, changed, UT)

    def test_a_changelog_line_with_code_picks_the_importers_and_the_changelog_readers(self):
        p = self.pick(['CHANGELOG.md', 'pkg/util.py'])
        self.assertEqual(p.kind, 'picked', p.reason)
        self.assertEqual(p.modules, ['test_any_md', 'test_changelog', 'test_util'])

    def test_a_docs_page_picks_the_tests_naming_its_folder_or_a_matching_glob(self):
        p = self.pick(['docs/guides/x.md'])
        self.assertEqual(p.kind, 'picked', p.reason)
        self.assertEqual(p.modules, ['test_any_md', 'test_docs_folder'])

    def test_the_suffix_alone_counts_as_reading(self):
        p = self.pick(['docs/index.rst'])
        self.assertEqual(p.kind, 'picked', p.reason)
        self.assertIn('test_suffix', p.modules)
        self.assertIn('test_docs_folder', p.modules)
        self.assertNotIn('test_lonely', p.modules)

    def test_a_doc_no_test_reads_runs_nothing(self):
        p = self.pick(['NOTES.txt'])
        self.assertEqual(p.kind, 'none', p)
        self.assertIn('reads', p.reason)

    def test_other_non_python_files_still_run_everything(self):
        for rel in ('pkg/notes.md', 'tests/fixture.md', 'docs/config.json', 'scripts/run.sh', 'Makefile'):
            with self.subTest(rel=rel):
                p = self.pick([rel, 'CHANGELOG.md'])
                self.assertEqual(p.kind, 'full', p)
                self.assertIn(rel, p.reason)


class ThisRepo(unittest.TestCase):
    """The rule on this repo: the tests that read CHANGELOG.md and docs/reference/cli.md are picked."""

    def test_changelog_and_cli_md_pick_their_readers(self):
        p = testpick.pick_for(ROOT, ['CHANGELOG.md', 'docs/reference/cli.md'], UT)
        self.assertEqual(p.kind, 'picked', p.reason)
        for m in ('test_plan_from_milestone', 'test_plan', 'test_testpick_docs_readers'):
            self.assertIn(m, p.modules)
        self.assertLess(len(p.modules), 150)


class Documented(unittest.TestCase):
    def read(self, rel):
        with open(os.path.join(ROOT, rel), encoding='utf-8') as f:
            return f.read()

    def test_config_keys_are_in_the_configuration_reference(self):
        text = self.read('docs/reference/configuration.md')
        for key in ('NIGHTLANE_LANE_CHECKS', 'NIGHTLANE_LANE_FULL_CHECKS_EVERY', 'full_checks_every', 'checks = "full"'):
            self.assertIn(key, text)

    def test_changelog_says_what_changed(self):
        text = self.read('CHANGELOG.md')
        self.assertTrue(_changelog.has(text, 'W134'))
        for word in ('picked tests', 'all tests', 'full_checks_every', 'checks = "full"'):
            self.assertTrue(_changelog.has(text, word), word)


if __name__ == '__main__':
    unittest.main()
