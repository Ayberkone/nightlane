"""A `done: <sha>` quoted inside a unit (a review finding copied into its title) is never that unit's tick.

Seen in use (17 Dec): a lane ticked R2 `done: b140bd8`, but R2's title was a review finding that quoted
"nightlane rejected `done: bff2c46`". goalfile took the FIRST `done:` anywhere in the unit, so the tick gate checked
bff2c46 (a goal-file-only commit) and rejected the tick, and the untick then cut the quote out of the title
("rejected ` because …"). The unit's own note is the `done: <sha>` at the end of its checkbox line (or of its last
wrapped title line, or a body line holding only the note); only a unit without one falls back to the first match.
review.add_units never writes a finding's `done: <sha>` in a form that parses as a tick."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, os, shutil, subprocess, tempfile, unittest  # noqa: E402
from contextlib import redirect_stderr, redirect_stdout  # noqa: E402

from nightlane import goalfile, report, review, rules, settle, verify  # noqa: E402

TODAY = '2026-12-17'
QUOTED, REAL = 'bff2c46', 'b140bd8'
FINDING = ('U5 is not ticked. nightlane rejected `done: {q}` because that commit only changes the goal and '
           'progress files (plans/G.md:33)')
TITLE = 'R2 Review finding: ' + FINDING


def git(repo, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.com', GIT_COMMITTER_NAME='t',
               GIT_COMMITTER_EMAIL='t@example.com')
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True,
                          timeout=_fsutil.scaled(30), env=env).stdout.strip()


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)


def unit_of(text, uid):
    return next(u for u in goalfile.parse_goal_text(text)['units'] if u['id'] == uid)


def tmpdir(case):
    d = os.path.realpath(tempfile.mkdtemp(prefix='nl-tick-quote-'))
    case.addCleanup(shutil.rmtree, d, True)
    return d


class OwnNoteWins(unittest.TestCase):
    """goalfile's parse: the tick note the unit itself carries, not a sha quoted earlier in its text."""

    def sha(self, text, uid='R2'):
        return unit_of(text, uid)['sha']

    def test_the_note_at_the_end_of_the_checkbox_line_wins(self):
        text = f'# g\n\n## Units\n\n- [x] {TITLE.format(q=QUOTED)} done: {REAL}\n  - AC: fixed\n'
        self.assertEqual(self.sha(text), REAL)

    def test_a_wrapped_title_has_its_note_on_its_last_line(self):
        text = (f'- [x] R2 Review finding: U5 is not ticked. nightlane rejected `done: {QUOTED}` because\n'
                f'  that commit only changes the goal and progress files. done: {REAL}\n  - AC: fixed\n')
        self.assertEqual(self.sha(text), REAL)

    def test_a_body_line_holding_only_the_note_beats_a_quote_above_it(self):
        text = (f'- [x] R2 Review finding: the gate read the wrong sha\n'
                f'  - AC: fixed, with a test that shows it — it read done: {QUOTED} from the title\n'
                f'  - done: {REAL}\n')
        self.assertEqual(self.sha(text), REAL)

    def test_a_quoted_already_done_does_not_make_the_tick_already_done(self):
        text = f'- [x] R2 Review finding: the lane wrote `already done: {QUOTED}` for new work done: {REAL}\n'
        u = unit_of(text, 'R2')
        self.assertEqual(u['sha'], REAL)
        self.assertFalse(u['already'])

    def test_the_own_already_done_note_still_counts(self):
        u = unit_of(f'- [x] U3 Work another lane did. already done: {REAL}\n', 'U3')
        self.assertEqual(u['sha'], REAL)
        self.assertTrue(u['already'])

    def test_without_an_own_note_the_first_match_still_counts(self):
        self.assertEqual(self.sha('- [x] U5 Title. done: abc1234 — after: U4\n', 'U5'), 'abc1234')
        self.assertEqual(self.sha('- [x] U5 Title. done: `abc1234`\n', 'U5'), 'abc1234')
        self.assertEqual(self.sha('- [x] U5 Title (done: abc1234).\n', 'U5'), 'abc1234')
        self.assertEqual(self.sha('- [x] U5 Title. done: abc1234, tests def5678.\n', 'U5'), 'abc1234')

    def test_a_quote_in_code_that_ends_the_title_is_not_the_note(self):
        text = f'- [x] R2 Review finding: the gate read `done: {QUOTED}`\n  - AC: fixed\n  - done: {REAL}\n'
        self.assertEqual(self.sha(text), REAL)


