"""Is a lane's session busy running a command (tests, a build) right now?

One `ps -ww -axo pid=,ppid=,tty=,time=,command=` read → the processes below the lane's roots (a tab's tty, a headless
runner's pid, a claude-bg session's pid) that the agent's tool shell started (never the agent, a shell, or an MCP
server the agent runs), and whether one of them gained CPU time since the previous read. Read-only: nothing here
signals a process. Stdlib, macOS + Linux `ps`, parsed defensively; any failure → None, and the caller keeps its old
behaviour."""
import os
import re
import subprocess

PS = ['ps', '-ww', '-axo', 'pid=,ppid=,tty=,time=,command=']  # -ww: procps cuts at $COLUMNS even into a pipe
AGENTS = ('claude', 'claude.exe', 'codex', 'gemini', 'aider', 'opencode', 'cursor-agent')
SHELLS = ('sh', 'bash', 'zsh', 'fish', 'dash', 'ksh', 'login', 'tmux', 'caffeinate', 'sleep')
MIN_GAIN = 0.5      # CPU seconds a child must gain between two reads to count as busy
MIN_GAP = 20        # reads closer than this reuse the previous verdict (a gain needs time to show)
TEST_RE = re.compile(r'(?:^|[\s/])(?:unittest|pytest|py\.test|nose2|tox|nox|jest|vitest|mocha|rspec|phpunit|ctest)'
                     r'(?:\s|$)|\b(?:npm|pnpm|yarn|bun|go|cargo|mix|dotnet|swift|deno|make|gradle|gradlew|mvn)'
                     r'\s+(?:run\s+)?test\b|\btest_[\w-]*\.py\b')


def cputime(text):
    """`ps` TIME (`1:02.34`, `01:02:03`, `2-03:04:05`) → seconds, or None."""
    text = (text or '').strip()
    days, _, rest = text.rpartition('-')
    try:
        secs = sum(float(p) * 60 ** i for i, p in enumerate(reversed(rest.split(':'))))
        return secs + (int(days) * 86400 if days else 0)
    except ValueError:
        return None


def parse(text):
    """`ps -axo pid=,ppid=,tty=,time=,command=` text → [{'pid', 'ppid', 'tty', 'cpu', 'cmd'}]; bad rows skipped."""
    rows = []
    for ln in (text or '').splitlines():
        parts = ln.split(None, 4)
        if len(parts) < 4:
            continue
        try:
            pid, ppid = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        cpu = cputime(parts[3])
        if cpu is None:
            continue
        rows.append({'pid': pid, 'ppid': ppid, 'tty': parts[2], 'cpu': cpu, 'cmd': parts[4] if len(parts) > 4 else ''})
    return rows


