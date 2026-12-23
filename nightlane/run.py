"""`nightlane run <goal.md>`: open a tab (cmux / tmux / herdr) or a detached headless runner and launch
the lane in it, which replaces hand-editing `examples/launch-lane.sh`.

Tab backends: the new tab runs `cd <cwd> && export NIGHTLANE_BACKEND=<b> … && exec claude [flags] "<first prompt>"`.
That line is written to `<state>/launch/<goal>.sh` and the tab gets only `exec sh '<script>'` typed: a typed line
over 1024 bytes is cut by the terminal (macOS canonical mode), and the shell then waits for a closing quote forever.
A tab with no lane file START_GRACE s after its launch is a failed start (`check_starts`, from the supervisor's tick).
The first prompt is the one the launchers have always used: `nightlane start <goal> …`, then do cycle 1. Every
later cycle is started by the Stop hook, as before. The tab is recorded in the supervisor's queue
(`tabs[<id>] = {backend, socket}`) so the supervisor reaches a tab that has no lane file yet (or the manager tab)
through the right backend without any config.

Headless: `nightlane headless <goal> …` is started in its own session with output to `<state>/<lane>.runner.log`,
so it survives the shell that started it. `--foreground` runs it right here instead.

Protected branches: without --worktree, a checkout on main/master (NIGHTLANE_PROTECTED_BRANCHES) is refused
unless --allow-protected.

Worktree: `--worktree` first creates or reuses `git worktree` <state>/worktrees/<repo>-<goal> on branch
`nightlane/<goal>` (see nightlane/worktree.py), then launches the lane there with the worktree's copy of the goal.
`--worktree-copy GLOB…` also brings untracked build inputs in (files copied, directories symlinked).

Backend choice: `--backend`, else `NIGHTLANE_BACKEND` (env / config.toml), else the terminal we are in, else
headless. An installed-but-unused cmux/tmux is not picked: from a plain shell a newcomer gets the detached
runner the README promises, not a tab in an app or a hidden tmux server. `--backend tmux` still starts one.
"""
import argparse
import glob
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import time

from nightlane import agents, backends, config, decide, tabname, trust
from nightlane.cli import DOCS_URL
from nightlane.core import git_out

HERE = os.path.dirname(os.path.abspath(__file__))
CHOICES = ('cmux', 'tmux', 'herdr', 'headless', 'claude-bg')  # claude-bg: experimental (fix-claude-bg)
# The command sits in backticks with nothing after it. A bare "Run: <cmd> . Then" made the agent pass the
# "." to `start` as an argument, which fails and costs a retry (and an approval prompt).
PROMPT = ("Run this command: `{start}`, then read that goal file and do cycle 1: ONE unit (the first unticked one), following its "
          "HARD RULES, write the progress file, and end the reply with NIGHTLANE: CONTINUE or NIGHTLANE: DONE. "
          + decide.RULE.replace('{', '{{').replace('}', '}}') + ' '
          + decide.ALREADY_DONE.replace('{', '{{').replace('}', '}}'))  # the same rule as the goal file


# `nightlane verify` dates each tick against the commit that first added the goal file. A goal file that is
# committed only after the work can't date the ticks it arrives with, so say so before the lane starts.
UNTRACKED = ('note: the goal file is not committed yet. Commit it before the lane starts '
             '(git add {q} && git commit -m "goal"), so `nightlane verify` can check that each tick is newer.')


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
    if r.returncode == 0:
        return False
    from nightlane import worktree  # a lane on another repo keeps it out of git on purpose; verify uses its start
    return not worktree.lane_start(d, worktree.info(d)['branch'])


# A lane commits once per unit. On `main`/`master` that means unreviewed commits on the branch everyone
# builds from, so `run` refuses a non-worktree lane there unless --allow-protected. The list is
# NIGHTLANE_PROTECTED_BRANCHES (config `protected_branches = ["main", "release/*"]`), fnmatch globs; "none" turns it off.
PROTECTED_DEFAULT = ('main', 'master')
PROTECTED = ("refusing to start a lane on the protected branch {b!r}: it would commit straight onto it.\n"
             "  use --worktree (a separate checkout on branch nightlane/<goal>), switch to a work branch "
             "(git switch -c nightlane/work),\n  or pass --allow-protected. The list: NIGHTLANE_PROTECTED_BRANCHES "
             "(config protected_branches).")


def protected_branches():
    v = config.get('NIGHTLANE_PROTECTED_BRANCHES')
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


def start_command(goal, cwd):
    """The `nightlane run` line init/plan print. On a protected branch it carries --worktree (the
    lane gets its own branch nightlane/<goal>), so the copied command starts instead of being refused."""
    import shlex
    wt = ' --worktree' if on_protected(cwd) else ''
    return f'nightlane run {shlex.quote(goal)}{wt} --for 8h --permission-mode auto'


def run_hint(goal_arg, cwd):
    """A "next: nightlane run <goal>" hint (verify, reject). On a protected branch it carries
    --worktree, like start_command, so the copied line starts instead of being refused. `goal_arg` is already quoted."""
    return f'nightlane run {goal_arg}' + (' --worktree' if cwd and on_protected(cwd) else '')


