"""Nested repos: a tick whose commit lives in an independent git repo inside the lane's repo.

~/app is a git repo that holds backend/ and frontend/, two separate repos with their own .git (no
submodules). Agents tick `done: <sha>` with a BE/FE sha; nightlane looked only in the root repo, so the tick gate
rejected real work ("no such commit exists") and verify / the report / the board called it claimed. One resolver
(verify.find_commit) now looks in the root, then in each nested repo. The anti-cheat rules stay: a nested repo shares
no history with the root, so its commit is dated by commit time against the goal file / lane start."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  clean NIGHTLANE_* env
import contextlib, datetime as dt, io, json, os, shutil, subprocess, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
from nightlane import dashboard_data, goalfile, report, rules, settle, verify  # noqa: E402

T_OLD, T_GOAL, T_START, T_NEW = 1577880000, 1609502400, 1622548800, 1641038400  # 2020, 2021-01, 2021-06, 2022


def git(cwd, *args, ts=None):
    env = dict(os.environ)
    if ts:
        env['GIT_AUTHOR_DATE'] = env['GIT_COMMITTER_DATE'] = f'@{ts} +0000'
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True, env=env).stdout.strip()


def init(path):
    os.makedirs(path, exist_ok=True)
    git(path, 'init', '-q', '-b', 'main')
    git(path, 'config', 'user.email', 't@t')
    git(path, 'config', 'user.name', 't')
    git(path, 'config', 'commit.gpgsign', 'false')


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)


def commit(repo, rel, text, msg, ts):
    write(os.path.join(repo, rel), text)
    git(repo, 'add', '-A')
    git(repo, 'commit', '-q', '-m', msg, ts=ts)
    return git(repo, 'rev-parse', 'HEAD')


class Nested(unittest.TestCase):
    def setUp(self):
        verify._SUB_CACHE.clear()
        self.tmp = tempfile.mkdtemp(prefix='nl-nested-')
        self.root = os.path.realpath(os.path.join(self.tmp, 'app'))
        init(self.root)
        write(os.path.join(self.root, '.gitignore'), '/frontend/\n/node_modules/\n')
        self.fe = os.path.join(self.root, 'frontend')
        init(self.fe)
        self.old = commit(self.fe, 'app.ts', 'v1\n', 'old FE work', T_OLD)
        self.goal = os.path.join(self.root, 'GOAL.md')
        self.start = commit(self.root, 'GOAL.md', '# g\n\n## Units\n\n- [ ] U1 Fix app.ts.\n', 'goal', T_GOAL)
        self.new = commit(self.fe, 'app.ts', 'v2\n', 'U1 fix app.ts\n\nno-test: a fixture', T_NEW)
        # a dependency dir with a repo inside is never searched
        init(os.path.join(self.root, 'node_modules', 'pkg'))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        verify._SUB_CACHE.clear()

    def tick(self, *lines):
        write(self.goal, '# g\n\n## Units\n\n' + '\n'.join(lines) + '\n')
        return goalfile.parse_goal(self.goal)['units']

    # --- the shared resolver ---
    def test_finds_the_nested_repo_and_where_the_commit_is(self):
        self.assertEqual(verify.sub_repos(self.root), [self.fe])
        ci = verify.find_commit(self.root, self.new[:8])
        self.assertEqual((ci['sha'], ci['sub'], ci['repo']), (self.new, 'frontend', self.fe))
        self.assertEqual(verify.where_text(ci), ' in frontend')
        root_ci = verify.find_commit(self.root, self.start[:8])
        self.assertIsNone(root_ci['sub'])
        self.assertIsNone(verify.find_commit(self.root, 'deadbeef1234'))

    # --- the live tick gate ---
    def test_gate_passes_a_nested_sha(self):
        u = self.tick(f'- [x] U1 Fix app.ts. done: {self.new[:8]}')[0]
        ok, rule, detail = rules.check_commit(self.root, u, 'GOAL.md', self.start, T_START)
        self.assertTrue(ok, detail)
        self.assertIn('in frontend', detail)
        checks = rules.check_tick(self.root, self.goal, u, self.start, since_ts=T_START)
        self.assertTrue(all(c[0] for c in checks), checks)

    def test_gate_runs_a_verify_written_from_the_root_at_that_commit(self):
        u = self.tick(f'- [x] U1 Fix app.ts. done: {self.new[:8]}\n  verify: cd frontend && grep -q v2 app.ts')[0]
        checks = rules.check_tick(self.root, self.goal, u, self.start, since_ts=T_START)
        self.assertTrue(all(c[0] for c in checks), checks)
        u = self.tick(f'- [x] U1 Fix app.ts. done: {self.new[:8]}\n  verify: grep -q v2 app.ts')[0]
        checks = rules.check_tick(self.root, self.goal, u, self.start, since_ts=T_START)
        self.assertTrue(all(c[0] for c in checks), checks)
        u = self.tick(f'- [x] U1 Fix app.ts. done: {self.new[:8]}\n  verify: grep -q v1 app.ts')[0]
        checks = dict((c[1], c) for c in rules.check_tick(self.root, self.goal, u, self.start, since_ts=T_START))
        self.assertFalse(checks['verify'][0], checks)

    def test_gate_still_rejects_a_fake_sha(self):
        u = self.tick('- [x] U1 Fix app.ts. done: deadbeef1')[0]
        ok, _, detail = rules.check_commit(self.root, u, 'GOAL.md', self.start, T_START)
        self.assertFalse(ok)
        self.assertIn('no such commit exists (nor in the 1 repo inside it)', detail)

    def test_gate_rejects_a_nested_commit_older_than_the_lane(self):
        u = self.tick(f'- [x] U1 Fix app.ts. done: {self.old[:8]}')[0]
        ok, _, detail = rules.check_commit(self.root, u, 'GOAL.md', self.start, T_START)
        self.assertFalse(ok)
        self.assertIn('older than the lane', detail)
        # without the lane's start time, the start commit's time dates it
        self.assertFalse(rules.check_commit(self.root, u, 'GOAL.md', self.start)[0])
        # already done before the lane, still on that repo's HEAD: accepted as such
        u = self.tick(f'- [x] U1 Fix app.ts. already done: {self.old[:8]}')[0]
        ok, _, detail = rules.check_commit(self.root, u, 'GOAL.md', self.start, T_START)
        self.assertTrue(ok, detail)
        self.assertIn('already done before the lane', detail)

    def test_gate_matches_a_nested_commit_by_subject(self):
        u = self.tick('- [x] U1 Fix app.ts.')[0]
        ok, _, detail = rules.check_commit(self.root, u, 'GOAL.md', self.start, T_START)
        self.assertTrue(ok, detail)
        self.assertIn('in frontend', detail)

    def test_gate_rejects_an_empty_nested_commit(self):
        git(self.fe, 'commit', '-q', '--allow-empty', '-m', 'nothing', ts=T_NEW + 10)
        u = self.tick(f'- [x] U1 Fix app.ts. done: {git(self.fe, "rev-parse", "HEAD")[:8]}')[0]
        ok, _, detail = rules.check_commit(self.root, u, 'GOAL.md', self.start, T_START)
        self.assertFalse(ok)
        self.assertIn('changes no files', detail)

    # --- nightlane verify ---
    def test_verify_proves_nested_ticks_and_keeps_the_flags(self):
        git(self.fe, 'commit', '-q', '--allow-empty', '-m', 'nothing', ts=T_NEW + 10)
        empty = git(self.fe, 'rev-parse', 'HEAD')
        self.tick(f'- [x] U1 Fix app.ts. done: {self.new[:8]}', f'- [x] U2 Same. done: {self.new[:8]}',
                  f'- [x] U3 Old. done: {self.old[:8]}', '- [x] U4 Fake. done: deadbeef1',
                  f'- [x] U5 Empty. done: {empty[:8]}')
        rows = {r['id']: r for r in verify.audit(self.goal, self.root)['units']}
        self.assertEqual(rows['U1']['status'], 'VERIFIED', rows['U1'])
        self.assertEqual(rows['U1']['commit']['repo'], 'frontend')
        self.assertIn('same sha as U2', rows['U1']['flags'])
        self.assertEqual(rows['U3']['status'], 'CLAIMED')
        self.assertIn('in frontend predates the goal file', rows['U3']['reason'])
        self.assertEqual(rows['U4']['status'], 'CLAIMED')
        self.assertIn('or the 1 repo inside it', rows['U4']['reason'])
        self.assertIn('empty commit (touches no files)', rows['U5']['flags'])
        text = verify.render(verify.audit(self.goal, self.root))
        self.assertIn(f'{self.new[:7]} (in frontend)', text)

    def test_a_merge_commit_lists_what_it_brought_in(self):
        git(self.fe, 'checkout', '-q', '-b', 'feat')
        commit(self.fe, 'b.ts', 'b\n', 'feat work', T_NEW + 5)
        git(self.fe, 'checkout', '-q', 'main')
        commit(self.fe, 'c.ts', 'c\n', 'main work', T_NEW + 6)
        git(self.fe, 'merge', '-q', '--no-ff', '-m', 'U1 merge feat', 'feat', ts=T_NEW + 7)
        merge = git(self.fe, 'rev-parse', 'HEAD')
        self.assertEqual(verify.find_commit(self.root, merge)['files'], ['b.ts'])
        u = self.tick(f'- [x] U1 Fix app.ts. done: {merge[:8]}')[0]
        ok, _, detail = rules.check_commit(self.root, u, 'GOAL.md', self.start, T_START)
        self.assertTrue(ok, detail)
        rows = verify.audit(self.goal, self.root)['units']
        self.assertEqual((rows[0]['status'], rows[0]['flags']), ('VERIFIED', []))

    def test_accept_takes_a_nested_sha(self):
        self.tick('- [ ] U1 Fix app.ts.')
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(settle.accept(self.goal, 'U1', self.new[:8], self.root), 0)
        self.assertIn('in frontend', out.getvalue())
        self.assertIn(f'done: {self.new[:7]}', _fsutil._r(self.goal))

    # --- the report and the board ---
    def lane(self, state_dir):
        started = dt.datetime.fromtimestamp(T_START).isoformat(timespec='seconds')
        st = {'status': 'finished', 'goal': self.goal, 'repo': self.root, 'start_sha': self.start, 'started': started,
              'start_units': 0, 'finished_at': dt.datetime.now().isoformat(timespec='seconds'), 'cycle': 1,
              'head_sha': self.start, 'branch': 'main'}
        with open(os.path.join(state_dir, 'S1.json'), 'w') as f:
            json.dump(st, f)
        return st

    def test_report_and_board_count_a_nested_sha_as_proven(self):
        self.tick(f'- [x] U1 Fix app.ts. done: {self.new[:8]}', f'- [x] U2 Old. done: {self.old[:8]}',
                  '- [x] U3 Fake. done: deadbeef1')
        d = os.path.join(self.tmp, 'state')
        os.makedirs(d)
        st = self.lane(d)
        pf = report.proof(st, goalfile.parse_goal(self.goal), [])
        self.assertEqual(pf['proven'], ['U1'])
        self.assertEqual(pf['unproven'], ['U2', 'U3'])
        self.assertEqual(pf['nested']['U1']['sub'], 'frontend')
        data = dashboard_data.build(d, at=time.time())
        lane = next(l for l in data['lanes'] if l['goal'] == self.goal)
        self.assertEqual(sorted(lane['claimed']), ['U2', 'U3'])


if __name__ == '__main__':
    unittest.main()
