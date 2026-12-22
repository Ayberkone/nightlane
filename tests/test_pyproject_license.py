"""pyproject uses the SPDX license form, not the deprecated table + classifier.

setuptools warns that `license = { file = ... }` and the `License ::` classifier are
deprecated (removal deadline 2027-02-18); the fix is `license = "MIT"` +
`license-files`, which needs setuptools>=77.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _pyproject():
    with open(os.path.join(ROOT, 'pyproject.toml'), encoding='utf-8') as f:
        return f.read()


class PyprojectLicense(unittest.TestCase):
    def test_spdx_license_string(self):
        self.assertRegex(_pyproject(), r'(?m)^license = "MIT"$')

    def test_license_files(self):
        self.assertRegex(_pyproject(), r'(?m)^license-files = \["LICENSE"\]$')
        self.assertTrue(os.path.exists(os.path.join(ROOT, 'LICENSE')))

    def test_no_license_classifier(self):
        self.assertNotIn('License ::', _pyproject())

    def test_setuptools_new_enough(self):
        m = re.search(r'"setuptools>=(\d+)', _pyproject())
        self.assertIsNotNone(m)
        self.assertGreaterEqual(int(m.group(1)), 77)

    def test_templates_listed_as_package(self):
        # else setuptools warns 'nightlane.templates is absent from packages' and a future
        # version drops goal-template.md from the wheel (nightlane init needs it)
        self.assertIn('"nightlane.templates"', _pyproject())


if __name__ == '__main__':
    unittest.main()
