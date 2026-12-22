"""Issue #1: a hung background task must never hold a cycle open forever. Fake tasks are Stop payload
background_tasks[] entries; nothing here starts a real hung process or sleeps."""
import json, os, subprocess, sys, tempfile, time, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _r, _rj, _w, _wj  # noqa: E402

HOOK = os.environ.get('NIGHTLANE_HOOK_UNDER_TEST') or os.path.join(os.path.dirname(__file__), '..', 'nightlane', 'core.py')
HUNG = [{'id': 'bwlugfrdn', 'status': 'running', 'description': 'grep -rn orderFilters | head'}]


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True).stdout.strip()


class HungTaskBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.repo = os.path.realpath(tempfile.mkdtemp())
        git(self.repo, 'init', '-q')
        git(self.repo, 'config', 'user.email', 't@example.invalid'); git(self.repo, 'config', 'user.name', 'T')
        git(self.repo, 'config', 'commit.gpgsign', 'false')
        _w(os.path.join(self.repo, 'f.txt'), 'first\n')
        git(self.repo, 'add', 'f.txt'); git(self.repo, 'commit', '-q', '-m', 'first')
        self.env = dict(os.environ, NIGHTLANE_STATE_DIR=self.tmp, CMUX_SURFACE_ID='SURF-HUNG',
                        NIGHTLANE_DRY_SPAWN='1', NIGHTLANE_NO_NOTIFY='1')
        for k in ('NIGHTLANE_DEFER_STOPS', 'NIGHTLANE_DEFER_CAP', 'NIGHTLANE_DEFER_STALL'):
            self.env.pop(k, None)
        self.goal = os.path.join(self.repo, 'NIGHTLANE-x.md')
        _w(self.goal, '# goal\n- [ ] U1 a\n- [ ] U2 b\n- [ ] U3 c\n')
        self.progress = self.goal[:-3] + '-PROGRESS.md'
        r = self.run_('start', self.goal); self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def run_(self, *args, stdin=''):
        return subprocess.run([sys.executable, HOOK, *args], input=stdin, capture_output=True, text=True,
                              env=self.env, cwd=self.repo)

    def state(self):
        return _rj(os.path.join(self.tmp, 'SURF-HUNG.json'))

    def log_(self):
        return _r(os.path.join(self.tmp, 'SURF-HUNG.log'))

    def events(self, kind):
        path = os.path.join(self.tmp, 'SURF-HUNG.events.jsonl')
        if not os.path.exists(path):
            return []
        return [e for e in map(json.loads, _r(path).splitlines()) if e.get('kind') == kind]

    def stop(self, text='NIGHTLANE: CONTINUE', tasks=HUNG):
        """One Stop of the cycle: the progress file is written once (as a cycle does), the reply differs each time."""
        if not os.path.exists(self.progress) or os.path.getmtime(self.progress) <= (self.state().get('cycle_started') or 0):
            time.sleep(0.01)
            with open(self.progress, 'a') as f:
                f.write('### entry\nResult: x\n**Next:** same thing\n')
        text = f'reply {time.time_ns()}\n{text}'  # identical replies are deduplicated as a re-fired Stop
        r = self.run_('hook-stop', stdin=json.dumps({'last_assistant_message': text, 'cwd': self.repo,
                                                     'session_id': f"sess-c{self.state()['cycle']}", 'background_tasks': tasks}))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r


class DeferredStops(HungTaskBase):
    def test_stops_a_never_ending_task_defers_twice_then_the_cycle_ends(self):
        self.stop()
        st = self.state()
        self.assertEqual((st['cycle'], st['deferred_end'], st['deferred_stops']), (1, 'CONTINUE', 1))
        self.stop()
        st = self.state()
        self.assertEqual((st['cycle'], st['deferred_stops']), (1, 2))
        self.assertNotIn('DRY spawn', self.log_())
        self.stop()  # well inside DEFER_CAP (20 min), yet the third Stop ends the cycle
        st = self.state()
        self.assertEqual(st['cycle'], 2)
        self.assertEqual([k for k in st if k.startswith('deferred_')], [])
        self.assertEqual(self.log_().count('DRY spawn'), 1)
        self.assertIn('bwlugfrdn still running', self.log_())

    def test_stops_a_reply_without_marker_after_deferrals_still_counts(self):
        self.stop(); self.stop()
        self.stop(text='still waiting on grep')  # no NIGHTLANE line: the remembered end is used
        self.assertEqual(self.state()['cycle'], 2)

    def test_stops_a_task_that_finishes_after_one_deferral_ends_normally(self):
        self.stop()
        self.stop(tasks=[{'id': 'bwlugfrdn', 'status': 'completed'}])
        st = self.state()
        self.assertEqual(st['cycle'], 2)
        self.assertNotIn('deferred_stops', st)
        self.assertNotIn('still running', self.log_())

    def test_stops_the_count_does_not_leak_into_the_next_cycle(self):
        self.stop(); self.stop(); self.stop()
        self.assertEqual(self.state()['cycle'], 2)
        self.run_('hook-prompt', stdin=json.dumps({'prompt': 'NIGHTLANE RESUME cycle 2/25'}))
        self.stop()  # cycle 2's first deferral starts again from 1
        st = self.state()
        self.assertEqual((st['cycle'], st['deferred_stops']), (2, 1))

    def test_stops_the_limit_comes_from_the_environment(self):
        self.env['NIGHTLANE_DEFER_STOPS'] = '0'
        self.stop()
        self.assertEqual(self.state()['cycle'], 2)


