"""release-ready U2: what release_check.sh found on wave6 HEAD stays fixed.

Every step passed, but the PyPI page did not: pypi.org shows README.md as the long description and cannot follow a
relative link into the repo, so all 29 README links were dead there. The check now has a `pypi-page` step, the README
links are absolute GitHub URLs, and the package summary says the README's pitch (it checks what agents did).
A relative image (the demo GIF) is a broken picture there too: it is a raw.githubusercontent URL now, and a FAIL."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _fsutil  # noqa: E402  (first: clean NIGHTLANE_* env, sandboxed HOME)
import re
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPT = os.path.join(ROOT, 'scripts', 'release_check.sh')
GH = 'https://github.com/Ayberkone/nightlane/blob/main/'
RAW = 'https://raw.githubusercontent.com/Ayberkone/nightlane/main/'


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding='utf-8') as f:
        return f.read()


def _prose(md):
    return re.sub(r'(?ms)^```.*?^```', '', md)


def run(readme=None, timeout=300):
    env = dict(os.environ, TMPDIR=tempfile.gettempdir())
    env.pop('RELEASE_CHECK_README', None)
    if readme:
        env['RELEASE_CHECK_README'] = readme
    return subprocess.run(['bash', SCRIPT, '--quick', '--python', sys.executable], cwd=ROOT, env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)


class ReadmeOnPyPI(unittest.TestCase):
    def test_readme_links_are_absolute_and_point_at_files_in_the_repo(self):
        links = re.findall(r'(?<!!)\[[^\]]*\]\(([^)\s]+)\)', _prose(_read('README.md')))
        self.assertGreater(len(links), 10)
        for url in links:
            if url.startswith('#') or url.startswith('mailto:'):
                continue
            self.assertTrue(url.startswith('http'), 'relative link, dead on pypi.org: ' + url)
            if url.startswith(GH):
                path = url[len(GH):].split('#')[0]
                self.assertTrue(os.path.exists(os.path.join(ROOT, path)), url)

    def test_readme_images_are_absolute_and_the_file_is_in_the_repo(self):
        md = _prose(_read('README.md'))
        imgs = re.findall(r'!\[[^\]]*\]\(([^)\s]+)\)', md) + re.findall(r'<img[^>]*src="([^"]+)"', md)
        self.assertIn(RAW + 'docs/assets/demo.gif', imgs)
        for url in imgs:
            self.assertTrue(url.startswith('https://'), 'relative image, broken on pypi.org: ' + url)
            if url.startswith(RAW):
                self.assertTrue(os.path.isfile(os.path.join(ROOT, url[len(RAW):])), url)

    def test_the_package_summary_says_the_readme_pitch(self):
        desc = re.search(r'(?m)^description = "(.+)"$', _read('pyproject.toml')).group(1)
        self.assertIn('Checks what any coding agent did', desc)
        self.assertNotIn('unattended overnight', desc)
        self.assertLessEqual(len(desc), 200)  # pip search / PyPI cards cut long summaries


@unittest.skipUnless(shutil.which('bash') and shutil.which('git'), 'needs bash and git')
class PypiPageStep(unittest.TestCase):
    def test_the_real_readme_passes(self):
        p = run()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('| pypi-page | PASS | no relative links or images', p.stdout)

    def test_a_relative_link_fails_the_check_but_one_in_a_code_block_does_not(self):
        with tempfile.TemporaryDirectory() as d:
            md = os.path.join(d, 'README.md')
            _fsutil._w(md, '# x\n\n[guide](docs/guide.md)\n\n```\n[not a link](a.md)\n```\n')
            p = run(md)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('| pypi-page | FAIL | 1 relative link(s), dead on pypi.org: docs/guide.md |', p.stdout)
        self.assertTrue(p.stdout.rstrip().endswith('release check: FAIL'), p.stdout)

    def test_a_relative_image_fails_the_check(self):
        with tempfile.TemporaryDirectory() as d:
            md = os.path.join(d, 'README.md')
            _fsutil._w(md, '# x\n\n![demo](docs/assets/demo.gif)\n\n[ok](https://example.com)\n')
            p = run(md)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('| pypi-page | FAIL | 1 relative image(s), broken on pypi.org: docs/assets/demo.gif |', p.stdout)


if __name__ == '__main__':
    unittest.main()
