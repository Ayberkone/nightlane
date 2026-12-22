"""`nightlane doctor`: check everything an unattended lane depends on, each with a fix hint.

Read-only: it never writes settings, state or the queue, never starts the supervisor and never sends a notification.
Each check is one line, `ok` / `warn` / `fail`, plus a fix hint when it is not ok. Exit code 1 when any check
fails, so `nightlane doctor && nightlane run …` is a safe one-liner. `--json` prints the same as a list.

Checks: python, the CLI on PATH, git (and whether the project is a repo), the agent CLI (`claude`, or
`NIGHTLANE_AGENT_CMD`) and the other agent CLIs found, whether claude is logged in (the same check the one-command
start stops on), the backend `nightlane run` would pick, the config file, the
state dir, the hooks wired in Claude Code's settings (reusing `init.wired`) including hook commands whose program is
gone, whether Claude Code trusts the folder, the notifier, the supervisor (running, heartbeat age, lanes that
need it), a manager tab when lanes are live, queued chains that can never start, headless lanes whose `runner_pid` is dead, live lanes whose goal file git doesn't track, and
`recovery:` ready or what a crash/reboot recovery would miss. Before any lane
exists, the lane-only checks (supervisor … worktrees) collapse into one `no lanes yet` line.
"""
import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time

from nightlane.cli import DOCS_URL

OK, WARN, FAIL = 'ok', 'warn', 'fail'
MARK = {OK: '✓', WARN: '!', FAIL: '✗'}
OTHER_AGENTS = ('codex', 'gemini', 'aider', 'opencode')
ADAPTED = ('codex', 'gemini')  # headless `--agent` adapters (nightlane/agents.py)


def check(name, status, detail, fix=None):
    return {'name': name, 'status': status, 'detail': detail, 'fix': fix}


def c_python(version=None):
    v = tuple(version or sys.version_info[:3])
    s = '.'.join(str(x) for x in v)
    if v < (3, 9):
        return check('python', FAIL, f'{s} at {sys.executable}', 'nightlane needs Python 3.9 or newer')
    return check('python', OK, f'{s} ({sys.executable})')


def c_git(cwd, which=shutil.which):
    if not which('git'):
        return check('git', FAIL, 'git is not on PATH', 'install git: progress only counts when git can prove it')
    try:
        r = subprocess.run(['git', '-C', cwd, 'rev-parse', '--show-toplevel'], capture_output=True, text=True,
                           timeout=10)
    except (OSError, subprocess.SubprocessError) as e:
        return check('git', WARN, f'git failed: {e}')
    if r.returncode != 0:
        return check('git', WARN, f'{cwd} is not a git repository',
                     f'run doctor from the repo the lane works in, or `git init` it (ticks are verified by git)')
    return check('git', OK, f'repo {r.stdout.strip()}')


def agent_words():
    from nightlane import config
    try:
        return shlex.split(config.get('NIGHTLANE_AGENT_CMD') or 'claude') or ['claude']
    except ValueError:
        return [config.get('NIGHTLANE_AGENT_CMD') or 'claude']


def c_cli(which=shutil.which, home=None):
    """After `pipx install`, `nightlane` isn't found when ~/.local/bin is not on PATH."""
    exe = which('nightlane')
    if exe:
        return check('cli', OK, f'nightlane → {exe}')
    pipx_bin = os.path.join(home or os.path.expanduser('~'), '.local', 'bin', 'nightlane')
    if os.path.exists(pipx_bin):
        return check('cli', WARN, f'nightlane is installed ({pipx_bin}) but that folder is not on PATH',
                     'run `pipx ensurepath`, then open a new terminal')
    if 'pipx' in sys.prefix:
        return check('cli', WARN, 'nightlane is not on PATH', 'run `pipx ensurepath`, then open a new terminal')
    return check('cli', OK, f'not on PATH; running from {os.path.dirname(os.path.dirname(os.path.abspath(__file__)))}'
                 ' (hooks call it by its full path)')


def c_agent(which=shutil.which):
    words = agent_words()
    exe = words[0]
    path = which(exe) or (exe if os.path.isabs(exe) and os.access(exe, os.X_OK) else None)
    others = [a for a in OTHER_AGENTS if which(a)]
    ready = [a for a in others if a in ADAPTED]
    planned = [a for a in others if a not in ADAPTED]
    extra = (f'; --agent ready: {", ".join(ready)} (headless)' if ready else '') + \
        (f'; also found: {", ".join(planned)} (no adapter yet)' if planned else '')
    if not path:
        hint = ('install Claude Code (https://docs.claude.com/en/docs/claude-code) or point NIGHTLANE_AGENT_CMD at '
                'your agent' if exe == 'claude' else f'NIGHTLANE_AGENT_CMD names {exe!r}, which is not on PATH')
        return check('agent', FAIL, f'{exe} not found{extra}', hint)
    return check('agent', OK, f'{" ".join(words)} → {path}{extra}')


