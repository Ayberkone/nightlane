"""`nightlane dashboard --serve`: the dashboard over HTTP, re-rendered on every request.

The use case is a phone on the LAN or a Tailscale tailnet (read-only), and your own Mac (where
answers and suggestions are sent from the page). Rules:
- GET and HEAD everywhere. POST only on a loopback bind and only to /answer, /suggest/approve, /suggest/skip, with
  all of: the per-page write token (random per server run, in a <meta> of the page, compared in constant time) in
  `X-Nightlane-Token`, a loopback Host, an Origin equal to `http://<Host>` (no CSRF, no DNS rebinding), a JSON body
  (an HTML form cannot send one) of at most 16 KB, and the access token too when one is set. A non-loopback server
  answers every POST with 405 as before: nothing there can change a lane, and its cards say "answer on the Mac";
- `/ping` is the health check: {nightlane, pid, state_dir}, no lane reading, so it answers at
  once however big the state is; on a loopback server it needs no token (only this Mac can reach it);
- `/` (or `/index.html`) is the page, `/status.js` is what the page polls every 15 s, `/status.json` is the raw model;
  each request builds a fresh model from the state dir while that is quick; once a build takes SLOW_BUILD or longer
  (a big state) a request gets the last built model at once and one background rebuild starts
  (at most one at a time, REBUILD_GAP s apart at least; an answer or approval starts the next one without the gap);
- a token is required for any non-loopback host (`--token`, `NIGHTLANE_DASHBOARD_TOKEN`, else a random one that is
  printed once). It is accepted as `?token=` (which sets an HttpOnly SameSite=Strict cookie and redirects to the clean
  URL, so the token leaves the address bar), as that cookie, or as `Authorization: Bearer <token>`;
- on a loopback host without a token, the Host header must be a loopback name (a DNS-rebinding guard).
"""
import argparse, datetime as dt, hmac, http.cookies, http.server, ipaddress, json, os, secrets, signal, socket, socketserver, sys, threading, time, urllib.parse

from nightlane import config

COOKIE = 'ap_token'
DEFAULT_PORT = 8765
LOOPBACK_NAMES = ('localhost', 'localhost.')
SECURITY_HEADERS = (
    ('Cache-Control', 'no-store'),
    ('X-Content-Type-Options', 'nosniff'),
    ('Referrer-Policy', 'no-referrer'),
    ('X-Frame-Options', 'DENY'),
)
WRITE_ROUTES = ('/answer', '/suggest/approve', '/suggest/skip')
MAX_BODY = 16 * 1024
WRITE_HEADER = 'X-Nightlane-Token'
MODEL_ROUTES = ('/', '/index.html', '/status.js', '/status.json')
SLOW_BUILD = 1.0   # s: a model build this slow or slower → serve the last one and rebuild in the background
REBUILD_GAP = 5.0  # s: no background rebuild starts within this long of the end of the last build


def is_loopback(host):
    h = (host or '').strip().strip('[]').lower()
    if h in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def _host_name(header):
    """'127.0.0.1:8765' / '[::1]:8765' / 'localhost' → the bare host."""
    h = (header or '').strip()
    if h.startswith('['):
        return h[1:h.find(']')] if ']' in h else h
    return h.rsplit(':', 1)[0] if h.count(':') == 1 else h


