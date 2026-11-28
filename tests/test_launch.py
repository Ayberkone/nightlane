"""Launch kit (U15): the README GIF, the tape that records it, and the drafts stay consistent and private."""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding='utf-8') as f:
        return f.read()


class LaunchKit(unittest.TestCase):
    def test_readme_images_exist(self):
        imgs = re.findall(r'!\[[^\]]*\]\(([^)]+)\)', _read('README.md'))
        self.assertIn('docs/assets/demo.gif', imgs)
        for rel in imgs:
            self.assertTrue(os.path.isfile(os.path.join(ROOT, rel)), rel)

    def test_tape_writes_the_readme_gif(self):
        tape = _read('docs', 'launch', 'demo.tape')
        self.assertRegex(tape, r'(?m)^Output docs/assets/demo\.gif$')
        self.assertIn('autopilot demo', tape)
        self.assertIn('AUTOPILOT_CONFIG=/dev/null', tape)  # no personal config in the recording

    def test_drafts_are_private_and_marked(self):
        d = os.path.join(ROOT, 'docs', 'launch')
        for name in os.listdir(d):
            text = _read('docs', 'launch', name)
            self.assertNotIn('/Users/', text, name)
            self.assertNotRegex(text.lower(), r'private-client', name)
        self.assertIn('nothing posted', _read('docs', 'launch', 'README.md'))


if __name__ == '__main__':
    unittest.main()
