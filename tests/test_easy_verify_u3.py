"""Easy-verify U3: a CLAIMED tick with no commit is explained once per run, not per line, in words a stranger gets
(`To prove a tick: put its commit on the line (done: <sha>) or commit with the item's text as the subject.`), and
`--json` says how each tick was matched (`match`: "sha" | "id-subject" | "text" | null) and lists near matches
(`maybe`)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, sys, unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from test_verify import Repo, write  # noqa: E402
from nightlane import verify  # noqa: E402

PLAIN = 'To prove a tick: put its commit on the line (done: <sha>) or commit with the item\'s text as the subject.'


def run(fn, *args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = fn(*args)
    return rc, out.getvalue(), err.getvalue()


class PlainPlan(Repo):
    def setUp(self):
        super().setUp()
        self.plan = os.path.join(self.repo, 'PLAN.md')
        write(self.plan, '# plan\n- [ ] Add a --json flag\n- [ ] Write the docs page\n- [ ] Add a yaml output\n')
        self.commit('add plan')

    def tick(self, *items):
        write(self.plan, '# plan\n' + ''.join(f'- [x] {t}\n' for t in items))

    def test_the_hint_is_said_once_for_several_claimed_ticks(self):
        self.commit('Add a --json flag', {'cli.py': 'json\n'})
        self.tick('Add a --json flag', 'Write the docs page', 'Add a yaml output')
        rc, out, _ = run(verify.cli, [self.plan])
        self.assertEqual(rc, 1)
        self.assertEqual(out.count('To prove a tick'), 1)
        self.assertIn(PLAIN, out)
        lines = out.splitlines()
        hint = lines.index(PLAIN)
        last_row = max(i for i, l in enumerate(lines) if l.startswith('✗ CLAIMED'))
        self.assertGreater(hint, last_row)  # after the rows, where the stranger has just read them
        self.assertTrue(lines[-1].startswith('1/3 ticks proven by git, 2 only claimed'))

    def test_no_hint_when_every_tick_is_proven(self):
        self.commit('Add a --json flag', {'cli.py': 'json\n'})
        self.tick('Add a --json flag')
        rc, out, _ = run(verify.cli, [self.plan])
        self.assertEqual(rc, 0)
        self.assertNotIn('To prove a tick', out)

    def test_no_hint_when_the_claimed_tick_has_a_commit(self):
        old = self.old[:7]
        self.tick(f'Add a --json flag done: {old}')
        rc, out, _ = run(verify.cli, [self.plan])
        self.assertEqual(rc, 1)
        self.assertIn('predates', out)
        self.assertNotIn('To prove a tick', out)  # it has a sha; the reason on its line says what is wrong

    def test_json_match_and_maybe(self):
        text = self.commit('Add a --json flag', {'cli.py': 'json\n'})
        near = self.commit('Write the docs page for the cli', {'docs.md': 'd\n'})
        sha = self.commit_sha('yaml', {'y.py': 'y\n'}, 7)
        self.tick('Add a --json flag', 'Write the docs page', f'Add a yaml output done: {sha}')
        rc, out, _ = run(verify.cli, [self.plan, '--json'])
        self.assertEqual(rc, 1)
        rows = {r['title'].split(' done:')[0]: r for r in json.loads(out)['units']}
        self.assertEqual(rows['Add a --json flag']['match'], 'text')
        self.assertEqual(rows['Add a --json flag']['commit']['sha'], text[:12])
        self.assertEqual(rows['Add a yaml output']['match'], 'sha')
        self.assertIsNone(rows['Write the docs page']['match'])
        self.assertEqual(rows['Write the docs page']['maybe'],
                         [{'sha': near[:12], 'subject': 'Write the docs page for the cli'}])
        self.assertEqual(rows['Add a --json flag']['maybe'], [])
        self.assertNotIn('To prove a tick', out)  # --json stays data only

    def test_markdown_says_it_once_too(self):
        self.tick('Write the docs page', 'Add a yaml output')
        rc, out, _ = run(verify.cli, [self.plan, '--markdown'])
        self.assertEqual(rc, 1)
        self.assertEqual(out.count('To prove a tick'), 1)
        self.assertIn('To prove a tick: put its commit on the line (`done: <sha>`) or commit with the item\'s text '
                      'as the subject.', out)  # in backticks: a bare <sha> is an HTML tag to GitHub


class GoalWithIds(Repo):
    def test_the_hint_names_the_id_way(self):
        self.set_goal('- [x] U1 a\n- [x] U2 b\n')
        rc, out, _ = run(verify.cli, [self.goal])
        self.assertEqual(rc, 1)
        self.assertEqual(out.count('To prove a tick'), 1)
        self.assertIn('To prove a tick: put its commit on the line (done: <sha>) or start the commit subject with '
                      'its id (feat: U1 …).', out)

    def test_json_match_for_ids(self):
        a = self.commit('feat: U1 the thing', {'a.py': '1\n'})
        b = self.commit_sha('other', {'b.py': '2\n'}, 7)
        alt = self.commit_sha('third', {'c.py': '3\n'}, 8)
        self.set_goal(f'- [x] U1 a\n- [x] U2 b. done: {b}\n- [x] U3 c (commit {alt})\n- [x] U4 d\n')
        rows = {r['id']: r for r in verify.audit(self.goal)['units']}
        self.assertEqual(rows['U1']['match'], 'id-subject')
        self.assertEqual(rows['U1']['commit']['sha'], a[:12])
        self.assertEqual(rows['U2']['match'], 'sha')
        self.assertEqual(rows['U3']['match'], 'sha')  # another notation is still a sha on the line
        self.assertIsNone(rows['U4']['match'])
        self.assertEqual(rows['U1']['matched'], 'subject')  # the older key keeps its meaning

    def test_old_reasons_are_unchanged(self):
        self.set_goal('- [x] U1 a\n')
        self.assertIn('add `done: <sha>`', verify.audit(self.goal)['units'][0]['reason'])


if __name__ == '__main__':
    unittest.main()