class ModelCache:
    """The dashboard model of one server. While a build is quick, get() builds a fresh one
    every time (nothing goes stale). Once a build took `slow` s or longer, get() returns the last model at once and
    starts one background rebuild — never two at a time, and not within `gap` s of the end of the last build unless
    invalidate() was called (a write happened). A request never waits for a rebuild that is running, except the very
    first one when there is no model at all yet. `clock` and `start` (runs a function in the background) are seams."""

    def __init__(self, build, clock=None, start=None, slow=None, gap=None):
        self._build, self._clock = build, clock or time.monotonic
        self._start = start or (lambda fn: threading.Thread(target=fn, name='nightlane-model', daemon=True).start())
        self.slow_after = SLOW_BUILD if slow is None else slow
        self.gap = REBUILD_GAP if gap is None else gap
        self._lock = threading.Lock()
        self._done = threading.Event()
        self.model, self.took, self.slow = None, None, False
        self.running, self.built_at, self.dirty, self.rebuilds = False, None, False, 0

    def _store(self, model, t0):
        now = self._clock()
        with self._lock:
            self.model, self.took, self.slow = model, now - t0, now - t0 >= self.slow_after
            self.built_at = now if self.built_at is None else max(self.built_at, now)

    def _background(self):
        t0 = self._clock()
        try:
            self._store(self._build(), t0)
        except Exception as e:  # keep serving the last model; the next rebuild tries again
            print(f'dashboard model rebuild: {e!r}', file=sys.stderr)
        finally:
            with self._lock:
                self.running, done, self._done = False, self._done, threading.Event()
            done.set()

    def _begin(self):  # under the lock
        self.running, self.dirty = True, False
        self.rebuilds += 1
        self._start(self._background)

    def warm(self):
        """Start the first build in the background (a starting server), so the first request rarely waits."""
        with self._lock:
            if self.model is None and not self.running:
                self._begin()

    def invalidate(self):
        """A write happened: the next get() starts a rebuild without waiting out the gap."""
        with self._lock:
            self.dirty = True

    def get(self):
        with self._lock:
            if self.model is not None and self.slow:
                if not self.running and (self.dirty or self._clock() - self.built_at >= self.gap):
                    self._begin()
                return self.model
            done = self._done if self.model is None and self.running else None
        if done is not None:  # nothing to show yet: wait for the first build rather than start a second one
            done.wait()
            with self._lock:
                if self.model is not None:
                    return self.model
        t0 = self._clock()
        model = self._build()  # an error here is the request's (500), as before
        self._store(model, t0)
        return model


def render(path, state_dir=None, mode='', write_token='', model=None):
    """(status, content_type, body bytes) for one read-only route, from `model` or else built fresh from the state
    dir. mode 'write' (a loopback server: the page sends answers itself, with write_token) or 'read' (LAN: "answer on
    the Mac")."""
    from nightlane import chain_status_page, dashboard_data, dashboard_page
    if path not in MODEL_ROUTES:
        return 404, 'text/plain; charset=utf-8', b'not found\n'
    if model is None:
        model = dashboard_data.build(state_dir or config.state_dir())
    if path == '/status.json':
        return 200, 'application/json; charset=utf-8', json.dumps(model, ensure_ascii=False, indent=1).encode()
    if path == '/status.js':
        js = dashboard_data.to_js(model)
        try:
            js += dashboard_page.to_js(dashboard_page.views(model))
        except Exception as e:  # pragma: no cover - the model alone still updates the page
            print(f'dashboard views: {e!r}', file=sys.stderr)
        return 200, 'application/javascript; charset=utf-8', js.encode()
    return 200, 'text/html; charset=utf-8', chain_status_page.render_all(model, mode, write_token).encode()


DENIED = (b'<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
          b'<title>Nightlane</title><body style="font:16px system-ui;margin:2rem;max-width:36rem">'
          b'<h1>Token required</h1><p>Open the URL that <code>nightlane dashboard --serve</code> printed, '
          b'the one ending in <code>?token=&hellip;</code>.</p></body>\n')


