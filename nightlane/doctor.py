"""`nightlane doctor` (v3 U9c): check everything an unattended lane depends on, each with a fix hint.

Read-only: it never writes settings, state or the queue, never starts the supervisor and never sends a notification.
Each check is one line, `ok` / `warn` / `fail`, plus a fix hint when it is not ok. Exit code 1 when any check
fails, so `nightlane doctor && nightlane run …` is a safe one-liner. `--json` prints the same as a list.

Checks: python, git (and whether the project is a repo), the agent CLI (`claude`, or `NIGHTLANE_AGENT_CMD`) and the
other agent CLIs found, the backend `nightlane run` would pick, the config file, the state dir, the hooks wired in
Claude Code's settings (reusing `init.wired`) including hook commands whose program is gone, the notifier, the
supervisor (running, heartbeat age, lanes that need it), headless lanes whose `runner_pid` is dead, and live lanes
whose goal file git doesn't track (U38).
"""
import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import time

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


def c_backend(env=None, which=shutil.which):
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
    if not which(name):
        return check('backend', FAIL, f'{name} selected ({where}) but `{name}` is not on PATH',
                     f'install {name}, or set NIGHTLANE_BACKEND / pass `--backend headless`')
    if name == 'herdr':
        from nightlane.backends.herdr import socket_from_env
        sock = socket_from_env()
        if sock and not os.path.exists(sock):
            return check('backend', WARN, f'herdr ({where}) but its socket {sock} does not exist',
                         'start herdr first, or set HERDR_SOCKET_PATH')
    return check('backend', OK, f'{name} ({where})')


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
                     'fix the file (see examples/config.toml); until then it is ignored')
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
        out.append(check('hooks', status, f'missing: {", ".join(missing)}',
                         f'run `nightlane init {shlex.quote(cwd)}`: it adds only the missing ones'))
    if stale:
        out.append(check('hooks', FAIL, f'hook program not found: {", ".join(stale)} (moved or uninstalled?)',
                         'remove the stale nightlane entries from settings.json, then run `nightlane init` again'))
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
    """One line per configured channel (v3 U18), or one WARN when none is. Never prints a token or a full topic."""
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
                         '`nightlane supervisor install-launchd` (macOS) / `install-systemd` (Linux) to keep one always running')
        return check('supervisor', OK, 'not running (nothing to watch; the hooks start it when a lane needs it)')
    stale = 3 * supervisor.INTERVAL + 60
    if age is None or age > stale:
        when = 'never' if age is None else f'{int(age // 60)} min ago'
        return check('supervisor', WARN, f'pid {pid} holds the lock but its last heartbeat was {when}',
                     f'look at {supervisor.LOG}; if it is hung: kill {pid} && nightlane supervisor ensure')
    return check('supervisor', OK, f'running (pid {pid}, heartbeat {int(age)} s ago)')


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


def c_worktrees(cwd=None):
    """v3 U19b: the lane worktrees (`run --worktree`), from the lanes' state and each repo's `git worktree list`."""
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
    for repo in sorted(repos):
        for w in worktree.lane_worktrees(repo):
            rows.append(f"{w['branch']} at {w['path']}")
    out = []
    if gone:
        out.append(check('worktrees', FAIL, 'live lane whose worktree is gone: ' + '; '.join(gone),
                         'stop it (`NIGHTLANE_LANE=<lane> nightlane stop`) and rerun `nightlane run <goal> --worktree`'))
    if rows:
        out.append(check('worktrees', OK, f'{len(rows)} lane worktree(s): ' + '; '.join(rows)
                         + ' — review with `git log <branch>`, merge, then `git worktree remove <path>`'))
    return out or check('worktrees', OK, 'no lane worktrees')


def c_safety():
    """v3 U19a: live lanes that will stop at a permission prompt, and lanes allowed to push."""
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
                         '--permission-mode acceptEdits` (see docs/reference/safety.md)'))
    if push:
        out.append(check('safety', WARN, 'git push allowed (--allow-push) for: ' + ', '.join(push),
                         'fine if you meant it; otherwise restart the lane without --allow-push'))
    return out or check('safety', OK, 'no live lane without a permission mode; the never-push guard is on')


def c_goals():
    """v3 U38: a live lane whose goal file git doesn't track. `verify` (and the Action) dates every tick against the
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


def diagnose(cwd=None, env=None, which=None, now=None):
    which = which or shutil.which
    cwd = os.path.abspath(cwd or os.getcwd())
    steps = [('python', c_python), ('git', lambda: c_git(cwd, which)), ('agent', lambda: c_agent(which)),
             ('backend', lambda: c_backend(env, which)), ('config', c_config), ('state', c_state),
             ('hooks', lambda: c_hooks(cwd, which)), ('notifier', c_notifier),
             ('supervisor', lambda: c_supervisor(now)), ('headless', c_headless), ('safety', c_safety), ('goals', c_goals),
             ('worktrees', lambda: c_worktrees(cwd))]
    out = []
    for name, step in steps:
        try:
            r = step()
        except Exception as e:  # one broken check must not hide the others
            r = check(name, WARN, f'check crashed: {e!r}')
        out.extend(r if isinstance(r, list) else [r])
    return out


def render(results):
    lines = []
    for r in results:
        lines.append(f"{MARK[r['status']]} {r['name']:<11}{r['detail']}")
        if r['fix'] and r['status'] != OK:
            lines.append(f"  {'':<11}fix: {r['fix']}")
    fails = sum(r['status'] == FAIL for r in results)
    warns = sum(r['status'] == WARN for r in results)
    lines.append('')
    lines.append('all good: ready for an unattended lane' if not fails and not warns else
                 f'{fails} problem(s), {warns} warning(s)' + ('' if fails else ': a lane can run'))
    return '\n'.join(lines)


def cli(argv, out=None):
    out = out or sys.stdout
    p = argparse.ArgumentParser(prog='nightlane doctor', description=(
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
