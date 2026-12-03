"""wave6-decide U4: one result per lane. The report (and --pr-body) starts each lane with a verdict line — "ready to
merge" / "needs you: <question>" / "partial: N of M units" — then what changed, the units with nightlane's rules
checks (when recorded), the review (when recorded), "Decided for you", how to try it and one line each to land or
throw it away. The lane-end notification starts with the same verdict line. Temp repos and state dirs only."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import core, report  # noqa: E402


STARTED = '2026-11-30T01:00:00'
STARTED_TS = report._epoch(STARTED)  # the lane's start; this run's events come after it
PROGRESS = """# progress

### 2026-11-30 01:10 cycle 1 — U1
Result: greet() added.
Decided: the helper lives in greet.py (why: one module per feature; to undo: move it into app.py)
**Next:** U2
"""


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, '-c', 'user.name=t', '-c', 'user.email=t@t', *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def write(path, text):
    with open(path, 'w') as f:
        f.write(text)
    return path


class Lane(unittest.TestCase):
    """A repo with a start commit and two unit commits; each test writes its own goal file over it."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, 'repo')
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.repo)
        os.makedirs(self.state)
        write(os.path.join(self.repo, 'app.py'), 'x = 1\n')
        git(self.repo, 'init', '-q', '-b', 'work')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'init')
        self.start = git(self.repo, 'rev-parse', 'HEAD')
        write(os.path.join(self.repo, 'greet.py'), 'def greet():\n    return "hi"\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'feat: U1 greet')
        self.u1 = git(self.repo, 'rev-parse', '--short=7', 'HEAD')
        write(os.path.join(self.repo, 'app.py'), 'x = 2\n')
        git(self.repo, 'commit', '-qam', 'feat: U2 bump')
        self.u2 = git(self.repo, 'rev-parse', '--short=7', 'HEAD')
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-greet.md')
        self.progress = write(os.path.join(self.tmp, 'NIGHTLANE-greet-PROGRESS.md'), PROGRESS)
        self.st = {'status': 'finished', 'finished_reason': 'model reported DONE', 'goal': self.goal,
                   'progress': self.progress, 'cycle': 2, 'started': STARTED, 'finished_at': '2026-11-30T02:00:00',
                   'repo': self.repo, 'start_sha': self.start, 'branch': 'work', 'start_units': 0}

    def units(self, u1='x', u2='x', extra=''):
        sha1 = f' done: {self.u1}' if u1 == 'x' else ''
        sha2 = f' done: {self.u2}' if u2 == 'x' else ''
        write(self.goal, f"# Goal: greet\n\nVerify-all: `python3 -m unittest`\n\n## Units\n\n"
                         f"- [{u1}] U1 Add greet().{sha1}\n- [{u2}] U2 Bump x.{sha2}\n{extra}")

    def report(self):
        return report.lane_report('lane-1', self.st, self.state)

    def events(self, *rows):
        with open(os.path.join(self.state, 'lane-1.events.jsonl'), 'w') as f:
            for kind, detail in rows:
                f.write(json.dumps({'ts': STARTED_TS + 3600, 'kind': kind, 'cycle': 1, 'detail': detail}) + '\n')


class Verdicts(Lane):
    def test_ready_to_merge(self):
        self.units()
        r = self.report()
        self.assertEqual(r['outcome'], 'r_ready')
        text = report.render([r], lang='en', width=200)
        lines = text.splitlines()
        head = next(i for i, x in enumerate(lines) if 'NIGHTLANE-greet' in x and '—' in x)
        self.assertEqual(lines[head + 1], '  ➜ ready to merge')  # the verdict comes first
        self.assertIn('  files: app.py, greet.py', lines)
        self.assertIn('  How to try it:', lines)
        self.assertIn(f'    cd {self.repo}', lines)
        self.assertIn('    python3 -m unittest', lines)
        self.assertIn('  Land it: nightlane land ' + report._goal_arg(r), lines)
        self.assertIn(f'  Throw it away: git -C {self.repo} reset --hard {self.start[:7]}', lines)
        self.assertNotIn('Redo one unit', text)
        self.assertIn('the helper lives in greet.py — to undo: move it into app.py', text)

    def test_needs_you_question(self):
        self.units(u2=' ', extra='  - BLOCKED(owner): which name should the greeting use? — since 2026-11-30\n')
        self.st['finished_reason'] = 'needs you: U2: which name should the greeting use?'
        r = self.report()
        self.assertEqual(r['outcome'], 'r_needs_q')
        self.assertEqual(report.outcome_text(r, 'en'), 'needs you: U2: which name should the greeting use?')
        text = report.render([r], lang='en', width=200)
        self.assertIn('  ➜ needs you: U2: which name should the greeting use?', text)
        self.assertIn("Redo one unit: nightlane reject", text)

    def test_partial(self):
        self.units(u2=' ')
        self.st['finished_reason'] = 'no progress in 3 cycles'
        r = self.report()
        self.assertEqual(report.outcome_text(r, 'en'), 'partial: 1 of 2 units')
        self.assertIn('  ➜ partial: 1 of 2 units', report.render([r], lang='en', width=200))
        self.assertEqual(report.outcome_text(r, 'tr'), 'kısmen: 2 birimin 1 tanesi')

    def test_claimed_unit_needs_you(self):
        self.units()
        with open(self.goal) as f:
            write(self.goal, f.read().replace(self.u2, 'deadbee'))
        r = self.report()
        self.assertEqual(report.outcome_text(r, 'en'), 'needs you: check U2, git does not show its commit')

    def test_running_lane_has_no_land_line(self):
        self.units(u2=' ')
        self.st.update(status='running', finished_reason=None, max_cycles=10)
        r = self.report()
        text = report.render([r], lang='en', width=200)
        self.assertIn('  ➜ still running', text)
        self.assertNotIn('Land it', text)
        self.assertNotIn('How to try it', text)

    def test_worktree_lane_lands_by_branch_and_throws_the_worktree(self):
        self.units()
        self.st.update(worktree=self.repo, branch='nightlane/greet')
        r = self.report()
        self.assertEqual(r['land'], 'nightlane land greet')
        self.assertEqual(r['throw'], f'git worktree remove --force {self.repo} && git branch -D nightlane/greet')


class RulesAndReview(Lane):
    def test_rules_events_under_their_unit_and_review_line(self):
        self.units()
        self.events(('rules', 'U1: commit ok · verify ok · tests ok'), ('rules', 'U2: lint skipped (none configured)'),
                    ('rules', 'baseline: no finished baseline'), ('review', 'clean: no must-fix findings'),
                    ('cycle', 'U1'))
        r = self.report()
        u = {x['id']: x for x in r['claimed']['units']}
        self.assertEqual(u['U1']['rules'], ['U1: commit ok · verify ok · tests ok'])
        self.assertEqual(r['rules_other'], ['baseline: no finished baseline'])
        text = report.render([r], lang='en', width=200)
        lines = text.splitlines()
        row = next(i for i, x in enumerate(lines) if x.startswith('  ✓ U1 VERIFIED'))
        self.assertEqual(lines[row + 1], '      rules: U1: commit ok · verify ok · tests ok')
        self.assertIn('  Review: clean: no must-fix findings', lines)
        body = report.render_pr_body([r], at=STARTED_TS)
        self.assertIn('**Rules checks (by nightlane):**', body)
        self.assertIn('- U1: U1: commit ok · verify ok · tests ok', body)
        self.assertIn('**Review:** clean: no must-fix findings', body)

    def test_no_events_no_rules_or_review_lines(self):
        self.units()
        text = report.render([self.report()], lang='en', width=200)
        self.assertNotIn('rules:', text)
        self.assertNotIn('Review:', text)

    def test_older_runs_events_are_left_out(self):
        self.units()
        with open(os.path.join(self.state, 'lane-1.events.jsonl'), 'w') as f:
            f.write(json.dumps({'ts': STARTED_TS - 86400, 'kind': 'review', 'detail': 'old'}) + '\n')
        self.assertIsNone(self.report()['review'])


class PrBody(Lane):
    def test_same_content_in_the_pr_body(self):
        self.units()
        body = report.render_pr_body([self.report()], at=STARTED_TS)
        self.assertIn('**Result: ready to merge**', body)
        self.assertLess(body.index('**Result: ready to merge**'), body.index('| | Unit |'))
        self.assertIn('Files: `app.py`, `greet.py`', body)
        self.assertIn('### Decided for you', body)
        self.assertIn('- the helper lives in greet.py — to undo: move it into app.py', body)
        self.assertIn(f'```sh\ncd {self.repo}\npython3 -m unittest\n```', body)
        self.assertIn('- Land it: `nightlane land ', body)
        self.assertIn(f'- Throw it away: `git -C {self.repo} reset --hard {self.start[:7]}`', body)

    def test_partial_pr_body(self):
        self.units(u2=' ')
        self.st['finished_reason'] = 'no progress in 3 cycles'
        body = report.render_pr_body([self.report()], at=STARTED_TS)
        self.assertIn('**Result: partial: 1 of 2 units**', body)
        self.assertIn('- Redo one unit: `nightlane reject ', body)


class Notification(Lane):
    def test_end_line(self):
        self.units()
        self.assertEqual(report.end_line('lane-1', self.st, 'en', self.state), '✅ NIGHTLANE-greet.md: ready to merge')
        self.units(u2=' ')
        self.assertEqual(report.end_line('lane-1', self.st, 'en', self.state), '◐ NIGHTLANE-greet.md: partial: 1 of 2 units')

    def test_finish_sends_one_notice_that_starts_with_the_verdict(self):
        self.units()
        sent = []
        st = dict(self.st, status='running')
        with mock.patch('nightlane.core.STATE_DIR', self.state), mock.patch('nightlane.core.save'), \
                mock.patch('nightlane.core.release_awake'), mock.patch('nightlane.handoff.write', return_value=None), \
                mock.patch('nightlane.core.notify', side_effect=lambda text, *a, **k: sent.append((text, k))), \
                mock.patch('nightlane.i18n.lang', return_value='en'), mock.patch('nightlane.report.default_lang',
                                                                                 return_value='en'):
            core.finish(st, 'lane-1', 'model reported DONE')
        self.assertEqual(len(sent), 1)
        text, kw = sent[0]
        self.assertEqual(text.split('\n')[0], '✅ NIGHTLANE-greet.md: ready to merge')
        self.assertIn('nightlane finished — model reported DONE', text)
        self.assertEqual(kw['head'], '✅ NIGHTLANE-greet.md: ready to merge')

    def test_finish_still_notifies_when_the_report_breaks(self):
        self.units()
        sent = []
        with mock.patch('nightlane.core.STATE_DIR', self.state), mock.patch('nightlane.core.save'), \
                mock.patch('nightlane.core.release_awake'), mock.patch('nightlane.handoff.write', return_value=None), \
                mock.patch('nightlane.report.lane_report', side_effect=RuntimeError('boom')), \
                mock.patch('nightlane.core.notify', side_effect=lambda text, *a, **k: sent.append(text)):
            core.finish(dict(self.st, status='running'), 'lane-1', 'model reported DONE')
        self.assertEqual(len(sent), 1)
        self.assertTrue(sent[0].startswith('🤖'))


if __name__ == '__main__':
    unittest.main()