class CheckboxLineNoteUnderAWrappedLine(unittest.TestCase):
    """Review round 1: the tick note ends the checkbox line (the HARD RULE format, and where nightlane's writers put
    it) while a plain line wraps under it. That note is the tick, not a `done:` quoted earlier on the line; and a
    note followed by more text (`— after: U4`, `**…**`) beats a quote before it."""

    def setUp(self):
        self.goal = os.path.join(tmpdir(self), 'G.md')
        self.lines = [f'- [x] R2 Finding: rejected `done: {QUOTED}` because x. done: {REAL}',
                      '  that commit only changes the goal file', '  - AC: fixed']
        write(self.goal, '# g\n\n## Units\n\n' + '\n'.join(self.lines) + '\n')

    def test_the_checkbox_line_note_is_the_tick(self):
        self.assertEqual(unit_of(read(self.goal), 'R2')['sha'], REAL)
        kept, shas = goalfile.drop_notes(self.lines)
        self.assertEqual(shas, [REAL])
        self.assertEqual(kept, [f'- [x] R2 Finding: rejected `done: {QUOTED}` because x.', *self.lines[1:]])

    def test_the_gate_untick_keeps_the_quote_and_names_the_tick(self):
        fail = [{'unit': 'R2', 'ok': False, 'checks': [(False, 'tests', 'broke')]}]
        self.assertEqual(rules.apply(self.goal, fail, TODAY)[0]['action'], 'rejected')
        self.assertEqual(read(self.goal).splitlines()[4:],
                         [f'- [ ] R2 Finding: rejected `done: {QUOTED}` because x.', *self.lines[1:],
                          f'  - REJECTED(nightlane): tests: broke (at {REAL}) — {TODAY}'])

    def test_reject_names_the_ticks_sha(self):
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(settle.reject(self.goal, 'R2', 'no', today=TODAY), 0)
        self.assertIn(f'its sha {REAL} dropped', out.getvalue())
        self.assertNotIn(QUOTED, out.getvalue())
        self.assertIn(f'- [ ] R2 Finding: rejected `done: {QUOTED}` because x.\n', read(self.goal))

    def test_a_note_followed_by_more_text_beats_an_earlier_quote(self):
        for tail in (' — after: U4', ' model:opus', ' (verified)'):
            for quote in (f'`done: {QUOTED}`', f'done: {QUOTED}'):
                line = f'- [x] R2 Finding: rejected {quote} because x. done: {REAL}{tail}'
                self.assertEqual(unit_of(line + '\n', 'R2')['sha'], REAL, line)
                kept, shas = goalfile.drop_notes([line])
                self.assertEqual((shas, kept), ([REAL], [f'- [x] R2 Finding: rejected {quote} because x.{tail}']))
        bold = f'- [x] R2 Finding: rejected `done: {QUOTED}` because x. **done: {REAL}**\n'
        self.assertEqual(unit_of(bold, 'R2')['sha'], REAL)

    def test_quote_done_writes_one_blank_each_side(self):
        self.assertEqual(goalfile.quote_done(f'done:{QUOTED} and DONE:  `{REAL}`'),
                         f'done - {QUOTED} and DONE - `{REAL}`')


def short(repo, rev='HEAD', n=7):
    """The commit's n-char short sha, amended until it has a digit (an all-letter short sha is not read as one)."""
    sha = git(repo, 'rev-parse', rev)
    for i in range(1, 50):  # about 1 in 1000 short shas has no digit: one amend almost always does
        if any(ch.isdigit() for ch in sha[:n]):
            return sha[:n]
        git(repo, 'commit', '-q', '--amend', '--allow-empty', '-m', f"{git(repo, 'log', '-1', '--format=%s')} {i}")
        sha = git(repo, 'rev-parse', 'HEAD')
    raise AssertionError(f'no short sha with a digit after 49 amends: {sha}')


