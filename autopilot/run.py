"""`autopilot run <goal.md>` (v3 U9b): open a tab (cmux / tmux / herdr) or a detached headless runner and launch
the lane in it, which replaces hand-editing `examples/launch-lane.sh`.

Tab backends: the new tab runs `cd <cwd> && export AUTOPILOT_BACKEND=<b> … && exec claude [flags] "<first prompt>"`.
The first prompt is the one the launchers have always used: `autopilot start <goal> …`, then do cycle 1. Every
later cycle is started by the Stop hook, as before. The tab is recorded in the supervisor's queue
(`tabs[<id>] = {backend, socket}`) so the supervisor reaches a tab that has no lane file yet (or the manager tab)
through the right backend without any config.

Headless: `autopilot headless <goal> …` is started in its own session with output to `<state>/<lane>.runner.log`,
so it survives the shell that started it. `--foreground` runs it right here instead.

Protected branches (U35): without --worktree, a checkout on main/master (AUTOPILOT_PROTECTED_BRANCHES) is refused
unless --allow-protected.

Worktree (U19b): `--worktree` first creates or reuses `git worktree` <state>/worktrees/<repo>-<goal> on branch
`autopilot/<goal>` (see autopilot/worktree.py), then launches the lane there with the worktree's copy of the goal.
`--worktree-copy GLOB…` (U28) also brings untracked build inputs in (files copied, directories symlinked).

Backend choice: `--backend`, else `AUTOPILOT_BACKEND` (env / config.toml), else the terminal we are in, else
headless. An installed-but-unused cmux/tmux is not picked (U12): from a plain shell a newcomer gets the detached
runner the README promises, not a tab in an app or a hidden tmux server. `--backend tmux` still starts one.
"""
import argparse
import os
import shlex
import shutil
import subprocess
import sys
import time

from autopilot import agents, backends, config
from autopilot.core import git_out

HERE = os.path.dirname(os.path.abspath(__file__))
CHOICES = ('cmux', 'tmux', 'herdr', 'headless')
PROMPT = ("Run: {start} . Then read that goal file and do cycle 1: ONE unit (the first unticked one), following its "
          "HARD RULES, write the progress file, and end the reply with AUTOPILOT: CONTINUE or AUTOPILOT: DONE.")


# v3 U30: `autopilot verify` dates each tick against the commit that first added the goal file. A goal file that is
# committed only after the work can't date the ticks it arrives with, so say so before the lane starts.
UNTRACKED = ('note: the goal file is not committed yet. Commit it before the lane starts '
             '(git add {q} && git commit -m "goal"), so `autopilot verify` can check that each tick is newer.')


