"""Terminal backends (v3 U6): the one seam between nightlane and whatever hosts the agent's tab.

Every call is failure-tolerant: a backend never raises, it returns False / None ("could not tell") instead, so a
missing binary, a closed tab or a timeout degrades to "do nothing" rather than crashing a hook or the supervisor.

Protocol (see `Backend`):
    send_text(target, text, submit=False) -> bool   type text (as keystrokes); submit → press Enter after it
    paste(target, text, submit=True) -> bool        paste text as one block (bracketed paste), then Enter
    send_key(target, key) -> bool                   one named key ('enter', 'escape', 'ctrl+c', …)
    read_screen(target) -> str | None               the visible screen, None when unreadable
    readiness(target, workspace=None) -> 'idle' | 'busy' | 'input' | None
    is_busy(target, workspace=None) -> bool | None  readiness() folded to a yes/no
    has_draft(target) -> bool | None                text sits unsent in the prompt (None = cannot tell)
    tab_exists(target) -> bool | None
    new_tab(cwd=None, command=None, name=None) -> str | None   the new tab's id
    set_status(workspace, text, icon=None, color=None, progress=None, label=None) -> bool   the lane's pill
    clear_status(workspace) -> bool
    log_line(workspace, text, level='info') -> bool

Selection: `get(name)` → explicit name, else `NIGHTLANE_BACKEND` (env / config.toml `backend = …`), else
auto-detect (`$CMUX_SURFACE_ID` → cmux, `$HERDR_ENV`+`$HERDR_PANE_ID` → herdr, `$TMUX` → tmux), else cmux (the v2
behaviour). `for_lane(st)` gives the backend a lane was started on (`st['backend']`, plus `st['backend_socket']` for
tmux/herdr), so the supervisor — which runs
outside any terminal — talks to each lane through its own backend. Tests inject one with `use(backend)`.
"""
import os
import re
import time

BUSY_RE = re.compile(r'esc to interrupt|…\s*\((\d+h\s*)?(\d+m\s*)?\d+s')  # Claude Code's "working" footer


class Backend:
    """Base class: generic screen heuristics on top of read_screen(); subclasses override what they know better."""
    name = 'base'
    snap_wait = 8  # seconds between the two screenshots of the "unchanged screen = idle" heuristic

    def send_text(self, target, text, submit=False):
        return False

    def paste(self, target, text, submit=True):
        return False

    def send_key(self, target, key):
        return False

    def read_screen(self, target):
        return None

    def screen_idle(self, target):
        """True = at a prompt; False = a reply is being written; None = cannot be read."""
        a = self.read_screen(target)
        if a is None:
            return None
        if BUSY_RE.search('\n'.join(a.splitlines()[-25:])):
            return False
        if self.snap_wait:
            time.sleep(self.snap_wait)
        b = self.read_screen(target)
        return None if b is None else b == a

    def readiness(self, target, workspace=None):
        return {True: 'idle', False: 'busy', None: None}[self.screen_idle(target)]

    def is_busy(self, target, workspace=None):
        r = self.readiness(target, workspace)
        return None if r is None else r != 'idle'

    def has_draft(self, target):
        return None

    def tab_exists(self, target):
        return None

    def new_tab(self, cwd=None, command=None, name=None):
        return None

    def set_status(self, workspace, text, icon=None, color=None, progress=None, label=None):
        return False

    def clear_status(self, workspace):
        return False

    def log_line(self, workspace, text, level='info'):
        return False

    def wait_state(self, target, until=('idle', 'done', 'blocked'), timeout=None):
        """Block until the agent reaches one of `until` → that state; None = this backend cannot wait (poll)."""
        return None


_override = None
_cache = {}


def names():
    return ('cmux', 'tmux', 'herdr')


def detect(env=None):
    """The terminal we are running in: cmux wins (a tmux inside a cmux tab still types through cmux)."""
    env = os.environ if env is None else env
    if env.get('CMUX_SURFACE_ID'):
        return 'cmux'
    if env.get('HERDR_ENV') == '1' and env.get('HERDR_PANE_ID'):
        return 'herdr'  # v3 U7h; before tmux: a herdr pane is the agent host even when $TMUX leaked in
    if env.get('TMUX') and env.get('TMUX_PANE'):
        return 'tmux'
    return 'cmux'  # the v2 default (U8 adds headless)


def target_id(name, env=None):
    """This tab's id in backend `name` (the lane id): `$CMUX_SURFACE_ID` / `$TMUX_PANE` / `$HERDR_PANE_ID`."""
    env = os.environ if env is None else env
    return env.get({'cmux': 'CMUX_SURFACE_ID', 'tmux': 'TMUX_PANE', 'herdr': 'HERDR_PANE_ID'}.get(name, '')) or ''


def resolve(name=None):
    """explicit name → NIGHTLANE_BACKEND → auto-detect; always a known name."""
    if not name:
        try:
            from nightlane import config
            name = config.get('NIGHTLANE_BACKEND')
        except Exception:
            name = os.environ.get('NIGHTLANE_BACKEND')
    name = (name or '').strip().lower()
    return name if name in names() else detect()


def _make(name, socket=None):
    if name == 'tmux':
        from nightlane.backends.tmux import TmuxBackend, socket_from_env
        return TmuxBackend(socket=socket or socket_from_env())
    if name == 'herdr':
        from nightlane.backends.herdr import HerdrBackend
        return HerdrBackend(socket=socket)  # None → $HERDR_SOCKET_PATH / $HERDR_SESSION / default, per call
    from nightlane.backends.cmux import CmuxBackend
    return CmuxBackend()


def get(name=None, socket=None):
    """The backend to use; never raises (an unknown name falls back to auto-detect)."""
    if _override is not None:
        return _override
    name = resolve(name)
    key = (name, socket)
    if key not in _cache:
        _cache[key] = _make(name, socket)
    return _cache[key]


def for_lane(st):
    """The backend lane `st` was started on; a v1/v2 lane (no 'backend' key) → normal selection."""
    st = st if isinstance(st, dict) else {}
    return get(st.get('backend'), st.get('backend_socket') or None)


def use(backend):
    """Force a backend (tests: a FakeBackend); None restores normal selection."""
    global _override
    _override = backend
