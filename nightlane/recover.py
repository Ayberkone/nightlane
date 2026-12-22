"""`nightlane recover [--dry-run]`: bring lanes back after the terminal app (or the Mac) crashed.

A crash of cmux brings every tab back as a bare shell: lane state, worktrees and tab ids survive, the agents do not.
Per live lane (running / stalled / paused, deadline not passed, in a terminal tab):
    agent  → nothing to do
    shell  → type the relaunch line (cd worktree, the lane's env, `claude --resume <agent_session>` + its permission
             mode; no recorded session → `claude --continue`, said so), wait until the tab is an idle agent prompt
             (bounded), then the normal `resume` (a paused lane stays paused)
    gone   → open a new lane tab (the backend's configured layout) running that line, move the lane's files to the
             new tab id, then the same wait + resume
    None   → cannot tell what runs there: left alone
Every registered manager tab (each project's): shell → `claude --resume <its session>` (else `--continue`). One
line per tab.
`--chats` (by hand only): the owner's other shell tabs with a cmux resume binding — listed, asked once (y/N),
then each gets its own recorded resume command.

SAFETY (section P): the relaunch line is the only thing ever typed into a shell, and only into a tab nightlane
opened (a lane's own tab or a registered manager). Never a fresh session in place of a recorded one.
`--dry-run` prints the plan and types nothing.
"""
import datetime as dt
import hashlib
import json
import os
import shlex
import subprocess
import sys
import time

if not __package__:  # pragma: no cover  run as a plain file
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from nightlane import core as ap  # noqa: E402
from nightlane import supervisor as sup  # noqa: E402
from nightlane.i18n import t  # noqa: E402

LIVE = ('running', 'stalled', 'paused')
TAB_BACKENDS = ('cmux', 'tmux', 'herdr')  # headless / claude-bg lanes have their own runner and watchdog
WAIT_PROMPT = 120  # s for a relaunched agent to reach its idle prompt
POLL = 3
LANE_FILES = ('.json', '.log', '.events.jsonl', '.gate.log')  # what a lane keeps under its tab id


def lane_name(st):
    return os.path.basename(str(st.get('goal') or '')).removeprefix('NIGHTLANE-').removesuffix('.md') or '?'


def live_lanes(at=None):
    """[(tab, state)] of lanes recover cares about: live, deadline not passed, in a terminal tab."""
    now = dt.datetime.fromtimestamp(at if at is not None else time.time())
    out = []
    for s, st in sorted(sup.lanes()):
        if st.get('status') not in LIVE or (st.get('backend') or 'cmux') not in TAB_BACKENDS:
            continue
        try:
            if dt.datetime.fromisoformat(st['deadline']) <= now:
                continue
        except (TypeError, ValueError):
            continue
        out.append((s, st))
    return out


def relaunch_line(st, fresh=False):
    """→ (shell line, resumed) — `resumed` False when no session id was recorded and `--continue` stands in.
    None when the lane's agent is not claude (no known resume form). `fresh`: a new session (no --resume/--continue),
    for a lane coming back from headless, whose session was one `claude -p` cycle's."""
    launch = st.get('launch') if isinstance(st.get('launch'), dict) else {}
    if (launch.get('agent') or 'claude') != 'claude':
        return None, False
    cwd = launch.get('cwd') or st.get('repo') or ''
    env = dict(launch.get('env') or {})
    mode = launch.get('permission_mode') or st.get('permission_mode')
    words = [f'{k}={shlex.quote(str(v))}' for k, v in sorted(env.items()) if k != 'VIRTUAL_ENV']
    if env.get('VIRTUAL_ENV'):  # the same as worktree.dep_export: the venv first on PATH
        v = env['VIRTUAL_ENV']
        words += [f"PATH={shlex.quote(os.path.join(v, 'bin'))}:\"$PATH\"", f'VIRTUAL_ENV={shlex.quote(v)}']
    sid = None if fresh else st.get('agent_session')
    agent = ['claude'] + ([] if fresh else ['--resume', sid] if sid else ['--continue'])
    if mode:
        agent += ['--permission-mode', mode]
    parts = ([f'cd {shlex.quote(cwd)}'] if cwd else []) + ([f"export {' '.join(words)}"] if words else [])
    parts.append(' '.join(shlex.quote(w) for w in agent))
    return ' && '.join(parts), bool(sid)


