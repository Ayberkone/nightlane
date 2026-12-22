"""`supervisor status` and `doctor` warn when a lane is live but no manager tab will take its hand-off.

Run in a subprocess with a temp state dir and a fake cmux whose `tree` lists the tabs that exist."""
import json, os, stat, subprocess, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _w, _wj  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAKE_CMUX = '''#!/bin/sh
if [ "$1" = tree ]; then cat "$FAKE_DIR/tree" 2>/dev/null; exit 0; fi
exit 0
'''
DOCTOR = ('import json; from nightlane import doctor; r = doctor.c_manager(); print(json.dumps(r)); '
          'print(any(x["name"] == "manager" for x in doctor.diagnose()))')
WARN_EN = ('no manager tab: finished lanes will report only to you — run `nightlane supervisor manager <tab>` '
           'in the tab that should take them')


class ManagerMissing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.fake = os.path.join(self.tmp, 'fake'); os.makedirs(self.fake)
        exe = os.path.join(self.fake, 'cmux'); _w(exe, FAKE_CMUX); os.chmod(exe, os.stat(exe).st_mode | stat.S_IEXEC)
        self.state = os.path.join(self.tmp, 'state'); os.makedirs(os.path.join(self.state, 'supervisor'))
        self.env = dict(os.environ, HOME=self.tmp, NIGHTLANE_STATE_DIR=self.state,
                        NIGHTLANE_DASHBOARD_DIR=os.path.join(self.tmp, 'dash'), CMUX_BUNDLED_CLI_PATH=exe,
                        FAKE_DIR=self.fake, NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_SUP_NO_DAEMON='1',
                        NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_LANG='en', PYTHONPATH=ROOT)
        for k in ('CMUX_SURFACE_ID', 'TMUX', 'TMUX_PANE', 'HERDR_ENV', 'HERDR_PANE_ID', 'NIGHTLANE_LANE',
                  'NIGHTLANE_BACKEND'):
            self.env.pop(k, None)
        self.queue = os.path.join(self.state, 'supervisor', 'queue.json')

    def lane(self, status='running', name='LANE1'):
        _wj(os.path.join(self.state, f'{name}.json'), {'status': status, 'goal': '/x/NIGHTLANE-demo.md',
                                                        'deadline': '2099-01-01T00:00:00'})

    def tabs(self, *ids):
        _w(os.path.join(self.fake, 'tree'), json.dumps({'windows': [{'workspaces': [{'surfaces': [
            {'id': i} for i in ids]}]}]}))

    def status(self, lang='en'):
        r = subprocess.run([sys.executable, '-m', 'nightlane', 'supervisor', 'status'], capture_output=True,
                           text=True, env=dict(self.env, NIGHTLANE_LANG=lang), cwd=self.tmp)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def doctor(self):
        r = subprocess.run([sys.executable, '-c', DOCTOR], capture_output=True, text=True, env=self.env, cwd=self.tmp)
        self.assertEqual(r.returncode, 0, r.stderr)
        first, listed = r.stdout.strip().splitlines()[-2:]
        self.assertEqual(listed, 'True')  # doctor runs the check
        return json.loads(first)

    def test_live_lane_and_no_manager_warns(self):
        self.lane()
        self.assertIn(WARN_EN, self.status())
        d = self.doctor()
        self.assertEqual(d['status'], 'warn')  # a warning, not a failure: the exit code is unchanged
        self.assertIn('no manager tab', d['detail'])
        self.assertIn('nightlane supervisor manager <tab>', d['fix'])

    def test_live_lane_and_a_manager_tab_that_is_gone_warns(self):
        self.lane()
        _wj(self.queue, {'manager_surface': 'OLD'})
        self.tabs('LANE1', 'OTHER')
        self.assertIn(WARN_EN, self.status())
        self.assertEqual(self.doctor()['status'], 'warn')

    def test_no_live_lane_no_warning(self):
        self.lane(status='finished')
        self.assertNotIn('no manager tab', self.status())
        self.assertEqual(self.doctor()['status'], 'ok')

    def test_live_manager_no_warning(self):
        self.lane()
        _wj(self.queue, {'manager_surface': 'MGR'})
        self.tabs('LANE1', 'MGR')
        self.assertNotIn('no manager tab', self.status())
        d = self.doctor()
        self.assertEqual(d['status'], 'ok')
        self.assertIn('MGR', d['detail'])

    def test_turkish_warning(self):
        self.lane()
        out = self.status(lang='tr')
        self.assertIn('yönetici sekmesi yok', out)
        self.assertNotIn('no manager tab', out)


if __name__ == '__main__':
    unittest.main()
