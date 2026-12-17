"""herdr backend: the agent runs in a herdr pane; nightlane talks to herdr's socket API directly.

Protocol (checked against `herdr api schema --json`, herdr 0.9.5 / protocol 22): one NDJSON request per connection,
`{"id", "method", "params"}` → `{"id", "result": {"type", ...}}` or `{"id", "error": {"code", "message"}}`.
Methods used: `pane.get`, `pane.read`, `pane.send_text`, `pane.send_keys`, `agent.prompt`, `agent.wait`,
`tab.create`, `pane.report_metadata`, and (`watch`) `events.subscribe` for `pane.agent_status_changed`,
the one call that keeps its connection open: herdr streams events on it. Nothing else is assumed.

Targets are herdr pane ids (`w1:p1`, what `$HERDR_PANE_ID` holds). The server: `socket` (a path), else
`$HERDR_SOCKET_PATH` (herdr injects it into its panes), else `NIGHTLANE_HERDR_SOCKET` (env or config.toml `herdr_socket`), else the socket of
`$HERDR_SESSION` (from `herdr session list --json`), else `~/.config/herdr/herdr.sock`. A lane records its socket at
`start`, so the supervisor (outside herdr) reaches the same server.

What herdr knows better than a screen scrape: each pane's `agent_status` (idle / working / blocked / done / unknown).
`readiness` uses it (working → busy, blocked → input, idle/done → idle) and only falls back to the screen heuristic
when herdr cannot classify the pane (`unknown`, e.g. no recognised agent). `wait_state` wraps `agent.wait`, so a
caller can block until an agent settles or asks for input instead of polling.

Mirrors cmux/tmux: typing refuses while the owner's draft sits in the prompt, and also while herdr reports `blocked`
(an approval dialog is up: typed text would answer it). The pill: `pane.report_metadata` with source `nightlane`
sets the pane title and an `nightlane` token. `log_line` has nowhere to go → False. Nothing raises.
like cmux/tmux, every request sets `self.down` to why herdr's socket did not answer (None = it answered),
so `type` exits 3 and the lane waits for herdr instead of calling it a draft/dialog and spending stall retries.
"""
import json
import os
import socket as _socket
import subprocess
import time

from nightlane.backends import Backend
from nightlane.backends import unsent
from nightlane.backends.tmux import screen_draft

DEFAULT_SOCKET = os.path.join('~', '.config', 'herdr', 'herdr.sock')
KEYS = {'enter': 'Enter', 'return': 'Enter', 'escape': 'esc', 'esc': 'esc', 'tab': 'Tab', 'space': 'Space',
        'backspace': 'Backspace', 'up': 'Up', 'down': 'Down', 'left': 'Left', 'right': 'Right'}
READY = {'working': 'busy', 'blocked': 'input', 'idle': 'idle', 'done': 'idle'}
SOURCE = 'nightlane'


def _cfg(key):
    try:
        from nightlane import config
        return config.get(key)
    except Exception:
        return os.environ.get(key)