def write(path, body, at=None):
    """One write route → (status, reply dict). The calls are the CLI's own (`nightlane answer`, `suggest approve|skip`):
    ValueError → 400, LookupError (unknown suggestion / answered or decided already) → 409."""
    from nightlane import ask
    if not isinstance(body, dict) or not isinstance(body.get('id'), str) or not body['id'].strip():
        return 400, {'ok': False, 'error': 'send a JSON object with an "id"'}
    sid = body['id'].strip()
    try:
        if path == '/answer':
            text = body.get('text')
            if not isinstance(text, (str, int)) or isinstance(text, bool):
                return 400, {'ok': False, 'error': 'send the answer as "text"'}
            lane, q, how = ask.answer(sid, str(text), at=at, scoped=False)  # the page names its lane, not our folder
            return 200, {'ok': True, 'id': q['id'], 'lane': lane, 'answer': q.get('answer'), 'how': how,
                         'message': ask.reply(lane, q, how)}
        item, how = ask.decide(sid, path == '/suggest/approve', at=at)
        msg = f'{sid}: ' + ask.t(f'suggest.{how}', cmd=item.get('cmd') or '', rc=item.get('rc'),
                                 result=item.get('result') or '', tab=item.get('tab') or '')
        return 200, {'ok': True, 'id': sid, 'how': how, 'status': item.get('status'), 'message': msg}
    except LookupError as e:
        return 409, {'ok': False, 'error': str(e.args[0] if e.args else e)}
    except ValueError as e:
        return 400, {'ok': False, 'error': str(e)}


def make_handler(token, state_dir=None, loopback=True, quiet=False, write_token=''):
    mode = 'write' if loopback and write_token else 'read'

    def build():
        from nightlane import dashboard_data
        return dashboard_data.build(state_dir or config.state_dir())

    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = 'nightlane-dashboard'
        sys_version = ''
        cache = ModelCache(build)

        def log_message(self, fmt, *args):
            if not quiet:
                sys.stderr.write('%s - %s\n' % (self.address_string(), fmt % args))

        def _send(self, status, ctype, body, extra=()):
            self.send_response(status)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(body)))
            for k, v in SECURITY_HEADERS + tuple(extra):
                self.send_header(k, v)
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(body)

        def _ok_token(self, given):
            return bool(given) and hmac.compare_digest(given.encode(), token.encode())

        def _cookie_token(self):
            try:
                c = http.cookies.SimpleCookie(self.headers.get('Cookie') or '')
            except http.cookies.CookieError:
                return ''
            return c[COOKIE].value if COOKIE in c else ''

        def _bearer(self):
            a = self.headers.get('Authorization') or ''
            return a[7:].strip() if a[:7].lower() == 'bearer ' else ''

        def do_GET(self):
            u = urllib.parse.urlsplit(self.path)
            path = u.path or '/'
            if not token and loopback and not is_loopback(_host_name(self.headers.get('Host'))):
                return self._send(403, 'text/plain; charset=utf-8', b'forbidden host\n')
            if path == '/ping' and loopback:
                return self._send(200, 'application/json; charset=utf-8', ping(state_dir))
            if token:
                q = urllib.parse.parse_qs(u.query).get('token', [''])[0]
                if self._ok_token(q):  # trade the query token for a cookie and drop it from the address bar
                    rest = urllib.parse.urlencode([(k, v) for k, v in urllib.parse.parse_qsl(u.query) if k != 'token'])
                    loc = path + ('?' + rest if rest else '')
                    cookie = f'{COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict'
                    return self._send(303, 'text/plain; charset=utf-8', b'',
                                      (('Location', loc), ('Set-Cookie', cookie)))
                if not (self._ok_token(self._cookie_token()) or self._ok_token(self._bearer())):
                    return self._send(401, 'text/html; charset=utf-8', DENIED, (('WWW-Authenticate', 'Bearer'),))
            try:
                model = self.cache.get() if path in MODEL_ROUTES else None
                status, ctype, body = render(path, state_dir, mode, write_token if mode == 'write' else '', model)
            except Exception as e:  # never kill the server over one bad state file
                print(f'dashboard render: {e!r}', file=sys.stderr)
                status, ctype, body = 500, 'text/plain; charset=utf-8', b'render error, see the server log\n'
            self._send(status, ctype, body)

        do_HEAD = do_GET

        def _readonly(self):
            self._send(405, 'text/plain; charset=utf-8', b'read-only\n', (('Allow', 'GET, HEAD'),))

        def _json(self, status, obj):
            self.close_connection = True
            self._send(status, 'application/json; charset=utf-8', json.dumps(obj, ensure_ascii=False).encode())

        def _same_origin(self):
            host = (self.headers.get('Host') or '').strip()
            if not host or not is_loopback(_host_name(host)):
                return False  # DNS rebinding: a loopback server only talks to loopback names
            if (self.headers.get('Sec-Fetch-Site') or 'same-origin') != 'same-origin':
                return False
            origin = (self.headers.get('Origin') or '').strip()
            return bool(origin) and hmac.compare_digest(origin.lower().encode(), f'http://{host}'.lower().encode())

        def do_POST(self):
            path = urllib.parse.urlsplit(self.path).path
            if mode != 'write' or path not in WRITE_ROUTES:
                return self._readonly()
            if not self._same_origin():
                return self._json(403, {'ok': False, 'error': 'forbidden origin'})
            if token and not (self._ok_token(self._cookie_token()) or self._ok_token(self._bearer())):
                return self._json(401, {'ok': False, 'error': 'token required'})
            given = self.headers.get(WRITE_HEADER) or ''
            if not hmac.compare_digest(given.encode(), write_token.encode()):
                return self._json(403, {'ok': False, 'error': 'reload the page (its write token is not this server\'s)'})
            if (self.headers.get('Content-Type') or '').split(';')[0].strip().lower() != 'application/json':
                return self._json(415, {'ok': False, 'error': 'send JSON'})
            try:
                n = int(self.headers.get('Content-Length') or 0)
            except ValueError:
                n = -1
            if not 0 < n <= MAX_BODY:
                return self._json(413 if n > MAX_BODY else 400, {'ok': False, 'error': 'body too large or missing'})
            try:
                body = json.loads(self.rfile.read(n).decode('utf-8'))
            except (ValueError, UnicodeDecodeError):
                return self._json(400, {'ok': False, 'error': 'bad JSON'})
            if state_dir and os.path.realpath(state_dir) != os.path.realpath(_core_state_dir()):
                return self._json(409, {'ok': False, 'error': 'this server shows another state dir; answer there'})
            try:
                status, reply = write(path, body)
                self.cache.invalidate()
            except Exception as e:  # never kill the server over one write
                print(f'dashboard write {path}: {e!r}', file=sys.stderr)
                status, reply = 500, {'ok': False, 'error': 'server error, see the server log'}
            self._json(status, reply)

        do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _readonly

    return Handler


