"""v3 U36: `nightlane report --pr-body` — the morning report as a GitHub PR description, plus the scheduled-lane docs."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, re, subprocess, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, HERE)
from nightlane import report  # noqa: E402
import test_report as base  # noqa: E402
from _fsutil import _r  # noqa: E402

ROOT = os.path.join(HERE, '..')


class PrBody(base.ReportModel):
    def gitlane(self, **kw):
        repo, start, sha1 = self.mkrepo()
        st = dict(repo=repo, start_sha=start, start_units=0, finished_reason='deadline reached',
                  branch='nightlane/night-1')
        st.update(kw)
        self.lane('G', f'- [x] U1 add | pipes done: {sha1[:8]}\n- [x] U2 b\n- [x] U3 c done: deadbeef\n- [ ] U4 d\n'
                       '  - BLOCKED(owner): which db?\n',
                  '### x cycle 3 — U3\nResult: U3 done.\n**Next:** U4 — the last bit\n', **st)
        return sha1

    def test_units_table_and_run_rows(self):
        sha1 = self.gitlane()
        r = self.build()['G']
        units = r['claimed']['units']
        self.assertEqual([(u['id'], u['status']) for u in units], [('U1', 'VERIFIED'), ('U2', 'CLAIMED'), ('U3', 'CLAIMED')])
        self.assertEqual(units[0]['commit'], {'sha': sha1, 'subject': 'first change'})
        self.assertIsNone(units[2]['commit'])
        self.assertEqual(len(r['commits']), 2)
        md = report.render_pr_body([r], at=self.now)
        self.assertIn('## nightlane: G.md — ', md)
        self.assertIn('Branch `nightlane/night-1` · 2 commit(s) · 2 files +3/-0 · units 3/4 ticked', md)
        self.assertIn(':warning: **1/3 unit(s) ticked in this run are proven by git.**', md)
        self.assertIn(f'| :white_check_mark: | U1 add \\| pipes | VERIFIED | `{sha1[:7]}` first change | +2/-0, 1 file |', md)
        self.assertIn('| :x: | U2 b | CLAIMED | no `done: <sha>` | |', md)
        self.assertIn('| :x: | U3 c | CLAIMED | `deadbeef` (not a commit of this lane) | |', md)
        self.assertIn('- Question: U4: which db?', md)
        self.assertIn('- Check the claimed unit(s) before merging: U2, U3', md)
        self.assertIn('**Next:** U4 — the last bit', md)
        self.assertIn('<details><summary>2 commit(s)</summary>', md)
        self.assertIn('</details>', md)
        # every table row has the same number of unescaped pipes
        rows = [ln for ln in md.splitlines() if ln.startswith('| ')]
        self.assertEqual({len(re.findall(r'(?<!\\)\|', ln)) for ln in rows}, {6})

    def test_all_proven_needs_nothing(self):
        repo, start, sha1 = self.mkrepo()
        self.lane('OK', f'- [x] U1 a done: {sha1[:8]}\n', repo=repo, start_sha=start, start_units=0)
        md = report.render_pr_body(list(self.build().values()), at=self.now)
        self.assertIn(':white_check_mark: **1/1 unit(s)', md)
        self.assertIn('Nothing. Review the diff as usual.', md)
        self.assertNotIn('**Next:**', md)

    def test_no_git_and_no_lanes(self):
        self.lane('V1', '- [x] a\n- [ ] b\n', finished_reason='deadline reached')
        md = report.render_pr_body(list(self.build().values()), at=self.now)
        self.assertIn('no git facts', md)
        self.assertIn('_No unit was ticked in this run._', md)
        self.assertIn('No lanes ran in this window.', report.render_pr_body([], at=self.now))

    def test_blocked_lane_is_a_need(self):
        self.lane('B', '- [ ] U1 a\n', status='blocked', blocked={'reason': 'usage limit'})
        md = report.render_pr_body(list(self.build().values()), at=self.now)
        self.assertIn('- The lane is blocked: usage limit', md)

    def test_pick(self):
        self.gitlane()
        self.lane('Z', '- [ ] U1 a\n')
        reps = report.build(self.state, at=self.now)
        for key in ('G', 'g.md', 'G', 'nightlane/night-1'):
            self.assertEqual([r['surface'] for r in report.pick(reps, key)], ['G'], key)
        self.assertEqual(report.pick(reps, 'nope'), [])
        self.assertEqual(len(report.pick(reps, None)), 2)

    def test_cli(self):
        self.gitlane()
        self.lane('Z', '- [ ] U1 a\n')
        r = self.cli('--pr-body', '--lane', 'G')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith('## nightlane: G.md'), r.stdout[:80])
        self.assertNotIn('Z.md', r.stdout)
        out = os.path.join(self.tmp, 'body.md')
        r = self.cli('--pr-body', '--lane', 'G', '--out', out)
        self.assertEqual((r.returncode, r.stdout), (0, ''), r.stderr)
        self.assertIn('VERIFIED', _r(out))
        self.assertEqual(self.cli('--pr-body', '--lane', 'nope').returncode, 1)
        self.assertEqual(self.cli('--pr-body', '--json').returncode, 2)
        self.assertEqual(self.cli('--out', os.path.join(self.tmp, 'no', 'dir', 'x.md')).returncode, 2)
        r = self.cli('--lang', 'en')  # the plain report is unchanged
        self.assertIn('nightlane morning report', r.stdout)


class ScheduledLaneDocs(unittest.TestCase):
    def test_github_action_doc_has_the_scheduled_lane(self):
        doc = _r(os.path.join(ROOT, 'docs', 'reference', 'github-action.md'))
        sec = doc[doc.index('## Scheduled lane'):]
        for needle in ('schedule:', 'cron:', 'nightlane run', '--backend headless', '--worktree', '--foreground', 'report --pr-body',
                       'gh pr create', '--body-file', 'contents: write', 'pull-requests: write', 'timeout-minutes'):
            self.assertIn(needle, sec, needle)

    def test_cli_doc_mentions_pr_body(self):
        self.assertIn('--pr-body', _r(os.path.join(ROOT, 'docs', 'reference', 'cli.md')))
        from nightlane import cli
        self.assertIn('--pr-body', cli.USAGE)


if __name__ == '__main__':
    unittest.main()
