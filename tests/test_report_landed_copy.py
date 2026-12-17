"""The report of a landed lane whose goal file left with its worktree reads the copy `nightlane land` archived.

`nightlane land` copies a lane's goal and progress files to `<state>/landed/<repo name>/`. When the goal was still
in the worktree at landing, the record keeps the worktree path; once the worktree is removed, the report said "goal
file moved or deleted" while `status --all` showed the count saved at finish. Now the report reads the landed copy,
says "goal from the landed copy" in one line and counts what status counts; only a lane with no copy anywhere says
"goal file moved or deleted". Temp state."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, shutil, tempfile, unittest  # noqa: E402
from unittest import mock  # noqa: E402

from nightlane import core, report  # noqa: E402

GOAL = '# g\n\n## Units\n\n- [x] U1 first\n  - done: aaaaaaa\n- [x] U2 second\n  - done: bbbbbbb\n- [ ] U3 third\n'
PROG = '# progress\n\n### 2026-12-03 cycle 2 — U2\nResult: did U2.\n**Next:** U3\n'


class LandedCopy(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.state, True)
        p = mock.patch.object(core, 'STATE_DIR', self.state)
        p.start(); self.addCleanup(p.stop)
        self.gone = os.path.join(self.state, 'worktrees', 'app-x')  # removed after landing: never created

    def copy(self, repo, goal=GOAL, prog=PROG, name='NIGHTLANE-x.md'):
        d = os.path.join(self.state, 'landed', repo)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, name), 'w') as f:
            f.write(goal)
        with open(os.path.join(d, name[:-3] + '-PROGRESS.md'), 'w') as f:
            f.write(prog)
        return os.path.join(d, name)

    def record(self, repo='app', landed=True, **kw):
        st = {'status': 'finished', 'finished_reason': 'model reported DONE', 'cycle': 2, 'max_cycles': 9,
              'goal': os.path.join(self.gone, 'NIGHTLANE-x.md'),
              'progress': os.path.join(self.gone, 'NIGHTLANE-x-PROGRESS.md'),
              'worktree': self.gone, 'branch': 'nightlane/x', 'start_units': 0, 'finished_at': '2026-12-03T12:00:00'}
        if landed:
            st['landed'] = {'into': 'main', 'sha': 'ccccccc1', 'at': '2026-12-03T13:00:00',
                            'repo': os.path.join(self.state, 'gone-repos', repo), 'proven': ['U1']}
        st.update(kw)
        return st

    def test_report_reads_the_landed_copy_and_says_so(self):
        copy = self.copy('app')
        st = self.record()
        r = report.lane_report('x', st, self.state)
        self.assertFalse(r['goal_missing'])
        self.assertNotEqual(r['verdict'], 'goalmissing')
        self.assertEqual(r['goal_copy'], copy)
        self.assertEqual((r['claimed']['done'], r['claimed']['total']), (2, 3))
        self.assertEqual(r['verified']['units'], ['U1'])
        self.assertEqual(r['next_text'], 'U3')  # the progress file is read from the copy too
        out = report.render([r], lang='en', width=120)
        self.assertEqual(out.count('goal from the landed copy'), 1, out)
        self.assertNotIn('moved or deleted', out)
        self.assertEqual(st['goal'], os.path.join(self.gone, 'NIGHTLANE-x.md'))  # the record is not changed

    def test_agrees_with_status_saved_count(self):
        self.copy('app')
        st = self.record(units=[1, 1, 3])
        r = report.lane_report('x', st, self.state)
        label = core.units_label(st['goal'], st)
        self.assertEqual(label, '1/3 proven · 1 claimed')
        self.assertEqual(f"{len(r['verified']['units'])}/{r['claimed']['total']} proven", label.split(' · ')[0])
        self.assertEqual(r['claimed']['unproven'], ['U2'])

    def test_status_reads_the_copy_when_nothing_was_saved(self):
        self.copy('app')
        st = self.record()
        self.assertEqual(core.units_label(st['goal'], st), '1/3 proven · 1 claimed')
        r = report.lane_report('x', st, self.state)
        self.assertEqual(len(r['verified']['units']), 1)

    def test_no_copy_anywhere_says_moved_or_deleted(self):
        st = self.record()
        r = report.lane_report('x', st, self.state)
        self.assertEqual(r['verdict'], 'landedgone')  # landed: it says so, and the goal it lost needs no one
        self.assertFalse(report.needs_you(r))
        self.assertIsNone(r['goal_copy'])
        out = report.render([r], lang='en', width=120)
        self.assertIn('goal file moved or deleted', out)
        self.assertNotIn('landed copy', out)
        self.assertEqual(core.units_label(st['goal'], st), 'goal file gone')

    def test_a_lane_that_never_landed_does_not_borrow_a_copy(self):
        self.copy('app')
        st = self.record(landed=False, repo=os.path.join(self.state, 'gone-repos', 'app'))
        r = report.lane_report('x', st, self.state)
        self.assertEqual(r['verdict'], 'goalmissing')
        self.assertIsNone(report.landed_copy(st, 'goal', self.state))

    def test_the_copy_of_its_own_repo_with_two_repos(self):
        self.copy('app', goal=GOAL)
        other = self.copy('web', goal='# other\n\n## Units\n\n- [ ] U1 only\n')
        st = self.record(repo='web')
        self.assertEqual(report.landed_copy(st, 'goal', self.state), other)
        r = report.lane_report('x', st, self.state)
        self.assertEqual(r['claimed']['total'], 1)

    def test_goal_still_there_is_read_where_it_is(self):
        self.copy('app')
        os.makedirs(self.gone)
        with open(os.path.join(self.gone, 'NIGHTLANE-x.md'), 'w') as f:
            f.write('# here\n\n## Units\n\n- [ ] U1 a\n- [ ] U2 b\n')
        st = self.record()
        self.assertIsNone(report.landed_copy(st, 'goal', self.state))
        r = report.lane_report('x', st, self.state)
        self.assertIsNone(r['goal_copy'])
        self.assertEqual(r['claimed']['total'], 2)

    def test_turkish_line(self):
        self.copy('app')
        r = report.lane_report('x', self.record(), self.state)
        self.assertIn('alınan kopyadan', report.render([r], lang='tr', width=120))

    def test_build_lists_it_with_the_copy(self):
        self.copy('app')
        with open(os.path.join(self.state, 'x.json'), 'w') as f:
            json.dump(self.record(units=[1, 1, 3]), f)
        at = report._epoch('2026-12-03T14:00:00')
        rows = report.build(self.state, at=at)
        self.assertEqual([r['verdict'] == 'goalmissing' for r in rows], [False])
        self.assertTrue(rows[0]['goal_copy'])


if __name__ == '__main__':
    unittest.main()
