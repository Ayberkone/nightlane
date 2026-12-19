"""A fresh review before a lane is done. When every unit is ticked (the plan's "Review: …" unit aside), one
review round runs in a fresh context (headless: a new agent process, optionally --review-agent / --review-model; tab:
/clear + the review prompt). Must-fix findings become `R<n>` units, nits are recorded, at most 2 rounds, then the
open findings are recorded and the lane ends. `--no-review` turns it off."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, shutil, subprocess, sys, tempfile, time, unittest  # noqa: E401
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import core, goalfile, headless, review, rules  # noqa: E402

TODAY = '2026-11-30'


def git(repo, *a):
    return subprocess.run(['git', '-C', repo, *a], capture_output=True, text=True, check=True).stdout.strip()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)


def read(path):
    with open(path) as f:
        return f.read()


def git_init(repo):
    os.makedirs(repo)
    git(repo, 'init', '-q', '-b', 'main')
    git(repo, 'config', 'user.email', 't@example.invalid')
    git(repo, 'config', 'user.name', 'T')
    git(repo, 'config', 'commit.gpgsign', 'false')
    write(os.path.join(repo, 'app.py'), 'x = 1\n')
    write(os.path.join(repo, 'test_app.py'), 'import unittest\n')
    git(repo, 'add', '-A')
    git(repo, 'commit', '-qm', 'start')


MUST = 'FINDING: must-fix | app.py:1 | x is never checked | a wrong x ships unnoticed'
NIT = 'FINDING: nit | app.py:1 | name x is vague | readers guess'


# ---------------------------------------------------------------- the pieces
class Parse(unittest.TestCase):
    def test_findings_in_the_fixed_format(self):
        found, ok = review.parse(f'Read it all.\n{MUST}\n- {NIT}\n**FINDING:** Must-Fix | b.py:3 | c | d\nNIGHTLANE: DONE')
        self.assertTrue(ok)
        self.assertEqual([(f['kind'], f['where'], f['what']) for f in found],
                         [('must-fix', 'app.py:1', 'x is never checked'), ('nit', 'app.py:1', 'name x is vague'),
                          ('must-fix', 'b.py:3', 'c')])
        self.assertEqual(found[0]['why'], 'a wrong x ships unnoticed')

    def test_clean_and_unreadable(self):
        self.assertEqual(review.parse('All good.\nREVIEW: CLEAN\nNIGHTLANE: DONE'), ([], True))
        self.assertEqual(review.parse('looks fine to me\nNIGHTLANE: DONE'), ([], False))
        self.assertEqual(review.parse(''), ([], False))


class GoalEdits(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp(prefix='nl-review-u4-')
        self.addCleanup(shutil.rmtree, d, True)
        p = mock.patch.dict(os.environ)  # restored after the test
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop('NIGHTLANE_LANE_REVIEW', None)  # the sandbox turns the review off for older tests
        self.goal = os.path.join(d, 'G.md')
        write(self.goal, '# g\n\n## Units\n\n- [x] U1 a done: abc1234\n  - verify: `true`\n'
                         '- [ ] U2 Review: self-review the whole diff after:U1\n  - verify: `true`\n\n'
                         '<!-- PROGRESS block format\n- not a unit\n-->\n')

    def test_must_fix_becomes_r_units_after_the_last_unit(self):
        found, _ = review.parse(f'{MUST}\nFINDING: must-fix | - | docs missing | users cannot start\n{NIT}')
        self.assertEqual(review.add_units(self.goal, found, 1, TODAY), ['R1', 'R2', 'R3'])  # the nit is a unit too
        text = read(self.goal)
        self.assertIn('  - verify: `true`\n- [ ] R1 Review finding: x is never checked (app.py:1)\n'
                      '  - AC: fixed, with a test that shows it — a wrong x ships unnoticed (review round 1, '
                      '2026-11-30)\n- [ ] R2 Review finding: docs missing (-)\n', text)
        self.assertIn('- [ ] R3 Review nit: name x is vague (app.py:1)\n'
                      '  - AC: fixed, with a test that shows it — readers guess (review round 1, 2026-11-30)\n', text)
        self.assertTrue(text.index('R3') < text.index('<!-- PROGRESS'))
        g = goalfile.parse_goal(self.goal)
        self.assertEqual([u['id'] for u in g['units'] if u['id']], ['U1', 'U2', 'R1', 'R2', 'R3'])
        self.assertEqual(review.add_units(self.goal, review.parse(MUST)[0], 2, TODAY), ['R4'])  # numbering goes on

    def test_due_waits_for_every_unit_but_the_review_one(self):
        st = {'goal': self.goal, 'repo': '/r'}
        self.assertTrue(review.due(st))
        review.add_units(self.goal, review.parse(MUST)[0], 1, TODAY)
        self.assertFalse(review.due(st))  # R1 is open
        self.assertFalse(review.due({'goal': self.goal, 'repo': '/r', 'no_review': True}))
        with mock.patch.dict(os.environ, {'NIGHTLANE_LANE_REVIEW': 'off'}):
            self.assertFalse(review.due(st))
        write(self.goal, '- [x] U1 a done: abc1234\n')
        self.assertFalse(review.due({'goal': self.goal, 'repo': '/r', 'review': {'rounds': [{}, {}]}}))
        self.assertFalse(review.due({'goal': self.goal, 'repo': '/r', 'review': {'rounds': [{}], 'done': True}}))

    def test_a_clean_review_ticks_the_plans_review_unit(self):
        self.assertEqual(review.tick_review_units(self.goal, 'deadbeef00', 1, TODAY), ['U2'])
        text = read(self.goal)
        self.assertIn('- [x] U2 Review: self-review the whole diff after:U1 done: deadbee\n  - verify: `true`\n'
                      '  - reviewed by nightlane: round 1, clean — 2026-11-30\n', text)
        self.assertIn('- not a unit\n-->', text)

    def test_the_prompt_has_goal_diff_rules_and_the_format(self):
        d = os.path.dirname(self.goal)
        repo = os.path.join(d, 'repo')
        git_init(repo)
        start = git(repo, 'rev-parse', 'HEAD')
        write(os.path.join(repo, 'app.py'), 'x = 42\n')
        git(repo, 'commit', '-qam', 'feat: U1 x')
        st = {'goal': self.goal, 'repo': repo, 'start_sha': start,
              'cycles': [{'rules': [{'unit': 'U1', 'ok': False, 'failed': 'tests', 'action': 'rejected'}]}, {}]}
        p = review.prompt(st)
        self.assertTrue(p.startswith('NIGHTLANE REVIEW round 1/2'))
        self.assertIn('FINDING: must-fix | <file>:<line> | <what is wrong> | <why it matters>', p)
        self.assertIn('REVIEW: CLEAN', p)
        self.assertIn('- [x] U1 a done: abc1234', p)
        self.assertIn('- U1: rejected (tests check failed)', p)
        self.assertIn(f'git diff {start}...HEAD', p)
        self.assertIn('+x = 42', p)


# ---------------------------------------------------------------- end to end: a headless lane with a fake agent
# Work prompts: take the first open U/R unit that is not "Review:", change code + its test, commit, tick with the sha.
# Review prompts (they start with NIGHTLANE REVIEW): answer the next line of FAKE_REVIEWS (JSON list).
FAKE = r'''#!/usr/bin/env python3
import json, os, re, subprocess, sys
goal = os.environ["FAKE_GOAL"]
args = sys.argv[1:]
prompt = next((a for a in args if a.startswith("NIGHTLANE REVIEW")), "") or next(
    (a for a in args if "NIGHTLANE" in a and "NIGHTLANE RULES" not in a), "")
text = open(goal).read()
log = os.environ["FAKE_LOG"]
def out(msg):
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": msg,
                      "session_id": "s", "num_turns": 1, "total_cost_usd": 0,
                      "usage": {"input_tokens": 1, "output_tokens": 1}}))
    sys.exit(0)
model = args[args.index("--model") + 1] if "--model" in args else None
if prompt.startswith("NIGHTLANE REVIEW"):
    n = sum(1 for line in open(log) if '"review": true' in line) if os.path.exists(log) else 0
    with open(log, "a") as f:
        f.write(json.dumps({"review": True, "model": model, "prompt": prompt}) + "\n")
    answers = json.loads(os.environ["FAKE_REVIEWS"])
    out(answers[min(n, len(answers) - 1)] + "\nNIGHTLANE: DONE")
with open(log, "a") as f:
    f.write(json.dumps({"review": False, "model": model, "goal": text}) + "\n")
if "NIGHTLANE SUMMARY" in prompt or "finished (" in prompt:
    out("summary")
units = re.findall(r"^- \[ \] ([UR]\d+)\b(?! Review:)", text, re.M)
if not units:
    out("nothing left\nNIGHTLANE: DONE")
uid = units[0]
k = len(re.findall(r"^- \[x\]", text, re.M))
open("app.py", "w").write(f"x = {k + 2}\n")
open("test_app.py", "w").write("import unittest\n\nclass T(unittest.TestCase):\n" + "".join(
    f"    def test_{i}(self):\n        self.assertTrue(True)\n\n" for i in range(k + 2)))
subprocess.run(["git", "add", "app.py", "test_app.py"], check=True)
subprocess.run(["git", "commit", "-qm", f"feat: {uid} step"], check=True)
sha = subprocess.run(["git", "rev-parse", "--short=7", "HEAD"], capture_output=True, text=True).stdout.strip()
text = re.sub(rf"^- \[ \] ({uid}\b[^\n]*?)\s*$", lambda m: f"- [x] {m.group(1)} done: {sha}", text, count=1,
              flags=re.M)
open(goal, "w").write(text)
open(goal[:-3] + "-PROGRESS.md", "a").write(f"\n### cycle — {uid}\nResult: did {uid}\n**Next:** more\n")
out(f"{uid} done\nNIGHTLANE: CONTINUE")
'''


class Lane(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='nl-review-u4-lane-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(self.state)
        git_init(self.repo)
        self.goal = os.path.join(self.repo, 'NIGHTLANE-r.md')
        write(self.goal, '# goal\n\n## Units\n\n- [ ] U1 first\n- [ ] U2 second\n'
                         '- [ ] U3 Review: self-review the whole diff against the task after:U1,U2\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'goal')
        self.agent = os.path.join(self.tmp, 'fake-agent')
        write(self.agent, FAKE)
        self.alog = os.path.join(self.tmp, 'agent.jsonl')
        env = {'HOME': os.path.join(self.tmp, 'home'), 'NIGHTLANE_STATE_DIR': self.state,
               'NIGHTLANE_DASHBOARD_DIR': os.path.join(self.tmp, 'dash'), 'NIGHTLANE_CONFIG': os.devnull,
               'NIGHTLANE_NO_NOTIFY': '1', 'NIGHTLANE_DRY_SPAWN': '1', 'NIGHTLANE_NO_CAFFEINATE': '1',
               'FAKE_GOAL': self.goal, 'FAKE_LOG': self.alog, 'NIGHTLANE_AGENT_CMD': f'{sys.executable} {self.agent}'}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop('NIGHTLANE_LANE_REVIEW', None)  # the sandbox turns the review off for older tests
        for k in ('CMUX_SURFACE_ID', 'TMUX', 'TMUX_PANE', 'HERDR_PANE_ID', 'HERDR_ENV', 'NIGHTLANE_LANE'):
            os.environ.pop(k, None)
        for pt in (mock.patch.object(core, 'STATE_DIR', self.state), mock.patch.object(headless, 'POLL', 0.2)):
            pt.start()
            self.addCleanup(pt.stop)
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)

    def run_lane(self, reviews, *extra):
        os.environ['FAKE_REVIEWS'] = json.dumps(reviews)
        out = io.StringIO()
        rc = headless.cli([self.goal, '--for', '2h', '--no-baseline', '--max-cycles', '10', *extra], out=out)
        s = headless.lane_id(self.goal)
        self.text = out.getvalue()
        self.assertEqual(rc, 0, self.text)
        self.st = core.load(s)
        self.calls = [json.loads(line) for line in read(self.alog).splitlines()]
        self.events = [json.loads(line) for line in read(os.path.join(self.state, f'{s}.events.jsonl')).splitlines()]
        return self.st

    def kinds(self):
        return ['review' if c['review'] else 'work' for c in self.calls]

    def review_events(self):
        return [e['detail'] for e in self.events if e['kind'] == 'review']

    def test_clean_review_ends_the_lane_done_and_counts_for_the_review_unit(self):
        st = self.run_lane(['Read it all.\nREVIEW: CLEAN'])
        self.assertEqual(st['finished_reason'], 'model reported DONE', self.text)
        self.assertEqual(self.kinds(), ['work', 'work', 'review', 'work'])  # the last one is the summary
        self.assertIn('git diff ', self.calls[2]['prompt'])
        self.assertIn('+x = 3', self.calls[2]['prompt'])  # the whole diff, not the last commit only
        self.assertRegex(read(self.goal), r'(?m)^- \[x\] U3 Review: .* done: [0-9a-f]{7}\n'
                                          r'  - reviewed by nightlane: round 1, clean — \d{4}-\d{2}-\d{2}$')
        self.assertTrue(st['review']['done'])
        self.assertEqual(st['review']['nits'], [])
        self.assertEqual(self.review_events()[-1], 'round 1: clean; U3 done')
        self.assertIn('review round 1: clean', self.text)
        self.assertNotIn('U3', [e['detail'][:2] for e in self.events if e['kind'] == 'rules'])  # not a lane tick

    def test_one_must_fix_adds_r1_which_is_worked_then_a_clean_second_review(self):
        st = self.run_lane([MUST, 'REVIEW: CLEAN'])
        self.assertEqual(st['finished_reason'], 'model reported DONE', self.text)
        self.assertEqual(self.kinds(), ['work', 'work', 'review', 'work', 'review', 'work'])
        self.assertIn('- [ ] R1 Review finding: x is never checked (app.py:1)', self.calls[3]['goal'])
        goal = read(self.goal)
        self.assertRegex(goal, r'(?m)^- \[x\] R1 Review finding: x is never checked \(app.py:1\) done: [0-9a-f]{7}$')
        self.assertIn('NIGHTLANE REVIEW round 2/2', self.calls[4]['prompt'])
        self.assertEqual([d.split(' — ')[0] for d in self.review_events()][1::2],
                         ['round 1: 1 must-fix → R1 added', 'round 2: clean; U3 done'])
        self.assertIn('R1 passed', [e['detail'].split(' — ')[0] for e in self.events if e['kind'] == 'rules'])
        self.assertEqual(st['review']['rounds'][0]['units'], ['R1'])
        self.assertEqual(st['review']['open'], [])

    def test_a_nit_with_review_clean_adds_r1_which_is_worked_before_the_lane_ends(self):
        # 17 Dec: five nits and `REVIEW: CLEAN` ended a lane DONE with all five open; two were real bugs
        st = self.run_lane([f'{NIT}\nREVIEW: CLEAN', 'REVIEW: CLEAN'])
        self.assertEqual(st['finished_reason'], 'model reported DONE', self.text)
        self.assertEqual(self.kinds(), ['work', 'work', 'review', 'work', 'review', 'work'])
        self.assertIn('- [ ] R1 Review nit: name x is vague (app.py:1)', self.calls[3]['goal'])
        self.assertIn('- [ ] U3 Review:', self.calls[3]['goal'])  # not ticked by a round that found something
        goal = read(self.goal)
        self.assertRegex(goal, r'(?m)^- \[x\] R1 Review nit: name x is vague \(app.py:1\) done: [0-9a-f]{7}$')
        self.assertEqual([d.split(' — ')[0] for d in self.review_events()][1::2],
                         ['round 1: 1 nit → R1 added', 'round 2: clean; U3 done'])
        self.assertIn('review round 1: 1 nit → R1 added to the goal', self.text)
        self.assertEqual(st['review']['rounds'][0]['units'], ['R1'])
        self.assertNotRegex(goal, r'(?m)^- \[ \]')

    def test_two_rounds_with_must_fix_end_the_lane_with_the_findings_recorded(self):
        # 11 Dec: a last-round must-fix ended the lane DONE with a known bug in it (s38, done-needs-full-run). Now it
        # becomes a unit like any round's; the lane fixes it before it can end, and there is no third round
        st = self.run_lane([MUST, 'FINDING: must-fix | app.py:1 | still unchecked | same reason'])
        self.assertEqual(st['finished_reason'], 'model reported DONE', self.text)
        self.assertEqual(self.kinds()[:6], ['work', 'work', 'review', 'work', 'review', 'work'])
        self.assertNotIn('review', self.kinds()[5:])  # no third round
        self.assertTrue(st['review']['done'])
        self.assertFalse(st['review'].get('open'))
        self.assertEqual(st['review']['rounds'][1]['units'], ['R2'])
        last = self.review_events()[-1]
        self.assertTrue(last.startswith('round 2 (last): 1 must-fix → R2 — the lane fixes it before it can end'), last)
        goal = read(self.goal)
        self.assertRegex(goal, r'(?m)^- \[x\] R2 Review finding: still unchecked \(app.py:1\) done: [0-9a-f]{7}$')
        self.assertRegex(goal, r'(?m)^- \[x\] U3 Review: .* done: [0-9a-f]{7}\n  - closed by nightlane: ')
        self.assertNotRegex(goal, r'(?m)^- \[ \]')  # a lane that ends DONE has nothing open

    def test_no_review_skips_it(self):
        st = self.run_lane([MUST], '--no-review')
        self.assertEqual(st['finished_reason'], 'model reported DONE', self.text)
        self.assertNotIn('review', self.kinds())
        self.assertNotIn('review', st)
        self.assertEqual(self.review_events(), [])
        # nobody reviews, so nightlane closes the plan's Review unit itself, saying so
        self.assertRegex(read(self.goal), r'(?m)^- \[x\] U3 Review: .* done: [0-9a-f]{7}\n'
                                          r'  - closed by nightlane: no Verify-all in the goal; review off')

    def test_review_model_runs_the_review_on_that_model(self):
        self.run_lane(['REVIEW: CLEAN'], '--review-model', 'opus-x', '--model', 'small-y')
        self.assertEqual([(c['review'], c['model']) for c in self.calls][:3],
                         [(False, 'small-y'), (False, 'small-y'), (True, 'opus-x')])

    def test_an_answer_in_no_format_is_recorded_and_the_lane_ends(self):
        # Asked once more, then the plan's Review unit stays open and is worked as a normal unit; this fake
        # agent never ticks it, so the lane ends — but never as "model reported DONE" with U3 open
        st = self.run_lane(['looks fine'])
        self.assertNotEqual(st['finished_reason'], 'model reported DONE', self.text)
        self.assertTrue(st['review']['unreadable'])
        self.assertEqual(st['review']['fallback'], ['U3'])
        self.assertIn('no FINDING line and no REVIEW: CLEAN', '\n'.join(self.review_events()))


# ---------------------------------------------------------------- tab lanes: /clear + the review prompt
class Tab(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='nl-review-u4-tab-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.state)
        self.repo = os.path.join(self.tmp, 'repo')
        git_init(self.repo)
        self.goal = os.path.join(self.repo, 'G.md')
        self.progress = os.path.join(self.repo, 'G-PROGRESS.md')
        write(self.goal, '# g\n\n- [ ] U1 first\n')
        write(self.progress, '# p\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'goal')
        self.s = 'tab-surface-u4'
        env = {'HOME': os.path.join(self.tmp, 'home'), 'NIGHTLANE_STATE_DIR': self.state, 'NIGHTLANE_CONFIG': os.devnull,
               'NIGHTLANE_NO_NOTIFY': '1', 'NIGHTLANE_DRY_SPAWN': '1', 'CMUX_SURFACE_ID': self.s,
               'NIGHTLANE_CMUX_SIDEBAR': '0'}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop('NIGHTLANE_LANE_REVIEW', None)  # the sandbox turns the review off for older tests
        pt = mock.patch.object(core, 'STATE_DIR', self.state)
        pt.start()
        self.addCleanup(pt.stop)
        st = {'status': 'running', 'goal': self.goal, 'progress': self.progress, 'cycle': 1, 'max_cycles': 10,
              'max_agents': 3, 'agents_this_cycle': 0, 'started': '2026-11-30T20:00:00', 'deadline': '2099-01-01T08:00:00',
              'surface': self.s, 'backend': 'cmux', 'cwd': self.repo, 'repo': self.repo,
              'start_sha': git(self.repo, 'rev-parse', 'HEAD'), 'start_units': 0, 'cycle_started': time.time() - 60}
        core.rules_snapshot(st)
        core.save(st, self.s)

    def stop(self, text, sid):
        st = core.load(self.s)
        st['cycle_started'] = time.time() - 30
        core.save(st, self.s)
        with mock.patch.object(core, 'spawn_next_cycle') as spawn, mock.patch.object(core, 'finish') as fin:
            core.hook_stop({'last_assistant_message': text, 'session_id': sid, 'cwd': self.repo})
        return spawn, fin

    def test_done_starts_a_review_after_clear_and_its_findings_become_r_units(self):
        write(os.path.join(self.repo, 'app.py'), 'x = 9\n')
        write(os.path.join(self.repo, 'test_app.py'), 'import unittest\n# more\n')
        git(self.repo, 'commit', '-qam', 'feat: U1 change')
        write(self.goal, read(self.goal).replace('- [ ] U1 first', f"- [x] U1 first done: {git(self.repo, 'rev-parse', '--short=7', 'HEAD')}"))
        with open(self.progress, 'a') as f:
            f.write('\n### cycle 1 — U1\nResult: x\n**Next:** none\n')
        spawn, fin = self.stop('U1 done\nNIGHTLANE: DONE', 'sess-1')
        fin.assert_not_called()
        spawn.assert_called_once()
        self.assertTrue(spawn.call_args[0][2].startswith('NIGHTLANE REVIEW round 1/2'))
        st = core.load(self.s)
        self.assertEqual((st['cycle'], st['review_pending']), (2, 1))
        spawn, fin = self.stop(f'{MUST}\nNIGHTLANE: DONE', 'sess-2')
        fin.assert_not_called()
        spawn.assert_called_once()
        self.assertEqual(len(spawn.call_args[0]), 2)  # the normal resume prompt: work on R1
        self.assertIn('- [ ] R1 Review finding: x is never checked (app.py:1)', read(self.goal))
        st = core.load(self.s)
        self.assertNotIn('review_pending', st)
        self.assertEqual(st['review']['rounds'][0]['units'], ['R1'])

    def test_no_review_finishes_as_before(self):
        st = core.load(self.s)
        st['no_review'] = True
        core.save(st, self.s)
        write(self.goal, '# g\n\n- [x] U1 first\n')
        with open(self.progress, 'a') as f:
            f.write('\n### cycle 1\nResult: x\n**Next:** none\n')
        with mock.patch.object(rules, 'check_cycle', return_value=[]):
            spawn, fin = self.stop('NIGHTLANE: DONE', 'sess-1')
        fin.assert_called_once()
        spawn.assert_not_called()


if __name__ == '__main__':
    unittest.main()