def table(run=subprocess.run):
    """The process table (parse() rows), or None when `ps` cannot be read."""
    try:
        r = run(PS, capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    rows = parse(r.stdout) if getattr(r, 'returncode', 1) == 0 else []
    return rows or None


def _tty(t):
    t = str(t or '').strip()
    t = t[5:] if t.startswith('/dev/') else t
    return t[3:] if t.startswith('tty') else t


def tty_roots(rows, tty):
    """The pids at the top of terminal `tty` (on it, parent not on it): the tab's login shell."""
    want = _tty(tty)
    if not want or want in ('?', '??', '-'):
        return []
    on = {r['pid'] for r in rows if _tty(r['tty']) == want}
    return [r['pid'] for r in rows if r['pid'] in on and r['ppid'] not in on]


def _argv0(cmd):
    words = (cmd or '').split()
    return os.path.basename(words[0]).lstrip('-') if words else ''


def is_agent_or_shell(cmd):
    """The agent itself (claude, or node running it) or a plain shell: never counted as a busy command."""
    name = _argv0(cmd)
    if name in AGENTS or name in SHELLS:
        return True
    words = cmd.split()
    return name.startswith('node') and len(words) > 1 and (os.path.basename(words[1]) in AGENTS
                                                            or '@anthropic-ai/claude-code' in words[1])


def short_name(cmd):
    """A command line → 'tests' for a test runner, else a short name (`python3 -m build` → `build`, `make`)."""
    if TEST_RE.search(cmd or ''):
        return 'tests'
    words = (cmd or '').split()
    name = _argv0(cmd)
    if name.startswith('python') and '-m' in words[:-1]:
        return words[words.index('-m') + 1][:40]
    return name[:40] or 'a command'


def _is_shell(cmd):
    return _argv0(cmd) in SHELLS


def _is_agent(cmd):
    return is_agent_or_shell(cmd) and not _is_shell(cmd)


def commands(rows, roots):
    """The rows below `roots` that a reply's tool shell started: under an agent, under a shell the agent started
    (the Bash tool's `zsh -c …`). The agent's other direct children (MCP servers, `npx …`, a browser an MCP opens)
    and everything below them are left out: their CPU says nothing about the reply. No agent above → nothing
    (an unknown tree keeps the alert). Agents and shells themselves are never commands."""
    by_pid = {r['pid']: r for r in rows}
    kids = {}
    for r in rows:
        kids.setdefault(r['ppid'], []).append(r)
    # state of a node: 'out' (no agent above yet), 'agent', 'tool' (inside the agent's tool shell)
    todo = [(pid, 'agent' if pid in by_pid and _is_agent(by_pid[pid]['cmd']) else 'out') for pid in roots]
    out, seen = [], set(roots)
    while todo:
        pid, state = todo.pop()
        for r in kids.get(pid, ()):
            if r['pid'] in seen:
                continue
            seen.add(r['pid'])
            cmd = r['cmd']
            if _is_agent(cmd):
                todo.append((r['pid'], 'agent'))
            elif state == 'out':
                todo.append((r['pid'], 'out'))
            elif state == 'agent':
                if _is_shell(cmd):
                    todo.append((r['pid'], 'tool'))
                # else: an MCP server or other helper of the agent: skipped with its subtree
            else:  # 'tool'
                if not _is_shell(cmd):
                    out.append(r)
                todo.append((r['pid'], 'tool'))
    return out


def tool_shell(rows, pid):
    """The pid of the shell an agent started that `pid` runs under (the Bash tool's `zsh -c …`): the top of the
    command, which outlives the children it restarts. `pid` itself when no agent is above it."""
    by_pid = {r['pid']: r for r in rows}
    top = pid
    for _ in range(len(by_pid)):  # bounded: a ppid loop in a bad table cannot spin
        up = by_pid.get(by_pid[top]['ppid']) if top in by_pid else None
        if up is None:
            return pid
        if _is_agent(up['cmd']):
            return top
        top = up['pid']
    return pid


def below(rows, pids):
    """The rows of `pids` and of everything under them, agents and shells left out: a run known to be the reply's
    (a test slot the lane holds) wherever it sits in the table, even orphaned under launchd."""
    by_pid = {r['pid']: r for r in rows}
    kids = {}
    for r in rows:
        kids.setdefault(r['ppid'], []).append(r)
    out, seen, todo = [], set(), [p for p in pids if p in by_pid]
    while todo:
        pid = todo.pop()
        if pid in seen:
            continue
        seen.add(pid)
        if not is_agent_or_shell(by_pid[pid]['cmd']):
            out.append(by_pid[pid])
        todo.extend(k['pid'] for k in kids.get(pid, ()))
    return out


def busy(rows, roots, prev, extra=()):
    """(the busiest command row below `roots` that gained CPU since `prev` ({pid: cpu}), or None; {pid: cpu} now).
    Only commands() count (a tool shell's children, never an MCP server), plus below(extra): runs known to be the
    reply's that left its tree. A pid not in `prev` counts with all its CPU (it started since). No `prev` (the first
    read) → no row: CPU used before it proves nothing, so the caller reads once more before deciding."""
    now, best, gain = {}, None, MIN_GAIN
    rs = commands(rows, roots)
    if extra:
        have = {r['pid'] for r in rs}
        rs += [r for r in below(rows, extra) if r['pid'] not in have]
    for r in rs:
        now[str(r['pid'])] = r['cpu']
        g = r['cpu'] - (prev or {}).get(str(r['pid']), 0.0)
        if prev is not None and g >= gain:
            best, gain = r, g
    return best, now
