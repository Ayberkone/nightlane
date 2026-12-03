"""W36: a lane whose goal file is gone says so. Its status reads "goal file moved or deleted: <short path>", then
its commits since it started (at most 10, then "… and N more (git log <branch>)"). No "0 units" wording anywhere:
not in the text, not in --pr-body; --json gets `"goal_missing": true`."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, HERE)
from nightlane import report  # noqa: E402
import test_report as base  # noqa: E402

UNIT_WORDS = ('0 units', 'all 0', '0/0', 'no unit', 'unit was ticked', 'units closed', 'units ticked',
              '0 iş', 'iş yok', 'işin hepsi')


class GoalMissing(base.ReportModel):
    def lane_with_commits(self, n_extra=1, branch='nightlane/wave6-gone'):
        repo, start, _ = self.mkrepo()  # two commits after start
        for i in range(n_extra):
            base._w(os.path.join(repo, f'x{i}'), f'{i}\n')
            base.git(repo, 'add', '.')
            base.git(repo, 'commit', '-qm', f'extra change {i}')
        goal = self.lane('GONE', '- [x] U1 a done: abcdef1\n', 'Result: U1 done.\n', repo=repo, start_sha=start,
                         start_units=0, branch=branch)
        os.remove(goal)
        self.lane('HERE', '- [x] U1 a done: abcdef1\n')
        return goal, self.build()

    def test_three_commits_goal_deleted(self):
        goal, r = self.lane_with_commits()
        g = r['GONE']
        self.assertTrue(g['goal_missing'])
        self.assertFalse(r['HERE']['goal_missing'])
        self.assertEqual(g['verdict'], 'goalmissing')
        self.assertEqual(len(g['commits']), 3)
        self.assertTrue(json.loads(json.dumps(g))['goal_missing'])
        short = report.verify.short_path(goal)
        for lang in ('en', 'tr'):
            text = report.render([g], lang, self.now, width=100)
            lane = text.split('\n', 2)[2]  # the lane's lines, without the header
            for word in UNIT_WORDS:
                self.assertNotIn(word, lane, (lang, word, text))
            self.assertIn('extra change 0', text)
            self.assertIn('second change', text)
            self.assertIn('first change', text)
            self.assertNotIn('… and', text)
            self.assertNotIn('… ve', text)
        en = report.render([g], 'en', self.now, width=100)
        self.assertIn(f'goal file moved or deleted: {short}', en)
        self.assertIn('3 commits', en)
        self.assertIn('needs you', en.splitlines()[0])
        body = report.render_pr_body([g], self.now)
        self.assertIn(f'goal file moved or deleted: {short}', body)
        for word in UNIT_WORDS:
            self.assertNotIn(word, body, word)
        self.assertIn('extra change 0', body)

    def test_more_than_ten_commits(self):
        _, r = self.lane_with_commits(n_extra=10)  # 12 commits
        text = report.render([r['GONE']], 'en', self.now, width=100)
        self.assertEqual(sum(' extra change ' in x or x.endswith(' change') for x in text.splitlines()), 10)
        self.assertIn('… and 2 more (git log nightlane/wave6-gone)', text)
        tr = report.render([r['GONE']], 'tr', self.now, width=100)
        self.assertIn('… ve 2 tane daha (git log nightlane/wave6-gone)', tr)

    def test_present_goal_unchanged(self):
        _, r = self.lane_with_commits()
        text = report.render([r['HERE']], 'en', self.now, width=100)
        self.assertIn('done, all 1 units closed'.replace('1 units', '1 unit'), text)
        self.assertNotIn('moved or deleted', text)


if __name__ == '__main__':
    unittest.main()
