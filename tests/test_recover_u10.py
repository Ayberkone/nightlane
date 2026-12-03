"""fix-disaster-recovery U10 (review of section P): the shell is re-checked right before the relaunch line is typed
(a tab relaunched by hand meanwhile runs an agent — the line would become a prompt), a lane that did not come back
makes `nightlane recover` exit 1, and the supervisor's notify counts as "other chats" only the tabs that
`nightlane recover --chats` would offer (never a finished lane's tab)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import unittest  # noqa: E402
from unittest import mock  # noqa: E402

from _fsutil import _wj  # noqa: E402
import test_recover_u3 as u3  # noqa: E402  its fixtures; imported as a module so its tests are not collected here twice
from test_recover_u3 import AT, CrashedCmux  # noqa: E402

from nightlane import backends, recover  # noqa: E402
from nightlane import supervisor as sup  # noqa: E402


class ReviewFixes(u3.Recover):
    def test_tab_no_longer_a_shell_is_not_typed_into(self):
        self.lane('B', 'lane-shell', session='sid-b')
        fake = CrashedCmux({'B': 'shell'})
        backends.use(fake)
        steps = recover.plan(AT)
        fake.agents['B'] = 'agent'  # the owner ran `claude --resume` there by hand between plan and run
        line = recover.run_step(steps[0], wait=0, clock=lambda: 0, sleep=lambda s: None,
                                resume=lambda tab, crash_at=None: self.resumed.append(tab))
        self.assertEqual(line, 'lane-shell: tab B is no longer a shell — left alone')
        self.assertFalse([c for c in fake.calls if c[0] in ('send_text', 'paste', 'send_key')])
        self.assertEqual(self.resumed, [])

    def test_lane_not_back_exits_1(self):
        self.lane('B', 'lane-shell', session='sid-b')
        backends.use(CrashedCmux({'B': 'shell'}, start_agents=False))  # the agent never reaches its prompt
        rc, lines = self.run_recover(wait=6)
        self.assertEqual(rc, 1)
        self.assertIn('not resumed', lines[0])

    def test_all_back_exits_0(self):
        self.lane('B', 'lane-shell', session='sid-b')
        backends.use(CrashedCmux({'B': 'shell'}))
        rc, _ = self.run_recover()
        self.assertEqual(rc, 0)

    def test_notify_does_not_count_a_finished_lane_tab_as_a_chat(self):
        self.lane('B', 'lane-shell', session='sid-b')
        self.lane('F', 'lane-finished', status='done')
        _wj(sup.QUEUE, {})
        fake = CrashedCmux({'B': 'shell', 'F': 'shell', 'X': 'shell'})
        backends.use(fake)
        surfaces = [{'id': t, 'tty': f'/dev/ttys00{i}'} for i, t in enumerate('BFX')]
        mem = {}
        r = {'since': AT, 'crash': AT, 'why': 'test', 'backend': 'cmux'}
        sent = []
        with mock.patch.object(sup, 'alert', lambda m, key, msg, *a, **k: sent.append(msg)), \
                mock.patch.object(sup, 'run_resume', lambda *a, **k: None):
            sup.run_recovery(mem, AT, r, fake, surfaces)
        self.assertEqual(len(sent), 1)
        self.assertIn('1 other chat is a shell', sent[0])  # X only; F is nightlane's finished lane tab


for _name in [n for n in dir(u3.Recover) if n.startswith('test_')]:  # reuse U3's fixtures, not its tests
    setattr(ReviewFixes, _name, None)


if __name__ == '__main__':
    unittest.main()