def manager_line(q, tab=None):
    """→ (shell line, resumed) for manager tab `tab` (default: the older single registration's): its own session
    (`managers[repo]['session']`, else the top-level `manager_session` when it is the `manager_surface` tab).
    With more than one manager the line first goes to the manager's repo (its session lives there)."""
    q = q or {}
    tab = tab or q.get('manager_surface')
    repo, m = sup.manager_of_tab(q, tab)
    sid = (m or {}).get('session') or (q.get('manager_session') if tab == q.get('manager_surface') else None)
    line = ('claude --resume ' + shlex.quote(sid)) if sid else 'claude --continue'
    if repo and len(sup.manager_tabs(q)) > 1:
        line = f'cd {shlex.quote(repo)} && {line}'
    return line, bool(sid)


def manager_name(q, tab):
    """`manager` (one manager), else `manager (<project>)`."""
    repo, _ = sup.manager_of_tab(q, tab)
    return f'manager ({os.path.basename(repo)})' if repo and len(sup.manager_tabs(q)) > 1 else 'manager'


def state_of(b, tab):
    try:
        return b.agent_state(tab)
    except Exception:
        return None


def plan(at=None):
    """→ [step]: one dict per lane tab (+ the manager) — what recover would do. Reads only."""
    steps = []
    for s, st in live_lanes(at):
        b = sup.bk(s)
        state = state_of(b, s)
        step = {'tab': s, 'name': lane_name(st), 'kind': 'lane', 'state': state, 'status': st['status'],
                'cycle': st.get('cycle'), 'st': st, 'b': b, 'action': 'none'}
        if state in ('shell', 'gone'):
            line, resumed = relaunch_line(st)
            if line is None:
                step['action'] = 'unsupported'
            else:
                step.update(action='relaunch' if state == 'shell' else 'open', line=line, resumed=resumed)
        elif state is None:
            step['action'] = 'unknown'
        steps.append(step)
    q = sup.jload(sup.QUEUE, {}) or {}
    for mgr in sup.manager_tabs(q):  # every project's manager tab, each with its own session
        if mgr in {s['tab'] for s in steps}:
            continue
        b = sup.bk(mgr)
        state = state_of(b, mgr)
        step = {'tab': mgr, 'name': manager_name(q, mgr), 'kind': 'manager', 'state': state, 'b': b, 'action': 'none'}
        if state == 'shell':
            line, resumed = manager_line(q, mgr)
            step.update(action='relaunch', line=line, resumed=resumed)
        elif state == 'gone':
            step['action'] = 'gone'
            step['line'], step['resumed'] = manager_line(q, mgr)
        elif state is None:
            step['action'] = 'unknown'
        steps.append(step)
    return steps


def wait_prompt(b, tab, ws=None, wait=WAIT_PROMPT, clock=time.time, sleep=time.sleep):
    """Until the tab runs an agent sitting at an idle prompt → True; False after `wait` seconds."""
    end = clock() + wait
    while True:
        if state_of(b, tab) == 'agent':
            try:
                if b.readiness(tab, ws) == 'idle':
                    return True
            except Exception:
                pass
        if clock() >= end:
            return False
        sleep(POLL)


def move_lane(old, new):
    """A lane reopened in a new tab: its files and queue entries follow it to the new tab id."""
    for ext in LANE_FILES:
        src = os.path.join(ap.STATE_DIR, old + ext)
        if os.path.exists(src):
            os.replace(src, os.path.join(ap.STATE_DIR, new + ext))
    with sup.queue_locked() as q:
        for key in ('chains', 'tabs'):
            d = q.get(key)
            if isinstance(d, dict) and old in d:
                d[new] = d.pop(old)


