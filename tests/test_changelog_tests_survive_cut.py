"""A test that reads the real CHANGELOG goes through tests/_changelog.py, so it still passes after a release cut.

14 Dec: the 3.5.0 release stopped at its full suite because two tests split the CHANGELOG on `## Unreleased`; the
release candidate had already renamed that section to `## v3.5.0`.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401
import os, re, unittest  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
DIRECT = re.compile(r"""(split|index|find|partition)\(\s*['"]\\?n?## Unreleased""")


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


if __name__ == '__main__':
    unittest.main()
