"""U29: release prep. One version everywhere, and a CHANGELOG section for it that stays public-safe."""
import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from _fsutil import _r  # noqa: E402
from nightlane import __version__  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def semver(v):
    """PEP 440 → SemVer for the plugin manifests: 3.0.0rc1 → 3.0.0-rc1, 3.0.0.dev0 → 3.0.0-dev0, 3.0.0 → 3.0.0."""
    m = re.fullmatch(r'(\d+\.\d+\.\d+)(?:\.?(a|b|rc|dev)(\d+))?', v)
    if not m:
        raise ValueError(v)
    base, tag, n = m.groups()
    return base if not tag else f'{base}-{tag}{n}'


class Version(unittest.TestCase):
    def test_semver(self):
        self.assertEqual(semver('3.0.0rc1'), '3.0.0-rc1')
        self.assertEqual(semver('3.0.0.dev0'), '3.0.0-dev0')
        self.assertEqual(semver('3.0.0'), '3.0.0')
        self.assertRaises(ValueError, semver, 'v3')

    def test_pep440(self):
        self.assertRegex(__version__, r'^\d+\.\d+\.\d+((a|b|rc)\d+|\.dev\d+)?$')

    def test_manifests_match(self):
        want = semver(__version__)
        with open(os.path.join(ROOT, 'plugins', 'nightlane', '.claude-plugin', 'plugin.json')) as f:
            self.assertEqual(json.load(f)['version'], want)
        with open(os.path.join(ROOT, '.claude-plugin', 'marketplace.json')) as f:
            self.assertEqual([p['version'] for p in json.load(f)['plugins']], [want])
        toml = _r(os.path.join(ROOT, 'integrations', 'herdr', 'herdr-plugin.toml'))
        self.assertIn(f'version = "{want}"', toml)


class Changelog(unittest.TestCase):
    def setUp(self):
        self.text = _r(os.path.join(ROOT, 'CHANGELOG.md'))

    def test_top_section_is_this_version(self):
        base = re.match(r'\d+\.\d+\.\d+', __version__).group(0)
        first = re.search(r'^## (.+)$', self.text, re.M).group(1)
        self.assertTrue(first.startswith(f'v{base}'), first)

    def test_public_safe(self):
        self.assertNotRegex(self.text, r'(?i)private-client|/Users/|/home/\w')

    def test_no_sha_references(self):
        # done: <sha> ticks point at this branch's history; a squashed public history would orphan them.
        v3 = self.text.split('\n## ', 2)[1]
        self.assertNotRegex(v3, r'\b[0-9a-f]{7,40}\b')


if __name__ == '__main__':
    unittest.main()