def c_login(env=None, which=shutil.which):
    """The same login check the one-command start stops on (`preflight.logged_in`), so doctor never
    approves a claude that would stop at its login screen. Nothing to say when the agent is not claude or not
    installed (the agent line already says so)."""
    from nightlane import preflight
    exe = agent_words()[0]
    if os.path.basename(exe) != 'claude' or not (which(exe) or (os.path.isabs(exe) and os.access(exe, os.X_OK))):
        return []
    if preflight.logged_in(env):
        return check('login', OK, 'claude is logged in')
    return check('login', FAIL, 'claude is installed but not logged in — run: claude',
                 'type /login in it (or set ANTHROPIC_API_KEY)')


LANE_ONLY = ('supervisor', 'manager', 'headless', 'safety', 'goals', 'worktrees', 'recovery', 'queue')


def c_backend(env=None, which=shutil.which, ping=None):
    from nightlane import run
    env = os.environ if env is None else env
    try:
        name = run.pick_backend(env=env, which=which)
    except Exception as e:
        return check('backend', WARN, f'could not pick a backend: {e}')
    here = run.inside(env)
    where = f'inside {here}' if here else 'outside any agent terminal'
    if name == 'headless':
        return check('backend', OK, f'headless ({where}): `nightlane run` starts a detached runner '
                                    '(`--backend tmux` opens a tmux session instead)', None)
    if name == 'claude-bg':
        if c_claude_bg(which):
            return check('backend', OK, f'claude-bg ({where}, experimental): each cycle is a `claude --bg` session')
        return check('backend', FAIL, f'claude-bg selected ({where}) but this Claude Code has no background '
                                      'sessions', 'update Claude Code, or use --backend headless')
    if not which(name):
        return check('backend', FAIL, f'{name} selected ({where}) but `{name}` is not on PATH',
                     f'install {name}, or set NIGHTLANE_BACKEND / pass `--backend headless`')
    if name == 'herdr':
        from nightlane.backends.herdr import socket_from_env
        sock = socket_from_env()
        if sock and not os.path.exists(sock):
            return check('backend', WARN, f'herdr ({where}) but its socket {sock} does not exist',
                         'start herdr first, or set HERDR_SOCKET_PATH')
    # The program is there, but does it answer? (a dead cmux was once taken for "a draft or dialog").
    # tmux outside tmux needs no server yet: `nightlane run --backend tmux` starts one.
    if name in ('cmux', 'herdr') or here == 'tmux':
        why = (ping or _ping)(name)
        if why:
            return check('backend', FAIL, f'{name} is not answering ({why})',
                         f'restart {name}, or use --backend headless')
    return check('backend', OK, f'{name} ({where})')


def c_claude_bg(which=shutil.which, available=None):
    """Shown only when this Claude Code has background sessions (`claude agents` answers)."""
    from nightlane.backends import claude_bg
    if not which(claude_bg.exe()) or not (available or claude_bg.available)():
        return []
    return check('claude-bg', OK, 'Claude Code background sessions found: `--backend claude-bg` (experimental) runs '
                                  'each cycle as `claude --bg`; watch one with `claude attach <id>`')


def _ping(name):
    from nightlane import backends
    return backends.get(name).ping()


def c_config():
    from nightlane import config
    path = config.config_path()
    if not os.path.exists(path) or path == os.devnull:
        return check('config', OK, f'no config file ({path}); env vars and defaults apply')
    try:
        with open(path, encoding='utf-8') as f:
            config._loads(f.read())
    except Exception as e:
        return check('config', FAIL, f'{path} does not parse: {e}',
                     f'fix the file (example: {DOCS_URL}examples/config.toml); until then it is ignored')
    return check('config', OK, path)


def c_state():
    from nightlane import core
    d = core.STATE_DIR
    probe = d
    while probe and not os.path.exists(probe):
        probe = os.path.dirname(probe)
    if os.path.isdir(d) and os.access(d, os.W_OK):
        return check('state', OK, d)
    if not os.path.isdir(d) and probe and os.access(probe, os.W_OK):
        return check('state', OK, f'{d} (created on the first lane)')
    return check('state', FAIL, f'{d} is not writable', 'set NIGHTLANE_STATE_DIR to a writable directory')


def settings_files(cwd):
    home = os.path.expanduser('~')
    return [('project', os.path.join(cwd, '.claude', 'settings.json')),
            ('local', os.path.join(cwd, '.claude', 'settings.local.json')),
            ('user', os.path.join(home, '.claude', 'settings.json'))]


def _program(command):
    """The program a hook command runs (skipping `VAR=value` prefixes), or None when it cannot be told."""
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    for w in words:
        if '=' in w and not w.startswith(('/', '.')) and w.split('=', 1)[0].isidentifier():
            continue
        return w
    return None


