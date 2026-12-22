"""v2 U10: nightlane/dashboard_data.py — the dashboard model, built from fixture state dirs.
Run: python3 -m unittest tests/test_dashboard_data.py"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
spec = importlib.util.spec_from_file_location('dashboard_data', os.path.join(ROOT, 'nightlane', 'dashboard_data.py'))
dd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dd)
sys.path.insert(0, ROOT)
from nightlane import goalfile  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
from _fsutil import _r, _rj, _w, _wj  # noqa: E402

NOW = time.time()


def iso(ts):
    return datetime.fromtimestamp(ts).isoformat(timespec='seconds')


class Fixture(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.d, 'supervisor'))

    def lane(self, sid, status='running', goal='- [ ] U1 a\n', progress='', events=(), log='[x] START\n', **extra):
        g = os.path.join(self.d, f'NIGHTLANE-{sid}.md')
        p = os.path.join(self.d, f'NIGHTLANE-{sid}-PROGRESS.md')
        _w(g, goal)
        _w(p, progress)
        st = dict(status=status, goal=g, progress=p, cycle=3, max_cycles=10, deadline=iso(NOW + 8 * 3600), **extra)
        _wj(os.path.join(self.d, f'{sid}.json'), st)
        _w(os.path.join(self.d, f'{sid}.log'), log)
        if events:
            with open(os.path.join(self.d, f'{sid}.events.jsonl'), 'w') as f:
                for e in events:
                    f.write((e if isinstance(e, str) else json.dumps(e)) + '\n')
        return g

    def heartbeat(self, age, pid=None):
        _wj(os.path.join(self.d, 'supervisor', 'heartbeat.json'), {'ts': int(NOW - age), 'pid': pid or os.getpid(), 'version': 'v2-u9', 'lanes': {}})

    def build(self):
        return dd.build(self.d, NOW)


class Supervisor(Fixture):
    def test_missing_heartbeat_is_down(self):
        self.assertEqual(self.build()['supervisor']['health'], 'down')

    def test_fresh_stale_old(self):
        for age, want in ((10, 'ok'), (dd.HB_STALE + 5, 'stale'), (dd.HB_DOWN + 5, 'down')):
            self.heartbeat(age)
            self.assertEqual(self.build()['supervisor']['health'], want, age)

    def test_dead_pid_is_down_even_when_fresh(self):
        p = subprocess.Popen([sys.executable, '-c', 'pass'])
        p.wait()
        self.heartbeat(5, pid=p.pid)
        sup = self.build()['supervisor']
        self.assertEqual((sup['health'], sup['pid_alive']), ('down', False))

    def test_garbage_heartbeat(self):
        _w(os.path.join(self.d, 'supervisor', 'heartbeat.json'), '{nope')
        self.assertEqual(self.build()['supervisor']['health'], 'down')


class Limits(Fixture):
    def test_fresh_and_stale_snapshot(self):
        path = os.path.join(self.d, 'ratelimits.json')
        _wj(path, {'ts': NOW - 30, 'five_hour': {'used_percentage': 31}, 'seven_day': {'used_percentage': 12}})
        lim = self.build()['limits']
        self.assertEqual((lim['five_hour']['used_percentage'], lim['seven_day']['used_percentage'], lim['age']), (31, 12, 30))
        _wj(path, {'ts': NOW - 3600, 'five_hour': {'used_percentage': 31}})
        self.assertIsNone(self.build()['limits'])


class Lanes(Fixture):
    def test_empty_and_missing_dir(self):
        m = self.build()
        self.assertEqual((m['lanes'], m['attention'], m['timeline']), ([], [], []))
        m = dd.build(os.path.join(self.d, 'nope'), NOW)
        self.assertEqual((m['lanes'], m['supervisor']['health']), ([], 'down'))
        json.dumps(m)  # serialisable

    def test_lane_fields_from_goalfile_and_progress(self):
        goal = ('- [x] U1 a. done: abc1234\n- [ ] U2 b after:U1\n- [ ] U3 c after:U2\n- [ ] U4 [P] d\n')
        prog = '### 2026-11-27 cycle 2 — U1\nResult: ok\n**Next:** U2 — b\n'
        self.lane('A', goal=goal, progress=prog, log='OK surface:1\n' + ''.join(f'line {i}\n' for i in range(8)),
                  tokens={'main': {'output': 5}})
        _wj(os.path.join(self.d, 'supervisor', 'queue.json'), {'chains': {'A': [{'goal': '/x/NIGHTLANE-later.md'}]}, 'manager_surface': 'A'})
        l = self.build()['lanes'][0]
        self.assertEqual(l['goal_name'], 'A')
        self.assertEqual(l['units'], {'total': 4, 'done': 1, 'open': 3, 'blocked': 0, 'actionable': 3})
        self.assertEqual((l['ready'], l['next_unit'], l['next']), (['U2', 'U4'], 'U2', 'U2 — b'))
        self.assertEqual((l['cycle'], l['max_cycles'], l['state'], l['live']), (3, 10, 'running', True))
        self.assertEqual(l['log_tail'], [f'line {i}' for i in range(3, 8)])  # last 5, cmux `OK` echo dropped
        self.assertEqual((l['chain_queue'], l['manager'], l['tokens']), (['later'], True, {'main': {'output': 5}}))
        self.assertNotIn('_st', l)

    def test_v1_state_and_broken_files_load(self):
        self.lane('V1')  # no repo/start_sha/cycles/tokens
        _w(os.path.join(self.d, 'broken.json'), '{half')
        _wj(os.path.join(self.d, 'list.json'), [1, 2])
        m = self.build()
        self.assertEqual([l['surface'] for l in m['lanes']], ['V1'])
        self.assertIsNone(m['lanes'][0]['commits'])

    def test_order_and_hidden_old_finished(self):
        self.lane('OLD', 'finished', finished_at=iso(NOW - 3 * 86400))
        self.lane('NEWFIN', 'finished', finished_at=iso(NOW - 3600))
        self.lane('RUN')
        self.lane('Q', 'quarantined', quarantined={'ts': int(NOW - 60), 'reason': '5 restarts in 2 h'})
        m = self.build()
        names = [l['surface'] for l in m['lanes']]
        self.assertEqual(m['hidden_lanes'], 1)
        self.assertNotIn('OLD', names)
        self.assertEqual(names[-1], 'NEWFIN')
        self.assertEqual(set(names[:2]), {'RUN', 'Q'})

    def test_state_word_priority(self):
        self.lane('ATT', attention={'kind': 'permission_prompt', 'message': 'Bash?', 'ts': int(NOW - 10)},
                  limit={'until': iso(NOW + 600)})
        self.lane('LIM', limit={'until': iso(NOW + 600), 'kind': 'session'})
        self.lane('LIMPAST', limit={'until': iso(NOW - 600)})
        st = {l['surface']: l['state'] for l in self.build()['lanes']}
        self.assertEqual(st, {'ATT': 'needs-you', 'LIM': 'limit', 'LIMPAST': 'running'})

    def test_commits_and_diffstat_from_git(self):
        repo = tempfile.mkdtemp()
        git = lambda *a: subprocess.run(['git', '-C', repo, *a], capture_output=True, text=True, check=True).stdout.strip()  # noqa: E731
        git('init', '-q')
        git('-c', 'user.email=t@t', '-c', 'user.name=t', 'commit', '-q', '--allow-empty', '-m', 'base')
        base = git('rev-parse', 'HEAD')
        _w(os.path.join(repo, 'f.txt'), 'a\nb\n')
        git('add', 'f.txt')
        git('-c', 'user.email=t@t', '-c', 'user.name=t', 'commit', '-q', '-m', 'feat: f')
        self.lane('G', repo=repo, start_sha=base)
        l = dd.build(self.d, time.time())['lanes'][0]
        self.assertEqual((l['commits']['count'], l['commits']['recent'][0]['subject']), (1, 'feat: f'))
        self.assertLess(l['commits']['last_age'], 120)
        self.assertEqual((l['diffstat']['files'], l['diffstat']['insertions']), (1, 2))


class Attention(Fixture):
    def test_every_kind_with_lane_age_and_command(self):
        self.lane('P', attention={'kind': 'permission_prompt', 'message': 'Bash rm?', 'ts': int(NOW - 100)})
        self.lane('B', 'blocked', blocked={'error': 'billing_error', 'raw': 'pay', 'ts': int(NOW - 50)})
        self.lane('Q', 'quarantined', quarantined={'ts': int(NOW - 70), 'reason': '5 restarts'})
        self.lane('S', 'stalled')
        self.lane('L', limit={'until': iso(NOW + 900), 'kind': 'session'})
        self.lane('O', 'finished', finished_at=iso(NOW - 60),
                  goal='- [x] U1 a. done: abc1234\n- [x] U2 b\n- [ ] U3 c\n  - BLOCKED(owner): which key? — since 2026-11-27\n',
                  progress='### x cycle 1 — U1\n**Ask:** prod or staging?\n')
        items = self.build()['attention']
        kinds = [i['kind'] for i in items]
        # severity first; inside severity 1 oldest first: owner question (since 27 Nov) → quarantined (70 s) → ask (now)
        # An unproven tick needs the owner (severity 2), ahead of a limit that waits by itself
        self.assertEqual(kinds, ['needs_input', 'blocked', 'owner_question', 'quarantined', 'owner_question',
                                 'unverified', 'stalled', 'limit'])
        self.assertEqual([i['severity'] for i in items], sorted(i['severity'] for i in items))
        p = items[0]
        self.assertEqual((p['lane'], p['goal'], p['age']), ('P', 'P', 100))
        self.assertIn('Bash rm?', p['message'])
        for i in items:
            self.assertTrue(i['command'], i)
            self.assertIn(i['lane'], i['key'])
        self.assertIn('NIGHTLANE_LANE=S nightlane resume', next(i for i in items if i['kind'] == 'stalled')['command'])
        self.assertIn('NIGHTLANE_LANE=B nightlane resume', next(i for i in items if i['kind'] == 'blocked')['command'])
        msgs = [i['message'] for i in items if i['kind'] == 'owner_question']
        self.assertTrue(any('which key?' in m for m in msgs) and any('prod or staging?' in m for m in msgs))
        unv = next(i for i in items if i['kind'] == 'unverified')
        self.assertIn('U2', unv['message']); self.assertIn('nightlane verify ', unv['command'])
        self.assertIn('nightlane reject ', unv['then']); self.assertTrue(unv['then'].endswith(' U2'))
        self.assertEqual(len({i['key'] for i in items}), len(items))  # stable unique keys for DOM patching

    def test_oldest_first_within_a_severity(self):
        self.lane('NEW', attention={'kind': 'permission_prompt', 'ts': int(NOW - 10)})
        self.lane('OLDER', attention={'kind': 'agent_needs_input', 'ts': int(NOW - 900)})
        self.assertEqual([i['lane'] for i in self.build()['attention']], ['OLDER', 'NEW'])

    def test_limit_parked_attention_is_one_limit_item(self):
        self.lane('LP', attention={'kind': 'limit_parked', 'ts': int(NOW - 10)}, limit={'until': iso(NOW + 60)})
        self.assertEqual([i['kind'] for i in self.build()['attention']], ['limit'])

    def test_finished_lane_attention_not_shown(self):
        self.lane('F', 'finished', finished_at=iso(NOW - 60), attention={'kind': 'permission_prompt', 'ts': 1})
        self.assertEqual(self.build()['attention'], [])

    def test_ask_in_code_prose_is_not_an_ask(self):
        prog = '### c — U9\nResult: parses PROGRESS `**Ask:**` lines\n- **Ask:** real one?\n'
        self.assertEqual(goalfile.parse_progress_text(prog)['asks'], ['real one?'])


class TimelineAndToday(Fixture):
    def test_timeline_window_order_and_garbage(self):
        self.lane('A', events=[{'ts': NOW - 3 * 86400, 'kind': 'start'}, {'ts': NOW - 100, 'kind': 'start', 'cycle': 1},
                               'garbage', {'ts': NOW - 10, 'kind': 'cycle_end', 'cycle': 1, 'detail': 'CONTINUE'}])
        self.lane('B', events=[{'ts': NOW - 50, 'kind': 'stall', 'cycle': 2}])
        tl = self.build()['timeline']
        self.assertEqual([(e['lane'], e['kind']) for e in tl], [('A', 'cycle_end'), ('B', 'stall'), ('A', 'start')])
        self.assertEqual(tl[0]['goal'], 'A')

    def test_today_counts(self):
        t0 = dd.midnight(NOW)
        at = max(NOW, t0 + 7200)
        y = t0 - 3600
        self.lane('A', start_units=0, events=[
            {'ts': y, 'kind': 'cycle_end'}, {'ts': t0 + 60, 'kind': 'cycle_end'}, {'ts': t0 + 120, 'kind': 'cycle_end'},
            {'ts': t0 + 130, 'kind': 'stall'}, {'ts': t0 + 140, 'kind': 'resume'}, {'ts': t0 + 150, 'kind': 'finish'}],
            cycles=[{'n': 1, 'ended': iso(y), 'units_done': 2},
                    {'n': 2, 'ended': iso(t0 + 60), 'units_done': 3,
                     'tokens': {'main': {'input': 10, 'output': 5, 'cache_read': 999, 'cache_create': 1}, 'side': {'output': 4}}},
                    {'n': 3, 'ended': iso(t0 + 120), 'units_done': 5}])
        today = dd.build(self.d, at)['today']
        self.assertEqual((today['cycles'], today['stalls'], today['resumes'], today['finished']), (2, 1, 1, 1))
        self.assertEqual((today['units'], today['tokens']), (3, 20))


class Output(Fixture):
    def test_write_json_and_js(self):
        self.lane('X', progress='### a — U1\n**Next:** close </script><b>\n')
        out = tempfile.mkdtemp()
        dd.write(out, self.d, NOW)
        m = _rj(os.path.join(out, 'status.json'))
        self.assertEqual(m['schema'], 1)
        self.assertEqual(m['lanes'][0]['next'], 'close </script><b>')
        js = _r(os.path.join(out, 'status.js'))
        self.assertTrue(js.startswith('window.__AP=') and js.rstrip().endswith(';'))
        self.assertNotIn('</script>', js)
        self.assertEqual(json.loads(js.splitlines()[0][len('window.__AP='):].rstrip().rstrip(';').replace('<\\/', '</')), m)
        self.assertTrue(js.splitlines()[1].startswith('window.__APV='))
        self.assertEqual(sorted(f for f in os.listdir(out)), ['status.js', 'status.json'])  # no tmp left

    def test_write_finds_dashboard_page_when_loaded_by_path_alone(self):
        # write() imported its sibling by bare name, so the views line silently vanished unless another test
        # had already put scripts/ on sys.path — the suite passed, the test alone failed (order-dependent)
        self.lane('X')
        out = tempfile.mkdtemp()
        code = ('import importlib.util,sys; s=importlib.util.spec_from_file_location("dd", sys.argv[1]); '
                'm=importlib.util.module_from_spec(s); s.loader.exec_module(m); m.write(sys.argv[2], sys.argv[3])')
        r = subprocess.run([sys.executable, '-I', '-c', code, os.path.join(ROOT, 'nightlane', 'dashboard_data.py'), out, self.d],
                           capture_output=True, text=True, timeout=_fsutil.scaled(60), cwd=self.d)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn('dashboard views', r.stderr)
        self.assertIn('\nwindow.__APV=', _r(os.path.join(out, 'status.js')))

    def test_chain_status_page_all_writes_data_files(self):
        self.lane('X')
        out = tempfile.mkdtemp()
        env = dict(os.environ, NIGHTLANE_STATE_DIR=self.d, NIGHTLANE_DASHBOARD_DIR=out)
        env.pop('NIGHTLANE_CHAINS_ROOT', None)
        r = subprocess.run([sys.executable, os.path.join(ROOT, 'nightlane', 'chain_status_page.py'), '--all'],
                           env=env, capture_output=True, text=True, timeout=_fsutil.scaled(60))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(os.listdir(out)), ['index.html', 'status.js', 'status.json'])
        self.assertEqual(_rj(os.path.join(out, 'status.json'))['lanes'][0]['surface'], 'X')

    def test_never_writes_into_state_dir(self):
        self.lane('X', events=[{'ts': NOW, 'kind': 'start'}])
        before = sorted(os.listdir(self.d)), sorted(os.listdir(os.path.join(self.d, 'supervisor')))
        self.build()
        self.assertEqual((sorted(os.listdir(self.d)), sorted(os.listdir(os.path.join(self.d, 'supervisor')))), before)


if __name__ == '__main__':
    unittest.main()