def resume_lane(tab, crash_at=None):
    """The normal `nightlane resume` for lane `tab` (the same command the supervisor runs) → its output.
    `crash_at` (epoch) → a cycle the crash cut mid-way gets the crash note in its resume prompt."""
    env = dict(os.environ, NIGHTLANE_LANE=tab, CMUX_SURFACE_ID=tab)
    if crash_at:
        env[ap.CRASH_ENV] = str(int(crash_at))
    r = subprocess.run([sys.executable, sup.NIGHTLANE, 'resume'], env=env, capture_output=True, text=True)
    return (r.stdout or r.stderr or '').strip()


def _of(step):
    """' (<project>)' after "manager" in a line, when there is more than one manager (manager_name)."""
    n = step['name']
    return n[len('manager'):] if n.startswith('manager (') else ''


def describe(step):
    """The dry-run line for a step."""
    n, a = step['name'], step['action']
    if a == 'none':
        return t('recover.ok', name=n)
    if a == 'unknown':
        return t('recover.unknown', name=n, tab=step['tab'])
    if a == 'unsupported':
        return t('recover.unsupported', name=n, agent=(step['st'].get('launch') or {}).get('agent'))
    if a == 'gone' and step['kind'] == 'manager':
        return t('recover.manager_gone', line=step['line'], of=_of(step))
    key = 'recover.would_open' if a == 'open' else 'recover.would_type'
    return t(key, name=n, line=step['line']) + ('' if step['resumed'] else ' ' + t('recover.no_session'))


def run_step(step, wait=WAIT_PROMPT, clock=time.time, sleep=time.sleep, resume=resume_lane):
    """Do one step → its one line."""
    a, b, n = step['action'], step['b'], step['name']
    if a not in ('relaunch', 'open'):
        return describe(step)
    tab = step['tab']
    cont = '' if step['resumed'] else ' ' + t('recover.no_session')
    if a == 'open':
        st = step['st']
        cwd = (st.get('launch') or {}).get('cwd') or st.get('repo')
        new = b.new_tab(cwd=cwd, command=step['line'], name=n)
        if not new:
            return t('recover.open_failed', name=n)
        move_lane(tab, new)
        ap.log(f'RECOVER: tab {tab} was gone — reopened as {new}', new)
        tab = new
    else:
        if state_of(b, tab) != 'shell':  # it changed since the plan (relaunched by hand?): typing would hit an agent
            return t('recover.changed', name=n, tab=tab)
        if not b.send_text(tab, step['line'], submit=True):
            return t('recover.type_failed', name=n, tab=tab)
        if step['kind'] == 'lane':
            ap.log(f'RECOVER: only a shell was left — typed: {step["line"]}', tab)
    if step['kind'] == 'manager':
        step['ok'] = True
        return t('recover.manager_back', of=_of(step)) + cont
    ws = step['st'].get('workspace')
    if not wait_prompt(b, tab, ws, wait=wait, clock=clock, sleep=sleep):
        return t('recover.no_prompt', name=n, s=wait) + cont
    step['ok'] = True  # the agent is back (counts these)
    if step['status'] == 'paused':
        return t('recover.paused', name=n) + cont
    # The crash time — the supervisor knows when the terminal went down; by hand, the lane's last sign of life
    resume(tab, step.get('crash_at') or step['st'].get('heartbeat'))
    return t('recover.resumed', name=n, cycle=step['cycle']) + cont


