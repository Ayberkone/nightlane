"""`autopilot init` (v3 U9a): wire autopilot into a project without touching anything that is already there.

- Merges the autopilot hooks into `.claude/settings.json` (or `~/.claude/settings.json` with --global).
  Our hook groups are *appended* to each event; existing hooks (a LifeOS/PAI-style setup, formatters, guards…)
  are never edited, removed or reordered. An existing statusLine is kept.
- Idempotent: a hook that is already wired (any spelling — console script, `-m autopilot`, the old
  `hooks/autopilot.py` shim) is not added again, so running init twice changes nothing.
- Backs the old file up next to it (`settings.json.autopilot-bak-<stamp>`) before the first change.
- Refuses to touch a settings file that is not valid JSON, so a hand-edited file is never clobbered.
- Writes a goal template + PROGRESS file (never overwriting) and a .gitignore line for the backups.
"""
import argparse, json, os, re, shlex, shutil, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, 'templates', 'goal-template.md')
BACKUP_GLOB = '.claude/settings.json.autopilot-bak-*'

# (event, matcher or None, the autopilot sub-command, the token that identifies it in an existing command)
HOOKS = (
    ('PreToolUse', 'Agent|Task|Workflow', 'hook-agent', 'hook-agent'),
    ('PreToolUse', 'Bash', 'hook-bash', 'hook-bash'),  # v3 U19a never-push guard
    ('PostToolUse', '*', 'hook-tool', 'hook-tool'),
    ('UserPromptSubmit', None, 'hook-prompt', 'hook-prompt'),
    ('UserPromptSubmit', None, 'supervisor ensure', 'ensure'),
    ('Stop', None, 'hook-stop', 'hook-stop'),
    ('StopFailure', None, 'hook-stopfail', 'hook-stopfail'),
    ('Notification', None, 'hook-notify', 'hook-notify'),
)


def base_command():
    """How a hook should call autopilot: the console script when it is on PATH, else this interpreter + package."""
    exe = shutil.which('autopilot')
    if exe:
        return shlex.quote(os.path.abspath(exe))
    parent = os.path.dirname(HERE)
    return f'PYTHONPATH={shlex.quote(parent)} {shlex.quote(sys.executable)} -m autopilot'


def _commands(groups):
    for g in groups if isinstance(groups, list) else []:
        for h in (g.get('hooks') if isinstance(g, dict) else None) or []:
            if isinstance(h, dict) and isinstance(h.get('command'), str):
                yield h['command']


def is_ours(command, token):
    """True when `command` already runs autopilot's `token` hook (any install style)."""
    return 'autopilot' in command and re.search(r'(?<![\w-])' + re.escape(token) + r'(?![\w-])', command) is not None


def wired(settings):
    """{sub-command: bool} — which autopilot hooks this settings dict already runs (also used by `doctor`)."""
    hooks = settings.get('hooks') if isinstance(settings.get('hooks'), dict) else {}
    return {sub: any(is_ours(c, tok) for c in _commands(hooks.get(ev))) for ev, _m, sub, tok in HOOKS}


def merge(settings, base, statusline=True):
    """Return (new settings, list of human-readable changes). `settings` is not mutated."""
    out = json.loads(json.dumps(settings))
    if out.get('hooks') is None:
        out['hooks'] = {}
    if not isinstance(out['hooks'], dict):
        raise ValueError('"hooks" is not an object')
    changes = []
    for ev, matcher, sub, tok in HOOKS:
        groups = out['hooks'].setdefault(ev, [])
        if not isinstance(groups, list):
            raise ValueError(f'"hooks.{ev}" is not a list')
        if any(is_ours(c, tok) for c in _commands(groups)):
            continue
        hook = {'type': 'command', 'command': f'{base} {sub}'}
        # one group per (event, matcher) for autopilot's own entries, appended after everything the owner already has
        mine = next((g for g in groups if isinstance(g, dict) and g.get('_autopilot')
                     and g.get('matcher') == matcher), None)
        if mine is None:
            mine = {'matcher': matcher, 'hooks': []} if matcher else {'hooks': []}
            mine['_autopilot'] = True
            groups.append(mine)
        mine['hooks'].append(hook)
        changes.append(f'+ hooks.{ev}: {sub}')
    for groups in out['hooks'].values():  # the marker is only for this merge pass, never written
        for g in groups if isinstance(groups, list) else []:
            if isinstance(g, dict):
                g.pop('_autopilot', None)
    if statusline:
        if 'statusLine' not in out:
            out['statusLine'] = {'type': 'command', 'command': f'{base} statusline'}
            changes.append('+ statusLine: autopilot statusline (5h/7d limit meters)')
        elif 'autopilot' not in json.dumps(out['statusLine']):
            changes.append('= statusLine kept (yours); `autopilot statusline` adds limit meters if you want them')
    return out, changes


def _write(path, text):
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    tmp = f'{path}.autopilot-tmp'
    with open(tmp, 'w') as f:
        f.write(text)
    os.replace(tmp, path)


