"""Which link is down when a lane's agent cannot reach the API.

11 Dec: a lane sat 34 min in Claude Code's API retry loop while the local proxy it used could reach neither its
upstream nor DNS; the supervisor knew within minutes (turnlog: unanswered requests) but said so only at the 30-min
long-reply limit, and only "network, proxy or API is likely down". The lane's hook records the network path its agent
uses (`path_from_env`: the proxy and the API host, never credentials), and the supervisor probes that path while a
retry streak lasts (`probe`), so the alert names the broken link.
"""
import os
import socket
from urllib.parse import urlsplit

API_HOST = 'api.anthropic.com'
TIMEOUT = 8.0
PROXY_VARS = ('HTTPS_PROXY', 'https_proxy', 'ALL_PROXY', 'all_proxy')


def _host_port(url, default_port):
    """(scheme, host, port) of a URL without its user:password, or None."""
    if not isinstance(url, str) or not url.strip():
        return None
    u = url.strip()
    if '://' not in u:
        u = 'http://' + u
    try:
        p = urlsplit(u)
        port = p.port or default_port
    except ValueError:
        return None
    return (p.scheme or 'http', p.hostname, port) if p.hostname else None


def _no_proxy(host, env):
    """True when NO_PROXY covers `host` (exact, suffix `.x` / `x`, or `*`)."""
    raw = env.get('NO_PROXY') or env.get('no_proxy') or ''
    for item in (x.strip().lower() for x in raw.split(',')):
        if not item:
            continue
        if item == '*':
            return True
        item = item.lstrip('*')
        if host == item.lstrip('.') or host.endswith(item if item.startswith('.') else '.' + item):
            return True
    return False


def path_from_env(env=None):
    """{'api': host, 'api_port': n, 'proxy': 'scheme://host:port' or None} for the agent whose environment this is.
    The proxy URL keeps no user or password."""
    env = os.environ if env is None else env
    api = _host_port(env.get('ANTHROPIC_BASE_URL') or f'https://{API_HOST}', 443) or ('https', API_HOST, 443)
    out = {'api': api[1], 'api_port': api[2], 'proxy': None}
    if _no_proxy(api[1].lower(), env):
        return out
    for name in PROXY_VARS:
        hp = _host_port(env.get(name), 8080)
        if hp:
            out['proxy'] = f'{hp[0]}://{hp[1]}:{hp[2]}'
            break
    return out


def _connect(host, port, timeout):
    return socket.create_connection((host, port), timeout=timeout)


def probe(path, timeout=TIMEOUT):
    """(kind, detail) for the lane's network path right now:
    'proxy_down'     nothing answers at the proxy
    'proxy_upstream' the proxy answers but cannot reach the API host (its upstream or its DNS is down)
    'dns'            no proxy, and the API host does not resolve
    'net'            no proxy, and the API host resolves but does not answer
    'ok'             the API host is reachable now (the API itself may be failing, or the retry is about to work)"""
    path = path if isinstance(path, dict) else {}
    api, port = path.get('api') or API_HOST, int(path.get('api_port') or 443)
    proxy = _host_port(path.get('proxy'), 8080)
    if proxy:
        name = f'{proxy[1]}:{proxy[2]}'
        if proxy[0] not in ('http', 'https'):  # a socks proxy: only "does it answer" is checked
            try:
                _connect(proxy[1], proxy[2], timeout).close()
            except OSError as e:
                return 'proxy_down', f'{name}: {e.strerror or e}'
            return 'ok', f'{name} answers'
        try:
            s = _connect(proxy[1], proxy[2], timeout)
        except OSError as e:
            return 'proxy_down', f'{name}: {e.strerror or e}'
        try:
            s.settimeout(timeout)
            s.sendall(f'CONNECT {api}:{port} HTTP/1.1\r\nHost: {api}:{port}\r\n\r\n'.encode())
            first = s.recv(256).split(b'\r\n', 1)[0].decode('latin-1', 'replace').strip()
        except OSError as e:
            return 'proxy_upstream', f'{name} → {api}: {e.strerror or e}'
        finally:
            s.close()
        parts = first.split()
        if len(parts) >= 2 and parts[1].startswith('2'):
            return 'ok', f'{name} → {api} connects'
        return 'proxy_upstream', f"{name} → {api}: {first or 'connection closed'}"
    try:
        socket.getaddrinfo(api, port, type=socket.SOCK_STREAM)
    except OSError as e:
        return 'dns', f'{api}: {e.strerror or e}'
    try:
        _connect(api, port, timeout).close()
    except OSError as e:
        return 'net', f'{api}:{port}: {e.strerror or e}'
    return 'ok', f'{api}:{port} connects'