def goal_untracked(goal):
    """True when the goal file sits in a git work tree but git doesn't track it (False when unsure)."""
    d, base = os.path.dirname(os.path.abspath(goal)), os.path.basename(goal)
    if git_out(['rev-parse', '--is-inside-work-tree'], d) != 'true':
        return False
    try:
        r = subprocess.run(['git', '-C', d, 'ls-files', '--error-unmatch', '--', base], capture_output=True,
                           timeout=15, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode != 0


# v3 U35: a lane commits once per unit. On `main`/`master` that means unreviewed commits on the branch everyone
# builds from, so `run` refuses a non-worktree lane there unless --allow-protected. The list is
# AUTOPILOT_PROTECTED_BRANCHES (config `protected_branches = ["main", "release/*"]`), fnmatch globs; "none" turns it off.
PROTECTED_DEFAULT = ('main', 'master')
PROTECTED = ("refusing to start a lane on the protected branch {b!r}: it would commit straight onto it.\n"
             "  use --worktree (a separate checkout on branch autopilot/<goal>), switch to a work branch "
             "(git switch -c autopilot/work),\n  or pass --allow-protected. The list: AUTOPILOT_PROTECTED_BRANCHES "
             "(config protected_branches).")


def protected_branches():
    v = config.get('AUTOPILOT_PROTECTED_BRANCHES')
    if v is None:
        return PROTECTED_DEFAULT
    words = tuple(w for w in v.replace(',', ' ').split() if w)
    return () if words in ((), ('none',)) else words


def current_branch(cwd):
    """The checked-out branch of the repo at `cwd`, or None (not a repo, detached HEAD, git missing)."""
    b = git_out(['symbolic-ref', '--quiet', '--short', 'HEAD'], cwd)
    return b or None


def on_protected(cwd):
    """The protected branch `cwd` has checked out, or None."""
    import fnmatch
    b = current_branch(cwd)
    if b and any(fnmatch.fnmatchcase(b, pat) for pat in protected_branches()):
        return b
    return None


NO_MODE = ('warning: no --permission-mode. An unattended Claude Code lane stops at the first permission prompt '
           '(headless: the tool call is refused). Use --permission-mode acceptEdits, or bypassPermissions only in '
           'a sandbox; see docs/reference/safety.md.')


def inside(env=None):
    """The terminal we run in, or None outside all (unlike `backends.detect`, which falls back to cmux)."""
    env = os.environ if env is None else env
    if env.get('CMUX_SURFACE_ID') or (env.get('HERDR_ENV') == '1' and env.get('HERDR_PANE_ID')) or (
            env.get('TMUX') and env.get('TMUX_PANE')):
        return backends.detect(env)
    return None


def pick_backend(arg=None, env=None, which=shutil.which):
    name = (arg or config.get('AUTOPILOT_BACKEND') or '').strip().lower()
    if name in CHOICES:
        return name
    return inside(env) or 'headless'


def base_command():
    """How the tab calls autopilot: the console script when on PATH, else this interpreter + package (= init)."""
    from autopilot.init import base_command as b
    return b()


def lane_args(a):
    out = []
    if a.for_:
        out += ['--for', a.for_]
    elif a.until:
        out += ['--until', a.until]
    out += ['--max-cycles', str(a.max_cycles), '--max-agents', str(a.max_agents)]
    if getattr(a, 'max_tokens', None):  # v3 U32: config caps are read by `start` / `headless` themselves
        out += ['--max-tokens', str(a.max_tokens)]
    if getattr(a, 'max_cost', None):
        out += ['--max-cost', str(a.max_cost)]
    return out


def first_prompt(a, goal, backend, base):
    start = ' '.join([base, 'start', shlex.quote(goal)] + [shlex.quote(x) for x in lane_args(a)]
                     + ['--backend', backend] + (['--allow-push'] if a.allow_push else []))
    return PROMPT.format(start=start)


def agent_words(a):
    words = shlex.split(a.agent_cmd or config.get('AUTOPILOT_AGENT_CMD') or 'claude')
    if a.model:
        words += ['--model', a.model]
    if a.permission_mode:
        words += ['--permission-mode', a.permission_mode]
    return words


def tab_command(a, goal, backend, cwd, base):
    """One shell line for the new tab. AUTOPILOT_BACKEND makes the hooks agree with `start --backend` even when a
    parent terminal's ids leaked into the tab's env (a tmux server started from inside cmux)."""
    env = f'AUTOPILOT_BACKEND={backend} CLAUDE_CODE_RETRY_WATCHDOG=1 AUTOPILOT_RUN=1'
    if a.permission_mode:  # v3 U19a: `start` records it, so `doctor` can tell a lane that will stop at a prompt
        env += f' AUTOPILOT_PERMISSION_MODE={shlex.quote(a.permission_mode)}'
    agent = ' '.join(shlex.quote(w) for w in agent_words(a) + [first_prompt(a, goal, backend, base)])
    return f'cd {shlex.quote(cwd)} && export {env} && exec {agent}'


def headless_argv(a, goal, cwd):
    argv = [sys.executable, '-m', 'autopilot', 'headless', goal] + lane_args(a) + ['--cwd', cwd]
    for flag, v in (('--model', a.model), ('--permission-mode', a.permission_mode), ('--agent', a.agent),
                    ('--agent-cmd', a.agent_cmd), ('--fallback-agent', getattr(a, 'fallback_agent', None)),
                    ('--fallback-agent-cmd', getattr(a, 'fallback_agent_cmd', None)),
                    ('--fallback-model', getattr(a, 'fallback_model', None))):
        if v:
            argv += [flag, v]
    if a.allow_push:
        argv.append('--allow-push')
    return argv


def hooks_wired(cwd):
    """True when the Stop hook is wired in the project's or the user's Claude Code settings (None: cannot tell)."""
    from autopilot.init import wired
    import json
    for p in (os.path.join(cwd, '.claude', 'settings.json'), os.path.join(cwd, '.claude', 'settings.local.json'),
              os.path.join(os.path.expanduser('~'), '.claude', 'settings.json')):
        try:
            with open(p) as f:
                s = json.load(f)
        except FileNotFoundError:
            continue
        except Exception:
            return None
        if isinstance(s, dict) and wired(s).get('hook-stop'):
            return True
    return False


def record_tab(tab, backend, socket, goal):
    """queue.json `tabs[<id>]`: which backend hosts a tab, for the supervisor's `bk()` (U7 Learned)."""
    from autopilot import supervisor
    with supervisor.queue_locked() as q:
        q.setdefault('tabs', {})[tab] = {'backend': backend, 'socket': socket, 'goal': goal, 'ts': int(time.time())}


def run_headless(a, goal, cwd, out):
    from autopilot import core, headless
    if a.foreground:
        return headless.cli(headless_argv(a, goal, cwd)[4:], out)
    lane = headless.lane_id(goal)
    old = core.load(lane)
    if old and old.get('status') in core.LIVE + core.HELD and headless.runner_state(old, lane) != 'dead':
        print(f"already running: {goal} (lane {lane}, pid {old['runner_pid']}) — "
              f"`AUTOPILOT_LANE={lane} autopilot stop` first", file=out)
        return 1
    p, logp = headless.spawn(headless_argv(a, goal, cwd), cwd, lane)
    time.sleep(0.5)
    if p.poll() not in (None, 0):
        print(f'the headless runner exited at once (code {p.returncode}); see {logp}', file=out)
        return 1
    print(f'autopilot: headless lane {lane} started (pid {p.pid}), detached.\n'
          f'  log:     {logp}\n'
          f'  control: AUTOPILOT_LANE={lane} autopilot status|pause|unpause|stop\n'
          f'  report:  autopilot report', file=out)
    return 0


def cli(argv, out=None):
    out = out or sys.stdout
    p = argparse.ArgumentParser(prog='autopilot run', description=(
        'Open a new tab (cmux, tmux, herdr) or a detached headless runner and launch a lane on a goal file.'))
    p.add_argument('goal')
    g = p.add_mutually_exclusive_group()
    g.add_argument('--until', default=None, help='HH:MM (default 08:00)')
    g.add_argument('--for', dest='for_', default=None, help='a duration: 6h, 90m, 1h30m')
    p.add_argument('--max-cycles', type=int, default=25)
    p.add_argument('--max-agents', type=int, default=3)
    p.add_argument('--backend', choices=CHOICES, default=None,
                   help='default: AUTOPILOT_BACKEND, else the terminal you are in, else headless')
    p.add_argument('--model', default=None, help='passed to the agent as --model')
    p.add_argument('--permission-mode', default=None,
                   help='passed to the agent as --permission-mode; an unattended lane stops at every permission '
                        'prompt without one (acceptEdits, or bypassPermissions in a sandbox)')
    p.add_argument('--agent', choices=agents.NAMES, default=None,
                   help='the agent CLI: claude (default), codex or gemini (headless only)')
    p.add_argument('--agent-cmd', default=None, help='the agent command (default: claude, or AUTOPILOT_AGENT_CMD)')
    p.add_argument('--allow-push', action='store_true',
                   help='let the lane `git push`; by default the never-push guard (hook-bash) denies it')
    p.add_argument('--cwd', default=None, help='the repo to work in (default: the current directory)')
    from autopilot import core
    core.add_budget_args(p)
    agents.add_fallback_args(p)
    p.add_argument('--worktree', action='store_true',
                   help='work in a separate git worktree on branch autopilot/<goal>; your checkout is not touched')
    p.add_argument('--branch', default=None, help='with --worktree: the branch (default: autopilot/<goal>)')
    p.add_argument('--worktree-dir', default=None,
                   help='with --worktree: where to put it (default: <state>/worktrees/<repo>-<goal>)')
    p.add_argument('--worktree-copy', nargs='+', action='extend', default=[], metavar='GLOB',
                   help='with --worktree: bring untracked build inputs into it (files copied, dirs such as '
                        'node_modules symlinked), e.g. --worktree-copy .env node_modules')
    p.add_argument('--allow-protected', action='store_true',
                   help='start a lane without --worktree even on a protected branch (main, master, or '
                        'AUTOPILOT_PROTECTED_BRANCHES)')
    p.add_argument('--name', default=None, help='tab name (default: autopilot <goal>)')
    p.add_argument('--foreground', action='store_true', help='headless only: run here instead of detaching')
    p.add_argument('--dry-run', action='store_true', help='print the backend and the command, start nothing')
    a = p.parse_args(argv)
    goal = os.path.abspath(a.goal)
    if not os.path.exists(goal):
        print(f'goal file missing: {goal}', file=out)
        return 2
    if a.for_ is not None:
        from autopilot import core
        if not core.duration_secs(a.for_):
            print(f'--for wants a duration like 6h, 90m or 1h30m (got {a.for_!r})', file=out)
            return 2
    cwd = os.path.abspath(a.cwd or os.getcwd())
    if not os.path.isdir(cwd):
        print(f'no such directory: {cwd}', file=out)
        return 2
    if (a.branch or a.worktree_dir or a.worktree_copy) and not a.worktree:
        print('--branch, --worktree-dir and --worktree-copy need --worktree', file=out)
        return 2
    if not a.worktree and not a.allow_protected:
        b = on_protected(cwd)
        if b:
            print(PROTECTED.format(b=b), file=out)
            return 2
    backend = pick_backend(a.backend)
    if a.worktree:
        from autopilot import worktree
        wt = (worktree.plan if a.dry_run else worktree.ensure)(goal, cwd, a.branch, a.worktree_dir)
        if 'error' in wt:
            print(f"worktree: {wt['error']}", file=out)
            return 2
        verb = {'reuse': 'reusing', 'checkout': 'checking out', 'create': 'creating'}[wt['action']]
        if a.dry_run:
            verb = 'would be ' + verb
        print(f"worktree: {wt['path']} on branch {wt['branch']} ({verb}"
              + (f"; copied {', '.join(wt['copied'])}" if wt.get('copied') else '') + ')', file=out)
        if a.worktree_copy:
            cp = worktree.copy_inputs(wt['repo'], wt['path'], a.worktree_copy, dry=a.dry_run)
            if 'error' in cp:
                print(f"worktree: {cp['error']}", file=out)
                return 2
            for line in worktree.describe_copy(cp, dry=a.dry_run):
                print(line, file=out)
        cwd, goal = wt['path'], wt['goal'] or goal
    if not a.permission_mode and not a.dry_run and (a.agent or 'claude') == 'claude':
        print(NO_MODE, file=out)
    if not a.dry_run and goal_untracked(goal):
        print(UNTRACKED.format(q=shlex.quote(os.path.relpath(goal))), file=out)
    if a.foreground and backend != 'headless':
        print('--foreground only applies to --backend headless', file=out)
        return 2
    if (a.agent or 'claude') != 'claude' and backend != 'headless':
        print(f'--agent {a.agent} runs only with --backend headless (tab lanes are driven by Claude Code hooks)',
              file=out)
        return 2
    why = agents.fallback_error(a)
    if why or (a.fallback_agent and backend != 'headless'):
        print(why or f'--fallback-agent runs only with --backend headless (a tab lane keeps its one agent)', file=out)
        return 2
    if backend == 'headless':
        if a.dry_run:
            print(f'backend: headless (detached{"" if not a.foreground else ": no, foreground"})\n'
                  f'command: {" ".join(shlex.quote(w) for w in headless_argv(a, goal, cwd))}', file=out)
            return 0
        return run_headless(a, goal, cwd, out)
    cmd = tab_command(a, goal, backend, cwd, base_command())
    name = a.name or f'autopilot {os.path.splitext(os.path.basename(goal))[0]}'
    if a.dry_run:
        print(f'backend: {backend}\ntab:     {name}\ncommand: {cmd}', file=out)
        return 0
    if hooks_wired(cwd) is False:
        print('warning: the autopilot hooks are not wired for this project, so the lane will stop after cycle 1.\n'
              f'         run `autopilot init {shlex.quote(cwd)}` (or `autopilot init --global`) first.', file=out)
    b = backends.get(backend)
    tab = b.new_tab(cwd=cwd, command=cmd, name=name)
    if not tab:
        print(f'could not open a {backend} tab (is {backend} running / installed?). '
              f'Try `--backend headless`, or `--dry-run` to see the command.', file=out)
        return 1
    socket = getattr(b, 'socket', None)
    if backend == 'herdr' and not socket:
        from autopilot.backends.herdr import socket_from_env
        socket = socket_from_env()
    try:
        record_tab(tab, backend, socket, goal)
    except Exception as e:  # the lane still runs; only the supervisor's no-config lookup is lost
        print(f'note: could not record the tab in the supervisor queue: {e}', file=out)
    print(f'autopilot: opened {backend} tab {tab} ({name}); the lane starts there with cycle 1.\n'
          f'  status: autopilot status --all\n  report: autopilot report', file=out)
    if backend == 'tmux' and not inside() and hasattr(b, 'server_args'):
        print(f'  attach: {" ".join(["tmux"] + b.server_args() + ["attach"])}', file=out)
    return 0
