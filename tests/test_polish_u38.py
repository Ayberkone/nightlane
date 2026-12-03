"""v3 U38: plan slugs cut at a word boundary without stop-words, the dashboard/report words folded into
i18n.STRINGS, and `doctor` warning about a live lane whose goal file git doesn't track."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, re, shutil, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
from nightlane import dashboard_page as dp, doctor, i18n, plan, report  # noqa: E402
import test_doctor  # noqa: E402


class Slug(unittest.TestCase):
    def test_stop_words_dropped(self):
        self.assertEqual(plan.slug('Add a CLI that greets the user'), 'cli-greets-user')
        self.assertEqual(plan.slug('Add a --json flag to export!'), 'json-flag-export')

    def test_cut_at_a_word_boundary(self):
        s = plan.slug('internationalization localization serialization deserialization pagination caching')
        self.assertLessEqual(len(s), 40)
        self.assertEqual(s, 'internationalization-localization')  # the next word would cross 40 chars
        for w in s.split('-'):
            self.assertIn(w, 'internationalization localization serialization deserialization'.split())

    def test_at_most_five_words(self):
        self.assertEqual(plan.slug('fix login page bug crash report export now'), 'fix-login-page-bug-crash')

    def test_fallbacks(self):
        self.assertEqual(plan.slug(''), 'plan')
        self.assertEqual(plan.slug('!!!'), 'plan')
        self.assertEqual(plan.slug('the a'), 'the-a')  # only stop-words: keep them rather than return nothing
        self.assertTrue(re.fullmatch(r'[a-z0-9-]+', plan.slug('Ünïcode ÇLI für Größe')))


class Folded(unittest.TestCase):
    def test_report_words_come_from_strings(self):
        for lg in ('en', 'tr'):
            self.assertEqual(report.WORDS[lg]['title'], i18n.STRINGS[lg]['report.title'])
        self.assertEqual(set(report.WORDS['en']), set(report.WORDS['tr']))
        self.assertIn('verified', report.WORDS['en'])

    def test_dashboard_tables_come_from_strings(self):
        self.assertEqual(dp.EVENT['finish'][2], 'finished')
        for table, pre in ((dp.LIVE_STATE, 'dash.v3.st.'), (dp.EVENT, 'dash.event.')):
            for k in table:
                self.assertIn(pre + k, i18n.STRINGS['en'])
                self.assertIn(pre + k, i18n.STRINGS['tr'])

    def test_no_literal_pairs_left_in_the_page_module(self):
        with open(dp.__file__, encoding='utf-8') as f:
            src = f.read()
        self.assertNotRegex(src, r'\bL\(\s*f?["\']')  # every bilingual text is an LK(key) now
        for key in re.findall(r'LK\(["\'](dash\.[\w.-]+)["\']', src):
            if key.endswith('.'):  # a prefix joined at run time ("dash.chip." + f), covered by the tables test
                continue
            self.assertIn(key, i18n.STRINGS['en'], key)
            self.assertIn(key, i18n.STRINGS['tr'], key)

    def test_lk_fills_both_languages(self):
        self.assertEqual(dp.LK('dash.units_of', d=2, t=5),
                         '<span class="tr">2/5 birim</span><span class="en">2/5 units</span>')
        self.assertIn('1 lane working', dp.LK('dash.live_one', n=1))
        self.assertIn('3 lanes working', dp.LK('dash.live_many', n=3))


class DoctorGoals(test_doctor.Base):
    def git(self, *a):
        subprocess.run(['git', '-C', self.repo, *a], check=True, capture_output=True)

    def setUp(self):
        super().setUp()
        self.git('init', '-q')
        self.git('-c', 'user.email=t@t', '-c', 'user.name=t', 'commit', '-q', '--allow-empty', '-m', 'init')
        self.goal = os.path.join(self.repo, 'NIGHTLANE-x.md')
        with open(self.goal, 'w') as f:
            f.write('# x\n- [ ] U1 a\n')

    def test_untracked_goal_of_a_live_lane_warns_with_the_commit_fix(self):
        self.lane('L1')
        r = doctor.c_goals()
        self.assertEqual(r['status'], doctor.WARN)
        self.assertIn('L1 (NIGHTLANE-x.md)', r['detail'])
        self.assertIn('add NIGHTLANE-x.md', r['fix'])
        self.assertIn('commit -m "goal: NIGHTLANE-x"', r['fix'])
        self.assertIn('goals', [x['name'] for x in doctor.diagnose(self.repo, which=self.which('git', 'claude'))])

    def test_tracked_goal_finished_lane_or_outside_git_is_ok(self):
        self.lane('L1', status='finished')
        self.assertEqual(doctor.c_goals()['status'], doctor.OK)
        self.git('add', 'NIGHTLANE-x.md')
        self.lane('L1')
        self.assertEqual(doctor.c_goals()['status'], doctor.OK)
        out = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, out, True)
        loose = os.path.join(out, 'g.md')
        with open(loose, 'w'):
            pass
        self.lane('L2', goal=loose)
        self.assertEqual(doctor.c_goals()['status'], doctor.OK)

    def test_missing_goal_file_is_not_this_checks_business(self):
        self.lane('L1', goal=os.path.join(self.repo, 'gone.md'))
        self.assertEqual(doctor.c_goals()['status'], doctor.OK)


if __name__ == '__main__':
    unittest.main()
