"""fix-disaster-recovery U5 (W119): the cut cycle. When recover resumes a lane whose cycle was in flight, the resume
prompt adds the crash time, `git status --short` of the worktree (max 20 lines) and "background jobs (tests,
Verify-all) were killed — run them again; don't tick a unit you did not see pass". A lane whose cycle had ended gets
the plain resume prompt."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt, io, os, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from _fsutil import _wj  # noqa: E402

from nightlane import backends, recover  # noqa: E402
from nightlane import core as ap  # noqa: E402
from nightlane import supervisor as sup  # noqa: E402
from test_recover_u3 import CrashedCmux  # noqa: E402

CRASH = dt.datetime(2026, 12, 1, 22, 58).timestamp()
DEADLINE = '2026-12-02T07:00:00'
AT = dt.datetime(2026, 12, 1, 23, 10).timestamp()


def git(cwd, *args):
    subprocess.run(['git', '-C', cwd, *args], check=True, capture_output=True,
                   env=dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t', GIT_COMMITTER_NAME='t',
                            GIT_COMMITTER_EMAIL='t@t'))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        sup_dir = os.path.join(self.state, 'supervisor')
        os.makedirs(sup_dir)
        for mod, name, val in ((ap, 'STATE_DIR', self.state), (sup, 'SUP_DIR', sup_dir),
                               (sup, 'QUEUE', os.path.join(sup_dir, 'queue.json')),
                               (sup, 'MEM', os.path.join(sup_dir, 'mem.json')),
                               (sup, 'slog', lambda *a: None)):
            p = mock.patch.object(mod, name, val)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(backends.use, None)
        self.repo = os.path.join(self.tmp, 'wt')
        os.makedirs(self.repo)
        git(self.repo, 'init', '-q')
        with open(os.path.join(self.repo, 'a.py'), 'w') as f:
            f.write('a\n')
        git(self.repo, 'add', 'a.py')
        git(self.repo, 'commit', '-qm', 'base')

    def st(self, in_flight=True, **kw):
        st = {'goal': '/w/G.md', 'progress': '/w/P.md', 'status': 'running', 'cycle': 9, 'max_cycles': 25,
              'deadline': DEADLINE, 'backend': 'cmux', 'repo': self.repo, 'cycle_started': CRASH - 600,
              'heartbeat': int(CRASH - 30), 'agent_session': 'sid-a', 'max_agents': 3,
              'launch': {'cwd': self.repo, 'env': {}, 'permission_mode': 'auto', 'agent': 'claude'}}
        if not in_flight:
            st['ended_cycle_started'] = st['cycle_started']
        st.update(kw)
        return st


class CrashNote(Base):
    def test_in_flight(self):
        self.assertTrue(ap.cycle_in_flight(self.st()))
        self.assertFalse(ap.cycle_in_flight(self.st(in_flight=False)))
        self.assertFalse(ap.cycle_in_flight(self.st(cycle_started=None)))
        # ended with background jobs still running (/clear deferred): the jobs died with the terminal
        self.assertTrue(ap.cycle_in_flight(self.st(deferred_end='NIGHTLANE: CONTINUE')))

    def test_note_names_crash_time_files_and_killed_jobs(self):
        with open(os.path.join(self.repo, 'a.py'), 'w') as f:
            f.write('changed\n')
        with open(os.path.join(self.repo, 'new.py'), 'w') as f:
            f.write('x\n')
        note = ap.crash_note(self.st(), CRASH)
        self.assertIn('22:58', note)
        self.assertIn('cycle 9', note)
        self.assertIn('M a.py', note)
        self.assertIn('?? new.py', note)
        self.assertIn("background jobs (tests, Verify-all) were killed — run them again; don't tick a unit you did "
                      "not see pass", note)
        self.assertNotIn('\n', note)  # typed as one prompt line

    def test_at_most_20_status_lines(self):
        for i in range(25):
            with open(os.path.join(self.repo, f'f{i:02}.py'), 'w') as f:
                f.write('x\n')
        note = ap.crash_note(self.st(), CRASH)
        self.assertIn('f19.py', note)
        self.assertNotIn('f20.py', note)
        self.assertIn('(+5 more)', note)

    def test_clean_worktree_and_unreadable(self):
        self.assertIn('no uncommitted changes', ap.crash_note(self.st(), CRASH))
        note = ap.crash_note(self.st(repo=None, launch={}), CRASH)
        self.assertIn('could not read', note)
        self.assertIn('run them again', note)


class ResumeCommand(Base):
    def resume(self, st, env):
        _wj(os.path.join(self.state, 'S.json'), st)
        spawned = []
        with mock.patch.object(ap, 'spawn_next_cycle', lambda st, s, prompt=None: spawned.append((s, prompt))), \
                mock.patch.object(ap, 'keep_awake', lambda st: None), \
                mock.patch.object(ap, 'event', lambda *a, **k: None), \
                mock.patch.dict(os.environ, dict(env, NIGHTLANE_LANE='S')), \
                mock.patch('sys.stdout', io.StringIO()):
            if ap.CRASH_ENV not in env:
                os.environ.pop(ap.CRASH_ENV, None)
            self.assertEqual(ap.cli(['resume']), 0)
        self.assertEqual(len(spawned), 1)
        return spawned[0][1]

    def test_cut_cycle_gets_the_note(self):
        prompt = self.resume(self.st(), {ap.CRASH_ENV: str(int(CRASH))})
        self.assertTrue(prompt.startswith(ap.RESUME_PREFIX))
        self.assertIn('22:58', prompt)
        self.assertIn('run them again', prompt)

    def test_ended_cycle_gets_the_plain_prompt(self):
        self.assertIsNone(self.resume(self.st(in_flight=False), {ap.CRASH_ENV: str(int(CRASH))}))

    def test_plain_resume_has_no_note(self):
        self.assertIsNone(self.resume(self.st(), {}))


class RecoverPassesTheCrashTime(Base):
    def lane(self, tab, **kw):
        st = self.st(**kw)
        _wj(os.path.join(self.state, f'{tab}.json'), st)

    def test_cli_recover_uses_the_last_heartbeat(self):
        self.lane('B')
        backends.use(CrashedCmux({'B': 'shell'}))
        got = []
        clock = iter(range(0, 10 ** 6, recover.POLL))
        recover.recover(at=AT, out=io.StringIO(), clock=lambda: next(clock), sleep=lambda s: None,
                        resume=lambda tab, crash_at=None: got.append((tab, crash_at)))
        self.assertEqual(got, [('B', int(CRASH - 30))])

    def test_resume_lane_passes_the_env(self):
        seen = {}

        def run(argv, env=None, **kw):
            seen.update(env)
            return subprocess.CompletedProcess(argv, 0, 'resuming cycle 9', '')
        with mock.patch.object(recover.subprocess, 'run', run):
            recover.resume_lane('B', CRASH)
        self.assertEqual(seen[ap.CRASH_ENV], str(int(CRASH)))
        self.assertEqual(seen['NIGHTLANE_LANE'], 'B')

    def test_supervisor_passes_when_cmux_went_down(self):
        self.lane('B')
        fake = CrashedCmux({'B': 'shell'})
        backends.use(fake)
        got = []
        with mock.patch.object(sup, 'run_resume', lambda s, name, why, crash_at=None: got.append((s, crash_at))), \
                mock.patch.object(sup, 'alert', lambda *a, **k: None), \
                mock.patch.object(sup, 'quarantine_gate', lambda *a, **k: False), \
                mock.patch.object(recover, 'WAIT_PROMPT', 0):
            sup.run_recovery({}, AT, {'crash': CRASH, 'since': CRASH + 60, 'why': 'test'}, fake)
        self.assertEqual(got, [('B', CRASH)])


if __name__ == '__main__':
    unittest.main()