def ping(state_dir=None):
    """The /ping body: whose server this is, without reading a lane."""
    sd = os.path.realpath(state_dir or config.state_dir())
    return json.dumps({'nightlane': 'dashboard', 'pid': os.getpid(), 'state_dir': sd}).encode()


def _core_state_dir():
    from nightlane import core
    return core.STATE_DIR


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self):
        # HTTPServer.server_bind calls socket.getfqdn(), a reverse-DNS lookup that can block for 20 s or more
        # on machines without reverse DNS (GitHub's macOS runners, some laptops on hotel Wi-Fi). The name is unused.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class _Server6(_Server):
    address_family = socket.AF_INET6


def make_server(host='127.0.0.1', port=DEFAULT_PORT, token='', state_dir=None, quiet=False):
    """Bind (port 0 picks a free one). A non-loopback host without a token is a ValueError."""
    loop = is_loopback(host)
    if not loop and not token:
        raise ValueError(f'a token is required to serve on {host!r} (non-loopback)')
    cls = _Server6 if ':' in host else _Server
    wt = secrets.token_urlsafe(24) if loop else ''  # the per-page write token; a LAN server has none
    srv = cls((host, port), make_handler(token, state_dir, loopback=loop, quiet=quiet, write_token=wt))
    srv.write_token = wt
    srv.cache = srv.RequestHandlerClass.cache
    return srv


