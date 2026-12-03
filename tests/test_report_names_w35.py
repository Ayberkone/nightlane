"""W35: two lanes whose goal files share a name can be told apart. Each heading adds its branch (without the
`nightlane/` prefix): `NIGHTLANE-wave6-polish.md (wave6-morning)`. A unique name stays as it is. Same in the
dashboard's lane list."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, HERE)
from nightlane import dashboard_data as dd, report  # noqa: E402
import test_report as base  # noqa: E402
import test_dashboard_data as dbase  # noqa: E402

NAME = 'NIGHTLANE-wave6-polish.md'


def twin(tmp, sub, body='- [x] U1 a done: abcdef1\n'):
    os.makedirs(os.path.join(tmp, sub), exist_ok=True)
    path = os.path.join(tmp, sub, NAME)
    with open(path, 'w') as f:
        f.write(body)
    return path


class Report(base.ReportModel):
    def setup_lanes(self):
        self.lane('A', '- [x] U1 a done: abcdef1\n', goal=twin(self.tmp, 'a'), branch='nightlane/wave6-morning')
        self.lane('B', '- [x] U1 a done: abcdef1\n', goal=twin(self.tmp, 'b'), branch='nightlane/wave6-evening')
        self.lane('C', '- [x] U1 a done: abcdef1\n', branch='nightlane/solo')
        return self.build()

    def test_shared_name_adds_branch_unique_stays(self):
        r = self.setup_lanes()
        self.assertEqual(r['A']['title'], f'{NAME} (wave6-morning)')
        self.assertEqual(r['B']['title'], f'{NAME} (wave6-evening)')
        self.assertEqual(r['C']['title'], 'C.md')
        self.assertEqual(r['A']['goal_name'], NAME)  # --json keeps the plain name; title is the new key
        for lang in ('en', 'tr'):
            text = report.render(list(r.values()), lang, self.now, width=100)
            self.assertIn(f' {NAME} (wave6-morning) — ', text)
            self.assertIn(f' {NAME} (wave6-evening) — ', text)
            self.assertIn(' C.md — ', text)
            self.assertNotIn('(solo)', text)
        body = report.render_pr_body(list(r.values()), self.now)
        self.assertIn(f'## nightlane: {NAME} (wave6-morning) — ', body)
        self.assertIn(f'## nightlane: {NAME} (wave6-evening) — ', body)
        self.assertIn('## nightlane: C.md — ', body)
        json.dumps(list(r.values()))

    def test_lane_pick_still_matches_plain_name(self):
        reports = report.build(self.state, at=self.now) if self.setup_lanes() else None
        self.assertEqual(len(report.pick(reports, NAME)), 2)
        self.assertEqual(len(report.pick(reports, 'wave6-morning')), 1)

    def test_same_branch_or_none_falls_back_to_surface(self):
        self.assertEqual(report.tell_apart([(NAME, 'nightlane/x', 'S1'), (NAME, 'nightlane/x', 'S2'),
                                            (NAME, None, 'S3'), ('other.md', None, 'S4')]),
                         [f'{NAME} (x, S1)', f'{NAME} (x, S2)', f'{NAME} (S3)', 'other.md'])


class Dashboard(dbase.Fixture):
    def test_lane_list_adds_branch_on_shared_name(self):
        for sid, sub, br in (('A', 'a', 'nightlane/wave6-morning'), ('B', 'b', 'wave6-evening'), ('C', None, 'x')):
            self.lane(sid, branch=br)
            if sub:
                path = os.path.join(self.d, f'{sid}.json')
                with open(path) as f:
                    st = json.load(f)
                st['goal'] = twin(self.d, sub, '- [ ] U1 a\n')
                with open(path, 'w') as f:
                    json.dump(st, f)
        names = sorted(l['goal_name'] for l in self.build()['lanes'])
        self.assertEqual(names, ['C', 'wave6-polish (wave6-evening)', 'wave6-polish (wave6-morning)'])

if __name__ == '__main__':
    unittest.main()
