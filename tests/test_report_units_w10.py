"""W10 (wave6-morning U1): the morning report lists each unit ticked this run on its own line — VERIFIED with the
commit's sha, subject, size and `git show <sha>`, or CLAIMED with what is missing and `nightlane verify <goal>`."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, re, subprocess, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, HERE)
from nightlane import core, report  # noqa: E402
import test_report as base  # noqa: E402
from _fsutil import _w  # noqa: E402


class UnitRows(base.ReportModel):
    def gitlane(self):
        repo, start, sha1 = self.mkrepo()
        self.lane('G', f'- [x] U1 add done: {sha1[:8]}\n- [x] U2 b\n- [x] U3 c done: deadbeef\n- [ ] U4 d\n',
                  repo=repo, start_sha=start, start_units=0, finished_reason='deadline reached')
        return repo, sha1

    def test_commit_size(self):
        repo, start, sha1 = self.mkrepo()
        self.assertEqual(core.commit_size(repo, sha1), {'files': 1, 'insertions': 2, 'deletions': 0})
        self.assertIsNone(core.commit_size(repo, 'deadbeef'))
        self.assertIsNone(core.commit_size(None, sha1))

    def test_rows_in_the_model(self):
        repo, sha1 = self.gitlane()
        units = self.build()['G']['claimed']['units']
        u1, u2, u3 = units
        self.assertEqual(u1['size'], {'files': 1, 'insertions': 2, 'deletions': 0})
        self.assertEqual(u1['show'], f'git show {sha1[:7]}')
        self.assertIsNone(u1['missing'])
        self.assertIsNone(u2['size'])
        self.assertEqual(u2['missing'], 'the tick names no commit')
        self.assertEqual(u3['missing'], 'deadbeef is not a commit of this run')
        self.assertIsNone(u3['show'])

    def test_text_rows(self):
        repo, sha1 = self.gitlane()
        r = self.build()['G']
        text = report.render([r], 'en', self.now)
        cmd = report.verify_cmd(r)
        self.assertIn(f'  ✓ U1 VERIFIED {sha1[:7]} first change · +2/-0, 1 file · git show {sha1[:7]}', text)
        self.assertIn(f'  ✗ U2 CLAIMED · the tick names no commit · {cmd}', text)
        self.assertIn(f'  ✗ U3 CLAIMED · deadbeef is not a commit of this run · {cmd}', text)
        tr = report.render([r], 'tr', self.now)
        self.assertIn(f'+2/-0, 1 dosya · git show {sha1[:7]}', tr)

    def test_at_most_ten_rows_per_lane(self):
        repo, start, sha1 = self.mkrepo()
        body = ''.join(f'- [x] U{i} t{i}\n' for i in range(1, 14))
        self.lane('BIG', body, repo=repo, start_sha=start, start_units=0)
        r = self.build()['BIG']
        text = report.render([r], 'en', self.now)
        self.assertEqual(len(re.findall(r'^  [✓✗] U\d+ ', text, re.M)), 10)
        self.assertIn(f'  … and 3 more ({report.verify_cmd(r)})', text)

    def test_pr_body_has_size(self):
        repo, sha1 = self.gitlane()
        md = report.render_pr_body([self.build()['G']], at=self.now)
        self.assertIn('| | Unit | Status | Commit | Size |', md)
        self.assertIn(f'| :white_check_mark: | U1 add | VERIFIED | `{sha1[:7]}` first change | +2/-0, 1 file |', md)
        self.assertIn('| :x: | U2 b | CLAIMED | no `done: <sha>` | |', md)

    def test_json_has_the_rows(self):
        repo, sha1 = self.gitlane()
        env = dict(os.environ, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_DASHBOARD_DIR=self.tmp)
        r = subprocess.run([sys.executable, '-m', 'nightlane', 'report', '--json'], capture_output=True, text=True,
                           env=env, cwd=os.path.join(HERE, '..'))
        self.assertEqual(r.returncode, 0, r.stderr)
        units = json.loads(r.stdout)[0]['claimed']['units']
        self.assertEqual(units[0]['size'], {'files': 1, 'insertions': 2, 'deletions': 0})
        self.assertEqual(units[0]['show'], f'git show {sha1[:7]}')
        self.assertEqual(units[1]['missing'], 'the tick names no commit')


if __name__ == '__main__':
    unittest.main()