def lan_ip():
    """This machine's address on its default route, without DNS: connecting a UDP socket sends no packet,
    it only picks the outgoing interface. Resolving the hostname instead can block for 20 s+ on some networks."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(('192.0.2.1', 9))  # TEST-NET-1, never routed anywhere real
        ip = s.getsockname()[0]
        return None if ip.startswith(('0.', '127.')) else ip
    except OSError:
        return None
    finally:
        s.close()


def urls(host, port, token):
    """The URLs worth printing: the bind address, or this machine's names when bound to every interface."""
    hosts = [host]
    if host in ('0.0.0.0', '::', ''):
        hosts = []
        try:
            hosts.append(socket.gethostname())
        except OSError:
            pass
        ip = lan_ip()
        if ip:
            hosts.append(ip)
        hosts = list(dict.fromkeys(hosts)) or ['127.0.0.1']
    q = f'/?token={urllib.parse.quote(token)}' if token else '/'
    return [f'http://{"[" + h + "]" if ":" in h else h}:{port}{q}' for h in hosts]


def _stop_on(srv):
    """The SIGTERM / SIGINT handler of a serving srv: it asks serve_forever to end (srv.shutdown(), from a helper
    thread, since serve_forever runs on this one), which a lost exception cannot undo. Raising KeyboardInterrupt
    here was not enough: a signal that lands while the main thread runs a weakref callback or a __del__ has its
    exception printed as "Exception ignored" and dropped, and the server went on serving (22 Dec: 2 of 24 stressed
    test runs waited out their 10 s stop)."""
    def handler(signum, frame):
        threading.Thread(target=srv.shutdown, name='nightlane-stop', daemon=True).start()
    return handler


def cli(argv):
    from nightlane import core
    p = core.Parser(prog='nightlane dashboard --serve',
                                description='Serve the dashboard over HTTP (re-rendered per request; writes from loopback only).')
    p.add_argument('--serve', action='store_true', help=argparse.SUPPRESS)
    p.add_argument('--all', action='store_true', help=argparse.SUPPRESS)
    p.add_argument('--host', default='127.0.0.1', help='bind address (default 127.0.0.1; 0.0.0.0 for the LAN)')
    p.add_argument('--port', type=int, default=DEFAULT_PORT, help=f'port (default {DEFAULT_PORT}; 0 = any free)')
    p.add_argument('--token', default=None,
                   help='access token (default NIGHTLANE_DASHBOARD_TOKEN; generated for a non-loopback host)')
    p.add_argument('--state-dir', default=None, help=argparse.SUPPRESS)
    p.add_argument('--quiet', action='store_true', help='no request log')
    a = p.parse_args(argv)
    if not 0 <= a.port <= 65535:
        p.error(f'--port must be 0-65535, not {a.port}')
    token = a.token if a.token is not None else (config.get('NIGHTLANE_DASHBOARD_TOKEN') or '')
    generated = False
    if not token and not is_loopback(a.host):
        token, generated = secrets.token_urlsafe(24), True
    try:
        sd = a.state_dir and os.path.expanduser(a.state_dir)
        if sd:
            core.STATE_DIR = sd  # answers and suggestions are written where the page reads
        if is_loopback(a.host):  # one loopback server per state dir; a second one does not serve
            live = running()
            if live and live.get('pid') != os.getpid():
                print(f"nightlane dashboard: this state dir is already served by pid {live.get('pid')} at "
                      f"{live.get('url')}; not starting a second server")
                return 0
        srv = make_server(a.host, a.port, token, sd, a.quiet)
    except (OSError, ValueError) as e:
        print(f'nightlane dashboard: cannot serve on {a.host}:{a.port}: {e}', file=sys.stderr)
        return 2
    # The stop handlers go in before anything announces the server: whoever reads "serving" may stop it at once
    # (the CI test sends Ctrl-C on that line; 23 Dec, a Ctrl-C between the line and the handlers ended it with -2 and
    # left server.json). A stop before serve_forever still ends it: shutdown()'s request makes serve_forever return.
    try:
        stop = _stop_on(srv)
        signal.signal(signal.SIGTERM, stop)  # `kill` stops it as cleanly as Ctrl-C (and drops server.json)
        if signal.getsignal(signal.SIGINT) is signal.default_int_handler:  # an ignored Ctrl-C stays ignored
            signal.signal(signal.SIGINT, stop)
    except (ValueError, OSError):  # not the main thread
        pass
    try:
        port = srv.server_address[1]
        srv.cache.warm()  # the first model is built while the server starts listening
        if is_loopback(a.host):  # `nightlane inbox` and doctor find this server, and do not start a second one
            record(a.host, port, token)
        how = ('read-only' if not is_loopback(a.host)
               else 'answers and approvals from this Mac only')
        print(f'nightlane dashboard: serving {how} on {a.host}:{port} (Ctrl-C stops)')
        for u in urls(a.host, port, token):
            print('  ' + u)
        if generated:
            print('  token generated for this run; pass --token or set NIGHTLANE_DASHBOARD_TOKEN to keep one')
        sys.stdout.flush()
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        forget()
    return 0