def session_socket(name, exe='herdr', timeout=10):
    """The socket of named session `name` from `herdr session list --json`; None when unknown."""
    try:
        r = subprocess.run([exe, 'session', 'list', '--json'], capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
        for s in json.loads(r.stdout or '{}').get('sessions') or []:
            if s.get('name') == name and s.get('socket_path'):
                return s['socket_path']
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        pass
    return None


def socket_from_env(env=None):
    """`$HERDR_SOCKET_PATH`, else `$HERDR_SESSION`'s socket, else None (→ the default socket)."""
    env = os.environ if env is None else env
    if env.get('HERDR_SOCKET_PATH'):
        return env['HERDR_SOCKET_PATH']
    if env.get('HERDR_SESSION'):
        return session_socket(env['HERDR_SESSION'], env.get('NIGHTLANE_HERDR_BIN') or 'herdr')
    return None


def _down(err):
    """Why herdr's socket did not answer (like backends.down_reason for cmux/tmux), or None when it may just be
    slow (a timeout) or the request itself was bad."""
    if isinstance(err, FileNotFoundError):
        return 'its socket is gone'
    if isinstance(err, ConnectionRefusedError):
        return 'Connection refused'
    if isinstance(err, (ConnectionResetError, BrokenPipeError)):
        return 'connection lost'
    return None


class HerdrError(Exception):
    def __init__(self, code, message=''):
        super().__init__(f'{code}: {message}')
        self.code = code


class HerdrBackend(Backend):
    name = 'herdr'
    timeout = 15
    snap_wait = 4  # only used by the screen fallback when herdr reports `unknown`

    def __init__(self, socket=None):
        self.socket = socket
        self._n = 0

    def socket_path(self):
        p = (self.socket or os.environ.get('HERDR_SOCKET_PATH') or _cfg('NIGHTLANE_HERDR_SOCKET')
             or socket_from_env() or DEFAULT_SOCKET)
        return os.path.expanduser(p)

    # ---- the wire: one request per connection
    def request(self, method, params=None, timeout=None):
        """→ the `result` dict; raises HerdrError (an `error` reply, or 'unreachable' / 'bad_reply')."""
        self._n += 1
        req = {'id': f'nightlane:{os.getpid()}:{self._n}', 'method': method, 'params': params or {}}
        try:
            s = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
            try:
                s.settimeout(timeout or self.timeout)
                s.connect(self.socket_path())
                s.sendall((json.dumps(req) + '\n').encode())
                buf = b''
                while not buf.endswith(b'\n'):
                    chunk = s.recv(65536)
                    if not chunk:
                        break
                    buf += chunk
            finally:
                s.close()
        except (OSError, ValueError) as e:
            self.down = _down(e)  # a dead herdr is named, never taken for a draft or a dialog
            raise HerdrError('unreachable', self.down or str(e))
        self.down = None  # any reply, even an error or garbage, means herdr answers
        try:
            reply = json.loads(buf.decode('utf-8', 'replace').splitlines()[0])
        except (ValueError, IndexError):
            raise HerdrError('bad_reply', buf[:200].decode('utf-8', 'replace'))
        if not isinstance(reply, dict):
            raise HerdrError('bad_reply', repr(reply)[:200])
        if 'error' in reply:
            err = reply.get('error') or {}
            raise HerdrError(err.get('code') or 'error', err.get('message') or '')
        res = reply.get('result')
        return res if isinstance(res, dict) else {}

    def call(self, method, params=None, timeout=None):
        """request() that never raises: the result dict, or None."""
        try:
            return self.request(method, params, timeout)
        except HerdrError:
            return None

    def ping(self):
        """Any reply (even "unknown method") means herdr answers; only a dead socket or garbage is a no."""
        try:
            self.request('ping', timeout=5)
        except HerdrError as e:
            if e.code in ('unreachable', 'bad_reply'):
                return self.down or str(e).split(': ', 1)[-1] or e.code
        return None

    # ---- reading
    def pane(self, target):
        r = self.call('pane.get', {'pane_id': target})
        return (r or {}).get('pane') if r else None

    def agent_status(self, target):
        p = self.pane(target)
        return p.get('agent_status') if isinstance(p, dict) else None

    def read_screen(self, target):
        r = self.call('pane.read', {'pane_id': target, 'source': 'visible', 'format': 'text', 'strip_ansi': True})
        read = (r or {}).get('read')
        return read.get('text') if isinstance(read, dict) and isinstance(read.get('text'), str) else None

    def readiness(self, target, workspace=None):
        st = self.agent_status(target)
        if st in READY:
            return READY[st]
        if st is None:
            return None  # pane gone or server unreachable
        return super().readiness(target, workspace)  # 'unknown': herdr cannot classify it → read the screen

    def has_draft(self, target):
        return screen_draft(self.read_screen(target))

    def tab_exists(self, target):
        try:
            self.request('pane.get', {'pane_id': target})
            return True
        except HerdrError as e:
            return False if e.code == 'pane_not_found' else None

    def wait_state(self, target, until=('idle', 'done', 'blocked'), timeout=None):
        """Block (herdr `agent.wait`) until the agent in `target` reaches one of `until`; → that status, or None
        (timeout, no recognised agent, unreachable). `timeout` in seconds; None = herdr's own (indefinite)."""
        params = {'target': target, 'until': list(until)}
        sock_to = None
        if timeout is not None:
            params['timeout_ms'] = int(timeout * 1000)
            sock_to = timeout + 5
        r = self.call('agent.wait', params, timeout=sock_to or 24 * 3600)
        agent = (r or {}).get('agent') if r else None
        return agent.get('agent_status') if isinstance(agent, dict) else None

    def watch(self, panes, until=('blocked', 'idle', 'done'), timeout=60.0, stop=None, step=1.0,
              clock=time.monotonic):
        """One `events.subscribe` connection for `pane.agent_status_changed` on `panes`; block until one of
        them reports a status in `until` → (pane_id, status). None on timeout, when `stop()` turns true (checked
        every `step` s), or when the server is unreachable / refuses (the caller then just sleeps). Never raises.
        Unlike every other call this connection stays open: herdr streams one NDJSON event per line on it."""
        panes = [p for p in dict.fromkeys(panes or []) if p]
        if not panes:
            return None
        end = clock() + max(0.0, timeout)
        self._n += 1
        req = {'id': f'nightlane:{os.getpid()}:{self._n}', 'method': 'events.subscribe',
               'params': {'subscriptions': [{'type': 'pane.agent_status_changed', 'pane_id': p} for p in panes]}}
        s = None
        try:
            s = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
            s.settimeout(min(self.timeout, max(0.1, timeout)))
            s.connect(self.socket_path())
            s.sendall((json.dumps(req) + '\n').encode())
            buf, started = b'', False
            while True:
                while b'\n' in buf:
                    line, buf = buf.split(b'\n', 1)
                    try:
                        msg = json.loads(line.decode('utf-8', 'replace'))
                    except ValueError:
                        continue
                    if not isinstance(msg, dict):
                        continue
                    if not started:
                        if 'error' in msg or (msg.get('result') or {}).get('type') != 'subscription_started':
                            return None  # an older herdr, or a refused subscription → poll
                        started = True
                        continue
                    data = msg.get('data') if isinstance(msg.get('data'), dict) else {}
                    if (msg.get('event') in ('pane.agent_status_changed', 'pane_agent_status_changed')
                            and data.get('pane_id') in panes and data.get('agent_status') in until):
                        return data['pane_id'], data['agent_status']
                left = end - clock()
                if left <= 0 or (stop and stop()):
                    return None
                s.settimeout(max(0.05, min(step, left)))
                try:
                    chunk = s.recv(65536)
                except _socket.timeout:
                    continue
                if not chunk:
                    return None  # the server went away
                buf += chunk
        except (OSError, ValueError):
            return None
        finally:
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass

    # ---- typing (refused over a draft or a blocked dialog)
    def _clear_to_type(self, target):
        if self.agent_status(target) == 'blocked':
            return False
        return unsent(self, target) is not True  # the prompt suggestion is no draft

    def _enter(self, target):
        return self.call('pane.send_keys', {'pane_id': target, 'keys': ['Enter']}) is not None

    def send_text(self, target, text, submit=False):
        if not self._clear_to_type(target):
            return False
        if self.call('pane.send_text', {'pane_id': target, 'text': text}) is None:
            return False
        return self._enter(target) if submit else True

    def paste(self, target, text, submit=True):
        """With a recognised agent and submit: `agent.prompt` (herdr pastes honouring bracketed-paste mode, then
        Enter, as one ordered submission). Otherwise the raw `pane.send_text` (+ Enter)."""
        if not self._clear_to_type(target):
            return False
        p = self.pane(target) or {}
        if submit and p.get('agent'):
            try:
                self.request('agent.prompt', {'target': target, 'text': text})
                return True
            except HerdrError as e:
                if e.code != 'agent_not_found':
                    return False  # e.g. agent_blocked: never fall through and type into a dialog
        if self.call('pane.send_text', {'pane_id': target, 'text': text}) is None:
            return False
        return self._enter(target) if submit else True

    def send_key(self, target, key):
        k = str(key).strip()
        k = KEYS.get(k.lower(), k)
        return self.call('pane.send_keys', {'pane_id': target, 'keys': [k]}) is not None

    # ---- tabs
    def new_tab(self, cwd=None, command=None, name=None, description=None):
        params = {'focus': False}
        if cwd:
            params['cwd'] = cwd
        if name:
            params['label'] = name
        r = self.call('tab.create', params)
        pane = (r or {}).get('root_pane') if r else None
        pid = pane.get('pane_id') if isinstance(pane, dict) else None
        if not pid:
            return None
        if command:
            time.sleep(0.3)  # let the shell draw its prompt
            if self.call('pane.send_text', {'pane_id': pid, 'text': command}) is None or not self._enter(pid):
                return None
        return pid

    # ---- the pill: pane title + an `nightlane` token, owned by source "nightlane"
    def set_status(self, workspace, text, icon=None, color=None, progress=None, label=None, target=None):
        value = text
        if progress is not None:
            value += f' {int(round(progress * 100))}%'
        return self.call('pane.report_metadata', {'pane_id': workspace, 'source': SOURCE, 'title': value,
                                                  'tokens': {SOURCE: value}}) is not None

    def clear_status(self, workspace, target=None):
        return self.call('pane.report_metadata', {'pane_id': workspace, 'source': SOURCE, 'clear_title': True,
                                                  'tokens': {SOURCE: None}}) is not None
