"""claude-bg backend (fix-claude-bg U2, experimental): a lane's cycles run as Claude Code background sessions.

Claude Code 2.1.x starts a session in the background with `claude --bg … -- "<prompt>"` and prints
`backgrounded · <short id> · <name>`; `claude agents --json --all [--cwd P]` lists sessions without a terminal;
`claude logs|attach|stop <id>` act on one (research: docs/private/claude-bg.md). nightlane never types into a terminal
here: the cycle prompt is a command-line argument, so the paste/draft/busy-tab class of bugs cannot happen.

The lane's "tab" is the session's short id. Mapping onto the Backend protocol:
    new_tab(cwd, command=<prompt>, name)  → dispatch a fresh bg session → its id (None when dispatch failed)
    tab_exists(id)                        → the id is still listed (any state); None when `agents` cannot be read
    readiness(id)                         → working → 'busy', blocked/waiting → 'input', done/failed/stopped → 'idle'
    read_screen(id)                       → `claude logs <id>` (recent output, ANSI stripped)
    close_tab(id)                         → `claude stop <id>`
    send_text / paste / send_key          → always False: this backend never types
The finer state ('working' | 'waiting' | 'done' | 'failed' | 'stopped' | 'gone') is `session_state(id)`; the driver
(U3) uses it with `limit_in(logs)` and `marker(logs)`.

Every bg session gets its settings through `--settings` JSON, because the session is spawned by Claude Code's own
supervisor and does not inherit our environment: `env` (NIGHTLANE_LANE / NIGHTLANE_HEADLESS so the hooks find the
lane), `permissions.defaultMode = auto` (the CLI flag alone is ignored for bg sessions) and
`worktree.bgIsolation = none` (an isolated bg session pushes its branch and opens a PR — never in a lane).

The executable is `NIGHTLANE_CLAUDE_BIN` (env / config.toml) or `claude`; tests point it at a fake script. Nothing
here raises: a missing binary, a timeout or unreadable output is None / False.
"""
import json
import os
import re
import subprocess

from nightlane.backends import Backend

NAME = 'claude-bg'
ID_RE = re.compile(r'backgrounded\s*·\s*([0-9a-f]{6,})', re.I)
MARKER_RE = re.compile(r'NIGHTLANE:\s*(CONTINUE|DONE)\b')
ANSI_RE = re.compile(r'\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07')
LIMIT_RE = re.compile(r"You['’]ve hit your \w+ limit|usage limit reached", re.I)
STATES = ('working', 'waiting', 'done', 'failed', 'stopped', 'gone')
READY = {'working': 'busy', 'waiting': 'input', 'done': 'idle', 'failed': 'idle', 'stopped': 'idle'}
TIMEOUT = 30


def exe():
    try:
        from nightlane import config
        v = config.get('NIGHTLANE_CLAUDE_BIN')
    except Exception:
        v = os.environ.get('NIGHTLANE_CLAUDE_BIN')
    return v or 'claude'


