"""A picked-only pass is never the final word. A DONE lane whose last full Verify-all is older than its last
commit runs the whole suite at that commit before it finishes; a new failure there unticks the last ticked unit and
the lane goes on. The running row says which run is under way: `checking cycle N (picked tests)` /
`final check: the whole test suite at <sha>`."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401
import io
import json
import os
import unittest
from unittest import mock

import test_gate_picked_tests as u2  # noqa: E402  (the module, so its test cases don't run here too)
from nightlane import core, headless, rules  # noqa: E402

TODAY = '2026-12-02'
BREAK_A = {'pkg/a.py': 'def one():\n    return 0\n'}


class Base(u2.Base):
    def setUp(self):
        super().setUp()
        self.state = os.path.dirname(self.log)
        os.makedirs(self.state, exist_ok=True)

    def picked_tick(self):
        """U1 ticked on a change the gate checks with picked tests only (U2 still open)."""
        sha = self.tick({'pkg/b.py': 'def two():\n    return 1 + 1\n'})
        self.assertIn('picked 1 module', self.verify_all()[2])
        return sha

    def commit(self, files, msg='fix: later'):
        for rel, text in files.items():
            u2.write(os.path.join(self.repo, rel), text)
        u2.git(self.repo, 'add', '-A')
        u2.git(self.repo, 'commit', '-q', '-m', msg)
        return u2.git(self.repo, 'rev-parse', 'HEAD')

    def st(self):
        return {'goal': self.goal, 'repo': self.repo, 'cwd': self.repo, 'baseline': dict(u2.CLEAN)}


class Label(Base):
    def test_kinds(self):
        self.assertEqual(rules.next_check_kind(self.goal, self.log, u2.CLEAN), 'picked')
        self.assertEqual(rules.next_check_kind(self.goal, None, u2.CLEAN), 'full')  # no gate log: plain full run
        u2.write(self.record, json.dumps({'since_full': 4}))
        self.assertEqual(rules.next_check_kind(self.goal, self.log, u2.CLEAN), 'full')  # the 5th check
        u2.write(self.record, json.dumps({'since_full': 0}))
        u2.write(self.goal, u2.goal_text('abc', more=False))
        self.assertEqual(rules.next_check_kind(self.goal, self.log, u2.CLEAN), 'full')  # no open unit left

    def test_checks_full_config(self):
        u2.write(os.environ['NIGHTLANE_CONFIG'], '[lane]\nchecks = "full"\n')
        self.assertEqual(rules.next_check_kind(self.goal, self.log, u2.CLEAN), 'full')

    def test_words(self):
        self.assertEqual((rules.doing_label('picked'), rules.doing_label('full')), ('picked tests', 'all tests'))


class NeedsFinal(Base):
    def test_no_record_needs_nothing(self):
        self.assertIsNone(rules.needs_final(self.repo, self.log))

    def test_a_picked_pass_needs_the_full_run(self):
        sha = self.picked_tick()
        self.assertEqual(rules.needs_final(self.repo, self.log), sha)

    def test_a_full_pass_at_the_last_commit_is_enough(self):
        sha = self.tick({'pkg/b.py': 'def two():\n    return 1 + 1\n'}, more=False)
        self.assertIn('Verify-all (full)', self.verify_all()[2])
        self.assertIsNone(rules.needs_final(self.repo, self.log, sha))

    def test_a_commit_after_the_full_pass_needs_it_again(self):
        self.tick({'pkg/b.py': 'def two():\n    return 1 + 1\n'}, more=False)
        self.verify_all()
        later = self.commit({'pkg/lonely.py': 'X = 3\n'})
        self.assertEqual(rules.needs_final(self.repo, self.log), later)

    def test_a_nested_repo_record_needs_nothing_here(self):
        u2.write(self.record, json.dumps({'last_ok': 'f' * 40, 'since_full': 0}))
        self.assertIsNone(rules.needs_final(self.repo, self.log))


class FinalCheck(Base):
    def test_passes_runs_the_whole_suite_and_records_it(self):
        sha = self.picked_tick()
        ok, rule, detail = rules.final_check(self.goal, self.repo, u2.CLEAN, self.log)
        self.assertTrue(ok, detail)
        self.assertEqual((rule, detail), ('verify-all', f'Verify-all (full, final) passes at {sha[:7]}'))
        self.assertNotIn(' -k ', self.ran())
        rec = json.loads(u2.read(self.record))
        self.assertEqual((rec['last_full'], rec['since_full'], rec['last_kind']), (sha, 0, 'full'))
        self.assertIsNone(rules.final_check(self.goal, self.repo, u2.CLEAN, self.log))  # nothing left to prove

    def test_no_finished_baseline_no_final_run(self):
        self.picked_tick()
        self.assertIsNone(rules.final_check(self.goal, self.repo, {'status': 'running'}, self.log))
        self.assertIsNone(rules.final_check(self.goal, self.repo, None, self.log))

    def test_a_failure_the_pick_missed_unticks_the_last_unit(self):
        self.picked_tick()
        later = self.commit(BREAK_A)  # never ticked, never checked: only the final run sees it
        check, actions = rules.final_gate(self.st(), 'lane', self.state, today=TODAY)
        self.assertFalse(check[0])
        self.assertTrue(check[2].startswith(f'Verify-all (full, final at {later[:7]}) has a new failure: test_a.T.test_it'), check)
        self.assertEqual([(a['unit'], a['action']) for a in actions], [('U1', 'rejected')])
        text = u2.read(self.goal)
        self.assertIn('- [ ] U1 Work.', text)
        self.assertIn('REJECTED(nightlane): verify-all: Verify-all (full, final at', text)
        self.assertNotIn('last_full', json.loads(u2.read(self.record)))

    def test_nothing_to_do_without_a_record(self):
        self.assertEqual(rules.final_gate(self.st(), 'lane', self.state, today=TODAY), (None, []))


class Runner(Base):
    def runner(self):
        p = mock.patch.object(core, 'STATE_DIR', self.state)
        p.start()
        self.addCleanup(p.stop)
        st = dict(self.st(), status='running', cycle=3)
        core.save(st, 'lane')
        return headless.Runner('lane', out=io.StringIO()), st

    def test_done_after_a_picked_pass_runs_all_tests_first(self):
        self.picked_tick()
        r, st = self.runner()
        seen = {}
        real = rules.final_gate

        def spy(*a, **k):
            seen['doing'] = (core.load('lane') or {}).get('doing')
            return real(*a, **k)
        with mock.patch.object(rules, 'final_gate', spy):
            self.assertEqual(r.final_check(st), 'DONE')
        self.assertTrue(seen['doing']['what'].startswith('final check: the whole test suite at '), seen)
        self.assertIn('DONE — the whole Verify-all at', r.out.getvalue())
        self.assertEqual(json.loads(u2.read(self.record))['last_reason'], 'final run at DONE')
        self.assertIsNone(rules.needs_final(self.repo, self.log))

    def test_a_new_failure_turns_done_into_continue(self):
        self.picked_tick()
        self.commit(BREAK_A)
        r, st = self.runner()
        self.assertEqual(r.final_check(st), 'CONTINUE')
        self.assertIn('U1 rejected by nightlane — verify-all', r.out.getvalue())
        self.assertIn('- [ ] U1 Work.', u2.read(self.goal))

    def test_no_record_finishes_as_before(self):
        r, st = self.runner()
        with mock.patch.object(rules, 'final_gate') as fg:
            self.assertEqual(r.final_check(st), 'DONE')
        fg.assert_not_called()

    def test_tick_check_row_names_the_kind(self):
        r, st = self.runner()
        self.assertEqual(r.check_label(st), 'picked tests')
        u2.write(self.record, json.dumps({'since_full': 4}))
        self.assertEqual(r.check_label(st), 'all tests')


if __name__ == '__main__':
    unittest.main()
