"""`nightlane init`: wire nightlane into a project without touching anything that is already there.

- Merges the nightlane hooks into `.claude/settings.local.json` (the hook commands hold absolute paths with the
  user's home folder, so they must not land in a file the repo commits); `--shared` writes `.claude/settings.json` on
  purpose, `--global` writes `~/.claude/settings.json`.
  Our hook groups are *appended* to each event; existing hooks (a LifeOS/PAI-style setup, formatters, guards…)
  are never edited, removed or reordered. An existing statusLine is kept.
- Idempotent: a hook that is already wired (any spelling — console script, `-m nightlane`, the old
  `hooks/nightlane.py` shim) is not added again, so running init twice changes nothing.
- Backs the old file up next to it (`<file>.nightlane-bak-<stamp>`) before the first change.
- Refuses to touch a settings file that is not valid JSON, so a hand-edited file is never clobbered.
- Writes a starter goal + PROGRESS file (never overwriting), but only when the project has no goal file yet or
  `--name` asks for one. Never edits .gitignore: a file it wrote that git would see (the local settings, a backup)
  goes into the repo's own `.git/info/exclude`, and only when git does not ignore it already.
- Adds a narrow `permissions.allow` (project init only, `--no-allow` to skip): nightlane itself, the local git
  commands a cycle needs (never push), and the repo's test command. Without it an `acceptEdits` lane asked 4 times
  in its first cycle, starting with nightlane's own `start`. Existing rules are kept; deny/ask rules still win.
"""
import argparse, json, os, re, shlex, shutil, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, 'templates', 'goal-template.md')
LOCAL = os.path.join('.claude', 'settings.local.json')
SHARED = os.path.join('.claude', 'settings.json')

# (event, matcher or None, the nightlane sub-command, the token that identifies it in an existing command)
HOOKS = (
    ('PreToolUse', 'Agent|Task|Workflow', 'hook-agent', 'hook-agent'),
    ('PreToolUse', 'Bash', 'hook-bash', 'hook-bash'),  # the never-push guard
    ('PreToolUse', 'SendMessage', 'hook-message', 'hook-message'),  # lanes and managers never message tabs
    ('PostToolUse', '*', 'hook-tool', 'hook-tool'),
    ('UserPromptSubmit', None, 'hook-prompt', 'hook-prompt'),
    ('UserPromptSubmit', None, 'supervisor ensure', 'ensure'),
    ('Stop', None, 'hook-stop', 'hook-stop'),
    ('StopFailure', None, 'hook-stopfail', 'hook-stopfail'),
    ('Notification', None, 'hook-notify', 'hook-notify'),
    ('SubagentStop', None, 'hook-subagent', 'hook-subagent'),  # the prompt suggestion, so it is not taken for a draft
)


def base_command():
    """How a hook should call nightlane: the console script when it is on PATH, else this interpreter + package."""
    exe = shutil.which('nightlane')
    if exe:
        return shlex.quote(os.path.abspath(exe))
    parent = os.path.dirname(HERE)
    from nightlane import SAFE_PATH
    return f'PYTHONPATH={shlex.quote(parent)} {shlex.quote(sys.executable)} {" ".join(SAFE_PATH + ["-m"])} nightlane'


# The local git a cycle needs. Push is not here on purpose (the never-push guard denies it anyway).
GIT_ALLOW = ('status', 'diff', 'log', 'show', 'add', 'commit', 'rev-parse', 'ls-files')


def allow_rules(base, test_cmd=None):
    """The `permissions.allow` rules `init` adds: nightlane itself, local git, the repo's test command."""
    rules = [f'Bash({base} *)']
    if base != 'nightlane':
        rules.append('Bash(nightlane *)')
    rules += [f'Bash(git {c} *)' for c in GIT_ALLOW]
    if test_cmd:
        rules.append(f'Bash({test_cmd} *)')
    return rules


def merge_allow(settings, rules):
    """Return (new settings, changes) with `rules` appended to permissions.allow. Not mutated; never reordered."""
    out = json.loads(json.dumps(settings))
    perms = out.setdefault('permissions', {})
    if not isinstance(perms, dict):
        raise ValueError('"permissions" is not an object')
    allow = perms.setdefault('allow', [])
    if not isinstance(allow, list):
        raise ValueError('"permissions.allow" is not a list')
    changes = []
    for r in rules:
        if r not in allow:
            allow.append(r)
            changes.append(f'+ permissions.allow: {r}')
    return out, changes


