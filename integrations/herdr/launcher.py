#!/usr/bin/env python3
"""autopilot herdr plugin: a thin launcher between herdr and the `autopilot` CLI (stdlib only).

  launcher.py open <entry>   (an action) open the plugin's <entry> popup through $HERDR_BIN_PATH
  launcher.py run            (the popup) pick a goal file in the focused pane's repo, `autopilot run --backend herdr`
  launcher.py status|report  (the popup) show `autopilot status --all` / `autopilot report`
  launcher.py verify         (the popup) pick a goal file, show `autopilot verify <goal> --repo <repo>`
  launcher.py event          (the [[events]] hook) a pane turned blocked/idle/done → `autopilot supervisor kick`

herdr runs plugin commands from the plugin directory, so the repo comes from HERDR_PLUGIN_CONTEXT_JSON
(focused_pane_cwd, then workspace_cwd). AUTOPILOT_BIN overrides the program (e.g. "python3 -m autopilot").
Extra `run` flags: the first line of $HERDR_PLUGIN_CONFIG_DIR/run-args (default: DEFAULT_RUN_ARGS).
"""
import glob, json, os, shlex, shutil, subprocess, sys

PLUGIN_ID = 'autopilot'
ENTRIES = ('run', 'status', 'report', 'verify')
DEFAULT_RUN_ARGS = '--for 8h --permission-mode acceptEdits'
GOAL_GLOBS = ('.claude/plans/active/AUTOPILOT*.md', 'docs/AUTOPILOT*.md', 'AUTOPILOT*.md', 'goals/*.md')
INSTALL_HINT = ('the autopilot CLI is not on PATH. Install it (pipx install <path or URL of the autopilot repo>), '
                'or set AUTOPILOT_BIN, e.g. "python3 -m autopilot", in the environment herdr starts from.')


def autopilot_cmd(env, which=shutil.which):
    """The argv prefix that runs the autopilot CLI, or None."""
    if env.get('AUTOPILOT_BIN'):
        return shlex.split(env['AUTOPILOT_BIN'])
    found = which('autopilot')
    if found:
        return [found]
    for p in ('~/.local/bin/autopilot', '/opt/homebrew/bin/autopilot', '/usr/local/bin/autopilot'):
        p = os.path.expanduser(p)  # herdr may start with a short PATH that misses pipx's bin dir
        if os.access(p, os.X_OK):
            return [p]
    return None


def context(env):
    try:
        ctx = json.loads(env.get('HERDR_PLUGIN_CONTEXT_JSON') or '{}')
        return ctx if isinstance(ctx, dict) else {}
    except ValueError:
        return {}


def repo_dir(env):
    """The focused pane's repo (git top level when there is one); never the plugin directory."""
    ctx = context(env)
    cwd = ctx.get('focused_pane_cwd') or ctx.get('workspace_cwd') or env.get('AUTOPILOT_HERDR_CWD')
    if not cwd or not os.path.isdir(cwd):
        return None
    try:
        top = subprocess.run(['git', '-C', cwd, 'rev-parse', '--show-toplevel'], capture_output=True, text=True,
                             timeout=10)
        if top.returncode == 0 and top.stdout.strip():
            return top.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return cwd


def goals(root):
    """Goal files under root, newest first (PROGRESS files are not goals)."""
    seen, out = set(), []
    for pat in GOAL_GLOBS:
        for p in glob.glob(os.path.join(root, pat)):
            rp = os.path.realpath(p)
            if rp in seen or p.endswith('-PROGRESS.md') or not os.path.isfile(p):
                continue
            seen.add(rp)
            out.append(p)
    return sorted(out, key=lambda p: (-os.path.getmtime(p), p))


def run_args(env):
    path = os.path.join(env.get('HERDR_PLUGIN_CONFIG_DIR') or '', 'run-args')
    try:
        with open(path) as f:
            for line in f:
                if line.strip() and not line.lstrip().startswith('#'):
                    return line.strip()
    except OSError:
        pass
    return DEFAULT_RUN_ARGS


def ask(prompt, inp, out, default=''):
    out.write(prompt)
    out.flush()
    line = inp.readline()
    if not line:  # EOF: no keyboard (a test, or herdr closed the popup)
        out.write('\n')
        return default
    return line.strip() or default


