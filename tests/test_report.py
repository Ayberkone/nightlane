"""U12: morning report — `nightlane.py report`, nightlane/report.py, and the supervisor's one-shot Telegram send."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt, json, os, subprocess, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, HERE)
from nightlane import report  # noqa: E402
import test_nightlane_supervisor as base  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
from _fsutil import _r, _rj, _w, _wj  # noqa: E402

HOOK = os.path.join(HERE, '..', 'nightlane', 'core.py')


def iso(t):
    return dt.datetime.fromtimestamp(t).isoformat(timespec='seconds')


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True).stdout.strip()


class ReportModel(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.state = os.path.join(self.tmp, 'state'); os.makedirs(self.state)
        self.now = time.time()

    def lane(self, s, goal_body, progress_body='', **st):
        goal = os.path.join(self.tmp, f'{s}.md'); _w(goal, goal_body)
        prog = os.path.join(self.tmp, f'{s}-PROGRESS.md'); _w(prog, progress_body)
        d = {'status': 'finished', 'goal': goal, 'progress': prog, 'cycle': 3, 'max_cycles': 25,
             'started': iso(self.now - 3 * 3600), 'deadline': iso(self.now + 3600),
             'finished_at': iso(self.now - 600), 'finished_reason': 'model reported DONE'}
        d.update(st)
        _wj(os.path.join(self.state, f'{s}.json'), d)
        return goal

    def build(self, **kw):
        return {r['surface']: r for r in report.build(self.state, at=self.now, **kw)}

    def mkrepo(self):
        repo = os.path.join(self.tmp, 'repo'); os.makedirs(repo)
        git(repo, 'init', '-q'); git(repo, 'config', 'user.email', 't@t'); git(repo, 'config', 'user.name', 't')
        _w(os.path.join(repo, 'a'), 'a\n'); git(repo, 'add', '.'); git(repo, 'commit', '-qm', 'base')
        start = git(repo, 'rev-parse', 'HEAD')
        _w(os.path.join(repo, 'b'), 'b\nb\n'); git(repo, 'add', '.'); git(repo, 'commit', '-qm', 'first change')
        sha1 = git(repo, 'rev-parse', 'HEAD')
        _w(os.path.join(repo, 'c'), 'c\n'); git(repo, 'add', '.'); git(repo, 'commit', '-qm', 'second change')
        return repo, start, sha1

    # ---- verdicts
    def test_verdicts(self):
        self.lane('DONE', '- [x] U1 a done: abcdef1\n')
        self.lane('OWNER', '- [x] U1 a done: abcdef1\n- [ ] U2 b\n  - BLOCKED(owner): which db?\n')
        self.lane('BUDGET', '- [ ] U1 a\n', finished_reason='deadline reached')
        self.lane('STOP', '- [ ] U1 a\n', finished_reason='stopped by command')
        self.lane('NOPROG', '- [ ] U1 a\n', finished_reason='no progress in 3 cycles')
        self.lane('DOPEN', '- [ ] U1 a\n- [ ] U2 b\n')
        self.lane('RUN', '- [ ] U1 a\n', status='running', finished_at=None, finished_reason=None)
        self.lane('BLK', '- [ ] U1 a\n', status='blocked', blocked={'error': 'billing_error'})
        self.lane('QUAR', '- [ ] U1 a\n', status='quarantined', quarantined={'reason': 'too many restarts'})
        r = self.build()
        got = {s: r[s]['verdict'] for s in r}
        self.assertEqual(got, {'DONE': 'done', 'OWNER': 'owner', 'BUDGET': 'budget', 'STOP': 'stopped',
                               'NOPROG': 'noprog', 'DOPEN': 'doneopen', 'RUN': 'running', 'BLK': 'blocked',
                               'QUAR': 'quarantined'})
        order = [x['surface'] for x in report.build(self.state, at=self.now)]
        self.assertLess(order.index('BLK'), order.index('OWNER'))
        self.assertLess(order.index('OWNER'), order.index('RUN'))
        self.assertEqual(order[-1], 'DONE')
        self.assertEqual(r['OWNER']['questions'], ['U2: which db?'])
        text = report.render(report.build(self.state, at=self.now), 'en', self.now)
        self.assertIn('billing_error', text)
        self.assertIn('waiting on the owner (1 question)', text)

    # ---- verified vs claimed
    def test_git_verified_units_vs_claimed_ticks(self):
        repo, start, sha1 = self.mkrepo()
        self.lane('G', f'- [x] U1 a done: {sha1[:8]}\n- [x] U2 b\n- [x] U3 c done: deadbeef\n- [ ] U4 d\n',
                  '### x cycle 3 — U3\nResult: U3 done.\n**Next:** U4 — the last bit\n',
                  repo=repo, start_sha=start, start_units=0, finished_reason='deadline reached',
                  tokens={'main': {'input': 1000, 'output': 500, 'cache_read': 9e9, 'cache_create': 500}, 'side': {}})
        r = self.build()['G']
        v, c = r['verified'], r['claimed']
        self.assertEqual(v['commits'], 2)
        self.assertEqual(v['diffstat'], {'files': 2, 'insertions': 3, 'deletions': 0})
        self.assertEqual(v['units'], ['U1'])            # deadbeef is not a commit of this run
        self.assertEqual(v['tokens'], 2000)              # cache reads are not counted
        self.assertEqual(c['units_ticked'], 3)
        self.assertEqual(c['unproven'], ['U2', 'U3'])
        self.assertEqual(c['result'], 'U3 done.')
        self.assertEqual(r['next_text'], 'U4 — the last bit')
        en = report.render([r], 'en', self.now)
        self.assertIn('VERIFIED (git): 2 commits · 2 files +3/-0 · units proven by git: U1 · 2k tokens', en)
        self.assertNotIn('by sha', en)
        self.assertIn('CLAIMED (progress file): 3 units ticked this run (3/4) · unproven: U2, U3', en)
        self.assertIn('→ Next: U4 — the last bit', en)
        tr = report.render([r], 'tr', self.now)
        self.assertIn('DOĞRULANMIŞ (git): 2 commit', tr)
        self.assertIn('git ile kanıtlı iş: U1', tr)
        self.assertNotIn('sha ile', tr)
        self.assertIn('İDDİA (ilerleme dosyası)', tr)
        self.assertIn('⌛ G.md — bütçe bitti (deadline reached), 1 iş açık', tr)
        r['verified']['units'] = []
        self.assertIn('no unit proven by git', report.render([r], 'en', self.now))
        self.assertIn('git ile kanıtlı iş yok', report.render([r], 'tr', self.now))

    def test_no_git_is_said_plainly_and_v1_state_loads(self):
        self.lane('V1', '- [x] a\n- [ ] b\n', finished_reason='deadline reached')
        r = self.build()['V1']
        self.assertFalse(r['verified']['git'])
        self.assertIsNone(r['claimed']['units_ticked'])
        text = report.render([r], 'en', self.now)
        self.assertIn('no git facts', text)
        self.assertIn('CLAIMED (progress file): 1/2', text)

    def test_window_keeps_live_lanes_and_drops_old_finished_ones(self):
        self.lane('OLD', '- [x] U1 a\n', finished_at=iso(self.now - 20 * 3600), started=iso(self.now - 30 * 3600))
        self.lane('NEW', '- [x] U1 a\n')
        self.lane('LIVE', '- [ ] U1 a\n', status='running', started=iso(self.now - 40 * 3600), finished_at=None)
        self.assertEqual(set(self.build()), {'NEW', 'LIVE'})
        self.assertEqual(set(self.build(since=24 * 3600)), {'OLD', 'NEW', 'LIVE'})

    def test_broken_files_and_empty_dir(self):
        _w(os.path.join(self.state, 'junk.json'), '{nope')
        _wj(os.path.join(self.state, 'list.json'), [1, 2])
        self.assertEqual(report.build(self.state, at=self.now), [])
        self.assertIn('bu aralıkta çalışan hat yok', report.render([], 'tr', self.now))  # W9: in the header
        self.lane('OK', '- [x] U1 a\n', goal='/nonexistent/goal.md')
        self.assertEqual(list(self.build()), ['OK'])

    def test_progress_asks_are_owner_questions(self):
        self.lane('ASK', '- [ ] U1 a\n', '### x cycle 1 — U1\nResult: stuck\n**Ask:** keep the old API?\n',
                  finished_reason='model reported DONE')
        r = self.build()['ASK']
        self.assertEqual(r['questions'], ['keep the old API?'])
        self.assertIn('   - keep the old API?', report.render([r], 'tr', self.now))

    def test_inline_code_in_an_ask_survives(self):
        # W19: "plain `status` changed" printed as "plain  changed"; an Ask inside `code` prose still never counts
        self.lane('CODE', '- [ ] U1 a\n  - BLOCKED(owner): keep `nightlane status` as is? — since 2026-11-30\n',
                  '### x cycle 1 — U1\nResult: r\n**Ask:** plain `status` changed — keep it?\n'
                  'prose naming `**Ask:** not one` here\n')
        r = self.build()['CODE']
        self.assertEqual(r['questions'], ['U1: keep `nightlane status` as is?', 'plain `status` changed — keep it?'])
        self.assertIn('   - plain `status` changed — keep it?', report.render([r], 'en', self.now, width=100))  # not the terminal's width

    def test_clip_keeps_under_the_telegram_cap(self):
        text = '\n'.join(f'line {i} ' + 'x' * 80 for i in range(200))
        out = report.clip(text, lang='en')
        self.assertLessEqual(len(out), report.TG_MAX)
        self.assertTrue(out.endswith('lines cut)'))
        self.assertEqual(report.clip('short'), 'short')

    # ---- CLI
    def cli(self, *args):
        env = dict(os.environ, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_NO_NOTIFY='1')
        env.pop('CMUX_SURFACE_ID', None); env.pop('TMUX_PANE', None); env.pop('TMUX', None); env.pop('HERDR_PANE_ID', None)
        return subprocess.run([sys.executable, HOOK, 'report', *args], capture_output=True, text=True, env=env)

    def test_cli_runs_outside_cmux(self):
        self.lane('C', '- [x] U1 a\n')
        r = self.cli('--lang', 'en')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('nightlane morning report', r.stdout)
        self.assertIn('✅ C.md — done, all 1 unit closed', r.stdout)
        r = self.cli('--json', '--since', '90m')
        self.assertEqual(json.loads(r.stdout)[0]['surface'], 'C')
        r = self.cli('--telegram')   # NIGHTLANE_NO_NOTIFY → no network, still exit 0
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.cli('--since', 'soon').returncode, 2)


class SupervisorReport(unittest.TestCase):
    def setUp(self):
        base.Supervisor.setUp(self)
        self.goal = self.mkgoal('NIGHTLANE-one.md', '- [x] a\n- [x] b\n')

    for _n in ('mkgoal', 'screen', 'sup', 'ap', 'st', 'patch', 'calls', 'lane_log', 'suplog', 'mem', 'start', 'finish'):
        locals()[_n] = getattr(base.Supervisor, _n)
    del _n

    def reportfile(self):
        p = os.path.join(self.state, 'supervisor', 'report.txt')
        return _r(p) if os.path.exists(p) else None

    def test_sent_once_when_every_lane_finished(self):
        self.start(); self.finish()
        self.sup('tick')
        text = self.reportfile()
        self.assertIsNotNone(text)
        self.assertIn('morning report', text)
        self.assertIn('NIGHTLANE-one.md', text)
        self.assertEqual(self.suplog().count('REPORT sent'), 1)
        self.sup('tick'); self.sup('tick')
        self.assertEqual(self.suplog().count('REPORT sent'), 1)
        mem = _rj(os.path.join(self.state, 'supervisor', 'mem.json'))
        self.assertEqual(mem['~report']['key'], self.st()['finished_at'])

    def test_not_while_another_lane_runs(self):
        self.start(); self.finish()
        r = self.ap('start', self.mkgoal('NIGHTLANE-two.md', '- [ ] x\n'), s='OTHER')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.screen('OTHER', base.BUSY)
        self.sup('tick')
        self.assertIsNone(self.reportfile())
        self.assertNotIn('REPORT sent', self.suplog())

    def test_not_while_a_chain_is_queued(self):
        nxt = self.mkgoal('NIGHTLANE-next.md', '- [ ] x\n')
        self.start()
        self.sup('queue', 'LANE', nxt)
        self.finish()
        # W142 U3: a handled finished lane's chain is dead and no longer blocks; a chain waiting on a tab whose lane
        # has not finished (here: no lane yet) still does
        _w(os.path.join(self.state, 'supervisor', 'queue.json'), json.dumps({'chains': {'WAITS': [{'goal': nxt, 'hours': 1, 'max_cycles': 3}]}}))
        mem = os.path.join(self.state, 'supervisor', 'mem.json')
        if os.path.exists(mem):
            os.remove(mem)
        # make the supervisor think it already concluded this lane
        _wj(mem, {'LANE': {'handled': self.st()['finished_at']}})
        self.sup('tick')
        self.assertNotIn('REPORT sent', self.suplog())

    def test_settle_delay_holds_it(self):
        self.env['NIGHTLANE_SUP_SETTLE'] = '600'
        self.start(); self.finish()
        self.sup('tick')
        self.assertNotIn('REPORT sent', self.suplog())

    def test_a_new_finish_makes_a_new_report(self):
        self.start(); self.finish()
        self.sup('tick')
        self.patch(finished_at=iso(time.time() - 5))
        self.sup('tick')
        self.assertEqual(self.suplog().count('REPORT sent'), 2)


class Stamp(unittest.TestCase):
    """U12: the English header must not use the European `28.11` day.month form, and must not depend on the locale."""

    def test_stamp(self):
        import datetime as _dt
        d = _dt.datetime(2030, 11, 3, 7, 5)
        self.assertEqual(report.stamp(d), 'Nov 3 07:05')
        self.assertEqual(report.stamp(d, tr=True), '03.11 07:05')


if __name__ == '__main__':
    unittest.main()
