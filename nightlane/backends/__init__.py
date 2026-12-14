"""Terminal backends: the one seam between nightlane and whatever hosts the agent's tab.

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
  prompt_state(backend, target) -> 'drafted' | 'idle' | 'busy' | 'unknown'   the one question to ask before typing
    tab_exists(target) -> bool | None
    agent_state(target) -> 'agent' | 'shell' | 'gone' | None   what runs in the tab (never type into a shell)
    new_tab(cwd=None, command=None, name=None) -> str | None   the new tab's id
    close_tab(target, workspace=None) -> bool       close a finished lane's tab (its agent process is killed)
    set_status(workspace, text, icon=None, color=None, progress=None, label=None, target=None) -> bool   the pill
    clear_status(workspace, target=None) -> bool
    log_line(workspace, text, level='info', target=None) -> bool
        (`target` = the lane's tab: cmux gives lanes that share a workspace their own pill)

Selection: `get(name)` → explicit name, else `NIGHTLANE_BACKEND` (env / config.toml `backend = …`), else
auto-detect (`$CMUX_SURFACE_ID` → cmux, `$HERDR_ENV`+`$HERDR_PANE_ID` → herdr, `$TMUX` → tmux), else cmux (the v2
behaviour). `for_lane(st)` gives the backend a lane was started on (`st['backend']`, plus `st['backend_socket']` for
tmux/herdr), so the supervisor — which runs
outside any terminal — talks to each lane through its own backend. Tests inject one with `use(backend)`.
"""
import os
import re
import time

# Claude Code's "working" footer, plus its `Waiting for background work… (2h 10m)` line: a reply
# that waits on a background shell — that timer shows no seconds once it passes an hour, so it needs its own words
BACKGROUND_RE = re.compile(r'Waiting for background work')
BUSY_RE = re.compile(r'esc to interrupt|Waiting for background work|…\s*\((\d+h\s*)?(\d+m\s*)?\d+s')


def screen_busy(screen):
    """What a screen says about the reply → 'background' (waiting on a background shell), 'busy'
    (the working footer) or None (no reply running: a prompt, a dialog, an empty screen)."""
    tail = '\n'.join((screen or '').splitlines()[-25:])
    if BACKGROUND_RE.search(tail):
        return 'background'
    return 'busy' if BUSY_RE.search(tail) else None


# A Claude Code selection dialog: a permission prompt, a question, a cross-session message to accept. Its options are
# numbered and the cursor `❯` sits on one ("❯ 1. Yes"); the input prompt never looks like that. 8 Dec: a lane sent its
# manager a message, the manager tab showed the "deliver it?" dialog, cmux's needs-input signal stayed off, and the
# supervisor's wake prompt (/clear + paste + Enter) answered the dialog → the message was declined unread.
DIALOG_RE = re.compile(r'^[\s│]*❯\s*\d+\.\s', re.M)


def screen_dialog(screen):
    """True when the bottom of the screen shows a selection dialog waiting for an answer."""
    tail = '\n'.join((screen or '').splitlines()[-25:])
    return bool(DIALOG_RE.search(tail))
# Claude Code's input line: `> text` (newer, between two rules) or `│ > text │` (boxed); `❯` in some themes
PROMPT_RE = re.compile(r'^\s*[│|]?\s*[>❯]\s?(.*?)\s*[│|]?\s*$')
PLACEHOLDER_RE = re.compile(r'^Try "')  # the dim hint Claude Code shows in an empty prompt
# The line that closes the input box: a plain rule (`────`) or the boxed prompt's bottom (`╰───╯`)
PROMPT_END_RE = re.compile(r'^\s*[╰└]?[─━]{3,}')
# A selection menu (a permission dialog): `❯ 1. Yes` with `  2. …` under it is not a prompt with text in it
MENU_RE = re.compile(r'^\d+\.\s')
MENU_NEXT_RE = re.compile(r'^\s*[│|]?\s+\d+\.\s')