def _missing_fix(cwd, have):
    """What adds the missing hooks, by the scope that holds the others: a project-wired repo gets them by itself
    (init.top_up at the next prompt, lane start or `nightlane run`), or now with `init` for that file; hooks wired
    only in ~/.claude/settings.json (`init --global`) are never topped up, so `init --global` it is."""
    from nightlane import init
    scopes = {w for where in have.values() for w in where}
    q = shlex.quote(cwd)
    if 'local' in scopes or 'project' in scopes:
        local = 'local' in scopes
        now = f'nightlane init {q}' if local else f'nightlane init --shared {q}'
        path = os.path.join(cwd, init.LOCAL if local else init.SHARED)
        if init._in_git(path) == 'tracked':  # the top-up leaves a tracked file in your checkout alone
            return f'run `{now}`: it adds only the missing ones ({os.path.basename(path)} is in git, so the ' \
                   f'automatic top-up leaves it alone)'
        return (f'nightlane adds them by itself at the next prompt, lane start or `nightlane run` in this repo; '
                f'to add them now, run `{now}`: it adds only the missing ones')
    return 'run `nightlane init --global`: it adds only the missing ones (your user settings are never topped up)'


def c_hooks(cwd, which=shutil.which):
    from nightlane import init, plugin
    have = {sub: [] for _ev, _m, sub, _t in init.HOOKS}
    bad, stale, found = [], [], []
    for scope, path in settings_files(cwd):
        try:
            with open(path) as f:
                s = json.load(f)
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as e:
            bad.append(f'{path}: {e}')
            continue
        if not isinstance(s, dict):
            bad.append(f'{path}: not a JSON object')
            continue
        found.append(scope)
        if plugin.plugin_enabled(s):  # the Claude Code plugin wires every hook itself (plugins/nightlane)
            for where in have.values():
                where.append(f'plugin via {scope}')
        for sub, yes in init.wired(s).items():
            if yes:
                have[sub].append(scope)
        hooks = s.get('hooks') if isinstance(s.get('hooks'), dict) else {}
        for groups in hooks.values():
            for cmd in init._commands(groups):
                if 'nightlane' not in cmd:
                    continue
                prog = _program(cmd)
                if prog and os.path.isabs(prog) and not os.path.exists(prog) and prog not in stale:
                    stale.append(prog)
                elif prog == 'nightlane' and not which(prog) and prog not in stale:
                    stale.append(prog)
    out = []
    if bad:
        out.append(check('hooks', FAIL, 'unreadable settings: ' + '; '.join(bad),
                         'Claude Code needs strict JSON here; fix the file, then run `nightlane init`'))
    missing = [sub for sub, where in have.items() if not where]
    if not missing:
        scopes = sorted({w for where in have.values() for w in where})
        out.append(check('hooks', OK, f'all {len(have)} nightlane hooks wired ({", ".join(scopes)} settings)'))
    elif len(missing) == len(have):
        out.append(check('hooks', FAIL, 'no nightlane hooks wired' + (f' (looked in {", ".join(found)} settings)'
                                                                       if found else ''),
                         f'run `nightlane init {shlex.quote(cwd)}` (or `nightlane init --global`), then restart the '
                         'agent session'))
    else:
        status = FAIL if 'hook-stop' in missing else WARN
        out.append(check('hooks', status, f'missing: {", ".join(missing)}', _missing_fix(cwd, have)))
    if stale:
        fix = ('`nightlane` is not on PATH: run `pipx ensurepath` and open a new terminal, or rerun `nightlane init` '
               'so the hooks call it by its full path' if stale == ['nightlane'] else
               'remove the stale nightlane entries from settings.json, then run `nightlane init` again')
        out.append(check('hooks', FAIL, f'hook program not found: {", ".join(stale)} (moved or uninstalled?)', fix))
    return out


def _c_telegram(env):
    try:
        with open(env) as f:
            text = f.read()
    except OSError as e:
        return check('notifier', FAIL, f'{env} is unreadable: {e}')
    keys = [k for k in ('TG_BOT_TOKEN', 'TG_CHAT_ID') if f'{k}=' not in text]
    if keys:
        return check('notifier', FAIL, f'{env} has no {" / ".join(keys)}', f'add {"=… and ".join(keys)}=… to it')
    if not shutil.which('curl') or not shutil.which('zsh'):
        return check('notifier', FAIL, 'Telegram is configured but curl or zsh is missing',
                     'install curl and zsh (the notifier runs `zsh -c … curl`)')
    return check('notifier', OK, f'Telegram ({env})')


def c_notifier():
    """One line per configured channel, or one WARN when none is. Never prints a token or a full topic."""
    from nightlane import notify
    if os.environ.get('NIGHTLANE_NO_NOTIFY'):
        return [check('notifier', WARN, 'NIGHTLANE_NO_NOTIFY is set: no notifications',
                      'unset NIGHTLANE_NO_NOTIFY to get the morning report on your phone')]
    chs = notify.channels()
    if not chs:
        return [check('notifier', WARN, 'no notifier configured: no phone or desktop notifications',
                      'add a [notify] section to ~/.nightlane/config.toml (ntfy = "<long random topic>", '
                      'webhook = "<Slack/Discord URL>", desktop = true) or a Telegram env file at '
                      f'{notify.telegram_env()}; test it with `nightlane notify`. Everything else works without it')]
    out = []
    for ch in chs:
        if ch['kind'] == 'telegram':
            out.append(_c_telegram(ch['target']))
        elif ch['kind'] == 'desktop':
            tool = notify.desktop_argv('x')[0]
            out.append(check('notifier', OK, f'desktop ({tool})') if shutil.which(tool) else
                       check('notifier', WARN, f'desktop notifications are on but {tool} is missing',
                             'install libnotify (notify-send)' if tool == 'notify-send' else f'{tool} must be on PATH'))
        else:
            out.append(check('notifier', OK, f"{ch['kind']} ({notify.redact(ch['kind'], ch['target'])})"))
    return out