NO_MODE = ('warning: no --permission-mode. An unattended Claude Code lane stops at the first permission prompt '
           '(headless: the tool call is refused). Use --permission-mode auto (or acceptEdits with the allow rules '
           '`nightlane init` writes; bypassPermissions only in a sandbox); see ' + DOCS_URL + 'docs/reference/safety.md.')


def inside(env=None):
    """The terminal we run in, or None outside all (unlike `backends.detect`, which falls back to cmux)."""
    env = os.environ if env is None else env
    if env.get('CMUX_SURFACE_ID') or (env.get('HERDR_ENV') == '1' and env.get('HERDR_PANE_ID')) or (
            env.get('TMUX') and env.get('TMUX_PANE')):
        return backends.detect(env)
    return None


def pick_backend(arg=None, env=None, which=shutil.which):
    name = (arg or config.get('NIGHTLANE_BACKEND') or '').strip().lower()
    if name in CHOICES:
        return name
    return inside(env) or 'headless'


def base_command():
    """How the tab calls nightlane: the console script when on PATH, else this interpreter + package (= init)."""
    from nightlane.init import base_command as b
    return b()


def lane_args(a):
    out = []
    if a.for_:
        out += ['--for', a.for_]
    elif a.until:
        out += ['--until', a.until]
    out += ['--max-cycles', str(a.max_cycles), '--max-agents', str(a.max_agents)]
    if getattr(a, 'max_tokens', None):  # config caps are read by `start` / `headless` themselves
        out += ['--max-tokens', str(a.max_tokens)]
    if getattr(a, 'max_cost', None):
        out += ['--max-cost', str(a.max_cost)]
    if getattr(a, 'max_weekly', None):
        out += ['--max-weekly', str(a.max_weekly).removesuffix('.0')]
    if getattr(a, 'no_baseline', False):  # passed on to `start` / `headless`, which run the baseline
        out.append('--no-baseline')
    if getattr(a, 'no_review', False):  # the fresh review before done
        out.append('--no-review')
    if getattr(a, 'review_model', None):
        out += ['--review-model', a.review_model]
    if getattr(a, 'pr', False):  # recorded in the lane's state; nightlane opens the PR at the end
        out.append('--pr')
    return out


def first_prompt(a, goal, backend, base):
    start = ' '.join([base, 'start', shlex.quote(goal)] + [shlex.quote(x) for x in lane_args(a)]
                     + ['--backend', backend] + (['--allow-push'] if a.allow_push else []))
    from nightlane import lessons  # lessons from past lanes in this repo, read first
    extra = lessons.prompt_line(goal)
    return PROMPT.format(start=start) + (' ' + extra if extra else '')


def agent_words(a):
    words = shlex.split(a.agent_cmd or config.get('NIGHTLANE_AGENT_CMD') or 'claude')
    if a.model:
        words += ['--model', a.model]
    if a.permission_mode:
        words += ['--permission-mode', a.permission_mode]
    return words


NO_SUGGESTION = 'CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION=false'


def tab_command(a, goal, backend, cwd, base):
    """One shell line for the new tab. NIGHTLANE_BACKEND makes the hooks agree with `start --backend` even when a
    parent terminal's ids leaked into the tab's env (a tmux server started from inside cmux).
    Claude Code's grey suggested next prompt is off in lane tabs. A screen read cannot tell it from a typed
    draft, so finished lane tabs with a suggestion were kept open for hours ("draft in the prompt")."""
    env = f'NIGHTLANE_BACKEND={backend} CLAUDE_CODE_RETRY_WATCHDOG=1 NIGHTLANE_RUN=1 {NO_SUGGESTION}'
    if a.permission_mode:  # `start` records it, so `doctor` can tell a lane that will stop at a prompt
        env += f' NIGHTLANE_PERMISSION_MODE={shlex.quote(a.permission_mode)}'
    from nightlane import launcher, worktree
    env += launcher.export()  # this tab hears when the lane finishes and lands (launcher.py)
    env += worktree.dep_export(cwd)  # the worktree's venv first on PATH (the tab's shell has none activated)
    agent = ' '.join(shlex.quote(w) for w in agent_words(a) + [first_prompt(a, goal, backend, base)])
    return f'cd {shlex.quote(cwd)} && export {env} && exec {agent}'


def launch_path(goal):
    """Where the launch script of a tab lane on `goal` goes: one per goal file, so a rerun overwrites it."""
    from nightlane import core, headless
    return os.path.join(core.STATE_DIR, 'launch', headless.lane_id(goal)[len(headless.PREFIX):] + '.sh')


def write_launch(goal, cmd):
    """The full launch line → a script in the state dir (atomic, owner-only). → its path."""
    path = launch_path(goal)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w') as f:
        f.write(f'#!/bin/sh\n# nightlane run: the launch of the lane on {os.path.basename(goal)} (typed as a short '
                f'line)\n{cmd}\n')
    os.chmod(tmp, 0o700)
    os.replace(tmp, path)
    return path