def _run(args, cwd=None, timeout=TIMEOUT):
    """→ CompletedProcess, or None when the binary could not be run / timed out."""
    try:
        return subprocess.run([exe()] + list(args), cwd=cwd, capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def settings_json(lane=None, extra_env=None):
    """The `--settings` JSON every lane session gets (see the module doc)."""
    env = {'NIGHTLANE_HEADLESS': '1'}
    if lane:
        env['NIGHTLANE_LANE'] = lane
    env.update(extra_env or {})
    return json.dumps({'env': env, 'permissions': {'defaultMode': 'auto'}, 'worktree': {'bgIsolation': 'none'}},
                      separators=(',', ':'))


def dispatch_argv(prompt, name=None, lane=None, model=None, resume=None, system=None):
    """The arguments after the executable. The prompt goes after `--`, so one starting with `-` stays a prompt.
    `system`: text for `--append-system-prompt` (the lane rules, as `claude -p` lanes get them)."""
    argv = ['--bg']
    if resume:
        argv += ['--resume', resume]
    if name:
        argv += ['--name', name]
    if model:
        argv += ['--model', model]
    if system:
        argv += ['--append-system-prompt', system]
    return argv + ['--settings', settings_json(lane), '--', prompt]


def parse_id(text):
    m = ID_RE.search(ANSI_RE.sub('', text or ''))
    return m.group(1).lower() if m else None


def dispatch(cwd, prompt, name=None, lane=None, model=None, resume=None, system=None):
    """Start a bg session in `cwd` → (short id, None) or (None, why it failed). `resume` = a full sessionId to
    continue (Claude may start a copy under a new id: always use the id returned here)."""
    p = _run(dispatch_argv(prompt, name, lane, model, resume, system), cwd=cwd, timeout=60)
    if p is None:
        return None, f'{exe()} could not be run'
    sid = parse_id(p.stdout) or parse_id(p.stderr)
    if sid:
        return sid, None
    why = ANSI_RE.sub('', (p.stderr or '').strip() or (p.stdout or '').strip()).splitlines()
    return None, (why[-1][:300] if why else f'exit {p.returncode}, no session id printed')


def list_sessions(cwd=None):
    """`claude agents --json --all [--cwd cwd]` → a list of dicts, or None when it cannot be read."""
    p = _run(['agents', '--json', '--all'] + (['--cwd', cwd] if cwd else []))
    if p is None or p.returncode != 0:
        return None
    try:
        rows = json.loads(p.stdout or '[]')
    except ValueError:
        return None
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else None


def find(sid, rows):
    """The row for short id or full sessionId `sid` (a prefix of the sessionId counts), or None."""
    sid = str(sid or '').lower()
    if not sid:
        return None
    for r in rows or ():
        if str(r.get('id') or '').lower() == sid:
            return r
    for r in rows or ():
        if str(r.get('sessionId') or '').lower().startswith(sid):
            return r
    return None


def state_of(row):
    """One row → 'working' | 'waiting' | 'done' | 'failed' | 'stopped' | 'gone' (no row). Unknown keys are ignored;
    a row without `state` (an older CLI) is read from `status`."""
    if not row:
        return 'gone'
    state = str(row.get('state') or '').lower()
    status = str(row.get('status') or '').lower()
    if state == 'blocked' or status == 'waiting' or row.get('waitingFor'):
        return 'waiting'
    if state in ('working', 'done', 'failed', 'stopped'):
        return state
    if status == 'busy':
        return 'working'
    if status == 'idle':
        return 'done'
    return 'working' if row.get('pid') else 'stopped'


def session_state(sid, cwd=None):
    """state_of(find(sid, list_sessions(cwd))); None when the list cannot be read."""
    rows = list_sessions(cwd)
    return None if rows is None else state_of(find(sid, rows))


def logs(sid):
    """`claude logs <id>` → its text (ANSI stripped), or None."""
    p = _run(['logs', str(sid)])
    if p is None or p.returncode != 0:
        return None
    return ANSI_RE.sub('', p.stdout or '')


def stop(sid):
    p = _run(['stop', str(sid)])
    return bool(p is not None and p.returncode == 0)


def marker(text):
    """The last `NIGHTLANE: CONTINUE|DONE` in `text` → 'CONTINUE' | 'DONE' | None."""
    found = MARKER_RE.findall(ANSI_RE.sub('', text or ''))
    return found[-1] if found else None


END_MARKER_RE = re.compile(r'^[\s>*`•⏺]*NIGHTLANE:\s*(CONTINUE|DONE)[\s`*.]*$', re.M)


def end_marker(text):
    """U3: the last marker that stands on a line of its own → 'CONTINUE' | 'DONE' | None. `claude logs` is terminal
    output that may still show the prompt, whose `… NIGHTLANE: CONTINUE … or NIGHTLANE: DONE …` is mid-sentence."""
    found = END_MARKER_RE.findall(ANSI_RE.sub('', text or ''))
    return found[-1] if found else None


def limit_in(text, base=None):
    """A usage-limit message in `text` → (reset datetime | None, kind); None when there is no limit message.
    Same wording and parser as tab and headless lanes (core.parse_reset)."""
    text = ANSI_RE.sub('', text or '')
    if not LIMIT_RE.search(text):
        return None
    from nightlane import core
    return core.parse_reset(text, base)


def available():
    """Does this Claude Code have background sessions? (`claude agents --help` answers) → bool. Read-only."""
    p = _run(['agents', '--help'], timeout=15)
    return bool(p is not None and p.returncode == 0 and '--json' in (p.stdout or '') + (p.stderr or ''))


def session_name(lane, cycle):
    """`nl-<lane>-c<N>`: one row per cycle in agent view, grouped by lane."""
    slug = re.sub(r'[^A-Za-z0-9._-]+', '-', str(lane or 'lane')).strip('-')[:40] or 'lane'
    return f'nl-{slug}-c{cycle}'


class ClaudeBgBackend(Backend):
    name = NAME
    snap_wait = 0

    def __init__(self, cwd=None, lane=None, model=None):
        self.cwd = cwd      # scopes `agents --cwd` and is where new sessions start
        self.lane = lane
        self.model = model
        self.last_error = None  # why the last new_tab could not dispatch

    def ping(self):
        if list_sessions() is not None:
            self.down = None
            return None
        self.down = f'`{exe()} agents --json` did not answer'
        return self.down

    # never types: the prompt is always an argument of a new session
    def send_text(self, target, text, submit=False):
        return False

    def paste(self, target, text, submit=True):
        return False

    def send_key(self, target, key):
        return False

    def has_draft(self, target):
        return False

    def read_screen(self, target):
        return logs(target) if target else None

    def state(self, target):
        return session_state(target, self.cwd) if target else None

    def tab_exists(self, target):
        st = self.state(target)
        return None if st is None else st != 'gone'

    def agent_state(self, target):
        """W116: a live session (working / waiting / done) → 'agent'; stopped, failed or not listed → 'gone'. Never
        'shell': there is no terminal to fall back to."""
        st = self.state(target)
        return None if st is None else ('agent' if st in ('working', 'waiting', 'done') else 'gone')

    def readiness(self, target, workspace=None):
        return READY.get(self.state(target))

    def turn_state(self, target):
        st = self.state(target)
        return None if st is None else ('busy' if st == 'working' else False)

    def new_tab(self, cwd=None, command=None, name=None, description=None):
        if not command:
            self.last_error = 'no prompt to start the session with'
            return None
        sid, self.last_error = dispatch(cwd or self.cwd, command, name=name, lane=self.lane, model=self.model)
        return sid

    def close_tab(self, target, workspace=None):
        return stop(target) if target else False


def run_refusal(a, cwd, out, dry=False):
    """U3: why `nightlane run --backend claude-bg` cannot start here (a line to print), or None. A checkout nightlane
    made (--worktree) is trusted in Claude Code first: `claude --bg` refuses an untrusted folder outright."""
    if (getattr(a, 'agent', None) or 'claude') != 'claude' or getattr(a, 'agent_cmd', None):
        return '--backend claude-bg runs Claude Code itself: drop --agent / --agent-cmd (or use --backend headless)'
    if not available():
        return (f'--backend claude-bg needs Claude Code with background sessions (`{exe()} agents --json`); '
                f'update Claude Code or use --backend headless')
    from nightlane import trust
    if trust.trusted(cwd):
        return None
    if not getattr(a, 'worktree', False):
        return f'not started: `claude --bg` refuses a folder Claude Code has never trusted. {trust.hint(cwd)}'
    if dry:
        print(f'would trust {trust.short(cwd)} in Claude Code', file=out)
        return None
    changed, why = trust.mark_trusted(cwd)
    if changed:
        print(f'trusted {trust.short(cwd)} in Claude Code', file=out)
        return None
    return f'not started: could not mark {trust.short(cwd)} trusted in Claude Code ({why})'


def result_text(text, prompt=None):
    """The part of `claude logs` output that is the session's answer: after the last echo of the prompt, so the
    prompt's own `NIGHTLANE: CONTINUE … or NIGHTLANE: DONE` wording is never read as the marker. Last 8000 chars."""
    text = ANSI_RE.sub('', text or '')
    if prompt:
        tail = prompt.strip()[-120:]
        i = text.rfind(tail)
        if i >= 0:
            text = text[i + len(tail):]
    return text.strip()[-8000:]