def _pid_running():
    """The supervisor's pid when one holds the lock, None when none does. Never creates the pid file."""
    from nightlane import supervisor
    if not os.path.exists(supervisor.PID):
        return None
    return supervisor.running_pid()


def c_supervisor(now=None):
    from nightlane import supervisor
    now = now or time.time()
    pid = _pid_running()
    try:
        needed = supervisor.live(now)
    except Exception:
        needed = False
    hb = supervisor.jload(supervisor.HEARTBEAT, {})
    age = now - hb['ts'] if isinstance(hb, dict) and isinstance(hb.get('ts'), (int, float)) else None
    if not pid:
        if needed:
            return check('supervisor', FAIL, 'lanes need watching but no supervisor is running',
                         'run `nightlane supervisor ensure` (the UserPromptSubmit hook normally starts it), or '
                         + ('`nightlane supervisor install-shell` so every new cmux tab starts one'
                            if supervisor.under_cmux() else
                            '`nightlane supervisor install-launchd` (macOS) / `install-systemd` (Linux) to keep one '
                            'always running'))
        return check('supervisor', OK, 'not running (nothing to watch; the hooks start it when a lane needs it)')
    stale = 3 * supervisor.INTERVAL + 60
    if age is None or age > stale:
        when = 'never' if age is None else f'{int(age // 60)} min ago'
        return check('supervisor', WARN, f'pid {pid} holds the lock but its last heartbeat was {when}',
                     f'look at {supervisor.LOG}; if it is hung: kill {pid} && nightlane supervisor ensure')
    old = supervisor.old_code()
    if old:
        return check('supervisor', WARN, old, 'run `nightlane supervisor ensure` (it stops the old one and starts the new code)')
    bad = supervisor.failing() + supervisor.draft_lines() + supervisor.reach_lines()
    if bad:
        refused = any(isinstance(r, dict) and r.get('state') == 'refused' for r in (hb.get('backends') or {}).values())
        cause = service_cause() if refused else None  # name what started it outside cmux
        if cause:
            return check('supervisor', WARN, '; '.join(bad + [cause[0]]),
                         f'{cause[1]}; the details are in {supervisor.LOG}')
        return check('supervisor', WARN, '; '.join(bad), f'the details are in {supervisor.LOG}')
    return check('supervisor', OK, f'running (pid {pid}, heartbeat {int(age)} s ago)')


def c_manager():
    """A live lane with no manager tab reports only to the owner. A warning, never a failure."""
    from nightlane import supervisor
    from nightlane.i18n import t
    if supervisor.manager_missing():
        return check('manager', WARN, *supervisor.missing_text())  # names the project with several managers
    lost = supervisor.unrouted_lines()  # a live lane of a repo with no manager reaches nobody
    if lost:
        return check('manager', WARN, '; '.join(lost), t('sup.unrouted_fix'))
    q = supervisor.jload(supervisor.QUEUE, {})
    bare = [(r, m['surface']) for r, m in sorted(supervisor.managers(q).items())
            if not supervisor.manager_plan(r, m, q)]  # its wakes can name no plan file of its own repo
    if bare:
        return check('manager', WARN, '; '.join(f'manager tab {s} (repo {r}) has no plan file' for r, s in bare),
                     ' ; '.join(supervisor.no_plan_hint(s) for _r, s in bare))
    regs = supervisor.managers(q)
    if len(regs) > 1:  # each project's manager: the one of the repo doctor runs in first, then the others
        from nightlane.backends import cmux_group
        here = supervisor.repo_of(os.getcwd(), folder=True)
        tabs = [f"{m['surface']} ({cmux_group.project_name(r)})"
                for r, m in sorted(regs.items(), key=lambda rm: (rm[0] != here, rm[0]))]
        if here in regs:
            return check('manager', OK, f"manager tab {tabs[0]}: this project's finished lanes report there; "
                         "other projects' manager tabs: " + ', '.join(tabs[1:]))
        return check('manager', OK, "manager tabs, one per project (each project's finished lanes report to its "
                     'own): ' + ', '.join(tabs))
    mgr = q.get('manager_surface') or next((m['surface'] for m in regs.values()), None)
    return check('manager', OK, f'manager tab {mgr}: finished lanes report there' if mgr
                 else 'no manager tab (no live lanes need one)')