def launch_line(script):
    """The line typed into the tab. `exec` keeps the old behaviour: the tab's shell becomes the agent."""
    return f'exec sh {shlex.quote(script)}'


START_GRACE = 60  # s after the launch with no lane file → the start failed


def lane_started(goal, since):
    """True when a lane file for `goal` was written at or after `since` (the tab's `start` makes one)."""
    import glob
    import json
    from nightlane import core
    real = os.path.realpath(goal)
    for f in glob.glob(os.path.join(core.STATE_DIR, '*.json')):
        try:
            if os.path.getmtime(f) < since - 5:
                continue
            with open(f) as fh:
                st = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(st, dict) and st.get('goal') and _same_goal(str(st['goal']), st.get('worktree'), real):
            return True
    return False


def _same_goal(lane_goal, worktree, real):
    """The lane's goal is the launched one, or its copy in the lane's worktree (`start` may move a lane into a
    worktree: a real night 1 Dec, a lane ran 12 cycles while status said "not started")."""
    if os.path.realpath(lane_goal) == real:
        return True
    if not worktree:
        return False
    rel = os.path.relpath(os.path.realpath(lane_goal), os.path.realpath(str(worktree)))
    return not rel.startswith('..') and real.endswith(os.sep + rel)


def check_starts(at=None):
    """Tabs `run` launched that have no lane file START_GRACE s later. Each is marked `failed` in the queue
    (so it is reported once) and returned as (tab, entry); a tab whose lane did start is marked `started`."""
    from nightlane import supervisor
    at = at or time.time()
    failed = []
    with supervisor.queue_locked() as q:
        for tab, e in (q.get('tabs') or {}).items():
            if not isinstance(e, dict) or not e.get('launch') or e.get('started') or e.get('failed'):
                continue
            if at - (e.get('ts') or at) < START_GRACE:
                continue
            if lane_started(e.get('goal') or '', e.get('ts') or 0):
                e['started'] = True
                continue
            e['failed'] = int(at)
            failed.append((tab, dict(e)))
    return failed


def failed_start_rows(at=None):
    """`nightlane status --all` rows for tabs whose lane never started (the last 48 h)."""
    from nightlane import core, supervisor
    at = at or time.time()
    try:
        with open(supervisor.QUEUE) as f:
            import json
            tabs = (json.load(f) or {}).get('tabs') or {}
    except (OSError, ValueError):
        return []
    rows = []
    for tab, e in tabs.items():
        if not isinstance(e, dict) or not e.get('failed') or e.get('started') or at - e['failed'] > core.STATUS_RECENT:
            continue
        if lane_started(e.get('goal') or '', e.get('ts') or 0):
            continue  # started late (someone answered a prompt in the tab)
        if not os.path.isfile(str(e.get('goal') or '')):
            continue  # its goal is gone (the worktree was removed after a land): nothing left to look at
        rows.append(f"{'not started':9} {os.path.basename(str(e.get('goal')))}  its {e.get('backend')} tab {tab} "
                    f"wrote no lane file within {START_GRACE} s; look at that tab. Launch: {e.get('launch')}")
    return rows


def headless_argv(a, goal, cwd):
    from nightlane import SAFE_PATH
    argv = [sys.executable, *SAFE_PATH, '-m', 'nightlane', 'headless', goal] + lane_args(a) + ['--cwd', cwd]
    for flag, v in (('--model', a.model), ('--permission-mode', a.permission_mode), ('--agent', a.agent),
                    ('--agent-cmd', a.agent_cmd), ('--fallback-agent', getattr(a, 'fallback_agent', None)),
                    ('--fallback-agent-cmd', getattr(a, 'fallback_agent_cmd', None)),
                    ('--fallback-model', getattr(a, 'fallback_model', None)),
                    ('--review-agent', getattr(a, 'review_agent', None))):
        if v:
            argv += [flag, v]
    if a.allow_push:
        argv.append('--allow-push')
    if getattr(a, 'claude_bg', False):
        argv.append('--claude-bg')
    return argv


def hooks_wired(cwd):
    """True when the Stop hook is wired in the project's or the user's Claude Code settings (None: cannot tell)."""
    from nightlane.init import wired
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


NOT_WIRED = ('not started: the nightlane hooks are not wired for {cwd} and its {local} is in git, so nightlane does not '
             'write there; a tab lane without them stops after cycle 1.\n'
             '         fix: start it with --worktree (the lane\'s own copy gets the hooks), or `nightlane init --global`')


