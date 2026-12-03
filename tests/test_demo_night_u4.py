"""fix-demo-night U4: the demo's morning (docs/launch/demo-story.md).

One report across all the demo's lanes whose headline says what git proves (N of M units VERIFIED by git), how many
lanes are ready to land and what waits for you; then `nightlane status` listing every lane. "Land it" only on the
two lanes ready to merge."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, os, re, shutil, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import demo, i18n, report  # noqa: E402


def lane(name, units, total, outcome, questions=(), landed=None, git=True):
    return {'goal_name': name, 'title': name, 'verdict': 'done', 'questions': list(questions),
            'verified': {'git': git, 'units': list(units)}, 'claimed': {'total': total, 'unproven': []},
            'outcome': outcome, 'landed': landed}


class Headline(unittest.TestCase):
    W = report.WORDS['en']

    def test_several_lanes_say_what_git_proves_and_what_is_ready(self):
        rs = [lane('fix-rounding', ['U1', 'U2'], 2, 'r_ready'), lane('add-discount', ['U1', 'U2', 'U3'], 3, 'r_ready'),
              lane('docs-tests', ['U1', 'U2'], 3, 'r_needs_q', questions=['U3: which name?'])]
        rs[2]['verdict'] = 'owner'
        s = report.summary(rs, self.W)
        self.assertIn('3 lanes, 1 needs you: docs-tests', s)
        self.assertIn('7 of 8 units VERIFIED by git', s)
        self.assertIn('2 ready to land', s)

    def test_one_lane_keeps_the_short_headline(self):
        s = report.summary([lane('a', ['U1'], 1, 'r_ready')], self.W)
        self.assertEqual(s, '1 lane, none needs you')

    def test_a_landed_lane_is_not_ready_to_land_again(self):
        rs = [lane('a', ['U1'], 1, 'r_ready', landed={'into': 'main', 'sha': 'abc1234'}),
              lane('b', ['U1'], 2, 'r_partial')]
        s = report.summary(rs, self.W)
        self.assertIn('2 of 3 units VERIFIED by git', s)
        self.assertNotIn('ready to land', s)

    def test_lanes_without_git_count_no_proof(self):
        rs = [lane('a', ['U1'], 1, 'r_ready', git=False), lane('b', [], 2, 'r_partial', git=False)]
        self.assertIn('0 of 3 units VERIFIED by git', report.summary(rs, self.W))

    def test_turkish_strings_in_step(self):
        for k in ('report.sum_proof', 'report.sum_ready'):
            self.assertIn(k, i18n.STRINGS['en'])
            self.assertIn(k, i18n.STRINGS['tr'])
        s = report.summary([lane('a', ['U1'], 1, 'r_ready'), lane('b', ['U1'], 1, 'r_ready')], report.WORDS['tr'])
        self.assertIn('2 işin 2 tanesi', s)


class DemoMorning(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp())
        out = io.StringIO()
        cls.rc = demo.run(os.path.join(cls.tmp, 'demo'), out=out, pace=0, lanes=3)
        cls.out = out.getvalue()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, True)

    def test_exit_ok(self):
        self.assertEqual(self.rc, 0, self.out)

    def test_one_report_headline_across_the_lanes(self):
        heads = [x for x in self.out.splitlines() if x.startswith(report.WORDS['en']['title'])]
        self.assertEqual(len(heads), 1, self.out)
        self.assertRegex(heads[0], r'3 lanes, 1 needs you: NIGHTLANE-docs-tests\.md · 7 of 8 units VERIFIED by git '
                                   r'· 2 ready to land')

    def test_land_it_only_on_the_two_ready_lanes(self):
        lands = re.findall(r'Land it: nightlane land (\S+)', self.out)
        self.assertEqual(sorted(lands), ['add-discount', 'fix-rounding'], self.out)

    def test_status_lists_every_lane_after_the_report(self):
        rep = self.out.index(report.WORDS['en']['title'])
        st = self.out.index('▶ nightlane status')
        self.assertGreater(st, rep)
        block = self.out[st:].split('\n▶', 1)[0]
        for name in ('add-discount', 'fix-rounding', 'docs-tests'):
            self.assertIn(f'NIGHTLANE-{name}.md', block)
        self.assertIn('needs you: U3', block)

    def test_single_lane_demo_has_no_status_step(self):
        out = io.StringIO()
        rc = demo.run(os.path.join(self.tmp, 'one'), out=out, pace=0, lanes=1)
        self.assertEqual(rc, 0, out.getvalue())
        self.assertNotIn('▶ nightlane status', out.getvalue())


if __name__ == '__main__':
    unittest.main()