def c_headless():
    from nightlane import core, headless, supervisor
    dead, hung = [], []
    n = 0
    for lane, st in supervisor.lanes():
        if not lane.startswith(headless.PREFIX) or st.get('status') not in core.LIVE:
            continue
        n += 1
        state = headless.runner_state(st, lane)
        if state == 'dead':
            dead.append((lane, st))
        elif state == 'hung':
            hung.append(lane)
    if dead:
        lines = [f"{lane} ({st.get('status')}, cycle {st.get('cycle')}, pid {st.get('runner_pid')})" for lane, st in dead]
        fixes = [f"nightlane run {shlex.quote(st.get('goal') or '<goal.md>')} --backend headless" for _l, st in dead]
        return check('headless', FAIL, 'runner dead for: ' + '; '.join(lines),
                     'rerun to continue at the same cycle: ' + ' ; '.join(fixes)
                     + f' — or give up on it: NIGHTLANE_LANE={dead[0][0]} nightlane stop')
    if hung:
        return check('headless', WARN, 'runner alive but silent (stale heartbeat) for: ' + ', '.join(hung),
                     f'look at <state>/{hung[0]}.runner.log; if it is stuck: NIGHTLANE_LANE={hung[0]} nightlane stop, '
                     'then rerun the goal')
    return check('headless', OK, f'{n} live headless lane(s), runners alive' if n else 'no live headless lanes')


def login_service(platform=None, env=None):
    """The file that starts the supervisor at login (launchd plist / systemd user unit), or None when this
    platform has neither. Exists or not is the check; doctor never loads it."""
    from nightlane import supervisor
    platform = platform or sys.platform
    env = os.environ if env is None else env
    if platform == 'darwin':
        d = env.get('NIGHTLANE_LAUNCHD_DIR') or os.path.expanduser('~/Library/LaunchAgents')
        return os.path.join(d, f'{supervisor.LAUNCHD_LABEL}.plist'), 'install-launchd'
    if platform.startswith('linux'):
        base = env.get('XDG_CONFIG_HOME') or os.path.expanduser('~/.config')
        d = env.get('NIGHTLANE_SYSTEMD_DIR') or os.path.join(base, 'systemd', 'user')
        return os.path.join(d, supervisor.SYSTEMD_UNIT), 'install-systemd'
    return None


def service_cause(platform=None, env=None):
    """(detail, fix) naming the launchd job's plist as what starts a supervisor outside cmux (which cmux
    refuses), with the line that takes it out; None when there is no such plist (or not on macOS)."""
    from nightlane import supervisor
    platform = platform or sys.platform
    svc = login_service(platform, env)
    if platform != 'darwin' or not svc or not os.path.exists(svc[0]):
        return None
    return (f'the launchd job {supervisor.LAUNCHD_LABEL} ({svc[0]}) starts it outside cmux',
            f'take it out: `{supervisor.launchd_undo(svc[0])}`')


def c_recovery(platform=None, env=None, now=None):
    """Can nightlane bring the lanes back by itself after a terminal crash or a reboot? `ready`, or what is
    missing: a supervisor that starts at login, lanes without a recorded agent session id, auto recovery off."""
    from nightlane import recover, supervisor
    miss, fixes = [], []
    svc = login_service(platform, env)
    cause = service_cause(platform, env)
    if supervisor.under_cmux(env):  # cmux refuses a launchd supervisor; a tab's shell starts it instead
        if not supervisor.shell_installed(env):
            miss.append('no supervisor starts when a cmux tab opens, so after a reboot nothing recovers until a '
                        'lane hook runs')
            fixes.append('`nightlane supervisor install-shell`')
        if cause:
            miss.append(cause[0] + ', and cmux refuses it')
            fixes.append(cause[1])
            cause = None  # named once
    elif svc and not os.path.exists(svc[0]):
        miss.append('no supervisor starts at login, so after a reboot nothing recovers until a lane hook runs')
        fixes.append(f'`nightlane supervisor {svc[1]}`')
    bare = [recover.lane_name(st) for _, st in recover.live_lanes(now)
            if not st.get('agent_session') and ((st.get('launch') or {}).get('agent') or 'claude') == 'claude']
    if bare:
        miss.append(f"{len(bare)} live lane(s) without a recorded session id ({', '.join(bare[:5])}): "
                    'they would come back with `claude --continue`')
        fixes.append('nothing to do by hand: the id is recorded at their next prompt')
    hb = supervisor.jload(supervisor.HEARTBEAT, {})
    refused = [r.get('name') or 'cmux' for r in ((hb or {}).get('backends') or {}).values()
               if isinstance(r, dict) and r.get('state') == 'refused']
    if refused:  # a launchd supervisor outside cmux gets "Access denied": it could not type into a lane tab
        miss.append(f'the running supervisor cannot reach {refused[0]}, so it cannot bring tab lanes back'
                    + (f': {cause[0]}' if cause else ''))
        fixes.append((f'{cause[1]}, then ' if cause else '')
                     + f'start the supervisor from a {refused[0]} tab (`nightlane supervisor ensure`)')
    if not supervisor.auto_recover_on():
        miss.append('automatic recovery is off (`[sup] auto_recover`)')
        fixes.append('turn it on, or run `nightlane recover` yourself after a crash')
    if not miss:
        return check('recovery', OK, 'ready (a crash or reboot brings the lanes back by itself)')
    return check('recovery', WARN, '; '.join(miss), '; '.join(fixes))