def wire_hooks(cwd, nightlane_checkout, backend, dry, out):
    """A lane is never started where the nightlane hooks are missing. A checkout nightlane made (--worktree) gets
    them in its own settings.local.json (skip-worktree when git tracks it); the user's own checkout gets them when
    that file is not in git (kept out of git, as preflight does); a tracked one there is not written, and a tab lane,
    which would stop after cycle 1, is not started. Headless lanes run without them in the user's checkout, as
    before. → an exit code (0: go on)."""
    from nightlane import init, preflight
    if hooks_wired(cwd) is True:
        # wired by an older nightlane: the hooks added since (a tracked file only in a checkout nightlane made,
        # which marks it skip-worktree below; the owner's own tracked file is left alone)
        found = init.top_up(cwd, dry_run=dry, tracked_ok=nightlane_checkout)
        if found:
            subs, path = found
            if dry:
                print(f"would add the nightlane hooks added since ({', '.join(subs)}) to {path}", file=out)
                return 0
            rel = os.path.relpath(path, cwd)
            if nightlane_checkout and preflight.tracked(cwd, rel):  # the lane's agent must not commit it
                preflight._git_out(cwd, 'update-index', '--skip-worktree', '--', rel)
            from nightlane import supervisor
            supervisor.slog(init.top_up_line(found))
            print(('' if nightlane_checkout else 'fixed: ') + init.top_up_line(found), file=out)
        return 0
    if not nightlane_checkout:
        if backend == 'headless':
            return 0
        if preflight.tracked(cwd):
            print(NOT_WIRED.format(cwd=cwd, local=init.LOCAL), file=out)
            return 2
    whose = "the lane's own " if nightlane_checkout else ''
    if dry:
        print(f'would wire the nightlane hooks into {whose}{init.LOCAL}', file=out)
        return 0
    lines, err = preflight.wire_lane(cwd, whose=whose)
    for line in lines:
        print(('' if nightlane_checkout else 'fixed: ') + line, file=out)
    if err:
        if backend == 'headless':
            print(f'note: could not wire the nightlane hooks: {err}', file=out)
            return 0
        print(f'not started: could not wire the nightlane hooks ({err}), so a tab lane would stop after cycle 1.\n'
              f'         fix: nightlane init {shlex.quote(cwd)}', file=out)
        return 2
    return 0


def record_tab(tab, backend, socket, goal, launch=None):
    """queue.json `tabs[<id>]`: which backend hosts a tab, for the supervisor's `bk()` (U7 Learned). `launch`:
    the launch script; the supervisor checks that such a tab writes its lane file (`check_starts`)."""
    from nightlane import supervisor
    e = {'backend': backend, 'socket': socket, 'goal': goal, 'ts': int(time.time())}
    if launch:
        e['launch'] = launch
    with supervisor.queue_locked() as q:
        q.setdefault('tabs', {})[tab] = e


def _common_dir(d):
    """The git common dir of `d` (the same for a repo and all its worktrees), else None."""
    c = git_out(['rev-parse', '--git-common-dir'], d)
    return os.path.realpath(os.path.join(d, c)) if c else None


def project_lane_live(cwd):
    """Is a lane of this repo (its checkout or any of its worktrees) live or held?"""
    from nightlane import core
    mine = _common_dir(cwd)
    if not mine:
        return False
    for f in sorted(glob.glob(os.path.join(core.STATE_DIR, '*.json'))):
        try:
            with open(f) as fh:
                st = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(st, dict) or st.get('status') not in core.LIVE + core.HELD:
            continue
        where = st.get('cwd') or st.get('repo') or (os.path.dirname(str(st['goal'])) if st.get('goal') else None)
        if where and os.path.isdir(str(where)) and _common_dir(str(where)) == mine:
            return True
    return False


def manager_registered():
    try:
        from nightlane import supervisor
        return bool(supervisor.manager_tabs(supervisor.jload(supervisor.QUEUE, {})))  # any project's manager
    except Exception:
        return False


def dry_summary(a, goal, cwd, backend, wt, name=None, hooks=False):
    """The five lines a dry run prints — lane, branch, deadline, mode, backend + what it would do."""
    from nightlane import core, headless
    lane = name if backend != 'headless' else headless.lane_id(goal)
    rel = os.path.relpath(goal, cwd)  # the goal inside the lane's folder; the branch line names that folder
    rel = trust.short(goal) if rel.startswith('..') else rel
    if wt:
        new = {'reuse': 'its existing', 'checkout': 'a new', 'create': 'a new'}[wt['action']]
        branch = f"{wt['branch']}, in {new} worktree {trust.short(wt['path'])} (your checkout is not touched)"
    else:
        branch = f"{git_out(['rev-parse', '--abbrev-ref', 'HEAD'], cwd) or '?'}, in {trust.short(cwd)} (your own checkout)"
    if a.for_:
        end = core.now() + core.dt.timedelta(seconds=core.duration_secs(a.for_))
        deadline = f"{a.for_} after the start (about {end:%H:%M} if it starts now)"
    else:
        deadline = a.until or f'{core.DEFAULT_UNTIL} (the default; change it with --until or --for)'
    mode = (f'--permission-mode {a.permission_mode}' if a.permission_mode
            else 'none (see the warning above)' if (a.agent or 'claude') == 'claude' else 'the agent\'s own')
    first = 'wire the nightlane hooks, then ' if hooks else ''
    if backend == 'headless':
        does = f'would {first}start a detached runner (the log goes to the state folder); --verbose shows the command'
    else:
        does = (f'would {first}open a {backend} tab "{name}" and start {(a.agent_cmd or "claude").split()[0]} in it; '
                f'--verbose shows the command')
    return [f'lane:      {lane} (goal {rel})', f'branch:    {branch}', f'deadline:  {deadline}',
            f'mode:      {mode}', f'backend:   {backend}: {does}']


