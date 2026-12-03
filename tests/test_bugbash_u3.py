"""bug-bash U3: the dashboard/inbox page on an empty state, a 1-lane state and a 60-lane state (generated).

Walked in headless Chrome (all three states, static file + served write/read modes): no console errors, the 60-lane
page renders every lane. Pinned here: every page renders in every mode, its inline script parses (node, when there),
it loads in headless Chrome without an uncaught error (when Chrome is there), the empty page points a newcomer at
`nightlane demo`, and nothing secret rides along (the write token only in write mode, never the LAN token).
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, re, shutil, subprocess, tempfile, time, unittest

from nightlane import dashboard_data as dd, dashboard_serve as ds, i18n

NOW = 1796300000.0
SIZES = (0, 1, 60)
STATUSES = ('running', 'finished', 'blocked', 'stalled')
WRITE_TOKEN = 'wtok-3f9a1c'
LAN_TOKEN = 'lan-secret-77b2e0'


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
            r = subprocess.run(['node', '--check', path], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)

    def load(self, path):
        """(dom, uncaught console errors) of one file in headless Chrome; skips the test when Chrome cannot run.
        Under a temp HOME Chrome exits 2 at teardown although the DOM and the console lines are complete, so the
        exit code is not used."""
        try:
            r = subprocess.run([chrome(), '--headless=new', '--disable-gpu', '--no-first-run',
                                '--user-data-dir=' + os.path.join(self.tmp, 'profile'), '--enable-logging=stderr',
                                '--v=0', '--virtual-time-budget=20000', '--dump-dom', 'file://' + path],
                               capture_output=True, text=True, timeout=90)
        except (OSError, subprocess.TimeoutExpired) as e:
            self.skipTest(f'headless Chrome did not run: {e!r}')
        return r.stdout, [ln for ln in r.stderr.splitlines() if 'CONSOLE' in ln and 'Uncaught' in ln]

    @unittest.skipUnless(chrome(), 'Chrome not installed')
    def test_no_js_errors_in_headless_chrome(self):
        """The static page next to its status.js (the 15 s reload runs inside the virtual time budget)."""
        canary = os.path.join(self.tmp, 'canary.html')
        with open(canary, 'w') as f:
            f.write('<script>no_such_function()</script>')
        if not self.load(canary)[1]:
            self.skipTest('this Chrome does not log console errors to stderr')
        for n in SIZES:
            out = os.path.join(self.tmp, f'static{n}')
            dd.write(out, os.path.join(self.tmp, f'state{n}'), NOW, self.models[n])
            with open(os.path.join(out, 'index.html'), 'w') as f:
                f.write(self.pages[n, ''][2])
            dom, errors = self.load(os.path.join(out, 'index.html'))
            self.assertEqual(errors, [], n)
            self.assertIn('id="inbox"', dom, n)

if __name__ == '__main__':
    unittest.main()