def _commands(groups):
    for g in groups if isinstance(groups, list) else []:
        for h in (g.get('hooks') if isinstance(g, dict) else None) or []:
            if isinstance(h, dict) and isinstance(h.get('command'), str):
                yield h['command']


def is_ours(command, token):
    """True when `command` already runs nightlane's `token` hook (any install style)."""
    return 'nightlane' in command and re.search(r'(?<![\w-])' + re.escape(token) + r'(?![\w-])', command) is not None


def wired(settings):
    """{sub-command: bool} — which nightlane hooks this settings dict already runs (also used by `doctor`)."""
    hooks = settings.get('hooks') if isinstance(settings.get('hooks'), dict) else {}
    return {sub: any(is_ours(c, tok) for c in _commands(hooks.get(ev))) for ev, _m, sub, tok in HOOKS}


def merge(settings, base, statusline=True, only=None):
    """Return (new settings, list of human-readable changes). `settings` is not mutated. `only`: the sub-commands
    to add (the top-up: a hook another settings file already runs is not added here too)."""
    out = json.loads(json.dumps(settings))
    if out.get('hooks') is None:
        out['hooks'] = {}
    if not isinstance(out['hooks'], dict):
        raise ValueError('"hooks" is not an object')
    changes = []
    for ev, matcher, sub, tok in HOOKS:
        fresh = ev not in out['hooks']
        groups = out['hooks'].setdefault(ev, [])
        if not isinstance(groups, list):
            raise ValueError(f'"hooks.{ev}" is not a list')
        if any(is_ours(c, tok) for c in _commands(groups)) or (only is not None and sub not in only):
            if fresh:
                del out['hooks'][ev]  # an event nothing is added to is not left behind as an empty list
            continue
        hook = {'type': 'command', 'command': f'{base} {sub}'}
        # one group per (event, matcher) for nightlane's own entries, appended after everything the owner already has
        mine = next((g for g in groups if isinstance(g, dict) and g.get('_nightlane')
                     and g.get('matcher') == matcher), None)
        if mine is None:
            mine = {'matcher': matcher, 'hooks': []} if matcher else {'hooks': []}
            mine['_nightlane'] = True
            groups.append(mine)
        mine['hooks'].append(hook)
        changes.append(f'+ hooks.{ev}: {sub}')
    for groups in out['hooks'].values():  # the marker is only for this merge pass, never written
        for g in groups if isinstance(groups, list) else []:
            if isinstance(g, dict):
                g.pop('_nightlane', None)
    if statusline:
        if 'statusLine' not in out:
            out['statusLine'] = {'type': 'command', 'command': f'{base} statusline'}
            changes.append('+ statusLine: nightlane statusline (5h/7d limit meters)')
        elif 'nightlane' not in json.dumps(out['statusLine']):
            changes.append('= statusLine kept (yours); `nightlane statusline` adds limit meters if you want them')
    return out, changes


def _write(path, text):
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    tmp = f'{path}.nightlane-tmp'
    with open(tmp, 'w') as f:
        f.write(text)
    os.replace(tmp, path)


def _backup(path, old_text):
    """Keep the file as it was next to it (`<file>.nightlane-bak-<stamp>`). → the backup's path."""
    bak = f"{path}.nightlane-bak-{time.strftime('%Y%m%d-%H%M%S')}"
    n = 1
    while os.path.exists(bak):
        bak = f"{path}.nightlane-bak-{time.strftime('%Y%m%d-%H%M%S')}-{n}"
        n += 1
    with open(bak, 'w') as f:
        f.write(old_text)
    return bak


def _read_settings(path):
    """(text, dict) of a settings file; (None, None) when it is not there; (text, None) when it cannot be used."""
    try:
        with open(path) as f:
            text = f.read()
    except FileNotFoundError:
        return None, None
    except OSError:
        return '', None
    try:
        s = json.loads(text)
    except ValueError:
        return text, None
    return text, (s if isinstance(s, dict) else None)