def adopt_manager(out, lane=None, dry=False):
    """This tab takes finished lanes' hand-offs when no live manager tab is set (one line, or nothing)."""
    try:
        from nightlane import supervisor
        line = supervisor.adopt_manager(lane=lane, dry=dry,  # a terminal is asked once about a take-over
                                        ask=supervisor.ask_yes if supervisor.can_ask() else None)
    except Exception as e:  # the lane matters more than the manager pointer
        line = f'note: could not make this tab the manager: {e}'
    if line:
        print(line, file=out)


def dry_manager(out, cwd, lane=None):
    """A dry run names the manager hand-over only when it matters — another lane of this repo is
    live, or a manager tab is registered (and gone). On a first run with nothing else going on it says nothing."""
    if project_lane_live(cwd) or manager_registered():
        adopt_manager(out, lane, dry=True)


def not_answering(b):
    """Why tab backend `b` does not answer (its ping fails with the backend down, e.g. Connection refused), or None
    when it answers or only refuses this process (an answering backend with a real error is no outage). A program
    that cannot be run at all is no outage either: it never answers, so a lane waiting for it would wait for nothing."""
    from nightlane import supervisor
    try:
        state, why = supervisor.backend_answer(b)
    except Exception:  # noqa: BLE001  a ping that breaks says nothing about an outage
        return None
    if state != 'down' or why == backends.down_reason(None, missing=True):
        return None
    return why or 'no answer'


def tab_record(name, b, env=None):
    """The `wants_tab` record of a lane that runs headless only because tab backend `name` did not answer: the
    backend, its socket and the caller's workspace (cmux), as `open_moved_back` reads them from an old tab."""
    env = os.environ if env is None else env
    socket = getattr(b, 'socket', None)
    if name == 'herdr' and not socket:
        from nightlane.backends.herdr import socket_from_env
        socket = socket_from_env()
    ws = (env.get('CMUX_WORKSPACE_ID') or None) if name == 'cmux' and inside(env) == 'cmux' else None
    return {'backend': name, 'backend_socket': socket, 'workspace': ws}


def outage_line(name, why, untrusted=None):
    """`untrusted`: the lane's folder when Claude Code has never trusted it. The supervisor moves such a lane only
    once it is trusted (a tab there would wait on the trust prompt), so the line says what to do."""
    line = (f'{name} did not answer ({why}), so this lane runs headless and moves into a {name} tab once {name} '
            f'answers again')
    if not untrusted:
        return line + '.'
    return (line + f' and Claude Code trusts {trust.short(untrusted)} (a tab there would wait on "Do you trust the '
            f'files in this folder?").\n         open it once by hand: cd {shlex.quote(untrusted)} && claude, answer '
            f'Yes, then /exit.')


def run_headless(a, goal, cwd, out, wants=None):
    """Start the detached runner. `wants`: the lane's `wants_tab` record (headless only because its tab backend
    did not answer), handed to the runner in headless.WANTS_TAB_ENV."""
    from nightlane import core, headless
    if a.foreground:
        argv = headless_argv(a, goal, cwd)
        return headless.cli(argv[argv.index('headless') + 1:], out)
    lane = headless.lane_id(goal)
    old = core.load(lane)
    if old and old.get('status') in core.LIVE + core.HELD and headless.runner_state(old, lane) != 'dead':
        print(f"already running: {goal} (lane {lane}, pid {old['runner_pid']}) — "
              f"`NIGHTLANE_LANE={lane} nightlane stop` first", file=out)
        return 1
    from nightlane import launcher
    me = launcher.from_env()
    if me:  # the runner's `start` keeps this tab, which hears when the lane finishes and lands
        os.environ[launcher.ENV] = json.dumps(me)
    os.environ[headless.WANTS_TAB_ENV] = json.dumps(wants)  # null: a lane chosen headless drops an old record
    try:
        p, logp = headless.spawn(headless_argv(a, goal, cwd), cwd, lane)
    finally:
        os.environ.pop(headless.WANTS_TAB_ENV, None)
    time.sleep(0.5)
    if p.poll() not in (None, 0):
        print(f'the headless runner exited at once (code {p.returncode}); see {logp}', file=out)
        return 1
    adopt_manager(out, lane)
    bg = getattr(a, 'claude_bg', False)
    print(f'nightlane: {"claude-bg" if bg else "headless"} lane {lane} started (pid {p.pid}), detached.\n'
          f'  log:     {logp}\n'
          + (f'  watch:   each cycle is a `claude --bg` session; `NIGHTLANE_LANE={lane} nightlane status` shows '
             f'`claude attach <id>`\n' if bg else '')
          + f'  control: NIGHTLANE_LANE={lane} nightlane status|pause|unpause|stop\n'
          f'  report:  nightlane report', file=out)
    _news_line(out)
    return 0


def _news_line(out):
    from nightlane import launcher
    line = launcher.run_line()
    if line:
        print(line, file=out)


