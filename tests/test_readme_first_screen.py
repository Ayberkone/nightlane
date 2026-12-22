"""The README's first screen is the whole story: install, one command, sleep, the morning report (a real one)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import _names  # noqa: E402
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def first_screen(n=60):  # 4 Dec: the verify example and the Action snippet come first now
    with open(os.path.join(ROOT, 'README.md'), encoding='utf-8') as f:
        return ''.join(f.readlines()[:n])


class FirstScreen(unittest.TestCase):
    def test_install_task_sleep_report_in_order(self):
        top = first_screen()
        steps = ['pipx install nightlane', 'nightlane "', 'nightlane report']
        at = [top.find(s) for s in steps]
        self.assertTrue(all(i >= 0 for i in at), at)
        self.assertEqual(at, sorted(at))

    def test_shows_a_real_report_with_proof_and_a_rejection(self):
        top = first_screen()
        self.assertIn('VERIFIED', top)
        self.assertIn('rejected', top)
        self.assertRegex(top, r'\b[0-9a-f]{7}\b')

    def test_no_local_paths_or_private_names(self):
        top = first_screen()
        self.assertNotIn('/Users/', top)
        self.assertNotRegex(top, re.compile(_names.PRIVATE_RE, re.I))

    def test_demo_still_reachable(self):
        with open(os.path.join(ROOT, 'README.md'), encoding='utf-8') as f:
            self.assertIn('nightlane demo', f.read())


if __name__ == '__main__':
    unittest.main()
