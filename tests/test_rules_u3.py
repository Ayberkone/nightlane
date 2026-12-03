"""W52 U3: a broken rule unticks the unit. nightlane's own tick checks put a failed unit back to `- [ ]` with a
`REJECTED(nightlane): <rule>: <detail> — <date>` note (goalfile parses it; not an owner question); the second rejection
of the same unit adds `BLOCKED(nightlane): rejected twice, see above` and the lane moves on. One `rules` event per
tick. Wired into headless lanes (the runner) and tab lanes (the Stop hook, or its detached `rules-end`)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, shutil, subprocess, sys, tempfile, time, unittest  # noqa: E401
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import core, goalfile, headless, rules  # noqa: E402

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


def failed_row(unit, rule='kept-tests', detail='commit abc1234 removes 1 test: test_two'):
    return {'unit': unit, 'ok': False, 'checks': [(True, 'commit', 'ok'), (False, rule, detail)]}


# ---------------------------------------------------------------- goalfile: the notes are parsed
class Parse(unittest.TestCase):
    def test_rejected_note_is_parsed_and_is_not_an_owner_question(self):
        g = goalfile.parse_goal_text('- [ ] U1 a\n  - REJECTED(nightlane): tests: no test — 2026-11-30\n- [ ] U2 b\n')
        u1 = g['units'][0]
        self.assertEqual(u1['rules_rejected'], ['tests: no test — 2026-11-30'])
        self.assertIsNone(u1['blocked'])
        self.assertTrue(u1['ready'])  # one rejection: the lane retries it
        self.assertEqual(g['owner_questions'], [])

    def test_blocked_by_nightlane_is_stuck_but_not_an_owner_question(self):
        g = goalfile.parse_goal_text('- [ ] U1 a\n  - REJECTED(nightlane): x — d\n  - REJECTED(nightlane): y — d\n'
                                     '  - BLOCKED(nightlane): rejected twice, see above\n- [ ] U2 b\n')
        u1 = g['units'][0]
        self.assertEqual(u1['blocked'], {'kind': 'nightlane', 'reason': 'rejected twice, see above'})
        self.assertTrue(u1['stuck'])
        self.assertEqual(g['ready'], ['U2'])  # the lane goes on with the next unit
        self.assertEqual(goalfile.next_unit(g)['id'], 'U2')
        self.assertEqual(g['owner_questions'], [])
        self.assertEqual(g['rules_blocked'], [{'id': 'U1', 'reason': 'rejected twice, see above',
                                               'rejections': ['x — d', 'y — d']}])

    def test_notes_quoted_in_code_or_mid_line_do_not_count(self):
        g = goalfile.parse_goal_text('- [ ] U1 a\n  it writes `BLOCKED(nightlane): rejected twice` and\n'
                                     '  `- REJECTED(nightlane): <rule>` under it\n')
        self.assertEqual(g['units'][0]['rules_rejected'], [])
        self.assertIsNone(g['units'][0]['blocked'])

    def test_a_dependent_of_a_blocked_unit_is_stuck_too(self):
        g = goalfile.parse_goal_text('- [ ] U1 a\n  - BLOCKED(nightlane): rejected twice, see above\n'
                                     '- [ ] U2 b after:U1\n- [ ] U3 c\n')
        self.assertEqual(g['ready'], ['U3'])


# ---------------------------------------------------------------- rules.apply: the goal file is edited
class Apply(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='nl-rules-u3-')
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.goal = os.path.join(self.dir, 'G.md')

    def test_first_rejection_unticks_drops_the_sha_and_says_why(self):
        write(self.goal, '# g\n\n- [x] U1 First. done: abc1234\n  - verify: `true`\n- [x] U2 Second. done: def5678\n\n'
                         '## Notes\n')
        acts = rules.apply(self.goal, [failed_row('U1'), {'unit': 'U2', 'ok': True, 'checks': []}], TODAY)
        self.assertEqual(acts, [{'unit': 'U1', 'action': 'rejected', 'rule': 'kept-tests',
                                 'detail': 'commit abc1234 removes 1 test: test_two'}])
        self.assertEqual(read(self.goal), '# g\n\n- [ ] U1 First.\n  - verify: `true`\n'
                         '  - REJECTED(nightlane): kept-tests: commit abc1234 removes 1 test: test_two (at abc1234) '
                         '— 2026-11-30\n- [x] U2 Second. done: def5678\n\n## Notes\n')
        u1 = goalfile.parse_goal(self.goal)['units'][0]
        self.assertFalse(u1['done'])
        self.assertIsNone(u1['sha'])  # the note's sha is not read as the unit's own `done:`
        self.assertEqual(len(u1['rules_rejected']), 1)

    def test_second_rejection_blocks_the_unit(self):
        write(self.goal, '- [x] U1 First. done: abc1234\n  - REJECTED(nightlane): tests: no test (at 1111111) — d\n'
                         '- [ ] U2 Next.\n')
        acts = rules.apply(self.goal, [failed_row('U1', 'tests', 'no test')], TODAY)
        self.assertEqual(acts[0]['action'], 'blocked')
        text = read(self.goal)
        self.assertEqual(text.count('REJECTED(nightlane)'), 2)
        self.assertIn('  - BLOCKED(nightlane): rejected twice, see above\n- [ ] U2 Next.', text)
        g = goalfile.parse_goal(self.goal)
        self.assertEqual(g['units'][0]['blocked']['kind'], 'nightlane')
        self.assertEqual(g['ready'], ['U2'])

    def test_a_blocked_unit_ticked_again_is_unticked_without_a_second_block(self):
        write(self.goal, '- [x] U1 First. done: abc1234\n  - REJECTED(nightlane): a — d\n  - REJECTED(nightlane): b — d\n'
                         '  - BLOCKED(nightlane): rejected twice, see above\n')
        acts = rules.apply(self.goal, [failed_row('U1')], TODAY)
        self.assertEqual(acts[0]['action'], 'blocked')
        text = read(self.goal)
        self.assertEqual(text.count('BLOCKED(nightlane)'), 1)
        self.assertTrue(text.startswith('- [ ] U1 First.\n'))

    def test_nothing_failed_leaves_the_file_alone(self):
        write(self.goal, '- [x] U1 First. done: abc1234\n')
        before = os.path.getmtime(self.goal)
        self.assertEqual(rules.apply(self.goal, [{'unit': 'U1', 'ok': True, 'checks': []}], TODAY), [])
        self.assertEqual(rules.apply(os.path.join(self.dir, 'missing.md'), [failed_row('U1')], TODAY), [])
        self.assertEqual(os.path.getmtime(self.goal), before)

    def test_event_text_is_one_plain_line(self):
        line = rules.event_text(failed_row('U2'), {'action': 'rejected'})
        self.assertEqual(line, 'U2 rejected — kept-tests: commit abc1234 removes 1 test: test_two | commit ok, '
                               'kept-tests failed')
        self.assertEqual(rules.event_text({'unit': 'U1', 'ok': True, 'checks': [(True, 'commit', 'x')]}),
                         'U1 passed — commit ok')


# ---------------------------------------------------------------- end to end: a headless lane with a fake agent
# Per cycle: logs the goal it saw, takes the first open unit not BLOCKED(nightlane), does that unit's step, ticks it
# with the real sha. U1 good; U2 first deletes a test, then (after the rejection) changes code with no test; U3 good.
FAKE = r'''#!/usr/bin/env python3
import json, os, re, subprocess, sys
goal = os.environ["FAKE_GOAL"]
text = open(goal).read()
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps({"goal": text}) + "\n")
def out(msg):
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": msg,
                      "session_id": "s", "num_turns": 1, "total_cost_usd": 0,
                      "usage": {"input_tokens": 1, "output_tokens": 1}}))
    sys.exit(0)
units = [u for u, body in re.findall(r"^- \[ \] (U\d+)\b[^\n]*((?:\n[ \t]+[^\n]*)*)", text, re.M)
         if "BLOCKED(nightlane)" not in body]
if not units:
    out("nothing left\nNIGHTLANE: DONE")
uid = units[0]
tries = len(re.findall(r"^\s+- REJECTED\(nightlane\)", text.split("- [ ] " + uid, 1)[1].split("\n- [")[0], re.M))
def put(rel, body):
    open(rel, "w").write(body)
def test_file(*names):
    return "import unittest\n\nclass T(unittest.TestCase):\n" + "".join(
        f"    def {n}(self):\n        self.assertTrue(True)\n\n" for n in names)
if uid == "U1":
    put("app.py", "x = 2\n"); put("test_app.py", test_file("test_one", "test_two", "test_three"))
elif uid == "U2" and tries == 0:
    put("app.py", "x = 3\n"); put("test_app.py", test_file("test_one", "test_three"))  # drops test_two
elif uid == "U2":
    put("app.py", "x = 4\n")  # code, no test, no `no-test:`
else:
    put("app.py", "x = 5\n"); put("test_app.py", test_file("test_one", "test_three", "test_four"))
subprocess.run(["git", "add", "app.py", "test_app.py"], check=True)
subprocess.run(["git", "commit", "-qm", f"feat: {uid} step"], check=True)
sha = subprocess.run(["git", "rev-parse", "--short=7", "HEAD"], capture_output=True, text=True).stdout.strip()
text = open(goal).read()
text = re.sub(rf"^- \[ \] ({uid}\b[^\n]*?)\s*$", lambda m: f"- [x] {m.group(1)} done: {sha}", text, count=1,
              flags=re.M)
open(goal, "w").write(text)
open(goal[:-3] + "-PROGRESS.md", "a").write(f"\n### cycle — {uid}\nResult: did {uid}\n**Next:** more\n")
out(f"{uid} done\nNIGHTLANE: " + ("DONE" if uid == "U3" else "CONTINUE"))
'''


class Lane(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='nl-rules-u3-lane-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(self.state)
        git_init(self.repo)
        self.goal = os.path.join(self.repo, 'NIGHTLANE-r.md')
        write(self.goal, '# goal\n\n## Units\n\n- [ ] U1 first\n- [ ] U2 second\n- [ ] U3 third\n')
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
        for k in ('CMUX_SURFACE_ID', 'TMUX', 'TMUX_PANE', 'HERDR_PANE_ID', 'HERDR_ENV', 'NIGHTLANE_LANE'):
            os.environ.pop(k, None)
        for pt in (mock.patch.object(core, 'STATE_DIR', self.state), mock.patch.object(headless, 'POLL', 0.2)):
            pt.start()
            self.addCleanup(pt.stop)
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)

    def test_deleted_test_is_rejected_then_blocked_and_the_lane_goes_on(self):
        out = io.StringIO()
        rc = headless.cli([self.goal, '--for', '2h', '--no-baseline', '--max-cycles', '8'], out=out)
        text = out.getvalue()
        s = headless.lane_id(self.goal)
        st = core.load(s)
        self.assertEqual(rc, 0, text)
        # with only the blocked unit left, the lane ends at once and names it (wave6-decide's waiting end)
        self.assertTrue(st['finished_reason'].startswith("needs you: U2: blocked by nightlane's checks, rejected "
                                                         'twice: tests: '), st['finished_reason'])
        seen = [json.loads(line)['goal'] for line in read(self.alog).splitlines()]
        self.assertEqual(len(seen), 5, text)  # U1, U2 (rejected), U2 again (blocked), U3, then the lane's summary
        # the next cycle's goal file shows why U2 was unticked
        self.assertRegex(seen[2], r'(?m)^- \[ \] U2 second\n  - REJECTED\(nightlane\): kept-tests: commit [0-9a-f]{7} '
                                  r'removes 1 test: test_two \(at [0-9a-f]{7}\) — \d{4}-\d{2}-\d{2}$')
        goal = read(self.goal)
        self.assertRegex(goal, r'(?m)^- \[x\] U1 first done: [0-9a-f]{7}$')
        self.assertRegex(goal, r'(?m)^- \[x\] U3 third done: [0-9a-f]{7}$')
        self.assertRegex(goal, r'(?m)^  - REJECTED\(nightlane\): tests: commit [0-9a-f]{7} changes code \(app.py\)')
        self.assertIn('  - BLOCKED(nightlane): rejected twice, see above\n- [x] U3', goal)
        g = goalfile.parse_goal(self.goal)
        self.assertEqual([b['id'] for b in g['rules_blocked']], ['U2'])
        self.assertEqual(g['owner_questions'], [])
        self.assertIn('U2 rejected by nightlane — kept-tests:', text)
        self.assertIn('U2 blocked by nightlane — tests:', text)
        events = [json.loads(line) for line in read(os.path.join(self.state, f'{s}.events.jsonl')).splitlines()]
        ru = [e['detail'] for e in events if e['kind'] == 'rules']
        self.assertEqual([d.split(' — ')[0] for d in ru], ['U1 passed', 'U2 rejected', 'U2 blocked', 'U3 passed'])
        self.assertEqual([c.get('rules') and c['rules'][0]['action'] for c in st['cycles']],
                         [None, 'rejected', 'blocked', None])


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


# ---------------------------------------------------------------- tab lanes: the Stop hook
class Tab(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='nl-rules-u3-tab-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.state)
        self.repo = os.path.join(self.tmp, 'repo')
        git_init(self.repo)
        self.goal = os.path.join(self.repo, 'G.md')
        self.progress = os.path.join(self.repo, 'G-PROGRESS.md')
        write(self.goal, '# g\n\n- [ ] U1 first\n- [ ] U2 second\n')
        write(self.progress, '# p\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'goal')
        self.s = 'tab-surface-1'
        env = {'HOME': os.path.join(self.tmp, 'home'), 'NIGHTLANE_STATE_DIR': self.state, 'NIGHTLANE_CONFIG': os.devnull,
               'NIGHTLANE_NO_NOTIFY': '1', 'NIGHTLANE_DRY_SPAWN': '1', 'CMUX_SURFACE_ID': self.s,
               'NIGHTLANE_CMUX_SIDEBAR': '0'}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        pt = mock.patch.object(core, 'STATE_DIR', self.state)
        pt.start()
        self.addCleanup(pt.stop)
        start = git(self.repo, 'rev-parse', 'HEAD')
        st = {'status': 'running', 'goal': self.goal, 'progress': self.progress, 'cycle': 1, 'max_cycles': 10,
              'max_agents': 3, 'agents_this_cycle': 0, 'started': '2026-11-30T20:00:00', 'deadline': '2099-01-01T08:00:00',
              'surface': self.s, 'backend': 'cmux', 'cwd': self.repo, 'repo': self.repo, 'start_sha': start,
              'start_units': 0, 'cycle_started': time.time() - 60}
        core.rules_snapshot(st)
        core.save(st, self.s)

    def bad_tick(self):
        """U1: code with no test, ticked with its real sha."""
        write(os.path.join(self.repo, 'app.py'), 'x = 9\n')
        git(self.repo, 'commit', '-qam', 'feat: U1 change')
        sha = git(self.repo, 'rev-parse', '--short=7', 'HEAD')
        write(self.goal, read(self.goal).replace('- [ ] U1 first', f'- [x] U1 first done: {sha}'))
        with open(self.progress, 'a') as f:
            f.write('\n### cycle 1 — U1\nResult: x\n**Next:** U2\n')

    def stop(self, marker='DONE'):
        with mock.patch.object(core, 'spawn_next_cycle') as spawn, mock.patch.object(core, 'finish') as fin:
            core.hook_stop({'last_assistant_message': f'ok\nNIGHTLANE: {marker}', 'session_id': 'sess-1',
                            'cwd': self.repo})
        return spawn, fin

    def test_the_stop_hook_unticks_and_a_done_becomes_another_cycle(self):
        self.bad_tick()
        spawn, fin = self.stop('DONE')
        self.assertIn('- [ ] U1 first\n  - REJECTED(nightlane): tests: commit', read(self.goal))
        fin.assert_not_called()  # U1 is open again: DONE is not done
        spawn.assert_called_once()
        st = core.load(self.s)
        self.assertEqual(st['cycle'], 2)
        self.assertEqual(st['ticked_before'], [])
        ev = [json.loads(line) for line in read(os.path.join(self.state, f'{self.s}.events.jsonl')).splitlines()]
        self.assertEqual([e['detail'][:11] for e in ev if e['kind'] == 'rules'], ['U1 rejected'])

    def test_no_new_tick_runs_no_checks(self):
        with open(self.progress, 'a') as f:
            f.write('\n### cycle 1\nResult: x\n**Next:** U1\n')
        with mock.patch.object(rules, 'check_cycle') as cc:
            spawn, fin = self.stop('CONTINUE')
        cc.assert_not_called()
        spawn.assert_called_once()

    def test_outside_tests_the_hook_hands_the_checks_to_a_detached_rules_end(self):
        self.bad_tick()
        real, spawned = subprocess.Popen, []

        def popen(argv, *a, **kw):  # only the detached rules-end is held back; git still runs
            if 'rules-end' in argv:
                spawned.append(argv)
                return mock.Mock()
            return real(argv, *a, **kw)
        with mock.patch.dict(os.environ, {'NIGHTLANE_DRY_SPAWN': ''}), \
                mock.patch.object(core.subprocess, 'Popen', side_effect=popen):
            spawn, fin = self.stop('CONTINUE')
        self.assertEqual(len(spawned), 1)
        self.assertEqual(spawned[0][-2:], ['rules-end', self.s])
        spawn.assert_not_called()
        self.assertIn('- [x] U1', read(self.goal))  # not yet checked
        st = core.load(self.s)
        self.assertEqual(st['rules_end']['marker'], 'CONTINUE')
        # the detached process: checks, unticks, then the normal cycle end; a second run finds nothing to do
        with mock.patch.object(core, 'spawn_next_cycle') as spawn2:
            self.assertEqual(core.cli(['rules-end', self.s]), 0)
            self.assertEqual(core.cli(['rules-end', self.s]), 0)
        spawn2.assert_called_once()
        self.assertIn('- [ ] U1 first\n  - REJECTED(nightlane)', read(self.goal))
        st = core.load(self.s)
        self.assertNotIn('rules_end', st)
        self.assertEqual(st['cycle'], 2)

    def test_rules_end_leaves_a_stopped_lane_alone(self):
        self.bad_tick()
        st = core.load(self.s)
        st['rules_end'] = {'marker': 'CONTINUE', 'streak': 0, 'cycle': 1}
        st['status'] = 'finished'
        core.save(st, self.s)
        with mock.patch.object(core, 'spawn_next_cycle') as spawn:
            core.cli(['rules-end', self.s])
        spawn.assert_not_called()
        self.assertIn('- [x] U1', read(self.goal))


class Marker(unittest.TestCase):
    def test_done_stays_done_when_nothing_is_left_to_work_on(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        goal = os.path.join(d, 'G.md')
        write(goal, '- [x] U1 a done: abc1234\n- [ ] U2 b\n  - BLOCKED(nightlane): rejected twice, see above\n')
        st = {'goal': goal}
        self.assertEqual(core.rules_marker(st, 'DONE', [{'unit': 'U2', 'action': 'blocked'}]), 'DONE')
        self.assertEqual(core.rules_marker(st, 'DONE', []), 'DONE')
        write(goal, '- [ ] U1 a\n  - REJECTED(nightlane): x — d\n')
        self.assertEqual(core.rules_marker(st, 'DONE', [{'unit': 'U1', 'action': 'rejected'}]), 'CONTINUE')
        self.assertEqual(core.rules_marker(st, None, [{'unit': 'U1', 'action': 'rejected'}]), None)


if __name__ == '__main__':
    unittest.main()
