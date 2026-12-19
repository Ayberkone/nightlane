"""A test that reads the real CHANGELOG goes through tests/_changelog.py, so it still passes after a release cut.

14 Dec: the 3.5.0 release stopped at its full suite because two tests split the CHANGELOG on `## Unreleased`; the
release candidate had already renamed that section to `## v3.5.0`.
19 Dec: the 3.7.0 release stopped the same way on a test that split off the top section and asserted
`top.startswith('Unreleased')`, a form the check did not catch; it now catches a test that asserts the top section's
name, and the release runs the CHANGELOG readers on the cut before its 15-minute checks (scripts/release.sh).
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401
import os, re, unittest  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
DIRECT = re.compile(r"""(split|index|find|partition)\(\s*['"]\\?n?## Unreleased"""
                    r"""|startswith\(\s*['"](?:## )?Unreleased"""  # the top section's name asserted: wrong after the cut
                    r"""|assert\w*\([^)\n]*['"](?:## )?Unreleased['"]""")


class ChangelogTestsSurviveTheCut(unittest.TestCase):
    def test_no_test_splits_the_real_changelog_on_unreleased(self):
        bad = []
        for name in sorted(os.listdir(HERE)):
            if not name.endswith('.py') or name in ('_changelog.py', os.path.basename(__file__)):
                continue
            with open(os.path.join(HERE, name), encoding='utf-8') as f:
                src = f.read()
            if 'CHANGELOG.md' in src and DIRECT.search(src):
                bad.append(name)
        self.assertEqual(bad, [], 'read the CHANGELOG with _changelog.current()/newest(), not a split on Unreleased')

    def test_the_forms_that_broke_a_release_are_caught(self):
        for src in ("text.split('\\n## Unreleased')[1]",  # 14 Dec, 3.5.0
                    "self.assertTrue(top.startswith('Unreleased'))",  # 19 Dec, 3.7.0
                    "self.assertEqual(heads[0], 'Unreleased')"):
            self.assertTrue(DIRECT.search(src), src)
        for src in ("if heads[0] == 'Unreleased':",  # test_release_version reads both sides of the cut
                    "CHANGELOG.replace('## Unreleased\\n\\n', '')",  # a made-up CHANGELOG, not the real one
                    "v3 = self.text.split('\\n## ', 2)[1]"):
            self.assertFalse(DIRECT.search(src), src)


if __name__ == '__main__':
    unittest.main()