def c_trust(cwd, env=None):
    """A tab lane in a folder Claude Code never trusted stops at the trust prompt before cycle 1."""
    from nightlane import trust
    if os.path.basename(agent_words()[0]) != 'claude':
        return check('trust', OK, 'agent is not claude: no folder-trust prompt')
    if trust.trusted(cwd, env):
        return check('trust', OK, f'Claude Code trusts {cwd}')
    return check('trust', WARN, f'Claude Code has no record of trusting {cwd}: a tab lane there stops at '
                 '"Do you trust the files in this folder?" before cycle 1 (headless lanes are not affected)',
                 trust.hint(cwd))


def c_worktrees(cwd=None):
    """The lane worktrees (`run --worktree`), from the lanes' state and each repo's `git worktree list`: the ones to
    review, the ones of lanes still running or held, and the landed-and-clean ones the next `land` (or `land --tidy`)
    removes (land.judge_worktrees, read-only)."""
    from nightlane import core, supervisor, worktree
    repos, rows, gone = set(), [], []
    here = core.repo_root(cwd) if cwd else None
    if here:
        common = worktree._git(here, 'rev-parse', '--git-common-dir')
        repos.add(os.path.dirname(os.path.realpath(os.path.join(here, common[1]))) if common[0] else here)
    for lane, st in supervisor.lanes():
        wt = st.get('worktree')
        if not wt:
            continue
        if not os.path.isdir(wt):
            if st.get('status') in core.LIVE:
                gone.append(f'{lane} ({wt})')
            continue
        common = worktree._git(wt, 'rev-parse', '--git-common-dir')
        if common[0]:
            repos.add(os.path.dirname(os.path.realpath(os.path.join(wt, common[1]))))
    busy, landed = [], []
    for repo in sorted(repos):
        try:  # the same rules `land` sweeps by, read-only
            from nightlane import land
            judged = {os.path.realpath(r['path']): r for r in land.judge_worktrees(repo, land.tidy_base(repo))}
        except Exception:
            judged = {}
        clean = []
        for w in worktree.lane_worktrees(repo):
            r = judged.get(os.path.realpath(w['path'])) or {}
            if r.get('removable'):
                clean.append(w['branch'])
            elif r.get('live'):
                busy.append(f"{w['branch']} at {w['path']}")
            else:
                rows.append(f"{w['branch']} at {w['path']}")
        if clean:
            when = ('removed at the next `nightlane land` in that repo, or now with ' if land.tidy_on()
                    else 'land_tidy is off, so remove them with ')  # with the switch off, land sweeps nothing
            landed.append(f'{len(clean)} landed and clean in {repo}: ' + ', '.join(clean)
                          + f' — {when}`nightlane land --tidy --repo {repo}`')
    out = []
    if gone:
        out.append(check('worktrees', FAIL, 'live lane whose worktree is gone: ' + '; '.join(gone),
                         'stop it (`NIGHTLANE_LANE=<lane> nightlane stop`) and rerun `nightlane run <goal> --worktree`'))
    if rows:
        out.append(check('worktrees', OK, f'{len(rows)} lane worktree(s): ' + '; '.join(rows)
                         + ' — review with `git log <branch>`, merge, then `git worktree remove <path>`'))
    if busy:
        out.append(check('worktrees', OK, f'{len(busy)} worktree(s) of lanes still running or held: '
                         + '; '.join(busy)))
    out += [check('worktrees', OK, line) for line in landed]
    return out or check('worktrees', OK, 'no lane worktrees')


def c_safety():
    """Live lanes that will stop at a permission prompt, and lanes allowed to push."""
    from nightlane import core, supervisor
    no_mode, push = [], []
    for lane, st in supervisor.lanes():
        if st.get('status') not in core.LIVE:
            continue
        known = st.get('backend') == 'headless' or st.get('launcher') == 'run'  # hand-started tabs: flags unknown
        if known and (st.get('agent') or 'claude') == 'claude' and not st.get('permission_mode'):
            no_mode.append(f"{lane} ({os.path.basename(str(st.get('goal') or '?'))})")
        if st.get('allow_push'):
            push.append(lane)
    out = []
    if no_mode:
        out.append(check('safety', WARN, 'started without --permission-mode: ' + '; '.join(no_mode),
                         'it stops at the first permission prompt: stop it and rerun `nightlane run <goal> '
                         f'--permission-mode auto` (see {DOCS_URL}docs/reference/safety.md)'))
    if push:
        out.append(check('safety', WARN, 'git push allowed (--allow-push) for: ' + ', '.join(push),
                         'fine if you meant it; otherwise restart the lane without --allow-push'))
    return out or check('safety', OK, 'no live lane without a permission mode; the never-push guard is on')