class ConfigFile(HungTaskBase):
    """The three DEFER_* knobs read ~/.nightlane/config.toml too (env first), like every other NIGHTLANE_* setting."""
    def config(self, text):
        path = os.path.join(self.tmp, 'config.toml')
        _w(path, text)
        self.env['NIGHTLANE_CONFIG'] = path

    def test_config_defer_stops_from_config_toml(self):
        self.config('defer_stops = 0\n')
        self.stop()
        self.assertEqual(self.state()['cycle'], 2)
        self.assertIn('0 deferred Stops', self.log_())

    def test_config_defer_cap_from_config_toml(self):
        self.config('defer_cap = 0.001\n')
        self.stop()  # the first Stop starts the deferral clock
        self.stop()
        self.assertEqual(self.state()['cycle'], 2)
        self.assertNotIn('deferred Stops', self.log_())

    def test_config_defer_stall_from_config_toml(self):
        self.config('defer_stall = 30\n')
        out = os.path.join(self.tmp, 'task.out'); _w(out, 'x\n')
        old = time.time() - 60; os.utime(out, (old, old))
        self.stop(tasks=[dict(HUNG[0], output_file=out)])
        self.assertEqual(self.state()['cycle'], 2)
        self.assertIn('stalled 1 min', self.log_())

    def test_config_the_environment_wins_over_config_toml(self):
        self.config('defer_stops = 0\n')
        self.env['NIGHTLANE_DEFER_STOPS'] = '2'
        self.stop()
        self.assertEqual((self.state()['cycle'], self.state()['deferred_stops']), (1, 1))


