"""v3 U41: `nightlane plan --from-milestone N|TITLE` — one unit per open issue of a GitHub milestone, read with a
fake `gh` (the real API is never called)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, subprocess, sys, tempfile, textwrap, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from nightlane import cli, goalfile, plan  # noqa: E402

MILESTONES = [
    {'number': 2, 'title': 'v1.0', 'description': 'First release.', 'html_url': 'https://github.com/o/r/milestone/2'},
    {'number': 5, 'title': 'Polish', 'description': '', 'html_url': 'https://github.com/o/r/milestone/5'},
]
ISSUES = [
    {'number': 14, 'title': 'Docs for export', 'body': 'Depends on #12, #13\n', 'url': 'https://github.com/o/r/issues/14'},
    {'number': 12, 'title': 'Add --json flag', 'body': 'No deps.\nblocked by #3 (closed)', 'url': 'https://github.com/o/r/issues/12'},
    {'number': 13, 'title': 'CSV   export', 'body': '- depends on: #12', 'url': 'https://github.com/o/r/issues/13'},
]

# A fake `gh`: logs its argv, answers repo view / api milestones / issue list from files in $FAKE_GH_DIR.
FAKE_GH = textwrap.dedent("""\
    #!{py}
    import json, os, sys
    d = os.environ['FAKE_GH_DIR']
    with open(os.path.join(d, 'calls.jsonl'), 'a') as f:
        f.write(json.dumps(sys.argv[1:]) + '\\n')
    a = sys.argv[1:]
    def out(name):
        with open(os.path.join(d, name)) as f:
            sys.stdout.write(f.read())
    if a[:2] == ['repo', 'view']:
        out('repo.json')
    elif a[0] == 'api' and '/milestones' in a[1]:
        out('milestones.json')
    elif a[:2] == ['issue', 'list']:
        out('issues.json')
    else:
        sys.stderr.write('fake gh: unexpected ' + ' '.join(a))
        sys.exit(1)
    """)


def read(path):
    with open(path) as f:
        return f.read()


class FakeGh(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.bin = os.path.join(self.d, 'bin')
        os.makedirs(self.bin)
        gh = os.path.join(self.bin, 'gh')
        with open(gh, 'w') as f:
            f.write(FAKE_GH.format(py=sys.executable))
        os.chmod(gh, 0o755)
        self.data(MILESTONES, ISSUES)
        self.repo = os.path.join(self.d, 'repo')
        os.makedirs(os.path.join(self.repo, 'tests'))
        subprocess.run(['git', 'init', '-q', '-b', 'main', self.repo], check=True)
        self.env = mock.patch.dict(os.environ, {
            'NIGHTLANE_CONFIG': os.devnull, 'FAKE_GH_DIR': self.d,
            'PATH': self.bin + os.pathsep + os.environ.get('PATH', '')})
        self.env.start()
        os.environ.pop('NIGHTLANE_GOAL_DIR', None)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def data(self, milestones, issues, repo='o/r'):
        for name, v in (('milestones.json', milestones), ('issues.json', issues),
                        ('repo.json', {'nameWithOwner': repo} if repo else {})):
            with open(os.path.join(self.d, name), 'w') as f:
                json.dump(v, f)

    def calls(self):
        p = os.path.join(self.d, 'calls.jsonl')
        return [json.loads(ln) for ln in read(p).splitlines()] if os.path.exists(p) else []

    def run_cli(self, *args, cwd=None):
        out, err = io.StringIO(), io.StringIO()
        old = os.getcwd()
        os.chdir(cwd or self.d)
        try:
            with mock.patch.object(sys, 'stderr', err):
                rc = plan.cli(list(args), out=out)
        finally:
            os.chdir(old)
        return rc, out.getvalue(), err.getvalue()


class ReadMilestone(FakeGh):
    def test_by_number_title_and_case(self):
        for ref in ('5', '#5', 'Polish', 'polish'):
            m = plan.read_milestone(ref, 'o/r')
            self.assertEqual((m['number'], m['title'], m['repo']), (5, 'Polish', 'o/r'), ref)
        m = plan.read_milestone('2', 'o/r')
        self.assertEqual([i['number'] for i in m['issues']], [12, 13, 14])  # sorted by number
        self.assertEqual(m['issues'][1]['title'], 'CSV export')  # whitespace folded
        self.assertEqual(m['url'], 'https://github.com/o/r/milestone/2')
        self.assertEqual(self.calls()[-2:], [
            ['api', 'repos/o/r/milestones?state=all&per_page=100'],
            ['issue', 'list', '--repo', 'o/r', '--milestone', 'v1.0', '--state', 'open', '--limit', '500',
             '--json', 'number,title,body,url']])

    def test_repo_from_gh_when_not_given(self):
        m = plan.read_milestone('v1.0', cwd=self.repo)
        self.assertEqual(m['repo'], 'o/r')
        self.assertEqual(self.calls()[0], ['repo', 'view', '--json', 'nameWithOwner'])

    def test_errors(self):
        with self.assertRaisesRegex(ValueError, "no milestone 'nope' in o/r .*#2 'v1.0'"):
            plan.read_milestone('nope', 'o/r')
        with self.assertRaisesRegex(ValueError, 'OWNER/NAME'):
            plan.read_milestone('2', 'not a repo')
        with self.assertRaisesRegex(ValueError, 'wants a milestone'):
            plan.read_milestone(' ', 'o/r')
        self.data(MILESTONES, [])
        with self.assertRaisesRegex(ValueError, 'no open issues'):
            plan.read_milestone('2', 'o/r')
        self.data(MILESTONES, ISSUES, repo=None)
        with self.assertRaisesRegex(ValueError, '--gh-repo'):
            plan.read_milestone('2', cwd=self.repo)
        with mock.patch.object(plan.shutil, 'which', return_value=None):
            with self.assertRaisesRegex(ValueError, 'GitHub CLI'):
                plan.read_milestone('2', 'o/r')
        fail = lambda argv, **kw: subprocess.CompletedProcess(argv, 1, '', 'HTTP 404: Not Found')
        with self.assertRaisesRegex(ValueError, 'gh api milestones failed: HTTP 404'):
            plan.read_milestone('2', 'o/r', runner=fail)
        junk = lambda argv, **kw: subprocess.CompletedProcess(argv, 0, 'not json', '')
        with self.assertRaisesRegex(ValueError, 'printed no JSON'):
            plan.read_milestone('2', 'o/r', runner=junk)

    def test_deps(self):
        self.assertEqual(plan.issue_deps('Depends on #12, #13\nblocked by #3 and #12\nsee #99'), [12, 13, 3])
        self.assertEqual(plan.issue_deps('this depends on nothing'), [])
        self.assertEqual(plan.issue_deps(''), [])


class Cli(FakeGh):
    def test_goal_from_milestone(self):
        rc, out, err = self.run_cli('--from-milestone', 'v1.0', '--repo', self.repo, '--gh-repo', 'o/r')
        self.assertEqual(rc, 0, err)
        goal = os.path.join(self.repo, '.claude/plans/active/NIGHTLANE-milestone-2.md')
        text = read(goal)
        self.assertEqual(plan.validate(text), [])
        g = goalfile.parse_goal(goal)
        self.assertEqual([u['id'] for u in g['units']], ['U1', 'U2', 'U3', 'U4'])
        by = {u['id']: u for u in g['units']}
        self.assertIn('#12 Add --json flag (https://github.com/o/r/issues/12)', by['U1']['title'])
        self.assertEqual(by['U1']['after'], [])  # #3 is not an open issue of the milestone
        self.assertEqual(by['U2']['after'], ['U1'])  # 13 depends on 12
        self.assertEqual(by['U3']['after'], ['U1', 'U2'])  # 14 depends on 12, 13
        self.assertEqual(by['U4']['after'], ['U1', 'U2', 'U3'])  # the final check
        self.assertTrue(all(u['verify'] for u in g['units']))
        self.assertIn('# v1.0', text)
        self.assertIn('milestone #2 of o/r, https://github.com/o/r/milestone/2', text)
        self.assertIn('> First release.', text)
        self.assertIn('4 units, template; ready now: U1', out)
        self.assertTrue(os.path.exists(goal[:-3] + '-PROGRESS.md'))

    def test_repo_owner_name_means_gh_repo(self):
        rc, out, err = self.run_cli('--from-milestone', '#5', '--repo', 'o/r', '--stdout', cwd=self.repo)
        self.assertEqual(rc, 0, err)
        self.assertTrue(out.startswith('# Polish\n'))
        self.assertNotIn(['repo', 'view', '--json', 'nameWithOwner'], self.calls())
        self.assertIn(['api', 'repos/o/r/milestones?state=all&per_page=100'], self.calls())

    def test_gh_repo_default_and_name(self):
        rc, _, err = self.run_cli('--from-milestone', '2', '--repo', self.repo, '--name', 'release')
        self.assertEqual(rc, 0, err)
        self.assertTrue(os.path.exists(os.path.join(self.repo, '.claude/plans/active/NIGHTLANE-release.md')))
        self.assertEqual(self.calls()[0], ['repo', 'view', '--json', 'nameWithOwner'])

    def test_dependency_cycle_writes_nothing(self):
        loop = [{'number': 1, 'title': 'A', 'body': 'depends on #2', 'url': None},
                {'number': 2, 'title': 'B', 'body': 'depends on #1', 'url': None}]
        self.data(MILESTONES, loop)
        rc, _, err = self.run_cli('--from-milestone', '2', '--repo', self.repo)
        self.assertEqual(rc, 1)
        self.assertIn('dependency cycle', err)
        self.assertFalse(os.path.exists(os.path.join(self.repo, '.claude')))

    def test_usage_errors(self):
        self.assertEqual(self.run_cli('--from-milestone', 'nope', '--repo', self.repo)[0], 2)
        rc, _, err = self.run_cli('--from-milestone', '2', '--from-issue', '3', '--repo', self.repo)
        self.assertEqual(rc, 2)
        self.assertIn('one or the other', err)
        rc, _, err = self.run_cli('--repo', self.repo)
        self.assertEqual(rc, 2)
        self.assertIn('--from-milestone', err)

    def test_help_and_docs(self):
        buf = io.StringIO()
        with mock.patch.object(sys, 'stdout', buf):
            cli.main(['help', 'all'])
        self.assertIn('--from-milestone', buf.getvalue())
        for doc in ('docs/reference/cli.md', 'CHANGELOG.md'):
            self.assertIn('--from-milestone', read(os.path.join(ROOT, doc)), doc)


if __name__ == '__main__':
    unittest.main()
