"""One row per lane. Two state files of the same lane (same worktree, goal file and branch) are two runs of one
lane: the report, --json, --pr-body and the dashboard show the newest as the row and keep the older run ids in
`previous_runs`. Two lanes on the same goal NAME in different worktrees stay two rows."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, subprocess, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, '..')
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
from nightlane import dashboard_data, report  # noqa: E402
import test_report as base  # noqa: E402
from _fsutil import _w, _wj  # noqa: E402

NAME = 'NIGHTLANE-batch-report.md'


class OneRow(unittest.TestCase):
    setUp, build = base.ReportModel.setUp, base.ReportModel.build

    def goal(self, wt, body='- [x] U1 a done: abcdef1\n- [x] U2 b done: abcdef2\n'):
        os.makedirs(wt, exist_ok=True)
        g = os.path.join(wt, NAME)
        if not os.path.exists(g):
            _w(g, body)
            _w(os.path.join(wt, 'P.md'), '')
        return g

    def run_(self, s, wt, started, branch='nightlane/batch-report', **st):
        d = {'status': 'finished', 'goal': self.goal(wt), 'progress': os.path.join(wt, 'P.md'), 'cycle': 3,
             'max_cycles': 25, 'started': base.iso(self.now - started), 'finished_at': base.iso(self.now - 60),
             'finished_reason': 'model reported DONE', 'worktree': wt, 'repo': wt, 'branch': branch}
        d.update(st)
        _wj(os.path.join(self.state, f'{s}.json'), d)

    def two_runs(self):
        wt = os.path.join(self.tmp, 'nightlane-batch-report')
        self.run_('OLD', wt, 3 * 3600, finished_reason='stopped by command')
        self.run_('NEW', wt, 2 * 3600)
        return wt

    def test_two_runs_of_one_lane_are_one_row_newest_status(self):
        self.two_runs()
        rows = report.build(self.state, at=self.now)
        self.assertEqual([r['surface'] for r in rows], ['NEW'])
        self.assertEqual(rows[0]['verdict'], 'done')
        self.assertEqual(rows[0]['previous_runs'], ['OLD'])
        self.assertEqual(rows[0]['title'], NAME)  # no "(branch)" tag: nothing to tell apart any more
        text = report.render(rows, 'en', self.now, width=200)
        self.assertEqual(text.count(NAME), 1)
        self.assertNotIn('stopped', text)
        self.assertEqual(report.render_pr_body(rows, at=self.now).count(f'## nightlane: {NAME}'), 1)
        self.assertEqual(json.loads(json.dumps(rows))[0]['previous_runs'], ['OLD'])

    def test_order_of_files_does_not_matter_newest_start_wins(self):
        wt = os.path.join(self.tmp, 'wt')
        self.run_('A', wt, 1 * 3600, finished_reason='stopped by command')  # newer, stopped
        self.run_('B', wt, 5 * 3600)
        rows = report.build(self.state, at=self.now)
        self.assertEqual([(r['surface'], r['verdict'], r['previous_runs']) for r in rows], [('A', 'stopped', ['B'])])

    def test_a_running_run_is_never_hidden_by_an_ended_one(self):
        wt = os.path.join(self.tmp, 'wt')
        self.run_('LIVE', wt, 5 * 3600, status='running', finished_at=None, finished_reason=None)
        self.run_('ENDED', wt, 1 * 3600)
        rows = report.build(self.state, at=self.now)
        self.assertEqual([(r['surface'], r['previous_runs']) for r in rows], [('LIVE', ['ENDED'])])

    def test_same_goal_name_other_worktree_or_branch_stays_two_rows(self):
        self.run_('A', os.path.join(self.tmp, 'one'), 3 * 3600)
        self.run_('B', os.path.join(self.tmp, 'two'), 2 * 3600)
        self.run_('C', os.path.join(self.tmp, 'one'), 1 * 3600, branch='nightlane/other')
        r = self.build()
        self.assertEqual(sorted(r), ['A', 'B', 'C'])
        self.assertTrue(all(x['previous_runs'] == [] for x in r.values()))

    def test_lane_with_one_run_has_empty_previous_runs(self):
        self.run_('ONLY', os.path.join(self.tmp, 'wt'), 3600)
        self.assertEqual(self.build()['ONLY']['previous_runs'], [])

    def test_dashboard_lane_list_one_row(self):
        self.two_runs()
        d = dashboard_data.build(self.state, at=self.now)
        self.assertEqual([(l['surface'], l['previous_runs']) for l in d['lanes']], [('NEW', ['OLD'])])
        self.assertEqual(d['projects'][0]['done'] + d['projects'][0]['review'] + d['projects'][0]['now'], 1)

    def test_cli_report_shows_lane_once(self):
        self.two_runs()
        env = dict(os.environ, HOME=self.tmp, NIGHTLANE_STATE_DIR=self.state,
                   NIGHTLANE_DASHBOARD_DIR=os.path.join(self.tmp, 'dash'))
        env.pop('NIGHTLANE_LANG', None)
        out = subprocess.run([sys.executable, '-m', 'nightlane', 'report', '--json'], cwd=ROOT, env=env,
                             capture_output=True, text=True, timeout=_fsutil.scaled(60))
        self.assertEqual(out.returncode, 0, out.stderr)
        rows = json.loads(out.stdout)
        rows = rows.get('lanes', rows) if isinstance(rows, dict) else rows
        self.assertEqual([(r['surface'], r['previous_runs']) for r in rows], [('NEW', ['OLD'])])


if __name__ == '__main__':
    unittest.main()
