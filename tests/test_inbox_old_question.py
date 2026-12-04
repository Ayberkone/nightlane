"""An open `nightlane ask` question keeps its finished lane on the page past the 48 h window (found 4 Dec: a lane
finished 2+ days ago dropped off the page, and its question with it)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json
import os
import shutil
import tempfile
import time
import unittest

from nightlane import dashboard_data as dd  # noqa: E402

NOW = 2_000_000_000.0
OLD = time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(NOW - 5 * 86400))


class OldQuestion(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)

    def lane(self, name, questions):
        st = {'goal': f'/tmp/x/{name}.md', 'status': 'finished', 'finished_at': OLD, 'questions': questions}
        path = os.path.join(self.d, name + '.json')
        with open(path, 'w') as f:
            json.dump(st, f)
        os.utime(path, (NOW - 5 * 86400,) * 2)

    def shown(self):
        data = dd.build(self.d, at=NOW)
        return [l['goal'] for l in data['lanes']], data.get('hidden_lanes')

    def test_open_question_keeps_an_old_lane(self):
        self.lane('A', [{'id': 'q1', 'question': 'Keep the old flag?', 'options': ['keep', 'drop']}])
        self.lane('B', [{'id': 'q2', 'question': 'Done?', 'answered': '2026-12-01T10:00:00'}])
        self.lane('C', [])
        goals, hidden = self.shown()
        self.assertEqual([os.path.basename(g) for g in goals], ['A.md'])
        self.assertEqual(hidden, 2)


if __name__ == '__main__':
    unittest.main()