class ForcedEnd(HungTaskBase):
    def test_forced_by_the_stop_cap_is_logged_and_recorded(self):
        self.stop(); self.stop(); self.stop()
        self.assertEqual(self.state()['cycle'], 2)
        self.assertIn('bwlugfrdn still running 0 min after the cycle ended — deferral forced to end (2 deferred Stops)',
                      self.log_())
        ev = self.events('defer_forced')
        self.assertEqual(len(ev), 1)
        self.assertEqual((ev[0]['cycle'], ev[0]['detail']), (1, '2 deferred Stops: bwlugfrdn'))

    def test_forced_by_the_time_cap_names_the_minutes(self):
        self.stop()
        st = self.state(); st['deferred_since'] -= 1300; _wj(os.path.join(self.tmp, 'SURF-HUNG.json'), st)
        self.stop()  # only one deferred Stop so far: the time cap, not the Stop cap, ends it
        self.assertEqual(self.state()['cycle'], 2)
        self.assertIn('deferral forced to end (21 min)', self.log_())
        self.assertIn('bwlugfrdn still running 21 min', self.log_())
        self.assertEqual([e['detail'] for e in self.events('defer_forced')], ['21 min: bwlugfrdn'])

    def test_forced_a_normal_end_writes_neither(self):
        self.stop()
        self.stop(tasks=[{'id': 'bwlugfrdn', 'status': 'completed'}])
        self.assertEqual(self.state()['cycle'], 2)
        self.assertNotIn('forced', self.log_())
        self.assertEqual(self.events('defer_forced'), [])

    def test_forced_the_notification_text_names_task_and_reason(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
        from nightlane.i18n import t
        msg = t('core.defer_forced', goal='G.md', cycle=11, ids='bwlugfrdn', reason='2 deferred Stops')
        self.assertIn('G.md, cycle 11', msg)
        self.assertIn('bwlugfrdn still running after 2 deferred Stops', msg)


class Stall(HungTaskBase):
    def output(self, age, name='bwlugfrdn.output'):
        path = os.path.join(self.tmp, name)
        _w(path, 'partial grep output\n')
        then = time.time() - age
        os.utime(path, (then, then))
        return path

    def task(self, **kw):
        return [dict(HUNG[0], **kw)]

    def test_stall_an_output_file_untouched_for_11_min_ends_the_cycle_on_the_first_stop(self):
        self.stop(tasks=self.task(output_file=self.output(11 * 60)))
        self.assertEqual(self.state()['cycle'], 2)
        self.assertIn('deferral forced to end (stalled 11 min)', self.log_())
        self.assertEqual([e['detail'] for e in self.events('defer_forced')], ['stalled 11 min: bwlugfrdn'])

    def test_stall_a_file_touched_1_min_ago_still_defers(self):
        self.stop(tasks=self.task(output_file=self.output(60)))
        st = self.state()
        self.assertEqual((st['cycle'], st['deferred_stops']), (1, 1))
        self.assertEqual(self.events('defer_forced'), [])

    def test_stall_the_other_payload_keys_and_relative_paths_count(self):
        self.output(11 * 60, 'rel.output')
        rel = os.path.relpath(os.path.join(self.tmp, 'rel.output'), self.repo)
        self.stop(tasks=self.task(outputFile='/no/such/file', output_path=rel))
        self.assertEqual(self.state()['cycle'], 2)
        self.assertIn('stalled 11 min', self.log_())

    def test_stall_one_live_task_without_a_file_falls_back_to_the_caps(self):
        tasks = self.task(output_file=self.output(11 * 60)) + [{'id': 'sub1', 'status': 'running'}]
        self.stop(tasks=tasks)
        self.assertEqual((self.state()['cycle'], self.state()['deferred_stops']), (1, 1))
        self.stop(tasks=tasks); self.stop(tasks=tasks)
        self.assertEqual(self.state()['cycle'], 2)
        self.assertIn('(2 deferred Stops)', self.log_())

    def test_stall_a_missing_output_file_falls_back_to_the_caps(self):
        self.stop(tasks=self.task(output_file=os.path.join(self.tmp, 'gone.output')))
        self.assertEqual(self.state()['cycle'], 1)

    def test_stall_the_threshold_comes_from_the_environment(self):
        self.env['NIGHTLANE_DEFER_STALL'] = '30'
        self.stop(tasks=self.task(output_file=self.output(60)))
        self.assertEqual(self.state()['cycle'], 2)
        self.assertIn('stalled 1 min', self.log_())



class Kill(HungTaskBase):
    def sleeper(self):
        proc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])
        self.addCleanup(lambda: proc.poll() is None and (proc.kill(), proc.wait()))
        return proc

    def test_kill_a_forced_end_terminates_the_hung_task(self):
        proc = self.sleeper()
        tasks = [dict(HUNG[0], pid=proc.pid)]
        self.stop(tasks=tasks); self.stop(tasks=tasks)
        self.assertIsNone(proc.poll())  # deferring never kills
        self.stop(tasks=tasks)
        self.assertEqual(self.state()['cycle'], 2)
        self.assertEqual(proc.wait(timeout=5), -15)
        self.assertIn(f'killed bwlugfrdn (pid {proc.pid})', self.log_())

    def test_kill_a_normal_end_leaves_the_process_alone(self):
        proc = self.sleeper()
        self.stop(tasks=[dict(HUNG[0], pid=proc.pid)])
        self.stop(tasks=[dict(HUNG[0], pid=proc.pid, status='completed')])
        self.assertEqual(self.state()['cycle'], 2)
        self.assertIsNone(proc.poll())
        self.assertNotIn('killed', self.log_())

    def test_kill_pid_1_the_parent_and_junk_are_never_signalled(self):
        tasks = [dict(HUNG[0], pid=1), {'id': 'me', 'status': 'running', 'pid': os.getpid()},
                 {'id': 'str', 'status': 'running', 'pid': str(os.getpid())}, {'id': 'nopid', 'status': 'running'}]
        self.stop(tasks=tasks); self.stop(tasks=tasks); self.stop(tasks=tasks)
        self.assertEqual(self.state()['cycle'], 2)
        self.assertNotIn('kill', self.log_())  # the test process (the hook's parent) is still here to check

    def test_kill_in_process_skips_own_pid_and_reports_errors(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
        from unittest import mock
        from nightlane import core
        sent, lines = [], []

        def fake_kill(pid, sig):
            sent.append((pid, sig))
            if pid == 4242 and sig:
                raise PermissionError('Operation not permitted')
        with mock.patch.object(core.os, 'kill', fake_kill):
            core.kill_tasks([{'id': 'a', 'pid': 1}, {'id': 'b', 'pid': os.getpid()}, {'id': 'c', 'pid': os.getppid()},
                             {'id': 'd', 'pid': True}, {'id': 'e', 'pid': 4242}], lines.append)
        self.assertEqual({p for p, _ in sent}, {4242})
        self.assertEqual(lines, ['could not kill e: Operation not permitted'])

    def test_kill_an_already_finished_pid_is_skipped_quietly(self):
        proc = subprocess.Popen([sys.executable, '-c', 'pass']); proc.wait()
        tasks = [dict(HUNG[0], pid=proc.pid)]
        self.stop(tasks=tasks); self.stop(tasks=tasks); self.stop(tasks=tasks)
        self.assertEqual(self.state()['cycle'], 2)
        self.assertNotIn('kill', self.log_())


if __name__ == '__main__':
    unittest.main()