def c_goals():
    """A live lane whose goal file git doesn't track. `verify` (and the Action) dates every tick against the
    goal file's first commit, so an untracked goal can't be audited anywhere but this checkout."""
    from nightlane import core, run, supervisor
    loose = []
    for lane, st in supervisor.lanes():
        goal = st.get('goal')
        if st.get('status') in core.LIVE and goal and os.path.isfile(goal) and run.goal_untracked(goal):
            loose.append((lane, goal))
    if loose:
        g = loose[0][1]
        return check('goals', WARN, 'goal file not tracked by git for: '
                     + '; '.join(f'{lane} ({os.path.basename(goal)})' for lane, goal in loose),
                     f'commit it so `nightlane verify` and CI can audit the lane: git -C {shlex.quote(os.path.dirname(g))} '
                     f'add {shlex.quote(os.path.basename(g))} && git -C {shlex.quote(os.path.dirname(g))} commit -m "goal: '
                     f'{os.path.splitext(os.path.basename(g))[0]}"')
    return check('goals', OK, 'every live lane\'s goal file is tracked by git (or no live lanes)')


def c_queue(exists=None):
    """A queued chain that can never start (supervisor.dead_chains) is named with the exact drop command.
    Read-only: the supervisor's tick drops it; doctor only says so. Nothing queued or nothing dead: no line."""
    from nightlane import supervisor
    from nightlane.i18n import t
    dead = supervisor.dead_chains(supervisor.jload(supervisor.QUEUE, {}), supervisor.jload(supervisor.MEM, {}), exists)
    if not dead:
        return []
    return [check('queue', WARN, t('sup.doctor_dead_chain', tab=s, why=why),
                  t('sup.doctor_dead_chain_fix', cmd=f'nightlane supervisor queue {shlex.quote(s)} --drop'))
            for s, why in sorted(dead.items())]


def _any_lane():
    from nightlane import supervisor
    try:
        return next(iter(supervisor.lanes()), None) is not None
    except Exception:
        return True  # can't tell: show every check


def c_inbox():
    """Where `nightlane inbox` serves the page; nothing when it does not run."""
    from nightlane import dashboard_serve
    from nightlane.i18n import t
    info = dashboard_serve.running()
    return [check('inbox', OK, t('inbox.doctor', url=info['url'], pid=info['pid']))] if info else []


def c_inbox_servers(procs=None):
    """More than one inbox server for this state dir is a leak; say how many and which
    to stop. None or one: nothing (c_inbox already gives the link)."""
    from nightlane import dashboard_serve
    from nightlane.i18n import t
    pids = sorted(dashboard_serve.servers(procs))
    if len(pids) < 2:
        return []
    try:  # the recorded server is the one to keep (when it is one of them)
        with open(dashboard_serve.server_file()) as f:
            keep = json.load(f).get('pid')
    except (OSError, ValueError, AttributeError):
        keep = None
    keep = keep if keep in pids else pids[0]  # no live record among them: keep one, the lowest pid
    stop = [p for p in pids if p != keep]
    return [check('inbox', WARN, t('inbox.doctor_many', n=len(pids), state=dashboard_serve._core_state_dir()),
                  t('inbox.doctor_many_fix', pids=' '.join(map(str, stop)), keep=keep))]


LEFTOVER_MIN_AGE = 3600  # an orphan younger than this may still be on its way out


def _plain_proc_table():
    """[{pid, pgid, ppid, cmd, age}] of the user's processes, with the command only: unlike `core.proc_table` (macOS
    `ps -E`), never the environment, since doctor prints the command."""
    from nightlane import core
    if os.path.isdir('/proc/self'):
        try:
            return core._proc_linux()
        except OSError:
            return []
    try:
        r = subprocess.run(['ps', '-x', '-ww', '-o', 'pid=,pgid=,ppid=,etime=,command='], capture_output=True,
                           text=True, timeout=10, env=dict(os.environ, LC_ALL='C'))
    except (OSError, subprocess.SubprocessError):
        return []
    return core._parse_ps_env(r.stdout, ()) if r.returncode == 0 else []


