"""`nightlane dashboard --serve` (v3 U25): the dashboard over HTTP, re-rendered on every request, read-only.

The use case is a phone on the LAN or a Tailscale tailnet. Rules:
- only GET and HEAD; every other method gets 405, and nothing on the server can change a lane;
- `/` (or `/index.html`) is the page, `/status.js` is what the page polls every 15 s, `/status.json` is the raw model;
  each request builds a fresh model from the state dir, so there is no writer loop and nothing goes stale;
- a token is required for any non-loopback host (`--token`, `NIGHTLANE_DASHBOARD_TOKEN`, else a random one that is
  printed once). It is accepted as `?token=` (which sets an HttpOnly SameSite=Strict cookie and redirects to the clean
  URL, so the token leaves the address bar), as that cookie, or as `Authorization: Bearer <token>`;
- on a loopback host without a token, the Host header must be a loopback name (a DNS-rebinding guard).
"""
import argparse, hmac, http.cookies, http.server, ipaddress, json, os, secrets, socket, socketserver, sys, urllib.parse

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


def render(path, state_dir=None):
    """(status, content_type, body bytes) for one read-only route, built fresh from the state dir."""
    from nightlane import chain_status_page, dashboard_data, dashboard_page
    if path not in ('/', '/index.html', '/status.js', '/status.json'):
        return 404, 'text/plain; charset=utf-8', b'not found\n'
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
    return 200, 'text/html; charset=utf-8', chain_status_page.render_all(model).encode()


DENIED = (b'<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
          b'<title>Nightlane</title><body style="font:16px system-ui;margin:2rem;max-width:36rem">'
          b'<h1>Token required</h1><p>Open the URL that <code>nightlane dashboard --serve</code> printed, '
          b'the one ending in <code>?token=&hellip;</code>.</p></body>\n')


def make_handler(token, state_dir=None, loopback=True, quiet=False):
    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = 'nightlane-dashboard'
        sys_version = ''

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
                status, ctype, body = render(path, state_dir)
            except Exception as e:  # never kill the server over one bad state file
                print(f'dashboard render: {e!r}', file=sys.stderr)
                status, ctype, body = 500, 'text/plain; charset=utf-8', b'render error, see the server log\n'
            self._send(status, ctype, body)

        do_HEAD = do_GET

        def _readonly(self):
            self._send(405, 'text/plain; charset=utf-8', b'read-only\n', (('Allow', 'GET, HEAD'),))

        do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _readonly

    return Handler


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
    return cls((host, port), make_handler(token, state_dir, loopback=loop, quiet=quiet))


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


def cli(argv):
    p = argparse.ArgumentParser(prog='nightlane dashboard --serve',
                                description='Serve the dashboard over HTTP (read-only, re-rendered per request).')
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
        srv = make_server(a.host, a.port, token, a.state_dir and os.path.expanduser(a.state_dir), a.quiet)
    except (OSError, ValueError) as e:
        print(f'nightlane dashboard: cannot serve on {a.host}:{a.port}: {e}', file=sys.stderr)
        return 2
    port = srv.server_address[1]
    print(f'nightlane dashboard: serving read-only on {a.host}:{port} (Ctrl-C stops)')
    for u in urls(a.host, port, token):
        print('  ' + u)
    if generated:
        print('  token generated for this run; pass --token or set NIGHTLANE_DASHBOARD_TOKEN to keep one')
    sys.stdout.flush()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0
