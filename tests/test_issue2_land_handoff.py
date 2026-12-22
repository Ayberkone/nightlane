"""`nightlane land` gets past nightlane's own writes to the manager's hand-off file (queue.json `handoff`), when
that file is tracked in the repo: uncommitted lines the supervisor appended to it in the base checkout are set aside
and put back after the fast-forward, and a "both sides added lines" conflict in it keeps both sides without the file
being named in `land_union`. Any other uncommitted change (an edit or removal in the hand-off file, a change to
another file the merge touches) still stops the land as before, and a hand-off file outside the repo or untracked
changes nothing (GitHub issue #2, item 4)."""
import os, sys, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401
from _fsutil import _r, _wj  # noqa: E402
import test_land_merge as u1  # noqa: E402
import fcntl  # noqa: E402
from nightlane import handoff, land  # noqa: E402

git, write = u1.git, u1.write
REL = os.path.join('docs', 'PLAN-handoff.md')
PLAN = '# plan\n\n- base line\n'
TAIL = '\n## 2026-12-19 01:00 — NIGHTLANE-x.md finished (model reported DONE)\n- hand-off from the supervisor\n'


class LandHandoff(u1.LandCase):
    def setUp(self):
        super().setUp()
        self.plan = os.path.join(self.repo, REL)
        write(self.plan, PLAN)
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'plan')
        self.register(self.plan)

    def register(self, path):
        os.makedirs(os.path.join(self.state, 'supervisor'), exist_ok=True)
        _wj(os.path.join(self.state, 'supervisor', 'queue.json'), {'handoff': path})

    def lane_appends(self, line='- lane line\n', rel=REL, base_text=PLAN):
        wt = self.lane()
        write(os.path.join(wt, rel), base_text + line)
        git(wt, 'add', '-A')
        git(wt, 'commit', '-qm', 'feat: U2 lane writes the plan')
        return wt

    def base_commits(self, line, rel=REL, base_text=PLAN):
        write(os.path.join(self.repo, rel), base_text + line)
        git(self.repo, 'commit', '-qam', 'plan: manager note')

    def head_text(self, rel=REL):
        return git(self.repo, 'show', f'base:{rel}') + '\n'

    def assert_refused(self, rc, out, old, name):
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.sha('base'), old)
        self.assertIn('uncommitted changes in files this merge changes', out)
        self.assertIn(name, out)

    # --- (a) nightlane's own uncommitted appends ------------------------------------------------------------------
    def test_uncommitted_append_kept_and_lane_lands(self):
        self.lane_appends()
        _fsutil._w(self.plan, TAIL, 'a')
        old = self.sha('base')
        rc, out = self.land('nightlane/demo')
        self.assertEqual(rc, 0, out)
        self.assertNotEqual(self.sha('base'), old)
        # committed: the base's lines and the lane's; the supervisor's tail stays uncommitted after them
        self.assertEqual(self.head_text(), PLAN + '- lane line\n')
        self.assertEqual(_r(self.plan), PLAN + '- lane line\n' + TAIL)
        self.assertEqual(git(self.repo, 'status', '--porcelain', '--untracked-files=no'), f'M {REL}')
        self.assertEqual(self.temp_worktrees(), [])

    def test_append_written_during_the_check_kept(self):
        wt = self.lane_appends()
        script = (f'import sys\nopen({self.plan!r}, "a").write({TAIL!r})\nsys.exit(0)\n')
        write(os.path.join(wt, 'check.py'), script)
        git(wt, 'commit', '-qam', 'feat: U3 check appends a hand-off')
        rc, out = self.land('nightlane/demo')
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.head_text(), PLAN + '- lane line\n')
        self.assertEqual(_r(self.plan), PLAN + '- lane line\n' + TAIL)

    def test_staged_append_kept(self):
        self.lane_appends()
        _fsutil._w(self.plan, TAIL, 'a')
        git(self.repo, 'add', REL)
        rc, out = self.land('nightlane/demo')
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.head_text(), PLAN + '- lane line\n')
        self.assertEqual(_r(self.plan), PLAN + '- lane line\n' + TAIL)
        # review R5: a fully staged append is staged again after the land
        self.assertEqual(git(self.repo, 'diff', '--cached', '--name-only'), REL)
        self.assertEqual(git(self.repo, 'show', f':{REL}') + '\n', PLAN + '- lane line\n' + TAIL)

    def test_failed_land_keeps_a_staged_append_staged(self):
        # review R5: "put back exactly as it was" holds for the index too: a staged (or partly staged) append is
        # not left un-staged when the fast-forward fails
        self.lane_appends()
        _fsutil._w(self.plan, TAIL, 'a')
        git(self.repo, 'add', REL)
        _fsutil._w(self.plan, '- not staged\n', 'a')
        old, real = self.sha('base'), land._git

        def no_ff(repo, *args, **kw):
            return (False, 'fatal: simulated') if args[:2] == ('merge', '--ff-only') else real(repo, *args, **kw)
        with mock.patch.object(land, '_git', no_ff):
            rc, out = self.land('nightlane/demo')
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.sha('base'), old)
        self.assertEqual(_r(self.plan), PLAN + TAIL + '- not staged\n')
        self.assertEqual(git(self.repo, 'show', f':{REL}') + '\n', PLAN + TAIL)  # the staged part, as it was

    def test_failed_fast_forward_puts_the_tail_back(self):
        self.lane_appends()
        _fsutil._w(self.plan, TAIL, 'a')
        old, real = self.sha('base'), land._git

        def no_ff(repo, *args, **kw):
            return (False, 'fatal: simulated') if args[:2] == ('merge', '--ff-only') else real(repo, *args, **kw)
        with mock.patch.object(land, '_git', no_ff):
            rc, out = self.land('nightlane/demo')
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.sha('base'), old)
        self.assertEqual(_r(self.plan), PLAN + TAIL)  # exactly as it was
        self.assertIn('could not move base', out)

    def test_os_error_setting_aside_prints_and_puts_the_file_back(self):
        # review R4: disk full (or no permission) while the tail is set aside → `✗ …` and exit 1, not a traceback,
        # and the file is put back exactly as it was
        self.lane_appends()
        _fsutil._w(self.plan, TAIL, 'a')
        old, real, calls = self.sha('base'), land._rewrite, []

        def full(fh, text):
            calls.append(text)
            if len(calls) == 1:
                fh.seek(0)
                fh.truncate()
                raise OSError(28, 'No space left on device')
            return real(fh, text)
        with mock.patch.object(land, '_rewrite', full):
            rc, out = self.land('nightlane/demo')
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.sha('base'), old)
        self.assertEqual(_r(self.plan), PLAN + TAIL)  # exactly as it was
        self.assertIn('✗ could not move base', out)
        self.assertIn('No space left on device', out)
        self.assertEqual(len(calls), 2)  # set aside (failed), then put back

    def test_writer_waiting_on_the_lock_follows_a_replaced_file(self):
        # land's fast-forward replaces the file while a hand-off writer waits for its lock: the writer must append
        # to the new file, not to the one that is gone
        real, calls = fcntl.flock, []

        def flock(f, op):
            calls.append(op)
            if len(calls) == 1:
                write(self.plan + '.new', PLAN + '- lane line\n')
                os.replace(self.plan + '.new', self.plan)
            return real(f, op)
        with mock.patch.object(handoff.fcntl, 'flock', flock), handoff.open_locked(self.plan) as f:
            f.write(TAIL)
        self.assertEqual(_r(self.plan), PLAN + '- lane line\n' + TAIL)
        self.assertEqual(len(calls), 2)

    # --- (b) both-added conflict in the hand-off file -------------------------------------------------------------
    def test_both_added_conflict_keeps_both_sides(self):
        self.lane_appends()
        self.base_commits('- manager note\n')
        old = self.sha('base')
        with mock.patch.dict(os.environ, {'NIGHTLANE_LAND_UNION': 'CHANGELOG.md'}):
            rc, out = self.land('nightlane/demo')
        self.assertEqual(rc, 0, out)
        self.assertNotEqual(self.sha('base'), old)
        text = _r(self.plan)
        self.assertEqual(text, PLAN + '- manager note\n- lane line\n')  # the base first, as for CHANGELOG.md
        self.assertNotIn('<<<<<<<', text)
        self.assertIn('kept both sides', out)

    def test_both_added_conflict_and_uncommitted_append(self):
        self.lane_appends()
        self.base_commits('- manager note\n')
        _fsutil._w(self.plan, TAIL, 'a')
        rc, out = self.land('nightlane/demo')
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.head_text(), PLAN + '- manager note\n- lane line\n')
        self.assertEqual(_r(self.plan), PLAN + '- manager note\n- lane line\n' + TAIL)

    def test_conflict_that_edits_a_line_still_stops(self):
        wt = self.lane()
        write(os.path.join(wt, REL), PLAN.replace('base line', 'base line, said by the lane'))
        git(wt, 'commit', '-qam', 'feat: U2 lane edits the plan')
        self.base_commits('', base_text=PLAN.replace('base line', 'base line, said by the manager'))
        old = self.sha('base')
        rc, out = self.land('nightlane/demo')
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.sha('base'), old)
        self.assertIn(REL, out)
        self.assertIn('merge it by hand', out)

    # --- (c) not a pure append ------------------------------------------------------------------------------------
    def test_uncommitted_edit_or_removal_still_blocks(self):
        cases = {
            'edit': PLAN.replace('base line', 'base line, edited') + TAIL,
            'removal': '# plan\n\n' + TAIL,
            'insert in the middle': '# plan\n- inserted\n\n- base line\n',
        }
        self.lane_appends()
        for name, text in cases.items():
            with self.subTest(name):
                write(self.plan, text)
                old = self.sha('base')
                rc, out = self.land('nightlane/demo')
                self.assert_refused(rc, out, old, REL)
                self.assertEqual(_r(self.plan), text)  # left exactly as it was
                self.assertEqual(self.head_text(), PLAN)
                # the refusal keeps the checked merge in a temp worktree: drop it before the next case
                for t in self.temp_worktrees():
                    git(self.repo, 'worktree', 'remove', '--force', t)

    def test_edit_of_an_unterminated_last_line_still_blocks(self):
        # committed text with no newline at the end: "- base line" → "- base line, edited" starts with it, but it
        # edits that line rather than adding one after it, so it must block like any other edit
        unterm = PLAN.rstrip('\n')
        self.base_commits('', base_text=unterm)
        self.lane_appends('\n- lane line\n', base_text=unterm)
        text = unterm + ', edited\n' + TAIL
        write(self.plan, text)
        old = self.sha('base')
        rc, out = self.land('nightlane/demo')
        self.assert_refused(rc, out, old, REL)
        self.assertEqual(_r(self.plan), text)  # left exactly as it was
        self.assertEqual(self.head_text(), unterm + '\n')

    # --- (d) other files the merge touches ------------------------------------------------------------------------
    def test_other_touched_file_still_blocks_and_tail_stays(self):
        wt = self.lane_appends()
        write(os.path.join(wt, 'README'), 'lane\n')
        git(wt, 'commit', '-qam', 'feat: U3 readme')
        write(os.path.join(self.repo, 'README'), 'owner edit\n')
        _fsutil._w(self.plan, TAIL, 'a')
        old = self.sha('base')
        rc, out = self.land('nightlane/demo')
        self.assert_refused(rc, out, old, 'README')
        self.assertEqual(_r(os.path.join(self.repo, 'README')), 'owner edit\n')
        self.assertEqual(_r(self.plan), PLAN + TAIL)  # the tail is back where it was
        self.assertEqual(self.head_text(), PLAN)

    def test_other_touched_file_alone_still_blocks(self):
        wt = self.lane()
        write(os.path.join(wt, 'README'), 'lane\n')
        git(wt, 'commit', '-qam', 'feat: U2 readme')
        _fsutil._w(os.path.join(self.repo, 'README'), 'appended by someone\n', 'a')  # an append, but not hand-off
        old = self.sha('base')
        rc, out = self.land('nightlane/demo')
        self.assert_refused(rc, out, old, 'README')

    # --- (e) hand-off file outside the repo or untracked ----------------------------------------------------------
    def test_handoff_outside_repo_changes_nothing(self):
        outside = os.path.join(self.tmp, 'handoff.md')
        write(outside, '# hand-offs\n')
        self.register(outside)
        self.lane_appends()
        _fsutil._w(self.plan, TAIL, 'a')  # this repo file is not the registered one: still blocks
        old = self.sha('base')
        rc, out = self.land('nightlane/demo')
        self.assert_refused(rc, out, old, REL)
        self.assertEqual(_r(self.plan), PLAN + TAIL)
        self.assertEqual(_r(outside), '# hand-offs\n')

    def test_handoff_outside_repo_no_union_for_plan(self):
        self.register(os.path.join(self.tmp, 'handoff.md'))
        self.lane_appends()
        self.base_commits('- manager note\n')
        old = self.sha('base')
        rc, out = self.land('nightlane/demo')
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.sha('base'), old)
        self.assertIn(REL, out)

    def test_untracked_handoff_in_repo_left_alone(self):
        loose = os.path.join(self.repo, 'docs', 'HANDOFF-loose.md')
        write(loose, '# loose\n' + TAIL)
        self.register(loose)
        self.lane()
        old = self.sha('base')
        rc, out = self.land('nightlane/demo')
        self.assertEqual(rc, 0, out)
        self.assertNotEqual(self.sha('base'), old)
        self.assertEqual(_r(loose), '# loose\n' + TAIL)
        self.assertIn('?? docs/HANDOFF-loose.md', git(self.repo, 'status', '--porcelain'))


if __name__ == '__main__':
    unittest.main()