def _base_of(settings):
    """How this file's nightlane hooks call nightlane (`/path/nightlane` of `/path/nightlane hook-stop`), else None.
    A call through the plugin (`nightlane plugin-hook <sub>`, its `nightlane-hook` script) is no base: plugin-hook
    steps aside for a hook a settings file wires, so a new hook written that way would never run."""
    hooks = settings.get('hooks') if isinstance(settings.get('hooks'), dict) else {}
    for ev, _m, sub, tok in HOOKS:
        for c in _commands(hooks.get(ev)):
            base = c[:-len(sub) - 1] if is_ours(c, tok) and c.endswith(' ' + sub) else ''
            words = base.split()
            if not words or words[-1] == 'plugin-hook' or os.path.basename(words[-1]) == 'nightlane-hook':
                continue
            return base
    return None


def _in_git(path):
    """How git holds a settings file: None (not tracked, or no git), 'skip' (tracked, marked skip-worktree: its
    changes stay out of commits) or 'tracked'."""
    try:
        r = subprocess.run(['git', '-C', os.path.dirname(path), 'ls-files', '-v', '--', os.path.basename(path)],
                           capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    line = r.stdout.strip() if r.returncode == 0 else ''
    return None if not line else 'skip' if line[:1] == 'S' else 'tracked'


def top_up(root, dry_run=False, tracked_ok=False):
    """A project wired by an older nightlane gets the hooks added since (17 Dec: no repo had `hook-subagent`, as
    only `init` wrote hooks and nobody ran it again). Called wherever nightlane meets a project: the prompt hook,
    a lane start, `nightlane run`, a manager registration.

    The missing HOOKS entries go into the project settings file that already holds nightlane's hooks (the local
    one before the shared one), called the way that file calls the others, with init's merge and one backup (kept
    out of git). Nothing is written when: no project file holds our hooks (an unwired project, or one wired only by
    `--global`: the user's own file is never written here), the plugin is enabled in any scope (it runs every
    hook), another scope already runs the hook (it would fire twice), a settings file cannot be read as JSON, or
    git tracks the file (a changed tracked file in the owner's checkout gets committed by a `git add -A`, home path
    and all): unless it is marked skip-worktree already, or `tracked_ok` (run.wire_hooks in a checkout nightlane
    made, which marks it). Costs a read of the project's files when there is nothing to do. Never raises.
    → (the sub-commands added, the file) or None."""
    try:
        from nightlane import plugin
        files = [os.path.join(root, LOCAL), os.path.join(root, SHARED)]
        read = [(p,) + _read_settings(p) for p in files]
        target = next(((p, text, s) for p, text, s in read if s is not None and any(wired(s).values())), None)
        if target is None:
            return None
        read.append((None,) + _read_settings(os.path.join(os.path.expanduser('~'), '.claude', 'settings.json')))
        if any(text is not None and s is None for _p, text, s in read):
            return None  # a file we cannot read may run the hook already
        scopes = [s for _p, _t, s in read if s is not None]
        if any(plugin.plugin_enabled(s) for s in scopes):
            return None
        missing = [sub for _ev, _m, sub, _tok in HOOKS if not any(wired(s).get(sub) for s in scopes)]
        if not missing:
            return None
        path, old_text, settings = target
        new, changes = merge(settings, _base_of(settings) or base_command(), statusline=False, only=missing)
        if not changes:
            return None
        if not tracked_ok and _in_git(path) == 'tracked':
            return None  # doctor names the `init` that adds them (doctor._missing_fix)
        if dry_run:
            return missing, path
        bak = _backup(path, old_text)
        _write(path, json.dumps(new, indent=2, ensure_ascii=False) + '\n')
        ensure_ignored(root, [bak])
        return missing, path
    except Exception:
        return None


def top_up_line(found):
    """The one log line of a top-up: `hooks: added hook-subagent to <path>`."""
    subs, path = found
    return f"hooks: added {', '.join(subs)} to {path}"


def init_settings(path, base, statusline=True, dry_run=False, allow=()):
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
        if allow:
            new, more = merge_allow(new, allow)
            changes += more
    except ValueError as e:
        return 1, [f'{path}: {e}; nothing was changed']
    real = [c for c in changes if not c.startswith('=')]
    if not real:
        return 0, [f'{path}: nightlane is already wired, nothing to do'] + changes
    lines = [f'{path}:'] + ['  ' + c for c in changes]
    if dry_run:
        return 0, lines + ['  (dry run: nothing written)']
    if old_text is not None:
        lines.append(f'  backup: {_backup(path, old_text)}')
    _write(path, json.dumps(new, indent=2, ensure_ascii=False) + '\n')
    return 0, lines


def goal_files(root):
    """The goal files the project already has (goal dir and repo root, PROGRESS files not counted)."""
    from nightlane import config
    found = []
    for d in (os.path.join(root, os.path.expanduser(config.get('NIGHTLANE_GOAL_DIR', '.claude/plans/active'))), root):
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        found += [os.path.join(d, n) for n in names
                  if re.fullmatch(r'NIGHTLANE-.+\.md', n) and not n.endswith('-PROGRESS.md')]
    return found


def fill_known(text, root, goal):
    """The slots init knows: `<repo>` (the folder name) and `<branch>` (nightlane/<goal> on a
    protected branch, where the start command adds --worktree; else the current branch). The rest is the user's."""
    from nightlane import run, worktree
    text = text.replace('`<repo>`', f'`{os.path.basename(os.path.abspath(root))}`')
    branch = worktree.branch_for(goal) if run.on_protected(root) else run.current_branch(root)
    return text.replace('`<branch>`', f'`{branch}`') if branch else text


def init_goal(root, name, dry_run=False, multi=False):
    from nightlane import config
    goal_dir = config.get('NIGHTLANE_GOAL_DIR', '.claude/plans/active')
    goal = os.path.join(root, os.path.expanduser(goal_dir), f'NIGHTLANE-{name}.md')
    progress = goal[:-3] + '-PROGRESS.md'
    lines = []
    for path, text in ((goal, None), (progress, f'# Nightlane progress — {os.path.basename(goal)}\n\n')):
        if os.path.exists(path):
            lines.append(f'= {os.path.relpath(path, root)} exists, kept')
            continue
        if text is None:
            with open(TEMPLATE) as f:
                from nightlane import plan  # the "Several lanes at once" block only for several lanes
                text = plan.for_lanes(fill_known(f.read(), root, goal), multi)
        if not dry_run:
            _write(path, text)
        lines.append(f'+ {os.path.relpath(path, root)}')
    return goal, lines


def _git(root, *args):
    import subprocess
    try:
        return subprocess.run(['git', '-C', root, *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None


def is_git_repo(root):
    """Inside a git work tree? Git missing counts as no."""
    r = _git(root, 'rev-parse', '--is-inside-work-tree')
    return bool(r and r.returncode == 0 and r.stdout.strip() == 'true')


def has_commits(root):
    """Does HEAD point at a commit? False in a fresh `git init` (and when git is missing)."""
    r = _git(root, 'rev-parse', '--verify', '-q', 'HEAD')
    return bool(r and r.returncode == 0)


def ensure_ignored(root, paths, dry_run=False):
    """Keep files nightlane wrote out of git without editing .gitignore. A path git already ignores (a global
    `**/.claude/settings.local.json`, the repo's .gitignore) is left alone; any other one gets a line in the repo's
    `.git/info/exclude` (never committed). Not a git repo, or git missing: nothing. Returns lines to print."""
    r = _git(root, 'rev-parse', '--git-path', 'info/exclude')
    if r is None or r.returncode:
        return []
    exclude = r.stdout.strip()
    exclude = exclude if os.path.isabs(exclude) else os.path.join(root, exclude)
    want = []
    for p in paths:
        rel = os.path.relpath(p, root)
        c = _git(root, 'check-ignore', '-q', '--no-index', rel)
        if c is not None and c.returncode == 0:
            continue
        t = _git(root, 'ls-files', '--error-unmatch', rel)
        if t is not None and t.returncode == 0:
            continue  # tracked on purpose (an existing settings.json): ignoring it would change nothing
        want.append('/' + rel.replace(os.sep, '/'))
    if not want:
        return []
    text = ''
    if os.path.exists(exclude):
        with open(exclude) as f:
            text = f.read()
    new = [w for w in want if w not in text.splitlines()]
    if new and not dry_run:
        os.makedirs(os.path.dirname(exclude), exist_ok=True)
        sep = '' if not text or text.endswith('\n') else '\n'
        with open(exclude, 'a') as f:
            f.write(sep + '# nightlane init: local files, never committed\n' + ''.join(w + '\n' for w in new))
    return [f'+ .git/info/exclude: {w}' for w in new]

ACTION_FILE = os.path.join('.github', 'workflows', 'nightlane-verify.yml')
ACTION_USES = 'Ayberkone/nightlane@v3'

ACTION_YML = """\
# Written by `nightlane init --action`. On every push and pull request it checks which ticked items of the plan
# are proven by a commit (VERIFIED) and which are only claimed (CLAIMED). Docs: docs/reference/github-action.md
# in the nightlane repo.
name: nightlane verify
on: [push, pull_request]
permissions:
  contents: read
jobs:
  verify:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with:
          fetch-depth: 0  # required: a shallow clone hides the older commits, and their ticks look unproven
      - uses: {uses}
        with:
          goal: {goal}  # empty: the action finds the plan itself, like `nightlane verify`
          # To also re-run each item's `verify:` command at its own commit, uncomment the two lines below
          # (they stay off for pull requests from forks, whose commands are not trusted):
          # run-verify: ${{{{ github.event.pull_request.head.repo.fork != true }}}}
          # at-commit: ${{{{ github.event.pull_request.head.repo.fork != true }}}}
"""


def _yaml_str(s):
    return "'" + s.replace("'", "''") + "'"


def init_action(root, dry_run=False):
    """Write .github/workflows/nightlane-verify.yml and nothing else. (rc, lines)."""
    from nightlane import i18n, verify
    path = os.path.join(root, ACTION_FILE)
    if os.path.lexists(path):
        return 1, [i18n.t('init.action_exists', path=ACTION_FILE)]
    found = verify.find_plans(root)
    goal = os.path.relpath(found[0], root).replace(os.sep, '/') if found else ''
    text = ACTION_YML.format(uses=ACTION_USES, goal=_yaml_str(goal))
    if goal:
        head = i18n.t('init.action_wrote', path=ACTION_FILE, goal=goal)
    else:
        head = i18n.t('init.action_wrote_nogoal', path=ACTION_FILE)
    lines = [head]
    if len(found) > 1:
        lines.append(i18n.t('init.action_several', n=len(found), goal=goal))
    if dry_run:
        return 0, [i18n.t('init.action_dry', path=ACTION_FILE), '', text.rstrip('\n')]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    _write(path, text)
    lines += ['', i18n.t('init.action_next'), f'  git add {ACTION_FILE.replace(os.sep, "/")}',
              '  git commit -m "Add the nightlane verify workflow"']
    if not is_git_repo(root):
        lines.append(i18n.t('init.action_nogit', root=os.path.relpath(root)))
    return 0, lines


def cli(argv):
    from nightlane import core
    p = core.Parser(prog='nightlane init', description=(
        'Wire nightlane into this project: merge its hooks into .claude/settings.local.json (yours are kept, '
        'with a backup; the file is not committed, because the hooks hold paths in your home folder) and, '
        'when the project has no goal file yet, write a starter goal + PROGRESS file.'))
    p.add_argument('dir', nargs='?', default='.', help='project root (default: .)')
    where_ = p.add_mutually_exclusive_group()
    where_.add_argument('--shared', action='store_true',
                        help='write .claude/settings.json instead (the file the repo commits: everyone who clones '
                             'it gets the hooks, and your home path with them)')
    where_.add_argument('--global', dest='glob', action='store_true',
                        help='wire the hooks into ~/.claude/settings.json instead (every project)')
    p.add_argument('--name', help='write a starter goal NIGHTLANE-<name>.md (default: NIGHTLANE-main.md, '
                                  'and only when the project has no goal file yet)')
    p.add_argument('--no-goal', action='store_true', help='only wire the hooks')
    p.add_argument('--multi', action='store_true',
                   help='the starter goal keeps the "Several lanes at once" rules (kept by itself when another '
                        'lane of the repo is running)')
    p.add_argument('--no-statusline', action='store_true', help='do not add the statusLine')
    p.add_argument('--no-allow', action='store_true',
                   help='do not add permissions.allow rules (nightlane, local git, the test command)')
    p.add_argument('--command', help='how hooks call nightlane (default: the `nightlane` on PATH)')
    p.add_argument('--dry-run', action='store_true', help='print what would change, write nothing')
    p.add_argument('--action', action='store_true',
                   help='only write .github/workflows/nightlane-verify.yml: the GitHub Action that runs '
                        'nightlane verify on every push and pull request (no hooks, no goal file)')
    a = p.parse_args(argv)
    if a.action:  # the workflow goes in the repo root, also when run from a subfolder
        from nightlane import verify
        root = os.path.abspath(a.dir)
        if os.path.isdir(root):
            root = verify._search_root(root)
        if not os.path.isdir(root):
            print(f'no such directory: {root}')
            return 2
        rc, lines = init_action(root, a.dry_run)
        print('\n'.join(lines))
        return rc
    if a.name is not None and not re.fullmatch(r'[\w.-]+', a.name):
        print(f'--name wants letters, digits, - _ . (got {a.name!r})')
        return 2
    root = os.path.abspath(a.dir)
    if not os.path.isdir(root):
        print(f'no such directory: {root}')
        return 2
    base = a.command or base_command()
    settings = (os.path.join(os.path.expanduser('~'), '.claude', 'settings.json') if a.glob
                else os.path.join(root, SHARED if a.shared else LOCAL))
    allow = ()
    if not a.glob and not a.no_allow:
        from nightlane import plan
        test = plan.guess_verify(root)
        allow = allow_rules(base, None if test == plan.UNKNOWN_VERIFY else test)
    rc, lines = init_settings(settings, base, statusline=not a.no_statusline, dry_run=a.dry_run, allow=allow)
    if rc:
        print('\n'.join(lines))
        return rc
    goal = None
    if not a.no_goal:
        existing = goal_files(root) if a.name is None else []
        if existing:
            rels = [os.path.relpath(g, root) for g in existing]
            lines.append(f'= goal file(s) already here ({", ".join(rels[:3])}{" …" if len(rels) > 3 else ""}): '
                         'no starter written (--name NAME writes one)')
        else:
            from nightlane import run
            multi = a.multi or run.project_lane_live(root)
            goal, glines = init_goal(root, a.name or 'main', a.dry_run, multi)
            if multi and glines and glines[0].startswith('+'):
                glines[0] += (' (with the "Several lanes at once" rules: '
                              f'{"--multi" if a.multi else "another lane of this repo is running"})')
            lines += glines
    if not a.glob:
        import glob as globmod
        mine = [] if a.shared else [settings]
        mine += globmod.glob(globmod.escape(settings) + '.nightlane-bak-*')
        lines += ensure_ignored(root, mine, a.dry_run)
    g = os.path.relpath(goal) if goal else None
    where = '~/.claude/settings.json' if a.glob else os.path.relpath(settings)
    if a.dry_run:  # the first line says what happened and what comes next
        print(f'dry run, nothing written: this is what nightlane init would change (drop --dry-run to do it)')
    elif g:
        print(f'nightlane is set up: hooks in {where}, goal file {g} — next: fill in the units in {g}')
    else:
        print(f'nightlane is set up: hooks in {where} — next: nightlane plan "<your idea>" writes a goal file')
    print('\n'.join(lines))
    if not a.glob and not is_git_repo(root):  # else "set up" is followed by a `run` that refuses
        print(f'note: {os.path.relpath(root)} is not a git repository yet; nightlane proves each unit with a commit, so '
              'first: git init && git add -A && git commit -m start')
    elif not a.glob and not has_commits(root):  # `run --worktree` needs a commit to branch from
        print(f'note: {os.path.relpath(root)} has no commits yet; a lane branches from one, so first: '
              'git add -A && git commit -m start')
    if a.shared and not a.dry_run:
        print('note: .claude/settings.json is usually committed; its hook commands hold the path to your home folder')
    if not a.dry_run:
        print('\nnext:')
        if goal:
            print(f'  1. fill in the units in {g}')
            print('  2. nightlane doctor')
            from nightlane import run
            print(f'  3. {run.start_command(g, root)}')
            print('     (a new tab in herdr/tmux/cmux when you are in one, else a detached headless runner)')
        print('  agent sessions that are already open normally pick the new hooks up by themselves; '
              'restart one that does not')
    return 0
