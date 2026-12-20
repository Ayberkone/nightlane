"""GitHub issue #2 item 5: `nightlane run --worktree NIGHTLANE-x.md` with a NEW goal printed "(reusing)" and reported
3/3 proven within a minute, from a lane of the same name that finished a week earlier: the new goal's units were never
worked. A run never quietly takes over a finished lane's worktree or branch when the goal's units differ; the same
units (resume, a restart line, an answered lane started again: only ticks and `done:` differ) reuse as before."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, unittest
from unittest import mock

from test_worktree import Base, git, write, read  # noqa: E402  (temp repo, temp state dir, fake env)
from nightlane import run  # noqa: E402

OLD = '# goal\n- [ ] U1 a\n- [ ] U2 b\n'
NEW = '# new goal\n- [ ] U1 another thing\n- [ ] U2 something else\n- [ ] U3 a third\n'
BRANCH = 'nightlane/demo'


class Reuse(Base):
    """An old lane `demo` worked in worktree self.wt on nightlane/demo; then a goal of the same file name is run."""

    def old_lane(self, landed, keep_worktree=True, units=OLD, path=None):
        """Lane `demo`'s worktree (in `path`, as --worktree-dir, else the default folder) with its goal committed on
        the branch, both units ticked."""
        from nightlane import worktree
        if path:
            self.wt = path
        res = worktree.ensure(self.goal, self.repo, path=path)
        self.assertNotIn('error', res, res)
        wgoal = os.path.join(self.wt, 'NIGHTLANE-demo.md')
        write(os.path.join(self.wt, 'work.txt'), 'x\n')
        git(self.wt, 'add', 'work.txt'); git(self.wt, 'commit', '-qm', 'feat: U1 a')
        sha = git(self.wt, 'rev-parse', '--short', 'HEAD')
        write(wgoal, units.replace('- [ ] U1 a', f'- [x] U1 a. done: {sha}')
              .replace('- [ ] U2 b', f'- [x] U2 b. done: {sha}'))
        git(self.wt, 'add', '-A'); git(self.wt, 'commit', '-qm', 'plan: U1 U2 ticked')
        self.tip = git(self.wt, 'rev-parse', 'HEAD')
        if landed:  # the manager landed it: the base has the branch tip (the goal file came along, tracked)
            for n in ('NIGHTLANE-demo.md', 'NIGHTLANE-demo-PROGRESS.md'):
                os.remove(os.path.join(self.repo, n))
            git(self.repo, 'merge', '-q', '--ff-only', BRANCH)
        if not keep_worktree:
            git(self.repo, 'worktree', 'remove', '--force', self.wt)
            self.assertFalse(os.path.exists(self.wt))
        write(self.goal, NEW)  # the owner's new goal of the same name
        return wgoal

    def record(self, status, **extra):
        st = {'status': status, 'goal': os.path.join(self.wt, 'NIGHTLANE-demo.md'),
              'progress': os.path.join(self.wt, 'NIGHTLANE-demo-PROGRESS.md'), 'worktree': self.wt, 'repo': self.wt,
              'cwd': self.wt, 'branch': BRANCH, 'cycle': 3, 'started': '2026-12-11T22:00:00',
              'deadline': '2099-01-01T06:00:00'}
        st.update(extra)
        with open(os.path.join(self.state, 'OLD-LANE.json'), 'w') as f:
            json.dump(st, f)

    def finished(self, reason='model reported DONE'):
        self.record('finished', finished_reason=reason, finished_at='2026-12-12T03:14:00')

    def dry(self):
        return self.run_cli(self.goal, '--worktree', '--backend', 'headless', '--permission-mode', 'acceptEdits',
                            '--cwd', self.repo, '--dry-run', '--verbose')

    def assertRefused(self, rc, out, reason, worktree_kept=True):
        self.assertEqual(rc, 2, out)
        self.assertNotIn('reusing', out)
        self.assertNotIn('checking out', out)
        self.assertIn(reason, out)  # the old lane's end
        self.assertIn(self.tip[:7], out)  # its branch tip
        self.assertIn('--branch nightlane/demo-2', out)  # way out 1: another branch
        self.assertIn(f'git branch -d {BRANCH}', out)  # way out 2: remove the old branch (and worktree)
        self.assertNotIn('branch -D', out)  # never the force delete: it loses a branch the base lacks (R8)
        if worktree_kept:
            self.assertIn(f'git worktree remove {self.wt}', out)

    def assertUntouched(self, wgoal):
        """Never deletes or overwrites the old worktree, branch or goal."""
        self.assertEqual(git(self.repo, 'rev-parse', BRANCH), self.tip)
        if os.path.exists(self.wt):
            self.assertIn('- [x] U1 a', read(wgoal))
            self.assertNotIn('another thing', read(wgoal))

    # (a) landed: the worktree is still there, the branch is merged into the base
    def test_a_landed_lanes_worktree_with_other_units_is_refused(self):
        wgoal = self.old_lane(landed=True)
        self.finished()
        rc, out = self.dry()
        self.assertRefused(rc, out, 'model reported DONE')
        self.assertUntouched(wgoal)

    # (b) finished but not landed (max cycles)
    def test_a_finished_unlanded_lanes_worktree_with_other_units_is_refused(self):
        wgoal = self.old_lane(landed=False)
        self.finished('max cycles reached')
        rc, out = self.dry()
        self.assertRefused(rc, out, 'max cycles reached')
        self.assertUntouched(wgoal)

    # (c) the branch was kept, its worktree removed: `checkout` would bring the old committed goal back
    def test_a_kept_landed_branch_with_other_committed_units_is_refused(self):
        wgoal = self.old_lane(landed=True, keep_worktree=False)
        self.finished()
        rc, out = self.dry()
        self.assertRefused(rc, out, 'model reported DONE', worktree_kept=False)
        self.assertNotIn('git worktree remove', out)  # there is none to remove
        self.assertUntouched(wgoal)

    def test_a_real_run_refuses_before_making_the_worktree_or_starting_anything(self):
        self.old_lane(landed=True, keep_worktree=False)
        self.finished()
        with mock.patch.object(run, 'run_headless', return_value=0) as started:
            rc, out = self.run_cli(self.goal, '--worktree', '--backend', 'headless', '--permission-mode',
                                   'acceptEdits', '--cwd', self.repo)
        self.assertEqual(rc, 2, out)
        started.assert_not_called()
        self.assertFalse(os.path.exists(self.wt), 'the old branch was checked out into a worktree anyway')
        self.assertEqual(git(self.repo, 'rev-parse', BRANCH), self.tip)
        self.assertEqual(read(self.goal), NEW)  # the owner's new goal: untouched

    def test_a_landed_branch_with_other_units_and_no_lane_record_is_refused(self):
        """The record can be gone (state cleaned); a branch the base already has is still a finished lane's."""
        self.old_lane(landed=True)
        rc, out = self.dry()
        self.assertEqual(rc, 2, out)
        self.assertIn(self.tip[:7], out)
        self.assertIn('--branch nightlane/demo-2', out)

    # The refusal's way out must itself work: taken word for word from the message, it starts the new goal
    def way_out(self, out):
        import re
        m = re.search(r'--branch (\S+?)[;,.]?\s', out)
        self.assertIsNotNone(m, out)
        return m.group(1)

    def printed_folder(self, out):
        import re
        m = re.search(r'\(its worktree: ([^)]+)\)', out)
        self.assertIsNotNone(m, out)
        return m.group(1)

    def assertWayOutWorks(self, out, wgoal):
        from nightlane import worktree
        branch, folder = self.way_out(out), self.printed_folder(out)
        rc, again = self.run_cli(self.goal, '--worktree', '--branch', branch, '--backend', 'headless',
                                 '--permission-mode', 'acceptEdits', '--cwd', self.repo, '--dry-run', '--verbose')
        self.assertEqual(rc, 0, again)
        # the folder the refusal promised is the one the way out uses (R5: a kept branch printed `-2`, used `demo`)
        self.assertIn(f'worktree: {folder} on branch {branch} (would be creating)', again)
        if os.path.exists(self.wt):
            self.assertNotIn(f'worktree: {self.wt} on', again)  # not the old lane's folder
        self.assertUntouched(wgoal)
        kept = os.path.exists(self.wt)
        res = worktree.ensure(self.goal, self.repo, branch)  # and for real
        self.assertEqual(res.get('path'), folder, res)
        if kept:
            self.assertNotEqual(os.path.realpath(res['path']), os.path.realpath(self.wt))
        self.assertNotIn('error', res, res)
        self.assertEqual((res['action'], res['branch']), ('create', branch))
        self.assertIn('another thing', read(res['goal']))  # the new goal, unticked
        self.assertNotIn('- [x]', read(res['goal']))
        if kept:
            self.assertUntouched(wgoal)
        self.assertEqual(git(self.repo, 'rev-parse', BRANCH), self.tip)
        res2 = worktree.ensure(self.goal, self.repo, branch)  # the same command again finds it
        self.assertEqual((res2['action'], res2['path']), ('reuse', res['path']))

    def test_the_way_out_of_a_landed_lanes_refusal_works(self):
        wgoal = self.old_lane(landed=True)
        self.finished()
        rc, out = self.dry()
        self.assertEqual(rc, 2, out)
        self.assertWayOutWorks(out, wgoal)

    def test_the_way_out_of_an_unlanded_lanes_refusal_works(self):
        wgoal = self.old_lane(landed=False)
        self.finished('max cycles reached')
        rc, out = self.dry()
        self.assertEqual(rc, 2, out)
        self.assertWayOutWorks(out, wgoal)

    def test_the_way_out_of_a_kept_branchs_refusal_works(self):
        wgoal = self.old_lane(landed=True, keep_worktree=False)
        self.finished()
        rc, out = self.dry()
        self.assertEqual(rc, 2, out)
        self.assertWayOutWorks(out, wgoal)

    def test_the_way_out_of_a_lane_whose_worktree_sat_elsewhere_names_its_folder(self):
        """The old worktree was made with --worktree-dir: the goal's default folder is free, so `--branch …-2` takes
        that one, and the refusal must say so."""
        from nightlane import worktree
        wgoal = self.old_lane(landed=True, path=os.path.join(self.tmp, 'elsewhere'))
        self.finished()
        rc, out = self.dry()
        self.assertEqual(rc, 2, out)
        self.assertEqual(self.printed_folder(out), worktree.default_path(self.repo, self.goal), out)
        self.assertWayOutWorks(out, wgoal)

    def test_the_way_out_skips_a_number_whose_folder_is_taken(self):
        wgoal = self.old_lane(landed=True)
        self.finished()
        write(os.path.join(self.wt + '-2', 'stray.txt'), 'x\n')  # someone's folder, not a worktree
        rc, out = self.dry()
        self.assertEqual(rc, 2, out)
        self.assertEqual(self.way_out(out), 'nightlane/demo-3', out)
        self.assertWayOutWorks(out, wgoal)

    def test_no_branch_way_out_when_every_number_is_taken(self):
        """R12: with `-2` … `-99` all taken, the loop used to stop at n == 100 with the `-99` plan, so the line named
        `--branch nightlane/demo-100` and `-99`'s folder. Past the bound it offers no `--branch`, only the removal."""
        from nightlane import worktree
        self.old_lane(landed=True)
        self.finished()
        real, asked = worktree.plan, []

        def taken(goal, cwd, branch=None, path=None):
            if branch and branch.startswith(BRANCH + '-'):
                asked.append(branch)
                return {'action': 'reuse', 'branch': branch, 'path': f'/taken/{branch}', 'repo': cwd}
            return real(goal, cwd, branch, path)
        with mock.patch.object(worktree, 'plan', side_effect=taken):
            rc, out = self.dry()
        self.assertEqual(rc, 2, out)
        self.assertEqual(asked[-1], 'nightlane/demo-99', asked[-3:])  # the bound: 2 … 99, as before
        self.assertNotRegex(out, r'--branch nightlane/demo-\d')  # neither -100 nor a taken number
        self.assertNotIn('/taken/', out)  # nor a taken plan's folder
        self.assertIn('No free --branch nightlane/demo-<n> up to 99', out)
        self.assertIn(f'git worktree remove {self.wt} && git branch -d {BRANCH}', out)  # the removal stays

    # R14: the way out of a run given --worktree-dir must work with that flag, or say to leave it out
    def dry_in(self, folder, *more):
        return self.run_cli(self.goal, '--worktree', '--worktree-dir', folder, *more, '--backend', 'headless',
                            '--permission-mode', 'acceptEdits', '--cwd', self.repo, '--dry-run', '--verbose')

    def test_a_worktree_dir_that_is_the_old_lanes_folder_says_to_leave_it_out(self):
        """The old lane was made with --worktree-dir E and the new goal is run with the same flag. `--branch …-2`
        with --worktree-dir E kept is refused again (E is not -2's worktree), so the line says to leave it out."""
        from nightlane import worktree
        e = os.path.join(self.tmp, 'elsewhere')
        wgoal = self.old_lane(landed=True, path=e)
        self.finished()
        rc, out = self.dry_in(e)
        self.assertEqual(rc, 2, out)
        self.assertIn(f"--branch nightlane/demo-2 and leave out --worktree-dir ({e} is the old lane's worktree; "
                      f"or give an empty folder)", out)
        self.assertEqual(self.printed_folder(out), worktree.default_path(self.repo, self.goal), out)
        rc, again = self.dry_in(e, '--branch', self.way_out(out))  # what the old line led to: a second refusal
        self.assertEqual(rc, 2, again)
        self.assertIn('is not the worktree of', again)
        self.assertWayOutWorks(out, wgoal)  # without --worktree-dir, as the line says
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for doc in ('docs/reference/cli.md', 'docs/reference/safety.md', 'CHANGELOG.md'):  # the docs say so too
            with open(os.path.join(root, doc), encoding='utf-8') as fh:
                self.assertIn('leave out `--worktree-dir`', fh.read(), doc)

    def test_a_free_worktree_dir_is_where_the_way_out_goes(self):
        """Run with --worktree-dir F (empty): the way out keeps F, and the line prints F, the folder it will use."""
        wgoal = self.old_lane(landed=True)
        self.finished()
        f = os.path.join(self.tmp, 'mine')
        rc, out = self.dry_in(f)
        self.assertEqual(rc, 2, out)
        self.assertNotIn('leave out --worktree-dir', out)
        self.assertEqual(self.printed_folder(out), f, out)
        branch = self.way_out(out)
        rc, again = self.dry_in(f, '--branch', branch)
        self.assertEqual(rc, 0, again)
        self.assertIn(f'worktree: {f} on branch {branch} (would be creating)', again)
        self.assertUntouched(wgoal)

    def test_a_non_empty_worktree_dir_says_to_leave_it_out(self):
        wgoal = self.old_lane(landed=True)
        self.finished()
        f = os.path.join(self.tmp, 'full')
        write(os.path.join(f, 'stray.txt'), 'x\n')
        rc, out = self.dry_in(f)
        self.assertEqual(rc, 2, out)
        self.assertIn(f'leave out --worktree-dir ({f} is not empty; or give an empty folder)', out)
        self.assertWayOutWorks(out, wgoal)

    # R8: the removal way out, run word for word, deletes a landed lane's branch and keeps an unlanded one's work
    def run_removal(self, out):
        import re, subprocess
        m = re.search(r'remove the old lane first \(in ([^)]+)\): (.+?)(?: \(its work is not|$)', out.strip())
        self.assertIsNotNone(m, out)
        return subprocess.run(m.group(2), shell=True, cwd=m.group(1), capture_output=True, text=True)

    def branch_exists(self):
        import subprocess
        return subprocess.run(['git', '-C', self.repo, 'rev-parse', '--verify', '-q', f'refs/heads/{BRANCH}'],
                              capture_output=True).returncode == 0

    def test_the_removal_way_out_deletes_a_landed_lanes_branch(self):
        self.old_lane(landed=True)
        self.finished()
        rc, out = self.dry()
        self.assertEqual(rc, 2, out)
        r = self.run_removal(out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.branch_exists())
        self.assertFalse(os.path.exists(self.wt))
        self.assertEqual(self.dry()[0], 0)  # and the new goal then runs on the name

    def test_the_removal_way_out_keeps_an_unlanded_lanes_branch(self):
        """The base lacks the old lane's work: the printed command must not delete it (no `-D`)."""
        self.old_lane(landed=False)
        self.finished('max cycles reached')
        rc, out = self.dry()
        self.assertEqual(rc, 2, out)
        self.assertIn('its work is not in the base', out)
        r = self.run_removal(out)
        self.assertNotEqual(r.returncode, 0, 'the branch with work the base lacks was deleted')
        self.assertTrue(self.branch_exists())
        self.assertEqual(git(self.repo, 'rev-parse', BRANCH), self.tip)

    def test_the_docs_give_the_safe_removal(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for doc, marker in (('CHANGELOG.md', '`run --worktree` no longer takes over'),
                            ('docs/reference/cli.md', 'reused only for the same goal')):
            para = next(p for p in read(os.path.join(root, doc)).split('\n') if marker in p)
            self.assertIn('git branch -d', para, doc)
            self.assertNotIn('branch -D', para, doc)

    def test_safety_md_gives_the_reuse_rule_the_run_follows(self):
        """docs/reference/safety.md's Worktrees section is where people read the reuse rule: it must say that a finished
        lane's worktree with other units is refused (exit 2) and give the same way out the refusal prints."""
        self.old_lane(landed=True)
        self.finished()
        rc, out = self.dry()
        self.assertEqual(rc, 2, out)
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        para = next(p for p in read(os.path.join(root, 'docs/reference/safety.md')).split('\n')
                    if p.startswith('- **Start point:**'))
        for want in ('reused only for the same goal', 'other units', 'exit 2', 'already in the base',
                     'branch and folder are both free', 'the goal the old lane started from'):
            self.assertIn(want, para)
        # the way out in the doc is the refusal's, with the goal's name as `<goal>`
        self.assertIn('--branch nightlane/demo-2', out)
        self.assertIn('--branch nightlane/<goal>-2', para)
        self.assertIn('git branch -d nightlane/demo', out)
        self.assertIn('git worktree remove <path> && git branch -d nightlane/<goal>', para)
        self.assertNotIn('branch -D', para)

    def test_the_module_docstring_gives_the_reuse_and_copy_rules(self):
        """worktree.py's docstring is where a reader of the code learns the reuse and copy rules: it must not say a
        worktree that has the branch is always reused, nor that the goal is copied in only when uncommitted."""
        from nightlane import worktree
        self.old_lane(landed=True)
        self.finished()
        rc, out = self.dry()
        self.assertEqual(rc, 2, out)  # the rule the docstring must give: a finished lane with other units is refused
        doc = ' '.join(worktree.__doc__.split())
        self.assertNotIn('Idempotent: a worktree that already has the branch checked out is reused', doc)
        self.assertNotIn('When it is not committed (so the worktree has no copy), it is copied in', doc)
        for want in ('Idempotent for the same goal', '`takeover` refuses a finished lane', 'other units',
                     'the goal the old lane started from', 'on a new branch also when the copy committed in HEAD '
                     'differs from the one you ran', 'A reused worktree or a kept branch checked out again keeps its own copy'):
            self.assertIn(want, doc)

    def test_the_refusal_and_the_docs_give_the_same_way_out(self):
        """The line names the folder `--branch <branch>-<n>` will use, and CHANGELOG + docs/reference/cli.md give that
        rule (branch and folder both free, `<repo>-<goal>-2`, or `--worktree-dir`), not the old dead end."""
        from nightlane import worktree
        self.old_lane(landed=True)
        self.finished()
        rc, out = self.dry()
        self.assertEqual(rc, 2, out)
        self.assertIn(f"--branch nightlane/demo-2 (its worktree: "
                      f"{worktree.default_path(self.repo, self.goal, 'nightlane/demo-2')})", out)
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for doc, marker, folder in (('CHANGELOG.md', '`run --worktree` no longer takes over', '`<repo>-x-2`'),
                                    ('docs/reference/cli.md', 'reused only for the same goal', '`<repo>-<goal>-2`')):
            para = next(p for p in read(os.path.join(root, doc)).split('\n') if marker in p)
            for want in ('branch and folder are both free', folder, '--worktree-dir', 'the path the line prints'):
                self.assertIn(want, para, doc)

    # (d) the same units: resume, a restart line, an answered lane started again, a run after a crash
    def test_the_same_units_with_other_ticks_reuse_as_today(self):
        self.old_lane(landed=False)
        write(self.goal, OLD)  # the owner's copy: unticked, the worktree's: ticked with done: shas
        self.finished()
        rc, out = self.dry()
        self.assertEqual(rc, 0, out)
        self.assertIn(f'worktree: {self.wt} on branch {BRANCH} (would be reusing)', out)

    def test_units_the_lane_split_or_the_review_added_still_count_as_the_same(self):
        wgoal = self.old_lane(landed=False)
        write(wgoal, read(wgoal).replace('- [x] U1 a.', '- [x] U1a a, part one.\n- [x] U1b a, part two.')
              + '- [ ] R1 a review finding\n')
        write(self.goal, OLD)
        self.finished()
        rc, out = self.dry()
        self.assertEqual(rc, 0, out)
        self.assertIn('(would be reusing)', out)
        write(self.goal, OLD + '- [ ] U3 a unit the owner added\n')  # a unit the old goal never had: another goal
        rc, out = self.dry()
        self.assertEqual(rc, 2, out)
        self.assertIn('--branch nightlane/demo-2', out)

    # R11: unit ids are optional (`verify` names an id-less unit by its title); such a goal is compared by its titles
    BARE_OLD = '# goal\n- [ ] Add a login page\n- [ ] Fix the typo in README\n'

    def bare_lane(self, landed):
        """Lane demo's goal has no unit ids; both units are ticked on its branch."""
        self.old_lane(landed=landed, units=self.BARE_OLD.replace('- [ ] Add a login page', '- [x] Add a login page.'
                                                                 ' done: abc1234')
                      .replace('- [ ] Fix the typo in README', '- [x] Fix the typo in README. done: abc1234'))
        self.finished()

    def assertBareRefused(self, landed):
        self.bare_lane(landed)
        write(self.goal, '# new goal\n- [ ] Add a signup page\n- [ ] Write the release notes\n')
        rc, out = self.dry()
        self.assertRefused(rc, out, 'model reported DONE')
        write(self.goal, '- [ ] Add a login page\n')  # one of the old titles only: still another goal
        rc, out = self.dry()
        self.assertEqual(rc, 2, out)
        self.assertIn('--branch nightlane/demo-2', out)
        write(self.goal, '- [ ] R1 a review finding\n')  # only R units: not the id-less goal either
        self.assertEqual(self.dry()[0], 2)

    def test_a_new_goal_without_ids_and_other_titles_is_refused(self):
        self.assertBareRefused(landed=False)

    def test_a_new_goal_without_ids_and_other_titles_is_refused_by_a_landed_lane(self):
        self.assertBareRefused(landed=True)

    def test_a_goal_without_ids_and_the_same_titles_reuses_as_today(self):
        self.bare_lane(landed=False)
        write(self.goal, self.BARE_OLD)  # the owner's copy, unticked
        rc, out = self.dry()
        self.assertEqual(rc, 0, out)
        self.assertIn(f'worktree: {self.wt} on branch {BRANCH} (would be reusing)', out)

    # R6: lanes edit their own goal (retitle a unit, add one); the goal they started from is still the same goal
    def retitled(self, landed, keep_worktree=True):
        """Lane demo started from OLD, then retitled U2 and added a unit of its own, committed on its branch; the
        owner runs OLD again (a restart after `max cycles reached`)."""
        wgoal = self.old_lane(landed=False)
        write(wgoal, read(wgoal).replace('- [x] U2 b.', '- [x] U2 b, in docs/reference.')
              + '- [ ] U3 a unit the lane added\n')
        git(self.wt, 'commit', '-qam', 'plan: U2 retitled, U3 added')
        self.tip = git(self.wt, 'rev-parse', 'HEAD')
        if landed:
            for n in ('NIGHTLANE-demo.md', 'NIGHTLANE-demo-PROGRESS.md'):
                os.remove(os.path.join(self.repo, n))
            git(self.repo, 'merge', '-q', '--ff-only', BRANCH)
        if not keep_worktree:
            git(self.repo, 'worktree', 'remove', '--force', self.wt)
        write(self.goal, OLD)
        self.finished('max cycles reached')
        return wgoal

    def assertReusesTheGoalItStartedFrom(self, want):
        rc, out = self.dry()
        self.assertEqual(rc, 0, out)
        self.assertIn(f'(would be {want})', out)
        write(self.goal, NEW)  # another goal is still refused
        rc, out = self.dry()
        self.assertEqual(rc, 2, out)
        self.assertIn('--branch nightlane/demo-2', out)

    def test_a_lane_that_retitled_its_units_reuses_for_the_goal_it_started_from(self):
        self.retitled(landed=False)
        self.assertReusesTheGoalItStartedFrom('reusing')

    def test_a_landed_lane_that_retitled_its_units_reuses_for_the_goal_it_started_from(self):
        self.retitled(landed=True)
        self.assertReusesTheGoalItStartedFrom('reusing')

    def test_a_kept_branch_that_retitled_its_units_checks_out_for_the_goal_it_started_from(self):
        self.retitled(landed=False, keep_worktree=False)
        self.assertReusesTheGoalItStartedFrom('checking out')

    def test_the_start_comes_from_the_lane_record_when_the_branch_has_no_reflog(self):
        base = git(self.repo, 'rev-parse', 'HEAD')
        self.retitled(landed=False)
        git(self.repo, 'reflog', 'expire', '--expire=now', '--all')
        rc, out = self.dry()
        self.assertEqual(rc, 2, out)  # nothing says where the lane started: its latest goal is all there is
        self.record('finished', finished_reason='max cycles reached', start_sha=base)
        self.assertReusesTheGoalItStartedFrom('reusing')

    def test_a_restarted_lanes_later_record_does_not_hide_where_it_began(self):
        """A restart makes a new record whose start sha already has the retitled goal; the branch still began
        with the goal it started from."""
        self.retitled(landed=False)
        self.record('finished', finished_reason='max cycles reached', start_sha=self.tip, base_sha=self.tip)
        self.assertReusesTheGoalItStartedFrom('reusing')

    def test_a_goal_committed_in_the_base_before_the_lane_is_its_start(self):
        git(self.repo, 'add', '-A'); git(self.repo, 'commit', '-qm', 'goal: demo')  # as nightlane's own repo does
        from nightlane import worktree
        self.assertNotIn('error', worktree.ensure(self.goal, self.repo))
        wgoal = os.path.join(self.wt, 'NIGHTLANE-demo.md')
        write(wgoal, read(wgoal).replace('- [ ] U2 b', '- [x] U2 b, in docs/reference.'))
        git(self.wt, 'commit', '-qam', 'plan: U2 retitled and ticked')
        self.tip = git(self.wt, 'rev-parse', 'HEAD')
        self.finished('max cycles reached')
        self.assertReusesTheGoalItStartedFrom('reusing')

    def test_the_same_units_of_a_landed_lane_reuse_as_today(self):
        self.old_lane(landed=True)
        write(self.goal, OLD)
        self.finished()
        rc, out = self.dry()
        self.assertEqual(rc, 0, out)
        self.assertIn('(would be reusing)', out)

    def test_the_same_units_on_a_kept_branch_check_out_as_today(self):
        self.old_lane(landed=False, keep_worktree=False)
        write(self.goal, OLD)
        self.finished()
        rc, out = self.dry()
        self.assertEqual(rc, 0, out)
        self.assertIn('(would be checking out)', out)

    def test_a_fresh_goal_creates_as_today(self):
        rc, out = self.dry()
        self.assertEqual(rc, 0, out)
        self.assertIn('(would be creating)', out)

    # (e) a live lane of that name: today's "another lane already works in" refusal, nothing new
    def test_a_running_lane_of_that_name_is_handled_as_today(self):
        self.old_lane(landed=False)
        self.record('running')
        rc, out = self.dry()
        self.assertEqual(rc, 2, out)
        self.assertIn('another lane already works', out)
        self.assertIn('lane OLD-LANE (running', out)
        self.assertNotIn('--branch nightlane/demo-2', out)

    def test_a_stalled_lane_of_that_name_is_handled_as_today(self):
        self.old_lane(landed=False)
        self.record('stalled')
        rc, out = self.dry()
        self.assertEqual(rc, 2, out)
        self.assertIn('lane OLD-LANE (stalled', out)
        self.assertNotIn('--branch nightlane/demo-2', out)


if __name__ == '__main__':
    unittest.main()