# ---------------------------------------------------------------- `nightlane inbox`
INBOX_USAGE = ('usage: nightlane inbox [--no-open] [--port P]\n'
               '  the page where you answer the lanes\' questions and approve the manager\'s suggestions: serves it on\n'
               '  this Mac only (127.0.0.1) in the background and opens it in the browser; already running → just opens it.\n'
               '  --no-open prints the link instead.')
START_WAIT = 8.0  # seconds for a freshly spawned server to say where it listens
_SPAWNED = {}


def server_file():
    """<state>/inbox/server.json: {pid, host, port, url, started} of the loopback server of this state dir."""
    from nightlane import ask
    return os.path.join(ask.inbox_dir(), 'server.json')


def record(host, port, token='', pid=None, at=None):
    from nightlane import ask
    os.makedirs(ask.inbox_dir(), exist_ok=True)
    info = {'pid': pid or os.getpid(), 'host': host, 'port': port, 'url': urls(host, port, token)[0],
            'started': (at or dt.datetime.now()).replace(microsecond=0).isoformat()}
    p = server_file()
    tmp = p + '.tmp'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # the URL may carry the access token
    with os.fdopen(fd, 'w') as f:
        json.dump(info, f)
    os.replace(tmp, p)
    return info


def forget(pid=None):
    """Drop server.json when it is this process's (a newer server's record stays)."""
    p = server_file()
    try:
        with open(p) as f:
            if json.load(f).get('pid') == (pid or os.getpid()):
                os.remove(p)
    except (OSError, ValueError, AttributeError):
        pass


def _alive(pid):
    try:
        os.kill(int(pid), 0)
    except (OSError, ValueError, TypeError):
        return False
    return True


PROBE_TIMEOUT = 2.0


def _probe(info):
    """Does the nightlane dashboard of this state dir answer on info's port? GET /ping: no lane reading, so it answers
    at once on any state (/status.json took ~5.7 s on a big one and a 2 s probe of it missed)."""
    import http.client
    c = http.client.HTTPConnection('127.0.0.1', int(info['port']), timeout=PROBE_TIMEOUT)
    try:
        c.request('GET', '/ping', headers={'Host': f"127.0.0.1:{info['port']}"})
        r = c.getresponse()
        body = r.read()
        if r.status != 200:
            return False
        got = json.loads(body.decode('utf-8'))
        return got.get('nightlane') == 'dashboard' and got.get('state_dir') == os.path.realpath(_core_state_dir())
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return False
    finally:
        c.close()


