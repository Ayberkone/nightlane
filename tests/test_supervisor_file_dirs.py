"""The supervisor's writers make the directory of the file they write, not SUP_DIR.

19 Dec: tests.test_run.OpenTab.test_opens_a_tab_and_records_its_backend_for_the_supervisor failed on its own with
FileNotFoundError. Its sandbox moved SUP_DIR and QUEUE but not LOG, and slog made SUP_DIR and then wrote LOG, whose
directory existed only if an earlier test had made it. LOG, QUEUE and the other files are computed from SUP_DIR at
import, so moving SUP_DIR alone never moves them.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')))
from nightlane import supervisor  # noqa: E402


class WritersMakeTheirOwnDir(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='nl-supdirs-')
        p = mock.patch.object(supervisor, 'SUP_DIR', os.path.join(self.tmp, 'elsewhere'))
        p.start(); self.addCleanup(p.stop)

    def test_slog_makes_the_log_directory(self):
        log = os.path.join(self.tmp, 'not-yet', 'log')
        with mock.patch.object(supervisor, 'LOG', log):
            supervisor.slog('hello')
        with open(log) as f:
            self.assertIn('hello', f.read())

    def test_jsave_makes_the_file_directory(self):
        path = os.path.join(self.tmp, 'also-not-yet', 'mem.json')
        supervisor.jsave(path, {'a': 1})
        self.assertEqual(supervisor.jload(path, None), {'a': 1})

    def test_queue_locked_makes_the_queue_directory(self):
        queue = os.path.join(self.tmp, 'q-dir', 'queue.json')
        with mock.patch.object(supervisor, 'QUEUE', queue):
            with supervisor.queue_locked() as q:
                q['x'] = 1
        self.assertEqual(supervisor.jload(queue, {}).get('x'), 1)


if __name__ == '__main__':
    unittest.main()
