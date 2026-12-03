"""Wave 6 W1/W3/W5/W6: the dashboard, report and status never show a claimed-but-unproven unit as plain done,
and the timeline speaks plain words."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt
import os
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, HERE)
from nightlane import dashboard_data as dd  # noqa: E402
from nightlane import dashboard_page as dp  # noqa: E402
from nightlane import report  # noqa: E402
from _fsutil import _w, _wj  # noqa: E402


def iso(t):
    return dt.datetime.fromtimestamp(t).isoformat(timespec='seconds')


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True).stdout.strip()


class ClaimedLane(unittest.TestCase):
    """A lane that finished with U1 proven and U2 ticked against a sha git has never seen (the demo's U3)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.state = os.path.join(self.tmp, 'state'); os.makedirs(self.state)
        self.now = time.time()
        repo = self.repo = os.path.join(self.tmp, 'repo'); os.makedirs(repo)
        git(repo, 'init', '-q'); git(repo, 'config', 'user.email', 't@t'); git(repo, 'config', 'user.name', 't')
        _w(os.path.join(repo, 'a'), 'a\n'); git(repo, 'add', '.'); git(repo, 'commit', '-qm', 'base')
        start = git(repo, 'rev-parse', 'HEAD')
        _w(os.path.join(repo, 'b'), 'b\n'); git(repo, 'add', '.'); git(repo, 'commit', '-qm', 'first change')
        sha1 = git(repo, 'rev-parse', 'HEAD')
        self.goal = os.path.join(repo, 'NIGHTLANE-g.md')
        _w(self.goal, f'- [x] U1 a done: {sha1[:7]}\n- [x] U2 b done: deadbee\n')
        prog = os.path.join(repo, 'NIGHTLANE-g-PROGRESS.md')
        _w(prog, '### x cycle 2 — U2\nResult: done.\n**Next:** nothing left\n')
        _wj(os.path.join(self.state, 'L1.json'),
            {'status': 'finished', 'goal': self.goal, 'progress': prog, 'repo': repo, 'start_sha': start,
             'start_units': 0, 'cycle': 2, 'max_cycles': 6, 'started': iso(self.now - 600),
             'finished_at': iso(self.now - 60), 'finished_reason': 'model reported DONE'})

    def env(self):
        return dict(os.environ, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_CONFIG='/dev/null', HOME=self.tmp)

    def test_proof_is_shared(self):
        st = {'start_units': 0}
        g = {'units': [{'id': 'U1', 'title': 'a', 'done': True, 'sha': 'abc1234'},
                       {'id': 'U2', 'title': 'b', 'done': True, 'sha': 'deadbee'}], 'done': 2}
        pf = report.proof(st, g, [{'sha': 'abc1234ffff'}])
        self.assertEqual((pf['proven'], pf['unproven'], pf['unproven_sha']), (['U1'], ['U2'], {'U2': 'deadbee'}))
        self.assertEqual(report.proof(st, g, None)['unproven'], ['U1', 'U2'])  # no git → nothing is proven

    def test_proof_matches_a_commit_subject_when_there_is_no_sha(self):
        # W18: the report, PR body and dashboard agree with `verify`: exactly one `U<n>` subject proves a sha-less tick
        st = {'start_units': 0}
        g = {'units': [{'id': 'U1', 'title': 'a', 'done': True, 'sha': None},
                       {'id': 'U2', 'title': 'b', 'done': True, 'sha': None},
                       {'id': 'U3', 'title': 'c', 'done': True, 'sha': None}], 'done': 3}
        rows = [{'sha': 'a' * 40, 'subject': 'feat: U1 final check'},
                {'sha': 'b' * 40, 'subject': 'feat: U2 one'}, {'sha': 'c' * 40, 'subject': 'fix: U2 two'},
                {'sha': 'd' * 40, 'subject': 'docs: see U3'}]
        pf = report.proof(st, g, rows)
        self.assertEqual(pf['proven'], ['U1'])  # U2 is ambiguous, U3 is only mentioned
        self.assertEqual(pf['unproven'], ['U2', 'U3'])
        self.assertEqual(pf['matched'], {'U1': 'a' * 40})

    def test_dashboard_lane_is_claimed_not_done_and_needs_you(self):
        m = dd.build(self.state, at=self.now)
        lane = m['lanes'][0]
        self.assertEqual(lane['state'], 'claimed')
        self.assertEqual((lane['proven'], lane['claimed']), (['U1'], ['U2']))
        att = [a for a in m['attention'] if a['kind'] == 'unverified']
        self.assertEqual(len(att), 1)
        self.assertEqual(att[0]['severity'], 2)
        self.assertIn('deadbee is not in git', att[0]['message'])
        self.assertTrue(att[0]['command'].startswith('nightlane verify '))
        self.assertEqual(lane['phase'], 'review')  # finished, but left the owner a tick to check
        self.assertEqual(dp.needs_you(m), 1)
        card = dp.review_card(lane, self.now)
        self.assertIn('aria-valuenow="50"', card)  # 1 of 2 proven, not 100 %
        self.assertIn('1 of 2 units proven by git', card)
        self.assertIn('1 unit is ticked, but git does not prove it', card)
        self.assertIn('nightlane verify ', card)
        self.assertIn('nightlane reject ', card)
        self.assertNotIn('nothing left', card)  # the agent's own "Next" is a claim too

    def test_dashboard_lane_with_everything_proven_stays_done(self):
        _w(self.goal, self.goal_text_proven())
        lane = dd.build(self.state, at=self.now)['lanes'][0]
        self.assertEqual((lane['state'], lane['claimed']), ('finished', []))

    def goal_text_proven(self):
        sha = git(self.repo, 'rev-parse', '--short=7', 'HEAD')
        return f'- [x] U1 a done: {sha}\n'

    def test_report_says_check_first_instead_of_nothing_left(self):
        text = report.render(report.build(self.state, at=self.now), 'en', self.now)
        # the owner is told to check the claimed unit, once: its row names the command (wave6-polish U2)
        self.assertIn('✗ U2 CLAIMED', text)
        self.assertEqual(text.count('nightlane verify '), 1, text)
        self.assertNotIn('Next: nothing left', text)

    def test_status_all_and_status_block(self):
        run = lambda *a, **kw: subprocess.run([sys.executable, '-m', 'nightlane', *a], capture_output=True, text=True,
                                              cwd=os.path.join(HERE, '..'), env=dict(self.env(), **kw))
        out = run('status', '--all').stdout
        self.assertIn('finished  1/2 proven · 1 claimed', out)
        out = run('status', NIGHTLANE_LANE='L1').stdout
        self.assertIn('nightlane ended at cycle', out)  # wave6-polish U4: status speaks like stop/pause
        self.assertIn(' · 1/2 proven · 1 claimed — nightlane report shows what it did', out)
        self.assertIn('check first: nightlane verify ', out)
        self.assertNotIn('nothing left', out)  # all ticked, one unproven: the agent's "next" would mislead
        self.assertIn('"status": "finished"', run('status', '--json', NIGHTLANE_LANE='L1').stdout)

    def test_status_all_hides_old_finished_lanes(self):
        old = os.path.join(self.state, 'OLD.json')
        _wj(old, {'status': 'finished', 'goal': '/x/NIGHTLANE-old.md', 'finished_reason': 'x'})
        os.utime(old, (self.now - 5 * 86400, self.now - 5 * 86400))
        run = lambda *a: subprocess.run([sys.executable, '-m', 'nightlane', *a], capture_output=True, text=True,
                                        cwd=os.path.join(HERE, '..'), env=self.env()).stdout
        self.assertNotIn('NIGHTLANE-old.md', run('status', '--all'))
        self.assertIn('+1 older finished lane: nightlane status --all --old', run('status', '--all'))
        self.assertIn('NIGHTLANE-old.md', run('status', '--all', '--old'))


class Timeline(unittest.TestCase):
    def ev(self, kind, detail, cycle=1, ts=0, lane='S'):
        return {'ts': 1000 + ts, 'lane': lane, 'goal': 'g', 'kind': kind, 'cycle': cycle, 'detail': detail}

    def test_plain_words_and_folded_noise(self):
        ev = [self.ev('finish', 'model reported DONE', 3, 9),
              self.ev('cycle_end', 'DONE head=a697784ffaf5', 3, 8),
              self.ev('resume', 'headless cycle 3', 3, 7),
              self.ev('cycle_end', 'CONTINUE head=a697784ffaf5', 2, 6),
              self.ev('limit', 'cleared (headless wait over)', 2, 5),
              self.ev('limit', 'session until 17:56', 2, 4),
              self.ev('cycle_end', 'CONTINUE head=233a7f5e88b7', 1, 2),
              self.ev('resume', 'headless cycle 1', 1, 1),
              self.ev('start', 'NIGHTLANE-g.md headless until 18:11 repo=/private/tmp/x sha=7fcc6c840f89', 1, 0)]
        html = dp.timeline_html({'generated_ts': 2000, 'timeline': ev})
        for want in ('started, runs until 18:11', 'cycle 1 done · HEAD 233a7f5', 'usage limit, waiting until 17:56',
                     'limit over, going on', 'cycle 2 done · HEAD a697784', 'cycle 3 done · no new commit',
                     'finished: the agent says all units are done'):
            self.assertIn(want, html)
        for gone in ('repo=', 'head=', '/private/tmp', 'headless cycle', 'sha=7fcc'):
            self.assertNotIn(gone, html)
        self.assertNotIn('_moved', str(ev))  # the model's events are not annotated in place

    def test_unknown_event_keeps_its_raw_detail(self):
        html = dp.timeline_html({'generated_ts': 2000, 'timeline': [self.ev('push_blocked', 'git push origin')]})
        self.assertIn('git push origin', html)


if __name__ == '__main__':
    unittest.main()
