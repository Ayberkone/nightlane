"""The dashboard/inbox page on an empty state, a 1-lane state and a 60-lane state (generated).

Walked in headless Chrome (all three states, static file + served write/read modes): no console errors, the 60-lane
page renders every lane. Pinned here: every page renders in every mode, its inline script parses (node, when there),
it loads in headless Chrome without an uncaught error (when Chrome is there), the empty page points a newcomer at
`nightlane demo`, and nothing secret rides along (the write token only in write mode, never the LAN token).
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import concurrent.futures, json, os, re, shutil, subprocess, tempfile, time, unittest, unittest.mock

from nightlane import dashboard_data as dd, dashboard_serve as ds, i18n

NOW = 1796300000.0
SIZES = (0, 1, 60)
STATUSES = ('running', 'finished', 'blocked', 'stalled')
WRITE_TOKEN = 'wtok-3f9a1c'
LAN_TOKEN = 'lan-secret-77b2e0'
CHROME_TRY_S = 25  # one headless Chrome load; a hung one is killed and tried again
CHROME_TRIES = 2


def iso(ts):
    return time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(ts))


def make_state(d, n):
    """n lanes in four kinds (running, finished, blocked, stalled); every third one asks the owner a question."""
    os.makedirs(os.path.join(d, 'supervisor'), exist_ok=True)
    for i in range(n):
        g = os.path.join(d, f'NIGHTLANE-lane{i}.md')
        p = os.path.join(d, f'NIGHTLANE-lane{i}-PROGRESS.md')
        with open(g, 'w') as f:
            f.write('# goal\n\n- [x] U1 first\n  - done: deadbee\n- [ ] U2 second\n- [ ] U3 third\n')
        with open(p, 'w') as f:
            f.write('### cycle 1\n**Ask:** which colour?\nDecided: blue\n' if i % 3 == 0 else '')
        st = dict(status=STATUSES[i % 4], goal=g, progress=p, cycle=3, max_cycles=10, deadline=iso(NOW + 8 * 3600),
                  started=iso(NOW - 3600), repo=d)
        with open(os.path.join(d, f'S{i}.json'), 'w') as f:
            json.dump(st, f)
        with open(os.path.join(d, f'S{i}.log'), 'w') as f:
            f.write('[x] START\n')


def chrome():
    for c in ('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', shutil.which('google-chrome') or '',
              shutil.which('chromium') or '', shutil.which('chromium-browser') or ''):
        if c and os.access(c, os.X_OK):
            return c
    return None


class Pages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.env = {k: os.environ.get(k) for k in ('NIGHTLANE_DASH_TABS', 'NIGHTLANE_DASHBOARD_TOKEN')}
        os.environ['NIGHTLANE_DASH_TABS'] = 'off'  # never read the real cmux tree from a test
        os.environ['NIGHTLANE_DASHBOARD_TOKEN'] = LAN_TOKEN
        cls.models, cls.pages = {}, {}
        for n in SIZES:
            d = os.path.join(cls.tmp, f'state{n}')
            make_state(d, n)
            m = cls.models[n] = dd.build(d, NOW)
            for mode in ('', 'write', 'read'):
                code, ctype, body = ds.render('/', d, mode, WRITE_TOKEN if mode == 'write' else '', model=m)
                cls.pages[n, mode] = (code, ctype, body.decode())

    @classmethod
    def tearDownClass(cls):
        for k, v in cls.env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_every_state_renders_in_every_mode(self):
        for (n, mode), (code, ctype, html) in self.pages.items():
            with self.subTest(n=n, mode=mode):
                self.assertEqual((code, ctype), (200, 'text/html; charset=utf-8'))
                self.assertTrue(html.startswith('<!doctype html>') and html.rstrip().endswith('</html>'))
                self.assertEqual(html.count('<script>'), 1)
                self.assertNotIn('Traceback', html)

    def test_the_model_has_what_was_generated(self):
        self.assertEqual([len(self.models[n]['lanes']) for n in SIZES], list(SIZES))

    def test_sixty_lanes_all_on_the_page(self):
        html = self.pages[60, ''][2]
        for i in range(60):
            self.assertIn(f'>lane{i}<', html)
        n = len(self.models[60]['attention'])
        self.assertGreater(n, 0)
        self.assertIn(f'<title>({n}) Nightlane</title>', html)

    def test_empty_page_reads_well(self):
        html = self.pages[0, ''][2]
        self.assertIn('<title>Nightlane</title>', html)  # no "(0)"
        for lang in ('en', 'tr'):
            for key in ('dash.inbox.needs_none', 'dash.v3.start_one', 'dash.v3.try_demo'):
                self.assertIn(i18n.t(key, lang).replace('"', '&quot;').replace('<', '&lt;').replace('>', '&gt;'),
                              html, (key, lang))

    def test_demo_hint_only_when_empty(self):
        page = re.sub(r'<script>.*?</script>', '', self.pages[1, ''][2], flags=re.S)
        self.assertNotIn(i18n.t('dash.v3.try_demo', 'en'), page)

    def test_nothing_secret_in_the_html(self):
        for (n, mode), (_c, _t, html) in self.pages.items():
            with self.subTest(n=n, mode=mode):
                self.assertNotIn(LAN_TOKEN, html)
                if mode == 'write':
                    self.assertIn(f'<meta name="nl-write" content="{WRITE_TOKEN}">', html)
                else:
                    self.assertNotIn(WRITE_TOKEN, html)
                    self.assertNotIn('<meta name="nl-write"', html)

    def test_status_js_has_no_token(self):
        d = os.path.join(self.tmp, 'state1')
        for path in ('/status.js', '/status.json'):
            body = ds.render(path, d, model=self.models[1])[2].decode()
            self.assertNotIn(LAN_TOKEN, body)
            self.assertNotIn(WRITE_TOKEN, body)

    @unittest.skipUnless(shutil.which('node'), 'node not installed')
    def test_inline_script_parses(self):
        for n in SIZES:
            js = re.search(r'<script>(.*?)</script>', self.pages[n, ''][2], re.S).group(1)
            path = os.path.join(self.tmp, f'app{n}.js')
            with open(path, 'w') as f:
                f.write(js)
            r = subprocess.run(['node', '--check', path], capture_output=True, text=True, timeout=_fsutil.scaled(60))
            self.assertEqual(r.returncode, 0, r.stderr)

    def load(self, path, profile='profile'):
        """(dom, uncaught console errors) of one file in headless Chrome; skips the test when Chrome cannot run.
        Under a temp HOME Chrome exits 2 at teardown although the DOM and the console lines are complete, so the
        exit code is not used. Chromes that run at the same time need their own `profile` (a profile dir is
        locked by the Chrome using it). Now and then one Chrome hangs and never exits (seen once in a full
        suite; a healthy load takes 2-20 s): it is killed after CHROME_TRY_S and tried once more in a fresh
        profile, so a hang costs at most two tries and stays under the suite's 60 s test time limit."""
        why = ''
        for attempt in range(CHROME_TRIES):
            try:
                r = subprocess.run([chrome(), '--headless=new', '--disable-gpu', '--no-first-run',
                                    '--user-data-dir=' + os.path.join(self.tmp, f'{profile}-try{attempt}'),
                                    '--enable-logging=stderr', '--v=0', '--virtual-time-budget=20000', '--dump-dom',
                                    'file://' + path],
                                   capture_output=True, text=True, timeout=CHROME_TRY_S)
                return r.stdout, [ln for ln in r.stderr.splitlines() if 'CONSOLE' in ln and 'Uncaught' in ln]
            except subprocess.TimeoutExpired as e:
                why = f'hung {attempt + 1} times: {e!r}'
            except OSError as e:
                why = f'did not run: {e!r}'
                break
        self.skipTest(f'headless Chrome {why}')  # the one skip of the Chrome check, as before the retry

    @unittest.skipUnless(chrome(), 'Chrome not installed')
    def test_no_js_errors_in_headless_chrome(self):
        """The static page next to its status.js (the 15 s reload runs inside the virtual time budget).
        The canary and every page load in their own Chrome at the same time: four Chromes one after the other
        were the slowest test of the suite (18 s idle, 80 s under load)."""
        canary = os.path.join(self.tmp, 'canary.html')
        with open(canary, 'w') as f:
            f.write('<script>no_such_function()</script>')
        pages = {}
        for n in SIZES:
            out = os.path.join(self.tmp, f'static{n}')
            dd.write(out, os.path.join(self.tmp, f'state{n}'), NOW, self.models[n])
            with open(os.path.join(out, 'index.html'), 'w') as f:
                f.write(self.pages[n, ''][2])
            pages[n] = os.path.join(out, 'index.html')
        with concurrent.futures.ThreadPoolExecutor(len(pages) + 1) as pool:
            canary_run = pool.submit(self.load, canary, 'profile-canary')
            runs = {n: pool.submit(self.load, path, f'profile{n}') for n, path in pages.items()}
            if not canary_run.result()[1]:
                self.skipTest('this Chrome does not log console errors to stderr')
            results = {n: run.result() for n, run in runs.items()}
        for n in SIZES:
            dom, errors = results[n]
            self.assertEqual(errors, [], n)
            self.assertIn('id="inbox"', dom, n)