def _cmdline(pid):
    """The command line of a process (`ps`), or None when there is no such process or it cannot be read."""
    import subprocess
    try:
        pid = int(pid)
        if pid <= 0:
            return None
        out = subprocess.run(['ps', '-ww', '-o', 'command=', '-p', str(pid)], capture_output=True, text=True,
                             timeout=5)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return None
    return (out.stdout.strip() or None) if out.returncode == 0 else None


def serves_here(cmd, state=None):
    """Is this command line a `nightlane dashboard --serve` of this state dir? (spawn puts --state-dir last.)"""
    if not cmd or 'nightlane' not in cmd or ' dashboard ' not in cmd + ' ' or '--serve' not in cmd:
        return False
    state = state or _core_state_dir()
    for sd in dict.fromkeys((state, os.path.realpath(state))):
        flag = f'--state-dir {sd}'
        if cmd.endswith(flag) or f'{flag} ' in cmd:
            return True
    return False


def running(probe=None, alive=None, cmdline=None):
    """The record of a live loopback server of this state dir, or None (a stale record is ignored). A recorded pid
    that is alive must answer /ping, or be a dashboard serving this state dir by its command line (a probe that
    misses once must not start a second server)."""
    try:
        with open(server_file()) as f:
            info = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(info, dict) or not info.get('url') or not info.get('port'):
        return None
    if not (alive or _alive)(info.get('pid')):
        return None
    if (probe or _probe)(info) or serves_here((cmdline or _cmdline)(info.get('pid'))):
        return info
    return None


def inbox_url(probe=None, alive=None):
    """The page's link when `nightlane inbox` (or `dashboard --serve` on loopback) runs, else None."""
    info = running(probe, alive)
    return info and info['url']