class LaneRepo(unittest.TestCase):
    """A lane repo like the one seen: the quoted sha is a real commit that only changes the goal file, the tick's
    sha is the code commit after it."""

    def setUp(self):
        self.repo = os.path.join(tmpdir(self), 'repo')
        os.makedirs(self.repo)
        git(self.repo, 'init', '-q', '-b', 'nightlane/quote')
        git(self.repo, 'config', 'commit.gpgsign', 'false')
        git(self.repo, 'config', 'core.hooksPath', os.devnull)
        git(self.repo, 'config', 'user.name', 't')
        git(self.repo, 'config', 'user.email', 't@example.com')
        self.goal = os.path.join(self.repo, 'plans', 'G.md')
        self.rel = os.path.join('plans', 'G.md')
        write(self.goal, '# g\n\n## Units\n\n- [ ] U1 First.\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'goal')
        self.start = git(self.repo, 'rev-parse', 'HEAD')
        write(self.goal, '# g\n\n## Units\n\n- [x] U1 First. done: 0000000\n')
        git(self.repo, 'commit', '-qam', 'plan: U1 ticked')
        self.quoted = short(self.repo)
        write(os.path.join(self.repo, 'app.py'), 'x = 1\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'fix: R2 the tick points at the code commit')
        self.real = short(self.repo)

    def ticked(self):
        return f'# g\n\n## Units\n\n- [x] {TITLE.format(q=self.quoted)} done: {self.real}\n  - AC: fixed\n'

    def test_the_gate_checks_the_ticks_own_commit(self):
        write(self.goal, self.ticked())
        u = unit_of(read(self.goal), 'R2')
        ok, rule, detail = rules.check_commit(self.repo, u, self.rel, since=self.start)
        self.assertTrue(ok, detail)
        self.assertEqual(rule, 'commit')
        self.assertIn(self.real, detail)
        ci, why = rules.resolve(self.repo, u, since=self.start)
        self.assertTrue(ci and ci['sha'].startswith(self.real), why)

    def test_verify_proves_the_unit_by_its_own_commit(self):
        write(self.goal, self.ticked())
        row = next(r for r in verify.audit(self.goal, self.repo)['units'] if r['id'] == 'R2')
        self.assertTrue(row['sha'].startswith(self.real), row)
        self.assertEqual(row['status'], 'VERIFIED', row)
        self.assertEqual(row['flags'], [], row)  # never "only touches the goal/progress files" (the quoted commit)

    def test_accept_on_a_ticked_unit_rewrites_its_note_in_place(self):
        write(self.goal, f'# g\n\n## Units\n\n- [x] U5 Title. done: {self.quoted} — after: U4\n')
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(settle.accept(self.goal, 'U5', self.real, today=TODAY), 0)
        self.assertEqual(read(self.goal).splitlines()[4], f'- [x] U5 Title. done: {self.real} — after: U4')

    def test_accept_ticks_at_the_end_and_keeps_the_quote(self):
        title = TITLE.format(q=self.quoted)
        write(self.goal, f'# g\n\n## Units\n\n- [ ] {title}\n'
                         f'  - REJECTED(nightlane): commit: commit {self.quoted} only changes the goal and progress '
                         f'files (at {self.quoted}) — {TODAY}\n')
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(settle.accept(self.goal, 'R2', self.real, today=TODAY), 0)
        lines = read(self.goal).splitlines()
        self.assertEqual(lines[4], f'- [x] {title} done: {self.real}')
        self.assertEqual(unit_of(read(self.goal), 'R2')['sha'], self.real)


class UntickKeepsTheQuote(unittest.TestCase):
    """The gate's untick and `nightlane reject` drop only the unit's own note: the quote stays, word for word."""

    def setUp(self):
        self.goal = os.path.join(tmpdir(self), 'G.md')
        self.title = TITLE.format(q=QUOTED)
        write(self.goal, f'# g\n\n## Units\n\n- [x] {self.title} done: {REAL}\n  - AC: fixed\n')

    def test_the_gate_untick_names_the_ticks_sha_and_keeps_the_title(self):
        fail = [{'unit': 'R2', 'ok': False, 'checks': [(False, 'tests', 'broke')]}]
        self.assertEqual(rules.apply(self.goal, fail, TODAY)[0]['action'], 'rejected')
        self.assertEqual(read(self.goal), f'# g\n\n## Units\n\n- [ ] {self.title}\n  - AC: fixed\n'
                                          f'  - REJECTED(nightlane): tests: broke (at {REAL}) — {TODAY}\n')

    def test_reject_drops_only_the_own_note(self):
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(settle.reject(self.goal, 'R2', 'no', today=TODAY), 0)
        self.assertEqual(read(self.goal), f'# g\n\n## Units\n\n- [ ] {self.title}\n  - rejected {TODAY}: no\n'
                                          f'  - AC: fixed\n')
        self.assertIn(f'its sha {REAL} dropped', out.getvalue())
        self.assertNotIn(QUOTED, out.getvalue())

    def test_the_gate_untick_keeps_a_quote_in_the_body(self):
        ac = f'  - AC: fixed, with a test that shows it read done: {QUOTED} from the title'
        write(self.goal, f'# g\n\n## Units\n\n- [x] R2 The gate read the wrong sha. done: {REAL}\n{ac}\n')
        fail = [{'unit': 'R2', 'ok': False, 'checks': [(False, 'tests', 'broke')]}]
        self.assertEqual(rules.apply(self.goal, fail, TODAY)[0]['action'], 'rejected')
        self.assertEqual(read(self.goal), f'# g\n\n## Units\n\n- [ ] R2 The gate read the wrong sha.\n{ac}\n'
                                          f'  - REJECTED(nightlane): tests: broke (at {REAL}) — {TODAY}\n')


class ReportProves(unittest.TestCase):
    """The report proves the unit by its own `done: <sha>`, so a quoted sha never turns it into a CLAIMED row."""

    def test_proof_and_row_use_the_ticks_sha(self):
        g = goalfile.parse_goal_text(f'# g\n\n## Units\n\n- [x] {TITLE.format(q=QUOTED)} done: {REAL}\n')
        full = REAL + '0' * 33
        rows = [{'sha': full, 'subject': 'fix: R2 the tick points at the code commit'}]
        st = {'start_units': 0}
        pf = report.proof(st, g, rows)
        self.assertEqual(pf['proven'], ['R2'])
        self.assertEqual(pf['unproven'], [])
        unit = report.run_unit_rows(st, pf, rows, pf['proven'], set())[0]
        self.assertEqual(unit['status'], 'VERIFIED')
        self.assertEqual(unit['commit']['sha'], full)


class AddUnitsNeverWriteATick(unittest.TestCase):
    """A must-fix finding that quotes `done: <sha>` becomes an R unit with no tick note in it; the sha stays readable."""

    def setUp(self):
        self.goal = os.path.join(tmpdir(self), 'G.md')
        write(self.goal, '# g\n\n## Units\n\n- [x] U1 First. done: abc1234\n')
        found = [{'kind': 'must-fix', 'where': 'plans/G.md:33', 'what': FINDING.format(q=QUOTED),
                  'why': f'the gate read done: {QUOTED}; tick U5 with done: `{REAL}` instead'}]
        self.assertEqual(review.add_units(self.goal, found, 1, TODAY), ['R1'])

    def r1_lines(self):
        lines = read(self.goal).splitlines()
        at = next(i for i, ln in enumerate(lines) if ln.startswith('- [ ] R1 '))
        return lines[at:]

    def test_the_new_unit_has_no_done_note(self):
        u = unit_of(read(self.goal), 'R1')
        self.assertIsNone(u['sha'])
        self.assertFalse(u['done'])
        for ln in self.r1_lines():
            self.assertIsNone(goalfile.DONE_RE.search(ln), ln)
            self.assertIsNone(goalfile.ALREADY_RE.search(ln), ln)

    def test_the_quoted_shas_stay_readable(self):
        text = '\n'.join(self.r1_lines())
        self.assertIn(QUOTED, self.r1_lines()[0])
        self.assertIn(REAL, text)
        self.assertIn('because that commit only changes the goal', text)

    def test_ticked_later_it_resolves_to_its_own_commit(self):
        text = read(self.goal).replace('- [ ] R1 ', '- [x] R1 ')
        lines = text.split('\n')
        at = next(i for i, ln in enumerate(lines) if ln.startswith('- [x] R1 '))
        lines[at] += ' done: 1234abc'
        self.assertEqual(unit_of('\n'.join(lines), 'R1')['sha'], '1234abc')


class OtherCopiersQuoteDone(unittest.TestCase):
    """Every other writer that copies outside text into a unit (the owner's reject reason, the gate's rejection
    detail, an issue task in a new plan) writes its `done: <sha>` as `done - <sha>`: readable, never a tick."""

    def assertNoTick(self, lines):
        for ln in lines:
            self.assertIsNone(goalfile.DONE_RE.search(ln), ln)
            self.assertIsNone(goalfile.ALREADY_RE.search(ln), ln)

    def test_quote_done_keeps_the_sha_its_case_and_its_code_marks(self):
        self.assertEqual(goalfile.quote_done(f'Done: `{REAL}` and already done: {QUOTED}.'),
                         f'Done - `{REAL}` and already done - {QUOTED}.')
        self.assertEqual(goalfile.quote_done('done: soon, no sha'), 'done: soon, no sha')
        self.assertEqual(goalfile.quote_done(None), '')

    def test_a_reject_reason_that_quotes_a_tick_is_no_tick(self):
        goal = os.path.join(tmpdir(self), 'G.md')
        write(goal, f'# g\n\n## Units\n\n- [x] U5 Fifth. done: {REAL}\n  - AC: fixed\n')
        with redirect_stdout(io.StringIO()):
            self.assertEqual(settle.reject(goal, 'U5', f'tick it with done: {QUOTED} instead', today=TODAY), 0)
        text = read(goal)
        self.assertIn(f'  - rejected {TODAY}: tick it with done - {QUOTED} instead\n', text)
        u = unit_of(text, 'U5')
        self.assertFalse(u['done'])
        self.assertIsNone(u['sha'])
        self.assertNoTick(text.splitlines())

    def test_the_gate_rejection_detail_that_quotes_a_tick_is_no_tick(self):
        goal = os.path.join(tmpdir(self), 'G.md')
        write(goal, f'# g\n\n## Units\n\n- [x] U5 Fifth. done: {REAL}\n')
        fail = [{'unit': 'U5', 'ok': False, 'checks': [(False, 'tests', f'the parent done: `{QUOTED}` broke')]}]
        self.assertEqual(rules.apply(goal, fail, TODAY)[0]['action'], 'rejected')
        text = read(goal)
        self.assertIn(f'REJECTED(nightlane): tests: the parent done - `{QUOTED}` broke (at {REAL})', text)
        self.assertIsNone(unit_of(text, 'U5')['sha'])
        self.assertNoTick(text.splitlines())

    def test_an_issue_task_that_quotes_a_tick_is_no_tick(self):
        from nightlane import plan
        issue = {'title': 'Fix it', 'number': 3,
                 'body': f'- [ ] Revert the tick done: {QUOTED}\n- [ ] Fix the gate (already done: {REAL}?)'}
        text = plan.render('', 'make test', issue=issue)
        units = [ln for ln in text.splitlines() if goalfile.CHECK_RE.match(ln)]
        self.assertIn(f'Revert the tick done - {QUOTED}', units[0])
        self.assertIn(f'already done - {REAL}', units[1])
        self.assertNoTick(units)
        self.assertEqual([(u['done'], u['sha']) for u in goalfile.parse_goal_text(text)['units']],
                         [(False, None)] * 3)


if __name__ == '__main__':
    unittest.main()
