"""Two Stop hooks at once (a real night 2 Dec 00:38): the cycle ends once and the lane state stays valid JSON."""
import json, os, subprocess, sys, tempfile, threading, time, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _r, _rj, _w  # noqa: E402

HOOK = os.environ.get('NIGHTLANE_HOOK_UNDER_TEST') or os.path.join(os.path.dirname(__file__), '..', 'nightlane', 'core.py')


class ConcurrentStop(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = dict(os.environ, NIGHTLANE_STATE_DIR=self.tmp, CMUX_SURFACE_ID='SURF-TEST',
                        NIGHTLANE_DRY_SPAWN='1', NIGHTLANE_NO_NOTIFY='1')
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-x.md'); _w(self.goal, '# goal\n')

    def run_(self, *args, stdin=''):
        return subprocess.run([sys.executable, HOOK, *args], input=stdin, capture_output=True, text=True,
                              env=self.env)

    def test_simultaneous_stops_end_the_cycle_once(self):
        r = self.run_('start', self.goal); self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        time.sleep(0.01); _w(self.goal[:-3] + '-PROGRESS.md', '- did a unit\n', 'a')
        texts = [f'reply {i}\nNIGHTLANE: CONTINUE' for i in range(4)]  # re-worded endings, as after a guard block
        ts = [threading.Thread(target=self.run_, args=('hook-stop',),
                               kwargs={'stdin': json.dumps({'last_assistant_message': t})}) for t in texts]
        for t in ts: t.start()
        for t in ts: t.join()
        st = _rj(os.path.join(self.tmp, 'SURF-TEST.json'))  # parses: no interleaved bytes
        self.assertEqual(st['cycle'], 2)
        self.assertEqual(_r(os.path.join(self.tmp, 'SURF-TEST.log')).count('DRY spawn'), 1)
        self.assertEqual([n for n in os.listdir(self.tmp) if n.endswith('.tmp')], [])

    def test_concurrent_saves_never_mix_bytes(self):
        code = ("import sys; sys.path.insert(0, %r); import core\n"
                "for i in range(200): core.save({'who': sys.argv[1], 'pad': 'x' * (int(sys.argv[1]) * 37 + i)}, 'L')\n"
                % os.path.dirname(os.path.abspath(HOOK)))
        ps = [subprocess.Popen([sys.executable, '-c', code, str(n)], env=self.env) for n in range(1, 5)]
        for p in ps: self.assertEqual(p.wait(), 0)
        st = _rj(os.path.join(self.tmp, 'L.json'))
        self.assertIn(st['who'], {'1', '2', '3', '4'})
        self.assertEqual([n for n in os.listdir(self.tmp) if n.endswith('.tmp')], [])


if __name__ == '__main__':
    unittest.main()