def say_trust(path, out, dry=False):
    """Mark nightlane's own worktree `path` trusted in Claude Code, saying so in one line BEFORE
    ~/.claude.json is edited (which file, one key, where the backup goes). A dry run only returns that line."""
    cfg = trust.config_path()
    what = f'{trust.short(cfg)} (one key; backup: {trust.short(cfg + ".nightlane-bak")})'
    if dry:
        if not os.path.exists(cfg):
            return f'would not mark {trust.short(path)} trusted: no Claude Code settings file at {trust.short(cfg)} ' \
                   f'(start claude once first)'
        return f'would trust {trust.short(path)} in Claude Code: would edit {what}'
    if os.path.exists(cfg):
        print(f'trusting {trust.short(path)} in Claude Code: editing {what}', file=out, flush=True)
    changed, why = trust.mark_trusted(path)
    if not changed:
        print(f'could not mark {trust.short(path)} trusted: {why}', file=out)
    return None


def cli(argv, out=None):
    out = out or sys.stdout
    from nightlane import core
    p = core.Parser(prog='nightlane run', description=(
        'Open a new tab (cmux, tmux, herdr) or a detached headless runner and launch a lane on a goal file.'))
    core.add_limit_args(p)
    p.add_argument('--backend', choices=CHOICES, default=None,
                   help='default: NIGHTLANE_BACKEND, else the terminal you are in, else headless')
    p.add_argument('--model', default=None, help='passed to the agent as --model')
    p.add_argument('--permission-mode', default=None,
                   help='passed to the agent as --permission-mode; an unattended lane stops at every permission '
                        'prompt without one (auto; acceptEdits; bypassPermissions only in a sandbox)')
    p.add_argument('--agent', choices=agents.NAMES, default=None,
                   help='the agent CLI: claude (default), codex or gemini (headless only)')
    p.add_argument('--agent-cmd', default=None, help='the agent command (default: claude, or NIGHTLANE_AGENT_CMD)')
    p.add_argument('--allow-push', action='store_true',
                   help='let the lane `git push`; by default the never-push guard (hook-bash) denies it')
    p.add_argument('--pr', action='store_true',
                   help='at the end (ready to merge or partial) nightlane pushes the branch and opens a draft PR; '
                        'the agent itself still may not push')
    p.add_argument('--cwd', default=None, help='the repo to work in (default: the current directory)')
    p.add_argument('--no-baseline', action='store_true',
                   help="don't run the goal's Verify-all once at the start to learn which tests already fail "
                        "(config: baseline = off)")
    core.add_budget_args(p)
    agents.add_fallback_args(p)
    from nightlane import review
    review.add_args(p)
    p.add_argument('--worktree', action='store_true',
                   help='work in a separate git worktree on branch nightlane/<goal>; your checkout is not touched')
    p.add_argument('--branch', default=None, help='with --worktree: the branch (default: nightlane/<goal>)')
    p.add_argument('--worktree-dir', default=None,
                   help='with --worktree: where to put it (default: <state>/worktrees/<repo>-<goal>)')
    p.add_argument('--worktree-copy', nargs='+', action='extend', default=[], metavar='GLOB',
                   help='with --worktree: bring untracked build inputs into it (files copied, dirs such as '
                        'node_modules symlinked), e.g. --worktree-copy .env node_modules')
    p.add_argument('--allow-protected', action='store_true',
                   help='start a lane without --worktree even on a protected branch (main, master, or '
                        'NIGHTLANE_PROTECTED_BRANCHES)')
    p.add_argument('--name', default=None, help='tab name (default: nightlane <goal>)')
    p.add_argument('--foreground', action='store_true', help='headless only: run here instead of detaching')
    p.add_argument('--dry-run', action='store_true',
                   help='print what would start (lane, branch, deadline, mode, backend), start nothing')
    p.add_argument('--verbose', action='store_true',
                   help='with --dry-run: also print the full command and the worktree/hooks details')
    p.add_argument('--deps-said', action='store_true', help=argparse.SUPPRESS)  # set by the one-command start
    p.add_argument('--worktree-new', action='store_true', help=argparse.SUPPRESS)  # the start just made it
    a = p.parse_args(argv)
    goal = os.path.abspath(a.goal)
    if not os.path.exists(goal):
        print(f'goal file missing: {goal}', file=out)
        return 2
    if os.path.isdir(goal):  # bug-bash: not "would open a tab" for a folder
        print(f'{goal} is a folder, not a goal file (nightlane plan "<idea>" writes one)', file=out)
        return 2
    from nightlane import goalfile, plancheck  # a goal straight from the template never runs (dry run too)
    try:
        with open(goal, encoding='utf-8', errors='replace') as f:
            hit = plancheck.placeholder(f.read())
    except OSError:
        hit = None
    if hit:
        print(plancheck.placeholder_text(goal, hit), file=out)
        return 2
    gp = goalfile.parse_goal(goal)  # bug-bash: a goal with no unit lines gives a lane nothing to do
    if not (gp or {}).get('units'):
        print(f'no units in {goal}: a unit line looks like `- [ ] U1 <what>` '
              '(nightlane plan "<idea>" writes a goal file)', file=out)
        return 2
    if a.for_ is not None:
        from nightlane import core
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
    # A dry run keeps the detail lines for --verbose; its summary says the same in five lines
    detail = io.StringIO() if a.dry_run else out
    wt, home = None, cwd  # home: the user's checkout (a dry run's worktree does not exist yet)
    src_goal = goal
    if a.worktree:
        from nightlane import worktree
        wt = worktree.plan(goal, cwd, a.branch, a.worktree_dir)
        why = None if 'error' in wt else worktree.takeover(wt, goal, a.worktree_dir)  # before anything is checked out (issue #2)
        if why:
            print(why, file=out)
            return 2
        if not a.dry_run and 'error' not in wt:
            wt = worktree.ensure(goal, cwd, a.branch, a.worktree_dir)
        if 'error' in wt:
            print(f"worktree: {wt['error']}", file=out)
            return 2
        verb = {'reuse': 'reusing', 'checkout': 'checking out', 'create': 'creating'}[wt['action']]
        if a.worktree_new and wt['action'] == 'reuse':  # made a moment ago by the same command
            verb = 'created'
        if a.dry_run:
            verb = 'would be ' + verb
        print(f"worktree: {wt['path']} on branch {wt['branch']} ({verb}"
              + (f"; copied {', '.join(wt['copied'])}" if wt.get('copied') else '') + ')', file=detail)
        if a.worktree_copy:
            cp = worktree.copy_inputs(wt['repo'], wt['path'], a.worktree_copy, dry=a.dry_run)
            if 'error' in cp:
                print(f"worktree: {cp['error']}", file=out)
                return 2
            for line in worktree.describe_copy(cp, dry=a.dry_run):
                print(line, file=detail)
        # node_modules / .venv / vendor/bundle cloned in (after --worktree-copy, which wins: it symlinks)
        res = {} if a.dry_run else worktree.bring_deps(wt['repo'], wt['path'])
        if a.deps_said and not res.get('error'):  # the one-command start's plan block already said it
            res = {}
        said = worktree.describe_deps(res) if res else None
        if said:
            print(f'deps: {said}', file=out)
        wt = dict(wt)
        cwd, goal = wt['path'], wt['goal'] or goal
    # --dry-run prints every warning a real run would; it only skips the actions
    warns = []  # a dry run prints them right under its first line, a real run here
    if not a.permission_mode and (a.agent or 'claude') == 'claude':
        warns.append(NO_MODE)
    checked = goal if os.path.exists(goal) else src_goal  # a dry run's worktree does not exist yet
    if goal_untracked(checked):
        warns.append(UNTRACKED.format(q=shlex.quote(os.path.relpath(checked))))
    if not a.dry_run:
        for w in warns:
            print(w, file=out)
    bg = backend == 'claude-bg'  # the headless runner, each cycle a `claude --bg` session
    if bg:
        from nightlane.backends import claude_bg
        why = claude_bg.run_refusal(a, cwd, out, a.dry_run)
        if why:
            print(why, file=out)
            return 2
        backend, a.claude_bg = 'headless', True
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
    from nightlane import core, headless
    hit = core.lane_in_the_way(goal, cwd, me=headless.lane_id(goal) if backend == 'headless' else None)
    if hit:  # one live lane per goal file and per worktree
        print(core.lane_in_the_way_text(hit), file=out)
        return 2
    claude = (a.agent or 'claude') == 'claude' \
        and os.path.basename(shlex.split(a.agent_cmd or 'claude')[0]) == 'claude'
    wants, outage, here = None, None, inside()
    if backend == 'headless' and a.backend == 'headless' and here and claude and not a.foreground \
            and not a.dry_run:
        # typed from inside a tab backend: headless only because that backend does not answer (22 Dec: managers
        # reran with --backend headless during a cmux outage, and their lanes stayed out of sight)
        tb = backends.get(here)
        outage = not_answering(tb)
        if outage:
            wants = tab_record(here, tb)
    kept = None
    if backend == 'headless' and not wants and claude and not a.foreground and not a.dry_run:
        # a rerun of the same live lane (doctor's fix for a dead runner) continues it: headless only because its
        # tab backend did not answer, it keeps its record and still comes into a tab (R7)
        old = core.load(headless.lane_id(goal)) or {}
        if old.get('status') in core.LIVE + core.HELD and isinstance(old.get(headless.WANTS_TAB), dict) \
                and old[headless.WANTS_TAB].get('backend'):
            wants = kept = old[headless.WANTS_TAB]
    hooks = False
    if claude:
        if wants:  # it moves into a tab later, and a tab lane without the Stop hook stops after cycle 1: wire as one
            said = io.StringIO()
            if wire_hooks(cwd, a.worktree, wants['backend'], a.dry_run, said):
                wants = None  # cannot be wired here (a tracked settings file): it runs headless for good
            else:
                out.write(said.getvalue())
        rc = wire_hooks(cwd, a.worktree, backend, a.dry_run, detail)
        if rc:
            if detail is not out:
                out.write(detail.getvalue())
            return rc
        hooks = detail is not out and 'would wire' in detail.getvalue()
    if backend == 'headless':
        if a.dry_run:
            print('dry run: nothing started; drop --dry-run to start this detached headless runner', file=out)
            for w in warns:
                print(w, file=out)
            for line in dry_summary(a, goal, cwd, backend, wt, hooks=hooks):
                if getattr(a, 'claude_bg', False):  # the runner is headless, the cycles are bg sessions
                    line = line.replace('backend:   headless', 'backend:   claude-bg (experimental, on the headless runner)', 1)
                print(line, file=out)
            dry_manager(out, home, headless.lane_id(goal))
            if a.verbose:
                out.write(detail.getvalue())
                print(f'backend: {"claude-bg" if getattr(a, "claude_bg", False) else "headless"} (detached{"" if not a.foreground else ": no, foreground"})\n'
                      f'command: {" ".join(shlex.quote(w) for w in headless_argv(a, goal, cwd))}', file=out)
            return 0
        if wants:
            if a.worktree:  # nightlane's own checkout: trusted now, so its later tab does not wait on the prompt
                say_trust(cwd, out)
            if kept:
                name = kept['backend']
                print(f'this lane runs headless only because {name} did not answer when it started, so it moves into '
                      f'a {name} tab once {name} answers', file=out)
            else:
                print(outage_line(here, outage, None if trust.trusted(cwd) else cwd), file=out)
        elif outage or kept:  # it wanted a tab, but cannot have one here: say so, never drop its record silently
            why = (f'{here} did not answer ({outage}), so this lane runs headless' if outage else
                   f'this lane ran headless only because {kept["backend"]} did not answer')
            print(f'{why}, and it stays headless: nightlane '
                  f'cannot wire its hooks for {cwd}, and a tab lane without them stops after cycle 1.\n'
                  f'         fix: start it with --worktree, or `nightlane init --global`', file=out)
        return run_headless(a, goal, cwd, out, wants=wants)
    cmd = tab_command(a, goal, backend, cwd, base_command())
    name = tabname.tab_name(backend, goal, cwd, a.name)
    claude_tab = (a.agent or 'claude') == 'claude' \
        and os.path.basename(shlex.split(a.agent_cmd or 'claude')[0]) == 'claude'
    untrusted = claude_tab and not trust.trusted(cwd)
    trust_line = None
    if untrusted and a.worktree:  # only the checkout nightlane made; the user's own folder stays their call
        trust_line = say_trust(cwd, out, dry=a.dry_run)
        untrusted = False if a.dry_run else not trust.trusted(cwd)
    if a.dry_run:
        print(f'dry run: nothing started; drop --dry-run to open this {backend} tab', file=out)
        for w in warns:
            print(w, file=out)
        for line in dry_summary(a, goal, cwd, backend, wt, name=name, hooks=hooks):
            print(line, file=out)
        if trust_line:
            print(trust_line, file=out)
        dry_manager(out, home)
        if a.verbose:
            out.write(detail.getvalue())
            print(f'backend: {backend}\ntab:     {name}\n'
                  f'typed:   {launch_line(launch_path(goal))}  (runs the command below, written to that script)\n'
                  f'command: {cmd}', file=out)
        return 0
    b = backends.get(backend)
    try:
        script = write_launch(goal, cmd)
    except OSError as e:
        print(f'could not write the launch script {launch_path(goal)}: {e}', file=out)
        return 1
    tab = b.new_tab(cwd=cwd, command=launch_line(script), name=name, description=tabname.description(goal, cwd))
    if not tab:
        why = not_answering(b)
        if why:  # the terminal is down, not the lane: run it headless now, into a tab once the terminal answers
            print(outage_line(backend, why, cwd if untrusted else None), file=out)
            return run_headless(a, goal, cwd, out, wants=tab_record(backend, b))
        if getattr(b, 'down', None) == backends.down_reason(None, missing=True):
            print(f'could not open a {backend} tab: the {backend} program was not found (is it installed and on '
                  f'PATH?). `--dry-run` shows the command.', file=out)
            return 1
        print(f'could not open a {backend} tab: {backend} answers but opened none. '
              f'`--dry-run` shows the command.', file=out)
        return 1
    if untrusted:  # only now: a lane that fell back to headless above never sees this prompt
        print(f'warning: Claude Code has never trusted {cwd}, so the tab opens on "Do you trust the files in this '
              f'folder?" and the lane waits there until someone answers.\n         {trust.hint(cwd)}', file=out)
    socket = getattr(b, 'socket', None)
    if backend == 'herdr' and not socket:
        from nightlane.backends.herdr import socket_from_env
        socket = socket_from_env()
    try:
        record_tab(tab, backend, socket, goal, launch=script)
    except Exception as e:  # the lane still runs; only the supervisor's no-config lookup is lost
        print(f'note: could not record the tab in the supervisor queue: {e}', file=out)
    adopt_manager(out, tab)
    print(f'nightlane: opened {backend} tab {tab} ({name}); the lane starts there with cycle 1.\n'
          f'  status: nightlane status --all\n  report: nightlane report', file=out)
    _news_line(out)
    if backend == 'tmux' and not inside() and hasattr(b, 'server_args'):
        print(f'  attach: {" ".join(["tmux"] + b.server_args() + ["attach"])}', file=out)
    return 0
