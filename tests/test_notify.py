"""v3 U18: notifiers — ntfy, generic webhook (Slack/Discord JSON), desktop, Telegram; config, doctor, CLI."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import http.server, io, json, os, shutil, socket, subprocess, sys, tempfile, threading, time, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import cli as apcli, core, doctor, notify  # noqa: E402

VARS = ('NIGHTLANE_NO_NOTIFY', 'NIGHTLANE_TELEGRAM_ENV', 'NIGHTLANE_NOTIFY_TELEGRAM_ENV', 'NIGHTLANE_NOTIFY_NTFY',
        'NIGHTLANE_NOTIFY_NTFY_TOKEN', 'NIGHTLANE_NOTIFY_WEBHOOK', 'NIGHTLANE_NOTIFY_WEBHOOK_FORMAT',
        'NIGHTLANE_NOTIFY_DESKTOP', 'NIGHTLANE_NOTIFY_TIMEOUT')


class Recorder(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        self.server.got.append({'path': self.path, 'headers': dict(self.headers), 'body': body})
        code = 500 if self.path.startswith('/fail') else 200
        if self.path.startswith('/slow'):
            time.sleep(3)
        self.send_response(code)
        self.end_headers()
        self.wfile.write(b'ok')

    def log_message(self, *a):
        pass


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        envp = mock.patch.dict(os.environ, HOME=self.tmp, NIGHTLANE_CONFIG=os.devnull)
        envp.start(); self.addCleanup(envp.stop)
        for k in VARS:
            os.environ.pop(k, None)
        self.srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Recorder)
        self.srv.got = []
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f'http://127.0.0.1:{self.srv.server_address[1]}'
        self.addCleanup(self.reap)  # runs first: detached senders finish before the server goes away

    @staticmethod
    def reap():
        for c in notify._children:
            try:
                c.wait(timeout=15)
            except subprocess.TimeoutExpired:
                c.kill(); c.wait()
        notify._children.clear()

    def wait_for(self, n, secs=15):
        end = time.time() + secs
        while len(self.srv.got) < n and time.time() < end:
            time.sleep(0.05)
        return self.srv.got


class Channels(Base):
    def test_none_configured(self):
        self.assertEqual(notify.channels(), [])
        self.assertEqual(notify.send('x', sync=True), [])

    def test_no_notify_wins(self):
        os.environ['NIGHTLANE_NOTIFY_NTFY'] = self.url + '/t'
        os.environ['NIGHTLANE_NO_NOTIFY'] = '1'
        self.assertEqual(notify.send('x', sync=True), [])
        self.assertEqual(self.srv.got, [])

    def test_ntfy_topic_and_url(self):
        self.assertEqual(notify.ntfy_url('my-topic'), 'https://ntfy.sh/my-topic')
        self.assertEqual(notify.ntfy_url('a b/'), 'https://ntfy.sh/a%20b')
        self.assertEqual(notify.ntfy_url('https://ntfy.example.org/t'), 'https://ntfy.example.org/t')

    def test_config_file_section(self):
        cfg = os.path.join(self.tmp, 'config.toml')
        with open(cfg, 'w') as f:
            f.write(f'[notify]\nntfy = ["{self.url}/a", "{self.url}/b"]\nwebhook = "{self.url}/hook"\ndesktop = true\n')
        os.environ['NIGHTLANE_CONFIG'] = cfg
        kinds = [(c['kind'], c['target']) for c in notify.channels()]
        self.assertEqual(kinds, [('ntfy', self.url + '/a'), ('ntfy', self.url + '/b'),
                                 ('webhook', self.url + '/hook'), ('desktop', sys.platform)])
        os.environ['NIGHTLANE_NOTIFY_DESKTOP'] = '0'  # env wins over the file
        self.assertNotIn('desktop', [c['kind'] for c in notify.channels()])

    def test_telegram_env_alias(self):
        env = os.path.join(self.tmp, 'tg.env')
        open(env, 'w').close()
        os.environ['NIGHTLANE_TELEGRAM_ENV'] = env
        self.assertEqual(notify.channels(), [{'kind': 'telegram', 'target': env}])
        os.environ['NIGHTLANE_NOTIFY_TELEGRAM_ENV'] = os.path.join(self.tmp, 'missing.env')
        self.assertEqual(notify.channels(), [])


class Http(Base):
    def test_ntfy_sync(self):
        os.environ['NIGHTLANE_NOTIFY_NTFY'] = self.url + '/topic'
        os.environ['NIGHTLANE_NOTIFY_NTFY_TOKEN'] = 'tk_secret'
        [r] = notify.send('lane done — ✓ çok iyi', sync=True)
        self.assertTrue(r['ok'], r)
        [got] = self.srv.got
        self.assertEqual(got['path'], '/topic')
        self.assertEqual(got['body'].decode('utf-8'), 'lane done — ✓ çok iyi')
        self.assertEqual(got['headers']['Title'], 'nightlane')
        self.assertEqual(got['headers']['Authorization'], 'Bearer tk_secret')
        self.assertNotIn('tk_secret', json.dumps(r))

    def test_webhook_formats(self):
        self.assertEqual(notify.webhook_body('https://hooks.slack.com/services/x', 'hi'), {'text': 'hi'})
        self.assertEqual(notify.webhook_body('https://discord.com/api/webhooks/1/x', 'hi'), {'content': 'hi'})
        self.assertEqual(len(notify.webhook_body('https://discord.com/api/webhooks/1/x', 'y' * 5000)['content']),
                         2000)
        self.assertEqual(notify.webhook_body('https://example.org/x', 'hi', 'discord'), {'content': 'hi'})
        os.environ['NIGHTLANE_NOTIFY_WEBHOOK'] = self.url + '/hook'
        [r] = notify.send('morning report', sync=True)
        self.assertTrue(r['ok'])
        self.assertEqual(json.loads(self.srv.got[0]['body']), {'text': 'morning report'})
        self.assertEqual(self.srv.got[0]['headers']['Content-Type'], 'application/json')

    def test_failures_never_raise(self):
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            dead = s.getsockname()[1]
        os.environ['NIGHTLANE_NOTIFY_WEBHOOK'] = f'{self.url}/fail http://127.0.0.1:{dead}/x not-a-url'
        res = notify.send('x', sync=True)
        self.assertEqual([r['ok'] for r in res], [False, False, False])
        self.assertIn('500', res[0]['detail'])

    def test_timeout(self):
        os.environ['NIGHTLANE_NOTIFY_WEBHOOK'] = self.url + '/slow'
        os.environ['NIGHTLANE_NOTIFY_TIMEOUT'] = '1'
        t0 = time.time()
        [r] = notify.send('x', sync=True)
        self.assertFalse(r['ok'])
        self.assertLess(time.time() - t0, 2.9)

    def test_async_returns_at_once_and_delivers(self):
        os.environ['NIGHTLANE_NOTIFY_NTFY'] = self.url + '/a'
        os.environ['NIGHTLANE_NOTIFY_WEBHOOK'] = self.url + '/hook'
        t0 = time.time()
        res = notify.send('from a hook')
        self.assertLess(time.time() - t0, 1.0)
        self.assertEqual([r['detail'] for r in res], ['sent in background'] * 2)
        got = self.wait_for(2)
        self.assertEqual(sorted(g['path'] for g in got), ['/a', '/hook'])

    def test_core_notify_routes_through_notifiers(self):
        os.environ['NIGHTLANE_NOTIFY_NTFY'] = self.url + '/core'
        core.notify('hello from core')
        [got] = self.wait_for(1)
        self.assertEqual(got['body'], 'hello from core\ntalk here: `nightlane go`'.encode())  # W96: says where to talk


class Desktop(Base):
    def test_argv(self):
        mac = notify.desktop_argv('done "quoted"; rm -rf /', 'darwin')
        self.assertEqual(mac[0], 'osascript')
        self.assertEqual(mac[-1], 'done "quoted"; rm -rf /')  # an argument, never spliced into the script
        self.assertNotIn('rm -rf', ' '.join(mac[:-1]))
        self.assertEqual(notify.desktop_argv('hi', 'linux'), ['notify-send', '--app-name', 'nightlane', 'nightlane', 'hi'])
        self.assertEqual(len(notify.desktop_argv('z' * 1000, 'linux')[-1]), notify.DESKTOP_MAX)

    def test_fake_binary(self):
        bindir = os.path.join(self.tmp, 'bin'); os.makedirs(bindir)
        log = os.path.join(self.tmp, 'argv.log')
        tool = notify.desktop_argv('x')[0]
        with open(os.path.join(bindir, tool), 'w') as f:
            f.write(f'#!/bin/sh\nprintf "%s\\n" "$@" > {log}\n')
        os.chmod(os.path.join(bindir, tool), 0o755)
        os.environ['PATH'] = bindir + os.pathsep + os.environ.get('PATH', '')
        os.environ['NIGHTLANE_NOTIFY_DESKTOP'] = 'yes'
        [r] = notify.send('lane finished', sync=True)
        self.assertTrue(r['ok'], r)
        with open(log) as f:
            self.assertEqual(f.read().splitlines()[-1], 'lane finished')

    def test_missing_binary(self):
        os.environ['PATH'] = self.tmp
        os.environ['NIGHTLANE_NOTIFY_DESKTOP'] = '1'
        [r] = notify.send('x', sync=True)
        self.assertFalse(r['ok'])
        self.assertIn('not found', r['detail'])
        [d] = doctor.c_notifier()
        self.assertEqual(d['status'], doctor.WARN)


class DoctorAndCli(Base):
    def test_doctor_lists_channels_redacted(self):
        os.environ['NIGHTLANE_NOTIFY_NTFY'] = 'supersecrettopic'
        os.environ['NIGHTLANE_NOTIFY_WEBHOOK'] = 'https://hooks.slack.com/services/T000/B000/XXXXSECRET'
        res = doctor.c_notifier()
        self.assertEqual([r['status'] for r in res], [doctor.OK, doctor.OK])
        blob = json.dumps(res, ensure_ascii=False)
        self.assertNotIn('supersecrettopic', blob)
        self.assertNotIn('XXXXSECRET', blob)
        self.assertIn('ntfy.sh/sup…', blob)
        self.assertIn('hooks.slack.com', blob)

    def test_doctor_none(self):
        [r] = doctor.c_notifier()
        self.assertEqual(r['status'], doctor.WARN)
        self.assertIn('[notify]', r['fix'])

    def run_cli(self, *args):
        out = io.StringIO()
        with mock.patch('sys.stdout', out):
            rc = apcli.main(['notify', *args])
        return rc, out.getvalue()

    def test_cli(self):
        rc, out = self.run_cli()
        self.assertEqual(rc, 1)
        self.assertIn('no notifier configured', out)
        os.environ['NIGHTLANE_NOTIFY_NTFY'] = self.url + '/t'
        rc, out = self.run_cli('hello', 'there')
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.srv.got[0]['body'], b'hello there')
        os.environ['NIGHTLANE_NOTIFY_WEBHOOK'] = self.url + '/fail'
        rc, out = self.run_cli()
        self.assertEqual(rc, 1)
        self.assertIn('FAIL webhook', out)
        rc, out = self.run_cli('--help')
        self.assertEqual(rc, 0)
        h = io.StringIO()
        with mock.patch('sys.stdout', h):
            apcli.main(['help', 'all'])
        self.assertIn('notify [TEXT]', h.getvalue())

    def test_report_notify_flag(self):
        state = os.path.join(self.tmp, 'state'); os.makedirs(state)
        os.environ['NIGHTLANE_NOTIFY_NTFY'] = self.url + '/report'
        out = io.StringIO()
        with mock.patch.object(core, 'STATE_DIR', state), mock.patch('sys.stdout', out):
            rc = core.cli(['report', '--notify'])
        self.assertEqual(rc, 0)
        [got] = self.wait_for(1)
        self.assertEqual(got['path'], '/report')
        self.assertTrue(got['body'])


if __name__ == '__main__':
    unittest.main()