def screen_draft(screen):
    """True = text sits unsent in the agent's prompt; False = the prompt is empty; None = no prompt line seen.
    A multi-line draft whose first line is blank (`> ` then `  more text`) is a draft too: the lines between the
    prompt line and the rule that closes the input box count, so nothing is typed into the owner's half-written text.
    A pasted block shows as `> [Pasted text #1 +12 lines]`: text on the prompt line, a draft. A dialog's option list
    (`❯ 1. Yes` over `  2. No`) is no prompt at all: None, so a dialog is never taken for the owner's text."""
    if screen is None:
        return None
    lines = screen.rstrip().splitlines()  # capture-pane pads to the pane height with blank lines
    tail = lines[-20:]
    for i in range(len(tail) - 1, -1, -1):
        m = PROMPT_RE.match(tail[i])
        if not m:
            continue
        text = m.group(1).strip()
        if MENU_RE.match(text) and any(MENU_NEXT_RE.match(ln) for ln in tail[i + 1:i + 3]):
            return None  # the cursor of a dialog's option list: no prompt seen (prompt_state → busy/unknown)
        if text:
            return not PLACEHOLDER_RE.match(text)
        below = tail[i + 1:]
        end = next((j for j, ln in enumerate(below) if PROMPT_END_RE.match(ln)), None)
        if end is None:  # no closing rule seen: what follows may be the footer, not the prompt
            return False
        return any(ln.strip(' \t│|') for ln in below[:end])
    return None


def prompt_state(b, target):
    """Ask before typing into a tab: 'drafted' (text sits unsent in its prompt: never type, never clear),
    'idle' (an empty prompt, no reply running: safe to type), 'busy' (a reply runs or a dialog waits) or 'unknown'
    (the screen cannot be read, or no prompt line was seen). One answer for every backend: the backend's own
    has_draft when it knows (tmux/herdr read the pane, claude_bg has no prompt), else the screen (cmux, which only
    refuses to type over a draft and never says so beforehand). A draft wins over busy: it is the owner's text."""
    try:
        draft = b.has_draft(target)
        if draft is not True and draft is not False:  # only a real yes/no counts (None = the screen decides)
            a = b.read_screen(target)
            draft = screen_draft(a) if isinstance(a, str) else None
        if draft is True:
            return 'drafted'
        r = b.readiness(target)
    except Exception:  # noqa: BLE001 — a backend never raises; a broken one is "cannot tell", never "idle"
        return 'unknown'
    if r in ('busy', 'input'):
        return 'busy'
    return 'idle' if r == 'idle' and draft is False else 'unknown'


# What a terminal program prints when it is not there at all (vs. a refusal, e.g. a draft in the prompt)
DOWN_RE = re.compile(r'connection refused|failed to connect|could not connect|cannot connect|no server running|'
                     r'error connecting to', re.I)


def down_reason(proc, missing=False):
    """Why the backend program did not answer, or None when it answered (even with "no").
    `missing` = the binary could not be run at all."""
    if missing:
        return 'not found'
    if not proc.returncode:
        return None
    text = f'{proc.stderr or ""}\n{proc.stdout or ""}'
    if not DOWN_RE.search(text):
        return None
    low = text.lower()  # the most telling words win ("Failed to connect …: Connection refused")
    return next((w for w in ('Connection refused', 'no server running') if w.lower() in low), 'cannot connect')


# What may sit in front of a tab. An agent (or the interpreter running one) → 'agent'; nothing but a login shell
# → 'shell' (the agent died: a crash of the terminal app brings tabs back like this); anything else → cannot tell.
AGENT_NAMES = ('claude', 'codex', 'gemini')
SHELL_NAMES = ('zsh', 'bash', 'sh', 'fish', 'dash', 'ksh', 'tcsh', 'csh', 'nu', 'login')
RUNNERS = ('node', 'bun', 'deno', 'python', 'python3')


def _word(w):
    return os.path.basename(w).lstrip('-')