def _cwds(pids):
    """{pid: working folder} for `pids`: one `lsof` call on macOS, /proc/<pid>/cwd on Linux. A pid it cannot read is
    left out (never reported)."""
    if os.path.isdir('/proc/self'):
        out = {}
        for p in pids:
            try:
                d = os.readlink(f'/proc/{p}/cwd')
            except OSError:
                continue
            out[p] = d[:-len(' (deleted)')] if d.endswith(' (deleted)') else d
        return out
    try:
        r = subprocess.run(['lsof', '-a', '-d', 'cwd', '-Fn', '-p', ','.join(map(str, pids))], capture_output=True,
                           text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return {}
    out, pid = {}, None
    for line in r.stdout.splitlines():  # lsof exits 1 when one pid is gone; the rest is still good
        if line[:1] == 'p' and line[1:].isdigit():
            pid = int(line[1:])
        elif line[:1] == 'n' and pid is not None:
            out[pid] = line[1:]
    return out


def _own_long_runner(cmd):
    """nightlane's own processes (supervisor, headless runner, rules-end, slots, a check's runner…), which may well
    run from a worktree a land removed since. A `dashboard --serve` is not left out: a test's server that outlived
    its temp folder is exactly what this check is for."""
    from nightlane import supervisor
    return supervisor.is_nightlane_cmd(cmd) and not re.search(r'\bdashboard\b.*--serve\b', cmd or '')


def c_leftover_processes(procs=None, cwds=None):
    """Orphans (parent launchd/init) of this user older than an hour whose working folder no longer exists: what a
    test or a lane left behind with no lane mark. Report only: it never ends anything."""
    from nightlane import supervisor
    if procs is None and os.environ.get('NIGHTLANE_TEST_NO_LEFTOVER_SWEEP'):
        procs = []  # the test sandbox: a real leftover on the machine must not turn a test's doctor verdict
    rows = _plain_proc_table() if procs is None else procs
    me = os.getpid()
    cand = [p for p in rows if p.get('ppid') == 1 and p.get('pid') != me and isinstance(p.get('age'), (int, float))
            and p['age'] >= LEFTOVER_MIN_AGE and not _own_long_runner(p.get('cmd'))]
    if not cand:
        return check('leftover processes', OK, 'none')
    where = (cwds or _cwds)(sorted(p['pid'] for p in cand))
    gone = [p for p in cand if where.get(p['pid']) and not os.path.isdir(where[p['pid']])]
    if not gone:
        return check('leftover processes', OK, 'none')
    lines = [f"pid {p['pid']} ({supervisor._age_words(p['age'])}): {(p.get('cmd') or '')[:100]} "
             f"— folder {where[p['pid']]} is gone" for p in gone]
    return check('leftover processes', WARN,
                 f'{len(gone)} orphaned process(es) outlived their folder:' + ''.join('\n' + ' ' * 13 + x for x in lines),
                 'if nothing still needs them: kill ' + ' '.join(str(p['pid']) for p in gone))


def diagnose(cwd=None, env=None, which=None, now=None):
    which = which or shutil.which
    cwd = os.path.abspath(cwd or os.getcwd())
    steps = [('python', c_python), ('cli', lambda: c_cli(which)), ('git', lambda: c_git(cwd, which)),
             ('agent', lambda: c_agent(which)), ('login', lambda: c_login(env, which)),
             ('backend', lambda: c_backend(env, which)), ('claude-bg', lambda: c_claude_bg(which)),
             ('config', c_config), ('state', c_state),
             ('hooks', lambda: c_hooks(cwd, which)), ('trust', lambda: c_trust(cwd, env)), ('notifier', c_notifier),
             ('supervisor', lambda: c_supervisor(now)), ('manager', c_manager), ('headless', c_headless), ('safety', c_safety), ('goals', c_goals),
             ('recovery', lambda: c_recovery(now=now)),
             ('worktrees', lambda: c_worktrees(cwd))]
    steps.append(('queue', c_queue))  # a dead queued chain, with the drop command
    steps.append(('inbox', c_inbox))  # the page's link, only while it runs
    steps.append(('inbox-servers', c_inbox_servers))  # warn when > 1 server per state dir
    steps.append(('leftover processes', c_leftover_processes))  # orphans whose folder is gone; report only
    if not _any_lane():  # before the first lane, the lane-only lines are noise; one line instead
        steps = [s for s in steps if s[0] not in LANE_ONLY]
        steps.append(('lanes', lambda: check('lanes', OK, 'no lanes yet (supervisor, manager and worktree checks '
                                                          'start after the first `nightlane run`)')))
    out = []
    for name, step in steps:
        try:
            r = step()
        except Exception as e:  # one broken check must not hide the others
            r = check(name, WARN, f'check crashed: {e!r}')
        out.extend(r if isinstance(r, list) else [r])
    return out


def render(results):
    fails = sum(r['status'] == FAIL for r in results)
    warns = sum(r['status'] == WARN for r in results)
    if not fails and not warns:  # the verdict is the first line, the checks follow
        head = 'all good: ready for an unattended lane — next: nightlane "<task>"'
    elif fails:
        head = f'{fails} problem(s), {warns} warning(s): fix the ✗ lines below, then run nightlane doctor again'
    else:
        head = f'{warns} warning(s): a lane can run; the ! lines below say what to improve'
    lines = [head, '']
    for r in results:
        lines.append(f"{MARK[r['status']]} {r['name'] + ' ':<11}{r['detail']}")
        if r['fix'] and r['status'] != OK:
            lines.append(f"  {'':<11}fix: {r['fix']}")
    return '\n'.join(lines)


def cli(argv, out=None):
    out = out or sys.stdout
    from nightlane import core
    p = core.Parser(prog='nightlane doctor', description=(
        'Check python, git, the agent CLI, the terminal backend, the hooks, the notifier, the supervisor and the '
        'headless runners; print a fix for each problem. Read-only. Exit 1 when something is broken.'))
    p.add_argument('dir', nargs='?', default='.', help='the project to check (default: .)')
    p.add_argument('--json', action='store_true', help='print the checks as JSON')
    a = p.parse_args(argv)
    results = diagnose(a.dir)
    if a.json:
        print(json.dumps(results, indent=2, ensure_ascii=False), file=out)
    else:
        print(render(results), file=out)
    return 1 if any(r['status'] == FAIL for r in results) else 0