def app_pid(run=subprocess.run):
    """Pid of the running cmux app (`…/cmux.app/Contents/MacOS/cmux`), or None. Read-only `ps`. The app launchd
    started (parent pid 1) wins over any other process running the same binary: 21 Dec, the app ran as pid 60909 since
    14 Dec, yet short-lived processes of that binary with lower pids (3646, 23011) were read as the app, so the
    supervisor logged "the cmux app restarted" 97 times and ran `nightlane recover` after each."""
    try:
        r = run(['ps', '-axo', 'pid=,ppid=,comm='], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    hits = []
    for row in (getattr(r, 'stdout', '') or '').splitlines():
        parts = row.strip().split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[2].strip().endswith('.app/Contents/MacOS/cmux'):
            hits.append((parts[1] != '1', int(parts[0])))
    return min(hits)[1] if hits else None


def boot_time(run=subprocess.run, proc='/proc/stat'):
    """When this computer last booted (epoch s), or None. macOS/BSD `sysctl -n kern.boottime`
    (`{ sec = 1795824069, usec = 980804 } …`), Linux /proc/stat `btime`. Read-only."""
    try:
        with open(proc) as f:
            for row in f:
                if row.startswith('btime '):
                    return float(row.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    try:
        r = run(['sysctl', '-n', 'kern.boottime'], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    out = getattr(r, 'stdout', '') or ''
    if 'sec =' not in out:
        return None
    try:
        return float(out.split('sec =', 1)[1].split(',', 1)[0].strip())
    except ValueError:
        return None


def last_beat(st):
    """Epoch s of the lane's last hook heartbeat (else its start), or None."""
    for key in ('heartbeat', 'started'):
        v = st.get(key)
        if isinstance(v, (int, float)):
            return float(v)
        if isinstance(v, str):
            try:
                return dt.datetime.fromisoformat(v).timestamp()
            except ValueError:
                continue
    return None


def before_boot(boot, at=None):
    """[(tab, state)] of live tab lanes whose last heartbeat predates the boot (their agents died with it)."""
    return [(s, st) for s, st in live_lanes(at) if (last_beat(st) or boot) < boot]


def tree(b):
    """Every terminal surface (dicts with a tty) in the backend's tree, or None when it cannot be read
    (or the backend has no tree: only cmux has one)."""
    if getattr(b, 'name', None) != 'cmux' or not hasattr(b, 'run'):
        return None
    from nightlane.backends import cmux as cmux_backend
    try:
        r = b.run('tree', '--all', '--json', '--id-format', 'both')
        if r.returncode:
            return None
        found = cmux_backend._surfaces(json.loads(r.stdout), [])
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return [x for x in found if isinstance(x.get('tty'), str) and x.get('tty')] or None


def tree_print(b, surfaces=None):
    """A short fingerprint of the tabs and their ttys — the tabs have settled when it stops changing."""
    found = tree(b) if surfaces is None else surfaces
    if not found:
        return None
    rows = sorted(f"{x.get('id')}|{x.get('tty')}" for x in found)
    return hashlib.sha1('\n'.join(rows).encode()).hexdigest()[:16]


def other_shells(b, skip, surfaces=None):
    """How many tabs that are not nightlane's (not in `skip`) have only a shell left — the owner's other
    chats. Counted only; `nightlane recover --chats` is the one that may touch them."""
    found = tree(b) if surfaces is None else surfaces
    n = 0
    for x in found or []:
        if x.get('id') in skip or x.get('ref') in skip:
            continue
        if state_of(b, x.get('id') or x.get('ref')) == 'shell':
            n += 1
    return n


def resume_command(b, tab):
    """The restart command cmux recorded for a tab (`cmux surface resume get --json` → resume_binding.command),
    or None (no binding, cleared, unreadable). Read-only."""
    if not hasattr(b, 'run'):
        return None
    try:
        r = b.run('surface', 'resume', 'get', '--json', '--surface', tab)
        if r.returncode:
            return None
        d = json.loads(r.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    bind = d.get('resume_binding') if isinstance(d, dict) and not d.get('cleared') else None
    cmd = bind.get('command') if isinstance(bind, dict) else None
    return cmd.strip() if isinstance(cmd, str) and cmd.strip() else None


def nightlane_tabs():
    """Every tab nightlane owns: each lane's tab (any status) and every registered manager."""
    tabs = {s for s, _ in sup.lanes()}
    return tabs | set(sup.manager_tabs(sup.jload(sup.QUEUE, {}) or {}))


def chats(b, surfaces=None):
    """The owner's other tabs that came back as a bare shell and have a cmux resume binding →
    [{'tab', 'title', 'command'}]. Lane tabs and the manager are `recover`'s, never listed here. Reads only."""
    found = tree(b) if surfaces is None else surfaces
    skip = nightlane_tabs()
    out = []
    for x in found or []:
        tab = x.get('id') or x.get('ref')
        if not tab or x.get('id') in skip or x.get('ref') in skip or state_of(b, tab) != 'shell':
            continue
        cmd = resume_command(b, tab)
        if cmd:
            out.append({'tab': tab, 'title': (x.get('title') or '').strip() or tab, 'command': cmd})
    return out


def ask_yes(question, out):
    """y/N on the terminal; no terminal (or EOF) → None (list only)."""
    if not sys.stdin.isatty():
        return None
    print(question, end=' ', file=out, flush=True)
    try:
        return input().strip().lower() in ('y', 'yes', 'e', 'evet')
    except EOFError:
        return None


def recover_chats(dry=False, out=None, ask=ask_yes, surfaces=None):
    """`nightlane recover --chats`: list the shell chats, ask once, on y type each tab's own recorded resume
    command. Only ever run by hand — the supervisor never calls this. → exit code."""
    out = out or sys.stdout
    b = sup.bk(None)
    found = chats(b, surfaces)
    if not found:
        print(t('recover.chats_none'), file=out)
        return 0
    print(t('recover.chats_list', n=len(found)), file=out)
    for c in found:
        print(f"  {c['title']}  ({c['tab']})", file=out)
    if dry:
        print(t('recover.dry'), file=out)
        return 0
    yes = ask(t('recover.chats_ask', n=len(found)), out)
    if yes is None:
        print(t('recover.chats_no_tty'), file=out)
        return 0
    if not yes:
        print(t('recover.chats_skipped'), file=out)
        return 0
    rc = 0
    for c in found:
        if state_of(b, c['tab']) != 'shell':  # it changed since the list: not a shell any more → hands off
            line = t('recover.chats_changed', title=c['title'])
        elif b.send_text(c['tab'], c['command'], submit=True):
            line = t('recover.chats_typed', title=c['title'])
        else:
            line, rc = t('recover.type_failed', name=c['title'], tab=c['tab']), 1
        sup.slog(f'RECOVER chats {line}')
        print(line, file=out)
    return rc


def recover(dry=False, at=None, out=None, wait=WAIT_PROMPT, clock=time.time, sleep=time.sleep, resume=resume_lane):
    """Every lane tab (+ the manager) → one printed line each. → exit code: 0, or 1 when a step failed."""
    out = out or sys.stdout
    steps = plan(at)
    if not steps:
        print(t('recover.nothing'), file=out)
        return 0
    rc = 0
    for step in steps:
        try:
            line = describe(step) if dry else run_step(step, wait=wait, clock=clock, sleep=sleep, resume=resume)
        except Exception as e:  # one broken tab never stops the others
            line, rc = f"{step['name']}: {e}", 1
        if not dry and step['action'] in ('relaunch', 'open') and not step.get('ok'):
            rc = 1  # not back (could not type / open, no prompt in time, changed under us)
        if not dry:
            sup.slog(f'RECOVER {line}')
        print(line, file=out)
    if dry:
        print(t('recover.dry'), file=out)
    return rc


def cli(argv, out=None):
    out = out or sys.stdout
    if any(a in ('-h', '--help') for a in argv):
        print('usage: nightlane recover [--dry-run] [--chats]\n  after a terminal crash: restart the agent in every live '
              'lane tab (and the manager tab), then resume the lane\n  --chats  your other tabs that came back as a '
              'shell: list them, ask once, restart each with the command cmux recorded for it', file=out)
        return 0
    bad = [a for a in argv if a not in ('--dry-run', '--chats')]
    if bad:
        print(f'nightlane recover: unknown argument {bad[0]!r} (usage: nightlane recover [--dry-run] [--chats])',
              file=sys.stderr)
        return 2
    if '--chats' in argv:
        return recover_chats(dry='--dry-run' in argv, out=out)
    return recover(dry='--dry-run' in argv, out=out)


if __name__ == '__main__':  # pragma: no cover
    sys.exit(cli(sys.argv[1:]))