def program_kind(words):
    """'agent' | 'shell' | None for one process's argv words (or a bare command name)."""
    words = [w for w in words if w]
    if not words:
        return None
    first = _word(words[0])
    if first in AGENT_NAMES:
        return 'agent'
    if first in RUNNERS and len(words) > 1 and _word(words[1]) in AGENT_NAMES:
        return 'agent'
    if first == 'login' and any(_word(w) in AGENT_NAMES for w in words[1:]):
        return 'agent'  # `login -pfl <user> claude …`: the tab was opened with the agent as its command
    return 'shell' if first in SHELL_NAMES else None


def classify_foreground(ps_out):
    """`ps -t <tty> -o pid=,pgid=,tpgid=,args=` → 'agent' (an agent is in the foreground process group),
    'shell' (only shells / login there), or None (something else runs in front, or nothing could be read)."""
    kinds = []
    for line in (ps_out or '').splitlines():
        parts = line.split()
        if len(parts) < 4 or not all(p.lstrip('-').isdigit() for p in parts[:3]):
            continue
        if parts[1] != parts[2] or parts[2].startswith('-'):
            continue  # not in the terminal's foreground process group
        kinds.append(program_kind(parts[3:]))
    if not kinds:
        return None
    if 'agent' in kinds:
        return 'agent'
    return 'shell' if all(k == 'shell' for k in kinds) else None

class Backend:
    """Base class: generic screen heuristics on top of read_screen(); subclasses override what they know better."""
    name = 'base'
    down = None  # why the last call found the backend program not answering (None = it answered)
    snap_wait = 8  # seconds between the two screenshots of the "unchanged screen = idle" heuristic

    def ping(self):
        """A cheap read-only "are you there?" → None when the backend program answers, else why not."""
        return None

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
        if screen_busy(a):
            return False
        if self.snap_wait:
            time.sleep(self.snap_wait)
        b = self.read_screen(target)
        return None if b is None else b == a

    def turn_state(self, target):
        """One screen read → screen_busy() of it; False when the screen says no reply is running,
        None when it cannot be read. Never the workspace signals: they called a background wait idle."""
        a = self.read_screen(target)
        return None if a is None else (screen_busy(a) or False)

    def dialog_open(self, target):
        """True = a selection dialog waits in the tab (never type into it); False = none or cannot be read."""
        return screen_dialog(self.read_screen(target))

    def readiness(self, target, workspace=None):
        r = {True: 'idle', False: 'busy', None: None}[self.screen_idle(target)]
        return 'input' if r == 'idle' and self.dialog_open(target) else r

    def is_busy(self, target, workspace=None):
        r = self.readiness(target, workspace)
        return None if r is None else r != 'idle'

    def has_draft(self, target):
        return None

    def tab_exists(self, target):
        return None

    def agent_state(self, target):
        """'agent' | 'shell' (only a bare shell in the tab) | 'gone' (no such tab) | None (cannot tell)."""
        return None

    def new_tab(self, cwd=None, command=None, name=None, description=None):
        return None

    def close_tab(self, target, workspace=None):
        return False

    def set_status(self, workspace, text, icon=None, color=None, progress=None, label=None, target=None):
        return False

    def clear_status(self, workspace, target=None):
        return False

    def log_line(self, workspace, text, level='info', target=None):
        return False

    def wait_state(self, target, until=('idle', 'done', 'blocked'), timeout=None):
        """Block until the agent reaches one of `until` → that state; None = this backend cannot wait (poll)."""
        return None


_override = None
_cache = {}


def names():
    return ('cmux', 'tmux', 'herdr', 'claude-bg')  # claude-bg: experimental, never auto-detected


def detect(env=None):
    """The terminal we are running in: cmux wins (a tmux inside a cmux tab still types through cmux)."""
    env = os.environ if env is None else env
    if env.get('CMUX_SURFACE_ID'):
        return 'cmux'
    if env.get('HERDR_ENV') == '1' and env.get('HERDR_PANE_ID'):
        return 'herdr'  # before tmux: a herdr pane is the agent host even when $TMUX leaked in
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
    if name == 'claude-bg':
        from nightlane.backends.claude_bg import ClaudeBgBackend
        return ClaudeBgBackend()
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
