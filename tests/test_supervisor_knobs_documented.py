"""Every NIGHTLANE_SUP_* setting the supervisor reads has a row in the configuration reference, and the CLI
reference says what the idle-manager nudge does (review round 2: the nudge's new settings had no rows)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import os, re, unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))


def read(rel):
    with open(os.path.join(ROOT, rel), encoding='utf-8') as f:
        return f.read()


def knobs():
    """The NIGHTLANE_SUP_* names supervisor.py reads through _num or ap._cfg (user settings, not test switches)."""
    return sorted(set(re.findall(r"(?:_num|_cfg)\('NIGHTLANE_SUP_([A-Z_]+)'", read('nightlane/supervisor.py'))))


def documented(name, table):
    """Named in full, or as shorthand on a row that starts with another NIGHTLANE_SUP_ setting: `_NAME`, or the
    tail after a shared prefix (`NIGHTLANE_SUP_JITTER_LO` / `_HI` names JITTER_HI)."""
    if '`NIGHTLANE_SUP_%s`' % name in table:
        return True
    parts = name.split('_')
    for line in table.splitlines():
        if not line.startswith('| `NIGHTLANE_SUP_'):
            continue
        for i in range(len(parts)):
            prefix = '`NIGHTLANE_SUP_' + ''.join(p + '_' for p in parts[:i])
            if prefix in line and '`_%s`' % '_'.join(parts[i:]) in line:
                return True
    return False


class KnobsDocumented(unittest.TestCase):
    def test_the_supervisor_reads_the_nudge_settings(self):
        self.assertTrue({'MGR_NUDGE', 'MGR_NUDGE_CAP', 'MGR_REST'} <= set(knobs()), knobs())

    def test_every_supervisor_setting_has_a_row(self):
        table = read('docs/reference/configuration.md')
        missing = [k for k in knobs() if not documented(k, table)]
        self.assertEqual(missing, [], 'add a row to docs/reference/configuration.md for NIGHTLANE_SUP_' +
                         ', NIGHTLANE_SUP_'.join(missing))

    def test_the_nudge_rows_give_the_defaults(self):
        from nightlane import supervisor
        table = read('docs/reference/configuration.md')
        for name, default in (('MGR_NUDGE', supervisor.MGR_NUDGE), ('MGR_NUDGE_CAP', supervisor.MGR_NUDGE_CAP),
                              ('MGR_REST', supervisor.MGR_REST)):
            row = next(line for line in table.splitlines() if line.startswith('| `NIGHTLANE_SUP_%s`' % name))
            self.assertIn('`%d`' % default, row)

    def test_cli_reference_says_what_the_nudge_does(self):
        cli = read('docs/reference/cli.md')
        self.assertIn('nothing can start', cli)
        self.assertIn('`nudge` line', cli)
        self.assertIn('NIGHTLANE_SUP_MGR_NUDGE', cli)


if __name__ == '__main__':
    unittest.main()