def init_settings(path, base, statusline=True, dry_run=False):
    """Returns (exit code, lines to print)."""
    old_text = None
    settings = {}
    if os.path.exists(path):
        with open(path) as f:
            old_text = f.read()
        if old_text.strip():
            try:
                settings = json.loads(old_text)
            except ValueError as e:
                return 1, [f'{path} is not valid JSON ({e}); fix it first — nothing was changed']
            if not isinstance(settings, dict):
                return 1, [f'{path} is not a JSON object; nothing was changed']
    try:
        new, changes = merge(settings, base, statusline)
    except ValueError as e:
        return 1, [f'{path}: {e}; nothing was changed']
    real = [c for c in changes if not c.startswith('=')]
    if not real:
        return 0, [f'{path}: autopilot hooks already wired, nothing to do'] + changes
    lines = [f'{path}:'] + ['  ' + c for c in changes]
    if dry_run:
        return 0, lines + ['  (dry run: nothing written)']
    if old_text is not None:
        bak = f"{path}.autopilot-bak-{time.strftime('%Y%m%d-%H%M%S')}"
        n = 1
        while os.path.exists(bak):
            bak = f"{path}.autopilot-bak-{time.strftime('%Y%m%d-%H%M%S')}-{n}"
            n += 1
        with open(bak, 'w') as f:
            f.write(old_text)
        lines.append(f'  backup: {bak}')
    _write(path, json.dumps(new, indent=2, ensure_ascii=False) + '\n')
    return 0, lines


def init_goal(root, name, dry_run=False):
    from autopilot import config
    goal_dir = config.get('AUTOPILOT_GOAL_DIR', '.claude/plans/active')
    goal = os.path.join(root, os.path.expanduser(goal_dir), f'AUTOPILOT-{name}.md')
    progress = goal[:-3] + '-PROGRESS.md'
    lines = []
    for path, text in ((goal, None), (progress, f'# Autopilot progress — {os.path.basename(goal)}\n\n')):
        if os.path.exists(path):
            lines.append(f'= {os.path.relpath(path, root)} exists, kept')
            continue
        if text is None:
            with open(TEMPLATE) as f:
                text = f.read()
        if not dry_run:
            _write(path, text)
        lines.append(f'+ {os.path.relpath(path, root)}')
    return goal, lines


def init_gitignore(root, dry_run=False):
    if not os.path.isdir(os.path.join(root, '.git')) and not os.path.exists(os.path.join(root, '.gitignore')):
        return []
    path = os.path.join(root, '.gitignore')
    text = ''
    if os.path.exists(path):
        with open(path) as f:
            text = f.read()
    if BACKUP_GLOB in text.splitlines():
        return []
    if not dry_run:
        sep = '' if not text or text.endswith('\n') else '\n'
        with open(path, 'a') as f:
            f.write(f'{sep}\n# autopilot: settings backups written by `autopilot init`\n{BACKUP_GLOB}\n')
    return [f'+ .gitignore: {BACKUP_GLOB}']


def cli(argv):
    p = argparse.ArgumentParser(prog='autopilot init', description=(
        'Wire autopilot into this project: merge its hooks into .claude/settings.json (yours are kept, '
        'with a backup), write a goal template + PROGRESS file, and ignore the backups in git.'))
    p.add_argument('dir', nargs='?', default='.', help='project root (default: .)')
    p.add_argument('--global', dest='glob', action='store_true',
                   help='wire the hooks into ~/.claude/settings.json instead (every project)')
    p.add_argument('--name', default='main', help='goal name: writes AUTOPILOT-<name>.md (default: main)')
    p.add_argument('--no-goal', action='store_true', help='only wire the hooks')
    p.add_argument('--no-statusline', action='store_true', help='do not add the statusLine')
    p.add_argument('--command', help='how hooks call autopilot (default: the `autopilot` on PATH)')
    p.add_argument('--dry-run', action='store_true', help='print what would change, write nothing')
    a = p.parse_args(argv)
    if not re.fullmatch(r'[\w.-]+', a.name):
        print(f'--name wants letters, digits, - _ . (got {a.name!r})')
        return 2
    root = os.path.abspath(a.dir)
    if not os.path.isdir(root):
        print(f'no such directory: {root}')
        return 2
    base = a.command or base_command()
    settings = (os.path.join(os.path.expanduser('~'), '.claude', 'settings.json') if a.glob
                else os.path.join(root, '.claude', 'settings.json'))
    rc, lines = init_settings(settings, base, statusline=not a.no_statusline, dry_run=a.dry_run)
    print('\n'.join(lines))
    if rc:
        return rc
    goal = None
    if not a.no_goal:
        goal, glines = init_goal(root, a.name, a.dry_run)
        print('\n'.join(glines))
    gl = init_gitignore(root, a.dry_run) if not a.glob else []
    if gl:
        print('\n'.join(gl))
    if not a.dry_run:
        print('\nnext:')
        if goal:
            g = os.path.relpath(goal)
            print(f'  1. fill in the units in {g}')
            print('  2. autopilot doctor')
            print(f'  3. autopilot run {g} --for 8h --permission-mode acceptEdits')
            print('     (a new tab in herdr/tmux/cmux when you are in one, else a detached headless runner)')
        print('  agent sessions that are already open load the new hooks only after a restart')
    return 0
