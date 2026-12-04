"""v3 U22: the GitHub Action for `nightlane verify` — Markdown renderer, the gha wrapper (inputs, outputs,
job summary, annotations, exit codes), shallow-clone detection, and the action.yml / CI dogfood shape."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, re, shutil, subprocess, sys, tempfile, unittest
import unittest.mock
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
from nightlane import gha, verify  # noqa: E402
from test_verify import Repo, git, write  # noqa: E402


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def parse_outputs(text):
    """Parse a $GITHUB_OUTPUT file the way the runner does (`k=v` and `k<<DELIM … DELIM`)."""
    out, lines, i = {}, text.split('\n'), 0
    while i < len(lines):
        line = lines[i]
        if '<<' in line and ('=' not in line or line.index('<<') < line.index('=')):
            k, delim = line.split('<<', 1)
            j = lines.index(delim, i + 1)
            out[k] = '\n'.join(lines[i + 1:j])
            i = j + 1
            continue
        if '=' in line:
            k, v = line.split('=', 1)
            out[k] = v
        i += 1
    return out


class Markdown(Repo):
    def test_table_rows_and_headline(self):
        a = self.commit('U1 work | with a pipe', {'a.py': 'x = 1\n'})
        self.set_goal(f'- [x] U1 a. done: {a[:7]}\n- [x] U2 b | c. done: deadbee\n- [ ] U3 open\n')
        md = verify.render_markdown(self.audit())
        self.assertIn('### nightlane verify: 1/2 ticks proven by git', md)
        self.assertIn('**1 verified**, **1 claimed**', md)
        self.assertIn('1 open', md)
        self.assertIn('| :white_check_mark: | U1 | VERIFIED | `' + a[:7] + '` U1 work \\| with a pipe |', md)
        row = next(l for l in md.splitlines() if '| U2 |' in l)
        self.assertIn(':x:', row)
        self.assertIn('not a commit in this repo', row)
        for line in md.splitlines():
            if line.startswith('| '):
                self.assertEqual(len(re.findall(r'(?<!\\)\|', line)), 6, line)

    def test_no_ticks_error_and_verify_notes(self):
        self.set_goal('- [ ] U1 a\n')
        self.assertIn('_No ticked units._', verify.render_markdown(self.audit()))
        self.assertIn(':x: cannot read goal file', verify.render_markdown(verify.audit('/nonexistent/GOAL.md')))
        a = self.commit('U1 work', {'a.py': 'x\n'})
        self.set_goal(f'- [x] U1 a. done: {a[:7]}\n  - verify: `false`\n')
        md = verify.render_markdown(self.audit(run_verify_cmds=True))
        self.assertIn('verify failed (exit 1)', md)
        self.assertIn('1 `verify:` command run', md)

    def test_cli_markdown_flag(self):
        a = self.commit('U1 work', {'a.py': 'x\n'})
        self.set_goal(f'- [x] U1 a. done: {a[:7]}\n')
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = verify.cli([self.goal, '--markdown'])
        self.assertEqual(rc, 0)
        self.assertIn('| :white_check_mark: | U1 |', buf.getvalue())
        with redirect_stdout(io.StringIO()), unittest.mock.patch('sys.stderr', io.StringIO()):
            self.assertEqual(verify.cli([self.goal, '--markdown', '--json']), 2)

    def test_shallow_clone_is_detected_and_warned(self):
        a = self.commit('U1 work', {'a.py': 'x\n'})
        self.set_goal(f'- [x] U1 a. done: {a[:7]}\n')
        self.commit('tick U1')
        self.assertFalse(self.audit()['shallow'])
        clone = os.path.join(self.tmp, 'shallow')
        subprocess.run(['git', 'clone', '-q', '--depth', '1', 'file://' + self.repo, clone], check=True,
                       capture_output=True)
        res = verify.audit(os.path.join(clone, 'docs', 'GOAL.md'))
        self.assertTrue(res['shallow'])
        self.assertEqual(res['units'][0]['status'], 'CLAIMED')
        self.assertIn('fetch-depth: 0', verify.render_markdown(res))
        self.assertIn('shallow clone', verify.render(res))


class Wrapper(Repo):
    def setUp(self):
        super().setUp()
        self.runner = os.path.join(self.tmp, 'runner')
        os.makedirs(self.runner)
        self.out = os.path.join(self.runner, 'output')
        self.summary = os.path.join(self.runner, 'summary')

    def env(self, **kw):
        e = {'AP_GOAL': 'docs/GOAL.md', 'GITHUB_WORKSPACE': self.repo, 'RUNNER_TEMP': self.runner,
             'GITHUB_OUTPUT': self.out, 'GITHUB_STEP_SUMMARY': self.summary}
        e.update(kw)
        return e

    def run_main(self, **kw):
        buf = io.StringIO()
        rc = gha.main(self.env(**kw), out=buf)
        return rc, buf.getvalue()

    def test_all_proven_writes_summary_and_outputs(self):
        a = self.commit('U1 work', {'a.py': 'x\n'})
        self.set_goal(f'- [x] U1 a. done: {a[:7]}\n- [ ] U2 b\n')
        rc, log = self.run_main()
        self.assertEqual(rc, 0)
        self.assertIn('✓ VERIFIED U1', log)
        self.assertIn('| :white_check_mark: | U1 |', read(self.summary))
        o = parse_outputs(read(self.out))
        self.assertEqual((o['ok'], o['verified'], o['claimed'], o['open'], o['shallow']),
                         ('true', '1', '0', '1', 'false'))
        self.assertEqual(o['comment'].strip(), read(self.summary).strip())
        self.assertEqual(read(o['comment-file']), read(self.summary))
        self.assertEqual(json.loads(read(o['json-file']))['summary']['verified'], 1)

    def test_claimed_fails_and_annotates_unless_fail_on_claimed_false(self):
        self.set_goal('- [x] U1 a. done: deadbee\n- [x] Plain, tick\n')
        rc, log = self.run_main()
        self.assertEqual(rc, 1)
        self.assertIn('::warning file=docs/GOAL.md,title=CLAIMED U1::sha deadbee is not a commit', log)
        self.assertIn('title=CLAIMED Plain%2C tick::', log)
        self.assertEqual(parse_outputs(read(self.out))['ok'], 'false')
        os.remove(self.out)
        rc, _ = self.run_main(AP_FAIL_ON_CLAIMED='false')
        self.assertEqual(rc, 0)
        self.assertEqual(parse_outputs(read(self.out))['claimed'], '2')

    def test_run_verify_and_timeout_inputs(self):
        a = self.commit('U1 work', {'a.py': 'x\n'})
        self.set_goal(f'- [x] U1 a. done: {a[:7]}\n  - verify: `test -f a.py`\n')
        rc, _ = self.run_main(AP_RUN_VERIFY='true', AP_TIMEOUT='30')
        self.assertEqual(rc, 0)
        self.assertIn('verify passed', read(self.summary))
        self.set_goal(f'- [x] U1 a. done: {a[:7]}\n  - verify: `test -f missing.py`\n')
        self.assertEqual(self.run_main(AP_RUN_VERIFY='false')[0], 0)
        self.assertEqual(self.run_main(AP_RUN_VERIFY='true')[0], 1)

    def test_bad_inputs_exit_2(self):
        for kw, msg in (({'AP_GOAL': ''}, 'no plan found'),  # easy-verify U4: empty goal → found like verify
                        ({'AP_RUN_VERIFY': 'maybe'}, 'run-verify must be true or false'),
                        ({'AP_FAIL_ON_CLAIMED': 'nope'}, 'fail-on-claimed must be true or false'),
                        ({'AP_TIMEOUT': 'soon'}, 'timeout must be a number'),
                        ({'AP_GOAL': 'docs/MISSING.md'}, 'cannot read goal file')):
            rc, log = self.run_main(**kw)
            self.assertEqual(rc, 2, kw)
            self.assertIn('::error title=nightlane verify::', log)
            self.assertIn(msg, log)

    def test_write_output_multiline_and_escaping(self):
        p = os.path.join(self.runner, 'o')
        gha.write_output(p, 'a', 'one')
        gha.write_output(p, 'b', 'line1\nline2')
        self.assertEqual(parse_outputs(read(p)), {'a': 'one', 'b': 'line1\nline2'})
        self.assertEqual(gha._esc_data('50%\nx'), '50%25%0Ax')
        self.assertEqual(gha._esc_prop('a:b,c'), 'a%3Ab%2Cc')


def action_text():
    return read(os.path.join(ROOT, 'action.yml'))


class ActionShape(Repo):
    def test_inputs_outputs_and_step(self):
        t = action_text()
        self.assertIn('using: composite', t)
        for name, default in (('goal', None), ('repo', "''"), ('run-verify', "'false'"),
                              ('fail-on-claimed', "'true'"), ('timeout', "'300'")):
            self.assertRegex(t, rf'\n  {name}:\n')
            self.assertIn(f'AP_{name.upper().replace("-", "_")}: ${{{{ inputs.{name} }}}}', t)
            if default:
                self.assertRegex(t, rf'\n  {name}:\n(    .*\n)*?    default: {re.escape(default)}\n')
        self.assertRegex(t, r'\n  goal:\n(    .*\n)*?    required: false\n')  # easy-verify U4: may be empty
        for o in ('ok', 'verified', 'claimed', 'open', 'suspicious', 'shallow', 'comment', 'comment-file',
                  'json-file'):
            self.assertIn(f'  {o}:\n', t)
            self.assertIn(f'value: ${{{{ steps.verify.outputs.{o} }}}}', t)
        run_lines = re.findall(r'\n\s+run: (.*)', t)
        self.assertEqual(len(run_lines), 1)
        self.assertNotIn('${{', run_lines[0], 'inputs must reach the shell via env, not interpolation')
        self.assertIn('shell: bash', t)
        for line in t.splitlines():
            self.assertNotIn('\t', line)

    def test_shell_harness_runs_the_step_from_a_foreign_workspace(self):
        """Run the action's `run:` line with bash the way the runner does: cwd is the workspace (which holds a
        decoy `nightlane/` package), GITHUB_ACTION_PATH is this checkout, inputs arrive as AP_* env."""
        a = self.commit('U1 work', {'a.py': 'x\n'})
        self.set_goal(f'- [x] U1 a. done: {a[:7]}\n- [x] U2 b. done: deadbee\n')
        write(os.path.join(self.repo, 'nightlane', '__init__.py'), 'raise SystemExit("decoy imported")\n')
        write(os.path.join(self.repo, 'nightlane', 'gha.py'), 'raise SystemExit("decoy imported")\n')
        run = re.search(r'\n\s+run: (.*)', action_text()).group(1)
        runner = os.path.join(self.tmp, 'runner')
        os.makedirs(runner)
        env = {k: v for k, v in os.environ.items() if not k.startswith(('AP_', 'GITHUB_'))}
        env.update(GITHUB_ACTION_PATH=ROOT, GITHUB_WORKSPACE=self.repo, RUNNER_TEMP=runner,
                   GITHUB_OUTPUT=os.path.join(runner, 'out'), GITHUB_STEP_SUMMARY=os.path.join(runner, 'sum'),
                   AP_GOAL='docs/GOAL.md', AP_REPO='', AP_RUN_VERIFY='false', AP_FAIL_ON_CLAIMED='true',
                   AP_TIMEOUT='300')
        r = subprocess.run(['bash', '-e', '-c', run], cwd=self.repo, env=env, capture_output=True, text=True,
                           timeout=60)
        self.assertNotIn('decoy', r.stdout + r.stderr)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        o = parse_outputs(read(os.path.join(runner, 'out')))
        self.assertEqual((o['verified'], o['claimed']), ('1', '1'))
        env['AP_FAIL_ON_CLAIMED'] = 'false'
        r = subprocess.run(['bash', '-e', '-c', run], cwd=self.repo, env=env, capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class Dogfood(unittest.TestCase):
    def test_ci_runs_the_action_on_the_example_goal_with_full_history(self):
        ci = read(os.path.join(ROOT, '.github', 'workflows', 'ci.yml'))
        self.assertIn('uses: ./', ci)
        self.assertIn('goal: examples/goal-template.md', ci)
        self.assertIn('fetch-depth: 0', ci)

    def test_docs_example_matches_the_inputs(self):
        doc = read(os.path.join(ROOT, 'docs', 'reference', 'github-action.md'))
        self.assertIn('fetch-depth: 0', doc)
        for name in ('goal', 'repo', 'run-verify', 'fail-on-claimed', 'timeout', 'comment-file'):
            self.assertIn(f'`{name}`', doc)


if __name__ == '__main__':
    unittest.main()