def _port_free(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(('127.0.0.1', port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def spawn(port):
    """Start `nightlane dashboard --serve` on loopback, detached from this terminal → its pid."""
    from nightlane import ask, core
    import subprocess
    os.makedirs(ask.inbox_dir(), exist_ok=True)
    argv = [sys.executable, '-m', 'nightlane', 'dashboard', '--serve', '--host', '127.0.0.1', '--port', str(port),
            '--quiet', '--state-dir', core.STATE_DIR]
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(x for x in (root, os.environ.get('PYTHONPATH')) if x))
    with open(os.path.join(ask.inbox_dir(), 'server.log'), 'ab') as log:
        pr = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env,
                              start_new_session=True, close_fds=True)
    _SPAWNED[pr.pid] = pr  # it outlives `nightlane inbox` on purpose; kept so it is not reaped as a leak
    return pr.pid


KEEP_UP_RETRY = 300.0  # seconds between two start attempts when the server will not come up
_KEPT = {'tried': 0.0}


def _procs():
    """Every process as (pid, command line), from `ps`; [] when ps cannot be run."""
    import subprocess
    try:
        out = subprocess.run(['ps', '-ww', '-axo', 'pid=,command='], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return []
    rows = []
    for line in out.stdout.splitlines():
        pid, _, cmd = line.strip().partition(' ')
        if pid.isdigit():
            rows.append((int(pid), cmd.strip()))
    return rows


def spawned_here(cmd, state=None):
    """Is this command line a loopback server that spawn() started for this state dir (`--quiet --state-dir <dir>`
    last)? A server the owner started by hand, a LAN one or another state dir's is never one."""
    return (serves_here(cmd, state) and ' --host 127.0.0.1 ' in cmd + ' '
            and any(cmd.endswith(f'--quiet --state-dir {sd}')
                    for sd in dict.fromkeys((state or _core_state_dir(), os.path.realpath(state or _core_state_dir())))))


def extras(keep, procs=None):
    """The pids of this state dir's spawned servers other than `keep` (the recorded one) and this process."""
    return [pid for pid, cmd in (procs or _procs)() if pid not in (keep, os.getpid()) and spawned_here(cmd)]


def servers(procs=None):
    """The pids of every `nightlane dashboard --serve` of this state dir (spawned or started by hand, any host),
    never this process."""
    return [pid for pid, cmd in (procs or _procs)() if pid != os.getpid() and serves_here(cmd)]


def stop_extras(keep, procs=None, kill=None):
    """SIGTERM the extra servers of this state dir (each drops nothing: server.json is the kept one's).
    → the pids signalled."""
    import signal
    done = []
    for pid in extras(keep, procs):
        try:
            (kill or os.kill)(pid, signal.SIGTERM)
            done.append(pid)
        except (OSError, ValueError):
            pass
    if done:
        print(f'nightlane inbox server: stopped {len(done)} extra server(s) of this state dir: '
              + ' '.join(map(str, done)), file=sys.stderr)
    return done


def keep_up(at=None, starter=None, alive=None, probe=None, cmdline=None, procs=None, kill=None):
    """The supervisor's call each tick: keep the loopback inbox server of this state dir running, so the page's
    Answer / Approve buttons send instead of copying a command (the static file hands off to it). Never waits for
    the start; a server that will not come up is tried again after KEEP_UP_RETRY s. While the recorded server lives,
    the extra servers of this state dir that a spawn started are stopped (one server per state dir). NIGHTLANE_INBOX_SERVER=0 turns
    it off. → the server's record, or None."""
    import time
    if os.environ.get('NIGHTLANE_INBOX_SERVER', '1') == '0':
        return None
    info = running(probe, alive, cmdline)
    if info:  # only while one is recorded and live: a fresh spawn that has not recorded itself yet is left alone
        stop_extras(info.get('pid'), procs, kill)
        return info
    now = time.monotonic() if at is None else at
    if _KEPT['tried'] and now - _KEPT['tried'] < KEEP_UP_RETRY:
        return None
    _KEPT['tried'] = now
    (starter or spawn)(DEFAULT_PORT if _port_free(DEFAULT_PORT) else 0)
    return None


def live_url(alive=None):
    """The loopback server's page link for the static file to hand off to (pid alive; the page itself checks that it
    answers before it moves), or ''."""
    info = running(probe=lambda _i: True, alive=alive)
    return (info or {}).get('url') or ''


def open_url(url):
    import webbrowser
    return webbrowser.open(url)


def inbox_cli(argv, opener=None, starter=None, probe=None, alive=None, sleep=None, clock=None):
    """`nightlane inbox`: serve once, open the page. 0 ok, 1 could not start, 2 bad usage."""
    import time
    from nightlane.i18n import t
    if argv[:1] and argv[0] in ('-h', '--help'):
        print(INBOX_USAGE)
        return 0
    no_open, port = False, DEFAULT_PORT
    it = iter(argv)
    for x in it:
        if x == '--no-open':
            no_open = True
        elif x == '--port':
            try:
                port = int(next(it))
                if not 0 <= port <= 65535:
                    raise ValueError
            except (StopIteration, ValueError):
                print('nightlane inbox: --port needs a number 0-65535', file=sys.stderr)
                return 2
        else:
            print(f'nightlane inbox: unknown option {x!r}\n{INBOX_USAGE}', file=sys.stderr)
            return 2
    info = running(probe, alive)
    if info:
        print(t('inbox.already', url=info['url']))
    else:
        if port and not _port_free(port):
            port = 0  # something else has 8765: any free port, the record says which
        pid = (starter or spawn)(port)
        sleep, clock = sleep or time.sleep, clock or time.monotonic
        end = clock() + START_WAIT
        while True:
            info = running(probe, alive)
            if info and info.get('pid') == pid:
                break
            if clock() >= end:
                from nightlane import ask
                print(t('inbox.no_start', log=os.path.join(ask.inbox_dir(), 'server.log')), file=sys.stderr)
                return 1
            sleep(0.2)
        print(t('inbox.started', url=info['url'], pid=pid))
    if not no_open:
        try:
            (opener or open_url)(info['url'])
        except Exception:  # no browser: the printed link is enough
            pass
    return 0
