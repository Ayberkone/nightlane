"""W62 U3: a supervisor start never sends the morning report by itself. The report has no clock time: it goes once
when every lane of the night has finished (and SETTLE has passed), keyed on the set of finish times kept in mem.json.
30 Nov: the rules lane finished 20:29:13, the report was due 20:33:13, the supervisor died 20:32 (U2), so the first
tick after the 20:40 `ensure` sent it — the rule, not the start. These tests pin that: a start or restart with
nothing new finished sends nothing; a new finish sends one report, once, even across a restart."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import datetime as dt
import os, shutil, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import core, report, supervisor  # noqa: E402

T0 = 1_800_000_000  # fixed fake clock


def iso(at):
    return dt.datetime.fromtimestamp(at).isoformat(timespec='seconds')


def lane(fin):
    return {'status': 'finished', 'goal': '/x/NIGHTLANE-a.md', 'deadline': '23:59',
            'started': iso(fin - 3600), 'finished_at': iso(fin)}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.tmp, True)
        sup = os.path.join(self.tmp, 'supervisor')
        os.makedirs(sup)
        envp = mock.patch.dict(os.environ, HOME=self.tmp, NIGHTLANE_STATE_DIR=self.tmp, NIGHTLANE_SUP_NO_DAEMON='1',
                               NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_LANG='en')
        envp.start(); self.addCleanup(envp.stop)
        self.sent = []
        self.rows = []
        for p in (mock.patch.object(core, 'STATE_DIR', self.tmp), mock.patch.object(supervisor, 'SUP_DIR', sup),
                  mock.patch.object(supervisor, 'MEM', os.path.join(sup, 'mem.json')),
                  mock.patch.object(supervisor, 'LOG', os.path.join(sup, 'log')),
                  mock.patch.object(supervisor, 'lanes', side_effect=lambda: iter(self.rows)),
                  mock.patch.object(report, 'build', return_value={}),
                  mock.patch.object(report, 'render', return_value='REPORT TEXT'),
                  mock.patch.object(report, 'send', side_effect=lambda text, lang: self.sent.append(text))):
            p.start(); self.addCleanup(p.stop)

    def start(self, at):
        """One tick of a freshly started (or restarted) supervisor: mem comes from disk, as in tick()."""
        mem = supervisor.jload(supervisor.MEM, {})
        out = supervisor.morning_report({}, mem, at)
        supervisor.jsave(supervisor.MEM, mem)
        return out


class StartDoesNotReport(Base):
    def test_start_with_nothing_new_finished_sends_nothing(self):
        self.rows = [(f'l{i}', lane(T0 + i * 60)) for i in range(12)]
        self.assertTrue(self.start(T0 + 3600))  # the night's report, once
        self.assertEqual(len(self.sent), 1)
        for later in (T0 + 7200, T0 + 4 * 3600):  # evening starts / restarts, same finished set
            self.assertFalse(self.start(later))
        self.assertEqual(len(self.sent), 1)

    def test_30_nov_new_finish_reports_once_even_across_restarts(self):
        """12 lanes already reported; a 13th finishes; the supervisor is down when it is due and starts later."""
        self.rows = [(f'l{i}', lane(T0 + i * 60)) for i in range(12)]
        self.start(T0 + 3600)
        self.rows.append(('rules', lane(T0 + 5 * 3600)))
        self.assertFalse(self.start(T0 + 5 * 3600 + 60))  # inside SETTLE: the summary reply is still landing
        self.assertTrue(self.start(T0 + 5 * 3600 + 11 * 60))  # first tick after the late `ensure`
        self.assertFalse(self.start(T0 + 5 * 3600 + 12 * 60))  # its restart: same key in mem.json, no resend
        self.assertEqual(len(self.sent), 2)
        with open(supervisor.LOG) as f:
            self.assertIn('REPORT sent (13 finished lanes)', f.read())

    def test_running_lane_holds_the_report(self):
        self.rows = [('a', lane(T0)), ('b', dict(lane(T0), status='running', finished_at=None))]
        self.assertFalse(self.start(T0 + 3600))
        self.assertEqual(self.sent, [])


if __name__ == '__main__':
    unittest.main()
