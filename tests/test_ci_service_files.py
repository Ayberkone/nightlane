"""CI checks the service files with the OS's own tools — `systemd-analyze verify --user` on the unit
`supervisor install-systemd` writes (ubuntu), `plutil -lint` on the plist `install-launchd` writes (macOS)."""
import os
import re
import unittest

import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _r  # also installs the per-test time guard

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CI = os.path.join(ROOT, '.github', 'workflows', 'ci.yml')


def steps():
    """[(name, block text)] of the steps in ci.yml (no YAML library needed: split on `- name:` lines)."""
    text = _r(CI)
    parts = re.split(r'(?m)^\s*- name: ', text)[1:]
    return [(p.splitlines()[0].strip(), p) for p in parts]


def step(word):
    found = [b for n, b in steps() if word in n]
    assert len(found) == 1, f'expected one CI step naming {word!r}, got {len(found)}'
    return found[0]


class CIServiceFiles(unittest.TestCase):
    def test_systemd_step(self):
        b = step('systemd-analyze')
        self.assertIn("runner.os == 'Linux'", b)
        self.assertIn('supervisor install-systemd --dir "$RUNNER_TEMP"', b)
        self.assertIn('systemd-analyze verify --user "$RUNNER_TEMP/nightlane-supervisor.service"', b)
        self.assertIn('set -euo pipefail', b)
        self.assertIn('NIGHTLANE_STATE_DIR', b)  # never the runner's real ~/.nightlane

    def test_plutil_step(self):
        from nightlane import supervisor
        b = step('plutil')
        self.assertIn("runner.os == 'macOS'", b)
        self.assertIn('supervisor install-launchd --dir "$RUNNER_TEMP"', b)
        self.assertIn(f'plutil -lint "$RUNNER_TEMP/{supervisor.LAUNCHD_LABEL}.plist"', b)
        self.assertIn('set -euo pipefail', b)

    def test_names_match_the_code(self):
        from nightlane import supervisor
        self.assertIn(supervisor.SYSTEMD_UNIT, step('systemd-analyze'))
        self.assertIn(supervisor.LAUNCHD_LABEL, step('plutil'))

    def test_after_the_suite_in_the_test_job(self):
        text = _r(CI)
        suite, dogfood = text.index('- name: Run the suite'), text.index('\n  verify:')
        for word in ('systemd-analyze verify the', 'plutil -lint the'):
            self.assertTrue(suite < text.index(word) < dogfood, word)

    def test_nothing_is_enabled_or_loaded(self):
        for word in ('systemd-analyze', 'plutil'):
            b = step(word)
            for bad in ('systemctl', 'launchctl', 'enable', 'bootstrap'):
                self.assertNotIn(bad, b.split('run: |', 1)[1])


if __name__ == '__main__':
    unittest.main()
