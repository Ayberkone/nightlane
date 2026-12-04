"""R3: `nightlane status` (and `status --all`) says which finished tabs stay open, and why.

`nightlane supervisor status` prints "tab <s> (<goal>) stays open: <why>" for each finished lane tab the close rule
keeps (supervisor.kept_lines). The plain `nightlane status` the owner types did not, so a kept tab was only explained
in the supervisor's own screen. Now `status --all` (and plain `status` outside a tab) prints the same lines, at most 5
then "+N more"; in a lane's own tab, `status` prints that tab's line only. A closed tab is not listed. Temp state."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import _changelog  # noqa: E402
import contextlib, io, json, os, shutil, tempfile, unittest  # noqa: E402
from unittest import mock  # noqa: E402

from nightlane import core, supervisor  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.state, True)
        os.makedirs(os.path.join(self.state, 'supervisor'))
        self.mem = os.path.join(self.state, 'supervisor', 'mem.json')
        for p in (mock.patch.object(core, 'STATE_DIR', self.state), mock.patch.object(supervisor, 'MEM', self.mem),
                  mock.patch.object(core, 'supervisor_down', lambda: None)):
            p.start(); self.addCleanup(p.stop)
        self.memo = {}

    def lane(self, s, kept=None, closed=False, status='finished'):
        st = {'status': status, 'goal': os.path.join(self.state, f'NIGHTLANE-{s}.md'), 'deadline': '2026-12-03T20:00:00',
              'finished_at': '2026-12-03T12:00:00', 'cycle': 2, 'max_cycles': 25}
        with open(os.path.join(self.state, f'{s}.json'), 'w') as f:
            json.dump(st, f)
        m = {}
        if kept:
            m['close_kept'] = kept
        if closed:
            m['closed'] = st['finished_at']
        self.memo[s] = m
        with open(self.mem, 'w') as f:
            json.dump(self.memo, f)

    def status(self, *args, tab=''):
        out = io.StringIO()
        env = {k: v for k, v in os.environ.items() if k not in ('NIGHTLANE_LANE', 'CMUX_SURFACE_ID')}
        if tab:
            env['NIGHTLANE_LANE'] = tab
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(core, 'backends', None), \
                contextlib.redirect_stdout(out):
            self.assertEqual(core.cli(['status', *args]), 0)
        return out.getvalue()


class StatusSaysWhyTabsStay(Base):
    def test_status_all_prints_the_supervisor_lines(self):
        self.lane('A', kept='needs you: U2: which port?')
        self.lane('B')
        out = self.status('--all')
        self.assertIn('tab A (NIGHTLANE-A.md) stays open: needs you: U2: which port?', out)
        self.assertNotIn('tab B', out)
        for line in supervisor.kept_lines():  # the very lines `supervisor status` prints
            self.assertIn(line, out)

    def test_plain_status_outside_a_tab_prints_them_too(self):
        self.lane('A', kept='draft in the prompt')
        self.assertIn('tab A (NIGHTLANE-A.md) stays open: draft in the prompt', self.status())

    def test_at_most_five_then_more(self):
        for i in range(7):
            self.lane(f'T{i}', kept='hand-off not written yet')
        out = self.status('--all')
        self.assertEqual(out.count('stays open: hand-off not written yet'), 5, out)
        self.assertIn('+2 more: nightlane supervisor status', out)

    def test_exactly_five_has_no_more_line(self):
        for i in range(5):
            self.lane(f'T{i}', kept='hand-off not written yet')
        out = self.status('--all')
        self.assertEqual(out.count('stays open'), 5, out)
        self.assertNotIn('more: nightlane supervisor status', out)

    def test_a_closed_tab_is_not_listed(self):
        self.lane('A', kept='draft in the prompt', closed=True)
        self.assertNotIn('stays open', self.status('--all'))

    def test_in_a_lane_tab_only_its_own_line(self):
        self.lane('A', kept='needs you: U2: which port?')
        self.lane('B', kept='draft in the prompt')
        out = self.status(tab='A')
        self.assertIn('tab A (NIGHTLANE-A.md) stays open: needs you: U2: which port?', out)
        self.assertNotIn('tab B', out)

    def test_no_supervisor_memory_prints_nothing(self):
        self.lane('A')
        os.remove(self.mem)
        self.assertNotIn('stays open', self.status('--all'))


class DocsPromise(unittest.TestCase):
    def test_changelog_and_reference_name_nightlane_status(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, 'CHANGELOG.md')) as f:
            text = f.read()
        prefix = '' if _changelog.released(text) else r'R3[^\n]*'  # the cut strips the ids
        self.assertRegex(_changelog.current(text), prefix + r'`nightlane status`[^\n]*stays open')
        with open(os.path.join(root, 'docs', 'reference', 'configuration.md')) as f:
            self.assertIn('`nightlane status` lists them too', f.read())


if __name__ == '__main__':
    unittest.main()