class HungChrome(unittest.TestCase):
    """A Chrome that hangs once is retried in a fresh profile instead of eating the whole test time limit
    (suite-speed U4: one hung Chrome sat out a 90 s timeout and failed the suite's 60 s limit)."""

    def setUp(self):
        self.page = Pages('test_inline_script_parses')
        self.page.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.page.tmp, True)
        self.calls = []

    def fake_run(self, hangs):
        def run(cmd, **kw):
            self.calls.append((cmd, kw['timeout']))
            if len(self.calls) <= hangs:
                raise subprocess.TimeoutExpired(cmd, kw['timeout'])
            return subprocess.CompletedProcess(cmd, 0, '<div id="inbox"></div>', '')
        return run

    def test_a_hung_chrome_is_tried_again_in_a_fresh_profile(self):
        with unittest.mock.patch.object(subprocess, 'run', self.fake_run(1)), \
                unittest.mock.patch(__name__ + '.chrome', return_value='chrome'):
            try:
                dom, errors = self.page.load('/x.html', 'p1')
            except unittest.SkipTest as e:
                self.fail(f'one hang skipped the Chrome check instead of trying again: {e}')
        self.assertEqual((dom, errors), ('<div id="inbox"></div>', []))
        self.assertEqual(len(self.calls), 2)
        profiles = [next(a for a in cmd if a.startswith('--user-data-dir=')) for cmd, _ in self.calls]
        self.assertNotEqual(profiles[0], profiles[1])

    def test_every_try_together_stays_under_the_test_time_limit(self):
        with unittest.mock.patch.object(subprocess, 'run', self.fake_run(99)), \
                unittest.mock.patch(__name__ + '.chrome', return_value='chrome'):
            with self.assertRaises(unittest.SkipTest):
                self.page.load('/x.html', 'p1')
        self.assertEqual(len(self.calls), CHROME_TRIES)
        # NIGHTLANE_TEST_TIME_LIMIT=0 turns the guard off; the tries must still fit the default limit then
        self.assertLess(sum(t for _, t in self.calls), _fsutil.time_limit() or 60.0)

    def test_a_chrome_that_cannot_start_skips_at_once_without_a_retry(self):
        def run(cmd, **kw):
            self.calls.append((cmd, kw['timeout']))
            raise FileNotFoundError(cmd[0])
        with unittest.mock.patch.object(subprocess, 'run', run), \
                unittest.mock.patch(__name__ + '.chrome', return_value='chrome'):
            with self.assertRaisesRegex(unittest.SkipTest, 'did not run'):
                self.page.load('/x.html', 'p1')
        self.assertEqual(len(self.calls), 1)

if __name__ == '__main__':
    unittest.main()
