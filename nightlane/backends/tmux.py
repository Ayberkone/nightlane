"""tmux backend (v3 U7): the agent runs in a tmux pane; nightlane types, reads and paints through the tmux CLI.

Targets are tmux pane ids (`%3`, what `$TMUX_PANE` holds), which stay stable while windows move around.
The server: `socket` (a path, `-S`, the first field of `$TMUX`), else `NIGHTLANE_TMUX_SOCKET`, else
`NIGHTLANE_TMUX_SERVER` (a name, `-L`), else tmux's own default. The supervisor runs outside tmux, so a lane
records its socket at `start` and the supervisor reaches the same server through it.

Behaviour that mirrors cmux:
- typing refuses (returns False) while the owner's draft sits in the prompt, as `cmux send` does: owner typing wins;
- `paste` is a bracketed paste (`paste-buffer -p`), so a multi-line prompt arrives as one block, then Enter;
- busy / idle comes from the captured pane (the base class's "esc to interrupt" footer + unchanged-screen check).
The pill: tmux has no sidebar, so `set_status` sets the pane option `@nightlane_status` (show it with
`set -g status-right '#{@nightlane_status}'` or in `pane-border-format`). `log_line` has nowhere to go → False.
"""
import os
import re
import subprocess
import time

from nightlane.backends import Backend, down_reason, program_kind

KEYS = {'enter': 'Enter', 'return': 'Enter', 'escape': 'Escape', 'esc': 'Escape', 'tab': 'Tab', 'space': 'Space',
        'backspace': 'BSpace', 'up': 'Up', 'down': 'Down', 'left': 'Left', 'right': 'Right'}

# Claude Code's input line: `> text` (newer, between two rules) or `│ > text │` (boxed); `❯` in some themes
PROMPT_RE = re.compile(r'^\s*[│|]?\s*[>❯]\s?(.*?)\s*[│|]?\s*$')
PLACEHOLDER_RE = re.compile(r'^Try "')  # the dim hint Claude Code shows in an empty prompt
STATUS_OPT = '@nightlane_status'


def screen_draft(screen):
    """True = text sits unsent in the agent's prompt; False = the prompt is empty; None = no prompt line seen."""
    if screen is None:
        return None
    lines = screen.rstrip().splitlines()  # capture-pane pads to the pane height with blank lines
    for line in reversed(lines[-20:]):
        m = PROMPT_RE.match(line)
        if m:
            text = m.group(1).strip()
            return bool(text) and not PLACEHOLDER_RE.match(text)
    return None


def socket_from_env(env=None):
    """`$TMUX` is "<socket path>,<server pid>,<session>" → the socket path, or None outside tmux."""
    v = (os.environ if env is None else env).get('TMUX') or ''
    return v.split(',')[0] or None