def pick_goal(root, inp, out):
    found = goals(root)
    if not found:
        out.write(f'No goal file in {root}.\nCreate one with:  autopilot init {root}\n')
        return None
    for i, p in enumerate(found, 1):
        out.write(f'  {i}) {os.path.relpath(p, root)}\n')
    choice = ask(f'goal [1-{len(found)}, Enter = 1]: ', inp, out, '1')
    if choice.isdigit() and 1 <= int(choice) <= len(found):
        return found[int(choice) - 1]
    path = os.path.join(root, os.path.expanduser(choice))
    if os.path.isfile(path):
        return path
    out.write(f'not a goal: {choice}\n')
    return None


def show(cmd, root, out, runner):
    out.write('$ ' + ' '.join(shlex.quote(c) for c in cmd) + '\n')
    out.flush()
    try:
        p = runner(cmd, cwd=root, capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError) as e:
        out.write(f'autopilot plugin: could not run it: {e}\n')
        return 1
    out.write(p.stdout or '')
    out.write(p.stderr or '')
    return p.returncode


def entry(name, env, inp, out, runner=subprocess.run, which=shutil.which):
    base = autopilot_cmd(env, which)
    if base is None:
        out.write('autopilot plugin: ' + INSTALL_HINT + '\n')
        return 127
    root = repo_dir(env)
    if name in ('run', 'verify') and not root:
        out.write('autopilot plugin: herdr gave no pane directory, so there is no repo to work in.\n')
        return 2
    if name == 'status':
        return show(base + ['status', '--all'], root, out, runner)
    if name == 'report':
        return show(base + ['report'], root, out, runner)
    out.write(f'repo: {root}\n')
    goal = pick_goal(root, inp, out)
    if not goal:
        return 2
    if name == 'verify':
        return show(base + ['verify', goal, '--repo', root], root, out, runner)
    extra = ask(f'run flags [Enter = {run_args(env)}]: ', inp, out, run_args(env))
    return show(base + ['run', goal, '--backend', 'herdr', '--cwd', root] + shlex.split(extra), root, out, runner)


KICK_ON = ('blocked', 'idle', 'done')


def event(env, out, runner=subprocess.run, which=shutil.which):
    """The `pane.agent_status_changed` hook: kick the supervisor when a pane settles or asks for input. herdr fires
    it for every pane, so `supervisor kick` itself ignores panes that are not a live lane's. Silent, always 0."""
    try:
        ev = json.loads(env.get('HERDR_PLUGIN_EVENT_JSON') or '{}')
    except ValueError:
        return 0
    data = ev.get('data') if isinstance(ev, dict) and isinstance(ev.get('data'), dict) else {}
    pane, status = data.get('pane_id') or env.get('HERDR_PANE_ID'), data.get('agent_status')
    if not pane or status not in KICK_ON:
        return 0
    base = autopilot_cmd(env, which)
    if base is None:
        return 0
    try:
        runner(base + ['supervisor', 'kick', pane, status], capture_output=True, text=True, timeout=30,
               stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        pass
    return 0


def open_popup(name, env, out, runner=subprocess.run):
    herdr = env.get('HERDR_BIN_PATH') or shutil.which('herdr') or 'herdr'
    cmd = [herdr, 'plugin', 'pane', 'open', '--plugin', env.get('HERDR_PLUGIN_ID') or PLUGIN_ID, '--entrypoint', name]
    try:
        p = runner(cmd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        out.write(f'autopilot plugin: could not open the {name} popup: {e}\n')
        return 1
    if p.returncode != 0:
        out.write((p.stdout or '') + (p.stderr or ''))
    return p.returncode


def main(argv=None, env=None, inp=None, out=None, runner=subprocess.run):
    argv = sys.argv[1:] if argv is None else argv
    env = os.environ if env is None else env
    inp, out = inp or sys.stdin, out or sys.stdout
    if argv == ['event']:
        return event(env, out, runner)
    if len(argv) == 2 and argv[0] == 'open' and argv[1] in ENTRIES:
        return open_popup(argv[1], env, out, runner)
    if len(argv) != 1 or argv[0] not in ENTRIES:
        out.write(__doc__)
        return 2
    rc = entry(argv[0], env, inp, out, runner)
    if env.get('HERDR_PLUGIN_ENTRYPOINT_ID'):  # a popup closes when we exit: keep the output on screen
        ask(f'\n[exit {rc}] press Enter to close ', inp, out)
    return rc


if __name__ == '__main__':
    sys.exit(main())
