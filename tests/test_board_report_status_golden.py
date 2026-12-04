"""The morning report, `status --all` and the board page say the same after the board stopped proving
each lane twice. One generated 20-lane state (fixed dates, so fixed shas) is rendered three ways and compared with
tests/fixtures/board_report_status_golden.txt, which was written by the code BEFORE the board proved each lane once (commit 263cc25) and written
again with the agreed proof answers: a sha on another branch is CLAIMED on all three (the board said
VERIFIED), and ticks proven by their commit subject count as proven in `status --all` too (it said claimed).

To write the file again (only when one of the three outputs changes on purpose):
    python3 tests/test_board_report_status_golden.py --write-golden"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, '..')
sys.path.insert(0, ROOT)
from nightlane import dashboard_data as dd  # noqa: E402
from nightlane import dashboard_page as page  # noqa: E402
from nightlane import report  # noqa: E402
from _fsutil import _r, _rj, _w, _wj  # noqa: E402
import test_board_proves_once as u1  # noqa: E402  the same lane kinds: proven, claimed, other branch, by subject, running

GOLDEN = os.path.join(HERE, 'fixtures', 'board_report_status_golden.txt')
NOW = 1796290000  # a fixed "now" (3 Dec 2026): every time on the three outputs is counted from it
GIT_DATE = '2026-12-01T10:00:00+00:00'
GIT_ENV = {'GIT_AUTHOR_DATE': GIT_DATE, 'GIT_COMMITTER_DATE': GIT_DATE, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t',
           'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t', 'GIT_CONFIG_GLOBAL': os.devnull,
           'GIT_CONFIG_NOSYSTEM': '1', 'TZ': 'UTC', 'NIGHTLANE_LANG': 'en'}
TMP_MARK = '/TMP'


class World:
    """The generated state: 4 repos x 5 lanes in a folder whose path has the same length on every machine."""

    def __init__(self):
        self.old_env = {k: os.environ.get(k) for k in GIT_ENV}
        os.environ.update(GIT_ENV)
        time.tzset()
        # the report wraps long lines, so the folder's path must not change their length: a fixed-length name
        self.base = tempfile.mkdtemp()
        self.tmp = os.path.realpath(self.base)
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.state)
        self.now = NOW
        n = 0
        for r in range(u1.REPOS):
            repo = os.path.join(self.tmp, f'repo{r}')
            os.makedirs(repo)
            u1.git(repo, 'init', '-q', '-b', 'main')
            u1.commit(repo, 'README', 'first')
            for k in range(u1.PER_REPO):
                u1.BoardSpeed.lane.__func__(self, repo, f'L{n:02d}', u1.KINDS[k], n)
                n += 1
        for f in os.listdir(self.state):  # a real lane file keeps its heartbeat as a number
            st = _rj(os.path.join(self.state, f))
            st['heartbeat'] = NOW - 5
            _wj(os.path.join(self.state, f), st)
            os.utime(os.path.join(self.state, f), (NOW - 30, NOW - 30))  # the board's "last activity"

    def close(self):
        shutil.rmtree(self.base, ignore_errors=True)
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        time.tzset()

    def clean(self, text):
        """The same text on every machine: the temp folder's name is the only thing that differs."""
        return text.replace(self.tmp, TMP_MARK).replace(self.base, TMP_MARK)

    def morning_report(self):
        return self.clean(report.render(report.build(self.state, since=10 ** 9, at=NOW), lang='en', at=NOW, width=100))

    def status_all(self):
        env = dict(os.environ, NIGHTLANE_STATE_DIR=self.state, PYTHONPATH=ROOT, COLUMNS='100')
        out = subprocess.run([sys.executable, '-m', 'nightlane', 'status', '--all', '--old'], cwd=self.tmp, env=env,
                             capture_output=True, text=True).stdout
        # the age of each lane file is real time (the files were written a moment ago), and so is the order of
        # lanes written in the same second: keep the numbers, sort the rows
        rows = [re.sub(r'last +-?\d+ min ago', 'last N min ago', x) for x in out.splitlines() if 'NIGHTLANE-L' in x]
        return self.clean('\n'.join(sorted(rows, key=lambda x: re.search(r'NIGHTLANE-(L\d+)', x).group(1))))

    def board(self):
        """The inbox, then every project's rows (Running, Done with the unit rows), then the model's own numbers."""
        model = dd.build(self.state, at=NOW)
        html = page.inbox_html(model) + ''.join(page.project_html(model, p) for p in page.projects(model))
        html = re.sub(r'<svg.*?</svg>', '', html, flags=re.S)
        html = re.sub(r'>\s*<', '>\n<', html)
        nums = [f"{l['surface']} {l['state']} done {l['units']['done']}/{l['units']['total']} proven {','.join(l['proven']) or '-'} claimed {','.join(l['claimed']) or '-'} units "
                + ' '.join(f"{u['id']}:{u['status']}:{u['sha'] or '-'}:{u['size'] or '-'}:{u['missing'] or '-'}"
                           for u in l['run_units'])
                for l in sorted(model['lanes'], key=lambda l: l['surface'])]
        return self.clean(html + '\n\n' + '\n'.join(nums))

    def snapshot(self):
        return ('=== nightlane report ===\n' + self.morning_report() + '\n\n=== nightlane status --all --old ===\n'
                + self.status_all() + '\n\n=== board page ===\n' + self.board() + '\n')


def parts(text):
    out = {}
    for block in text.split('=== ')[1:]:
        name, _, body = block.partition(' ===\n')
        out[name] = body.strip('\n')
    return out


class Golden(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.world = World()
        try:
            cls.got = parts(cls.world.snapshot())
        finally:
            cls.world.close()
        cls.want = parts(_r(GOLDEN))

    def test_the_golden_file_covers_the_three_outputs(self):
        self.assertEqual(sorted(self.want), ['board page', 'nightlane report', 'nightlane status --all --old'])
        self.assertIn('VERIFIED', self.want['board page'])
        self.assertIn('CLAIMED', self.want['board page'])
        self.assertIn('proven', self.want['nightlane status --all --old'])
        self.assertEqual(len(self.want['nightlane status --all --old'].splitlines()), u1.LANES)

    def test_the_morning_report_is_the_same(self):
        self.assertEqual(self.got['nightlane report'], self.want['nightlane report'])

    def test_status_all_is_the_same(self):
        self.assertEqual(self.got['nightlane status --all --old'], self.want['nightlane status --all --old'])

    def test_the_board_page_is_the_same(self):
        self.assertEqual(self.got['board page'], self.want['board page'])


if __name__ == '__main__':
    if '--write-golden' in sys.argv:
        w = World()
        try:
            _w(GOLDEN, w.snapshot())
        finally:
            w.close()
        print('wrote', GOLDEN)
    else:
        unittest.main()