class TmuxBackend(Backend):
    name = 'tmux'
    timeout = 15
    submit_delay = 0.3  # let the TUI take the pasted block before Enter
    session = 'nightlane'  # the detached session new_tab creates when no tmux server runs yet

    def __init__(self, socket=None, server=None):
        self.socket = socket
        self.server = server

    def exe(self):
        return os.environ.get('NIGHTLANE_TMUX_BIN') or 'tmux'

    def _cfg(self, key):
        try:
            from nightlane import config
            return config.get(key)
        except Exception:
            return os.environ.get(key)

    def server_args(self):
        sock = self.socket or self._cfg('NIGHTLANE_TMUX_SOCKET')
        if sock:
            return ['-S', sock]
        name = self.server or self._cfg('NIGHTLANE_TMUX_SERVER')
        return ['-L', name] if name else []

    def run(self, *args, input=None, timeout=None):
        """One tmux call → CompletedProcess; a missing binary / dead server / timeout → returncode 1, never raises."""
        try:
            r = subprocess.run([self.exe(), *self.server_args(), *args], capture_output=True, text=True,
                                  input=input, timeout=timeout or self.timeout,
                                  stdin=None if input is not None else subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError, ValueError) as e:
            self.down = down_reason(None, missing=True) if isinstance(e, FileNotFoundError) else None
            return subprocess.CompletedProcess(args, 1, '', str(e))
        self.down = down_reason(r)  # W25: a dead backend is named, never taken for a draft or a dialog
        return r

    def ping(self):
        r = self.run('list-sessions', '-F', '#{session_name}', timeout=5)
        if r.returncode == 0:
            return None
        lines = (r.stderr or r.stdout or '').strip().splitlines()
        return self.down or (lines[0][:120] if lines else 'no answer')

    def ok(self, *args, **kw):
        return self.run(*args, **kw).returncode == 0

    # ---- typing (refused over a draft, like cmux)
    def _clear_to_type(self, target):
        return self.has_draft(target) is not True

    def _enter(self, target):
        if self.submit_delay:
            time.sleep(self.submit_delay)
        return self.ok('send-keys', '-t', target, 'Enter')

    def send_text(self, target, text, submit=False):
        if not self._clear_to_type(target):
            return False
        if not self.ok('send-keys', '-t', target, '-l', '--', text):
            return False
        return self._enter(target) if submit else True

    def paste(self, target, text, submit=True):
        if not self._clear_to_type(target):
            return False
        buf = f'nightlane-{os.getpid()}-{time.time_ns()}'
        if not self.ok('load-buffer', '-b', buf, '-', input=text):
            return False
        if not self.ok('paste-buffer', '-p', '-d', '-b', buf, '-t', target):
            self.run('delete-buffer', '-b', buf)
            return False
        return self._enter(target) if submit else True

    def send_key(self, target, key):
        k = str(key).strip()
        low = k.lower()
        if low.startswith('ctrl+') and len(low) > 5:
            k = 'C-' + low[5:]
        else:
            k = KEYS.get(low, k)
        return self.ok('send-keys', '-t', target, k)

    # ---- reading
    def read_screen(self, target):
        r = self.run('capture-pane', '-p', '-J', '-t', target)
        return None if r.returncode else r.stdout

    def has_draft(self, target):
        return screen_draft(self.read_screen(target))

    def tab_exists(self, target):
        r = self.run('list-panes', '-a', '-F', '#{pane_id}')
        if r.returncode:
            return None
        return target in set(r.stdout.split())

    def agent_state(self, target):
        """W116: `#{pane_current_command}` → 'agent' / 'shell' / None (something else); a pane tmux cannot find →
        'gone' when it is not listed."""
        r = self.run('display-message', '-p', '-t', target, '#{pane_current_command}')
        if r.returncode:
            return 'gone' if self.tab_exists(target) is False else None
        return program_kind(r.stdout.split()[:1])

    # ---- tabs
    def new_tab(self, cwd=None, command=None, name=None, description=None):
        args = ['new-window', '-d', '-P', '-F', '#{pane_id}']
        if name:
            args += ['-n', name]
        if cwd:
            args += ['-c', cwd]
        if command:
            args.append(command)
        r = self.run(*args)
        out = r.stdout.strip()
        if r.returncode == 0 and out.startswith('%'):
            return out
        # v3 U9b: no server yet (`nightlane run` from a plain shell) → start one, detached, with this as its window
        args[:1] = ['new-session', '-s', self.session]
        r = self.run(*args)
        out = r.stdout.strip()
        return out if r.returncode == 0 and out.startswith('%') else None

    # ---- the pill: a pane option the owner's status line can show
    def set_status(self, workspace, text, icon=None, color=None, progress=None, label=None, target=None):
        value = text  # icon/color are cmux SF-symbol names and hex colours: meaningless in a tmux status line
        if progress is not None:
            value += f' {int(round(progress * 100))}%'
        return self.ok('set-option', '-p', '-t', workspace, STATUS_OPT, value)

    def clear_status(self, workspace, target=None):
        return self.ok('set-option', '-p', '-u', '-t', workspace, STATUS_OPT)
