"""W141/W142 U4: review walk-through on a temp state — two chains queued, one lane finishes, the morning report
fires, doctor names the dead chain, the owner drops it with the printed command; `supervisor bogus` is an error;
docs and CHANGELOG say so."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import _changelog  # noqa: E402
import contextlib, io, json, os, re, shutil, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import core, doctor, report, supervisor  # noqa: E402

FIN = '2026-12-03T00:40:00'
AT = supervisor.ts(FIN) + 3600


def read(rel):
    with open(os.path.join(ROOT, rel), encoding='utf-8') as f:
        return f.read()


class WalkThrough(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.tmp, True)
        sup = os.path.join(self.tmp, 'supervisor')
        os.makedirs(sup)
        envp = mock.patch.dict(os.environ, HOME=self.tmp, NIGHTLANE_STATE_DIR=self.tmp, NIGHTLANE_SUP_NO_DAEMON='1',
                               NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_LANG='en')
        envp.start(); self.addCleanup(envp.stop)
        self.sent = []
        for p in (mock.patch.object(core, 'STATE_DIR', self.tmp), mock.patch.object(supervisor, 'SUP_DIR', sup),
                  mock.patch.object(supervisor, 'QUEUE', os.path.join(sup, 'queue.json')),
                  mock.patch.object(supervisor, 'MEM', os.path.join(sup, 'mem.json')),
                  mock.patch.object(supervisor, 'LOG', os.path.join(sup, 'log')),
                  mock.patch.object(supervisor, 'tab_exists', side_effect=AssertionError('no terminal calls')),
                  mock.patch.object(supervisor, 'ensure', return_value=0),
                  mock.patch.object(supervisor, 'running_pid', return_value=None),
                  mock.patch.object(supervisor, 'manager_missing', return_value=False),
                  mock.patch.object(supervisor, 'failing', return_value=[]),
                  mock.patch.object(report, 'build', return_value={}),
                  mock.patch.object(report, 'render', return_value='REPORT TEXT'),
                  mock.patch.object(report, 'send', side_effect=lambda text, lang: self.sent.append(text))):
            p.start(); self.addCleanup(p.stop)
        self.sales = self.goal('NIGHTLANE-sales.md', '- [ ] a\n')
        self.found = self.goal('NIGHTLANE-foundation.md', '- [ ] a\n')

    def goal(self, name, body):
        p = os.path.join(self.tmp, name)
        with open(p, 'w') as f:
            f.write(body)
        return p

    def lane(self, s, status):
        st = {'status': status, 'goal': self.sales, 'deadline': '23:59'}
        if status == 'finished':
            st['finished_at'] = FIN
        with open(os.path.join(self.tmp, f'{s}.json'), 'w') as f:
            json.dump(st, f)

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = supervisor.cli(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def test_queue_finish_report_doctor_drop(self):
        # Two chains: OLD's lane finished and was handled long ago (its tab is gone); NEW's lane still runs.
        self.lane('OLD', 'finished')
        self.lane('NEW', 'running')
        for tab, g in (('OLD', self.sales), ('OLD', self.found), ('NEW', self.found)):
            self.assertEqual(self.cli('queue', tab, g)[0], 0)
        q = supervisor.jload(supervisor.QUEUE, {})
        self.assertEqual(sorted(q['chains']), ['NEW', 'OLD'])
        mem = {'OLD': {'handled': FIN}}
        supervisor.jsave(supervisor.MEM, mem)

        # A lane still runs: no morning report yet.
        self.assertFalse(supervisor.morning_report(q, mem, AT))
        # NEW finishes and is handled: OLD's dead chain no longer blocks, the report goes out once.
        self.lane('NEW', 'finished')
        mem['NEW'] = {'handled': FIN}
        supervisor.jsave(supervisor.MEM, mem)
        self.assertTrue(supervisor.morning_report(q, mem, AT))
        self.assertEqual(self.sent, ['REPORT TEXT'])

        # Doctor: OLD's tab is gone, NEW's tab is still open → only OLD is named, with the exact command.
        [r] = doctor.c_queue(exists=lambda s: s == 'NEW')
        self.assertIn('OLD', r['detail'])
        cmd = re.search(r'nightlane supervisor queue \S+ --drop', r['fix']).group(0)
        self.assertEqual(cmd, 'nightlane supervisor queue OLD --drop')

        # Drop one goal first, then the rest, with the printed command; status shows what is left.
        rc, out, _ = self.cli('queue', 'OLD', 'NIGHTLANE-sales.md', '--drop')
        self.assertEqual(rc, 0)
        self.assertIn('dropped NIGHTLANE-sales.md from the chain of OLD', out)
        self.assertIn('chain OLD: NIGHTLANE-foundation.md', out)
        rc, out, _ = self.cli(*cmd.split()[2:])
        self.assertEqual(rc, 0)
        self.assertIn('chain OLD: (none left)', out)
        self.assertEqual(doctor.c_queue(exists=lambda s: s == 'NEW'), [])
        rc, out, _ = self.cli('status')
        self.assertEqual(rc, 0)
        self.assertIn('chain NEW: NIGHTLANE-foundation.md', out)
        self.assertNotIn('chain OLD', out)
        # Dropping again says there is nothing, rc 1.
        rc, out, _ = self.cli(*cmd.split()[2:])
        self.assertEqual((rc, out.strip()), (1, 'nothing queued for OLD'))

    def test_tick_drops_the_dead_chain_by_itself(self):
        self.lane('OLD', 'finished')
        self.cli('queue', 'OLD', self.sales)
        self.assertEqual(supervisor.drop_dead({'OLD': {'handled': FIN}}, exists=lambda s: False), ['OLD'])
        self.assertEqual(supervisor.jload(supervisor.QUEUE, {}).get('chains'), {})
        with open(supervisor.LOG) as f:
            self.assertIn('chain OLD dropped', f.read())


class UnknownSubcommand(unittest.TestCase):
    def test_bogus_is_rc_2_with_the_real_subcommands(self):
        err = io.StringIO()
        with mock.patch.object(supervisor, 'running_pid', side_effect=AssertionError('status must not run')), \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()) as out:
            rc = supervisor.cli(['bogus'])
        self.assertEqual(rc, 2)
        self.assertEqual(out.getvalue(), '')
        self.assertEqual(err.getvalue().strip(),
                         "nightlane supervisor: unknown command 'bogus' (status|tick|kick|run|ensure|queue|manager|"
                         "install-launchd|install-systemd|install-shell|uninstall-shell)")

    def test_every_listed_subcommand_is_handled_in_cli(self):
        src = read('nightlane/supervisor.py')
        body = src[src.index('def cli(argv):'):]
        for c in supervisor.CMDS:
            if c != 'status':  # status is the fall-through
                self.assertIn(f"cmd == '{c}'", body, c)

    def test_top_level_help_names_the_same_subcommands(self):
        self.assertIn('supervisor [' + '|'.join(supervisor.CMDS) + ']', read('nightlane/cli.py'))


class Docs(unittest.TestCase):
    def test_cli_reference_has_the_drop_line(self):
        self.assertIn('nightlane supervisor queue <surface> [goal.md] --drop', read('docs/reference/cli.md'))

    def test_changelog_names_both_fixes(self):
        text = read('CHANGELOG.md')
        for w in ('W141', 'W142', '--drop'):
            self.assertTrue(_changelog.has(text, w), w)


if __name__ == '__main__':
    unittest.main()
