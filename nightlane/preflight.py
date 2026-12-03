"""wave6-oneshot U2: the checks `nightlane "<task>"` runs before it shows the plan.

What can be caught at the start must not stop the lane at 3 a.m. So, in this order:

- stop, with one fix line: not a git repo (or no git), no agent CLI, the agent (`claude`) not logged in, settings
  files that are not valid JSON;
- fix on the way, one `fixed: …` line each: the nightlane hooks not wired, the `permissions.allow` rules (nightlane,
  local git, the test command) missing, `nightlane` installed in ~/.local/bin but that folder not on PATH (the hooks
  then call it by its full path);
- say, without stopping: uncommitted changes are not in the lane (it works on its own copy of HEAD), and, for a tab
  lane with claude in a folder Claude Code never trusted, that the lane's own copy is trusted when it starts (`run
  --worktree` does that; the user's own folder is left alone), once per folder (W73).

Reuses doctor's checks and init's merge; writes only the project's `.claude/settings.local.json` (W59: the hooks hold
paths in the user's home folder, so never the committed settings.json; backup first, kept out of git like init does),
and nothing at all with `dry_run`.

W65: when the repo tracks `.claude/settings.local.json`, the user's copy is never written (what an earlier nightlane
wrote into it is put back); `wire_lane` wires the lane worktree's own copy instead, marked `--skip-worktree` there so
the agent can't commit it. `run` calls it for every checkout it starts a lane in.
"""
import json
import os
import shlex
import shutil
import subprocess
import time

from nightlane import doctor, init, trust

LOGIN_ENV = ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'CLAUDE_CODE_OAUTH_TOKEN', 'CLAUDE_CODE_USE_BEDROCK',
             'CLAUDE_CODE_USE_VERTEX')


class Result:
    def __init__(self):
        self.stop = None      # one line: why the task does not start, and the fix
        self.lines = []       # `fixed: …` / `note: …` lines, in order
        self.root = None      # the repo's top folder

    @property
    def ok(self):
        return self.stop is None


def _home(env):
    return env.get('HOME') or os.path.expanduser('~')


def logged_in(env=None):
    """Is the claude CLI logged in? Read-only: an API key / token / cloud provider in the environment, an
    `oauthAccount` in Claude Code's settings file (written by /login), or a credentials file."""
    env = os.environ if env is None else env
    if any(env.get(k) for k in LOGIN_ENV):
        return True
    try:
        with open(trust.config_path(env), encoding='utf-8') as f:
            data = json.load(f)
        if isinstance(data, dict) and data.get('oauthAccount'):
            return True
    except (OSError, ValueError):
        pass
    folder = env.get('CLAUDE_CONFIG_DIR') or os.path.join(_home(env), '.claude')
    return os.path.exists(os.path.join(folder, '.credentials.json'))


def uncommitted(root):
    """How many paths `git status` lists (changed, staged or untracked), or 0 when git can't say. The Claude Code
    settings files are not counted: `run --worktree` copies those into the lane's checkout."""
    try:
        r = subprocess.run(['git', '-C', root, 'status', '--porcelain', '--untracked-files=all'], capture_output=True,
                           text=True, timeout=30, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return 0
    if r.returncode != 0:
        return 0
    paths = [ln[3:].strip('"') for ln in r.stdout.splitlines() if ln.strip()]
    return len([p for p in paths if not p.startswith(('.claude/settings.json', '.claude/settings.local.json'))])


def _allow_missing(root, rules):
    """The rules none of the settings files (project, local, user) allows yet."""
    have = set()
    for _scope, path in doctor.settings_files(root):
        try:
            with open(path) as f:
                s = json.load(f)
        except (OSError, ValueError):
            continue
        perms = s.get('permissions') if isinstance(s, dict) else None
        allow = perms.get('allow') if isinstance(perms, dict) else None
        if isinstance(allow, list):
            have.update(r for r in allow if isinstance(r, str))
    return [r for r in rules if r not in have]


def _write_settings(path, base, hooks, allow, backup=True):
    """Merge the missing hooks and/or allow rules into `path` (backup first, unless `backup` is False). Returns an
    error line or None."""
    old = None
    settings = {}
    if os.path.exists(path):
        with open(path) as f:
            old = f.read()
        if old.strip():
            settings = json.loads(old)  # c_hooks already proved it is JSON
    try:
        new = settings
        if hooks:
            new, _ = init.merge(new, base, statusline=False)
        if allow:
            new, _ = init.merge_allow(new, allow)
    except ValueError as e:
        return f'{path}: {e}'
    if old is not None and backup:
        bak = f"{path}.nightlane-bak-{time.strftime('%Y%m%d-%H%M%S')}"
        n = 1
        while os.path.exists(bak):
            bak = f"{path}.nightlane-bak-{time.strftime('%Y%m%d-%H%M%S')}-{n}"
            n += 1
        with open(bak, 'w') as f:
            f.write(old)
    init._write(path, json.dumps(new, indent=2, ensure_ascii=False) + '\n')
    return None


def tracked(root, rel=init.LOCAL):
    """Does git track `rel` in `root`?"""
    try:
        r = subprocess.run(['git', '-C', root, 'ls-files', '--error-unmatch', '--', rel], capture_output=True,
                           stdin=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def _git_out(root, *args):
    try:
        r = subprocess.run(['git', '-C', root, *args], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                           timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def restore_tracked(root, dry_run=False):
    """W65: an earlier nightlane wrote its hooks into the user's tracked settings.local.json. Put the committed copy
    back when that is provably all that changed: the newest `.nightlane-bak-*` next to it is the committed copy, and
    the file now has the nightlane Stop hook. Anything else is the user's own edit and is left alone. → a line or
    None."""
    path = os.path.join(root, init.LOCAL)
    committed = _git_out(root, 'show', ':' + init.LOCAL.replace(os.sep, '/'))
    if committed is None or not os.path.exists(path):
        return None
    with open(path, encoding='utf-8') as f:
        now = f.read()
    if now == committed:
        return None
    import glob as globmod
    baks = sorted(globmod.glob(globmod.escape(path) + '.nightlane-bak-*'), key=os.path.getmtime)
    if not baks:
        return None
    with open(baks[-1], encoding='utf-8') as f:
        if f.read() != committed:
            return None
    try:
        s = json.loads(now)
    except ValueError:
        return None
    if not (isinstance(s, dict) and init.wired(s).get('hook-stop')):
        return None
    if not dry_run:
        if _git_out(root, 'checkout', '--', init.LOCAL) is None:
            return None
        for bak in baks:  # nightlane's own backups of the committed copy: nothing in them is lost
            try:
                with open(bak, encoding='utf-8') as f:
                    if f.read() == committed:
                        os.remove(bak)
            except OSError:
                pass
    return (f"{'would restore' if dry_run else 'restored'}: your {init.LOCAL} is in git, so the nightlane hooks an "
            'earlier nightlane wrote there were taken out again (the lane gets them in its own copy)')


def wire_lane(path, env=None, which=shutil.which, whose="the lane's own "):
    """W65: wire the nightlane hooks and allow rules into the settings.local.json of the checkout a lane works in.
    When git tracks that file there, it is marked `--skip-worktree`, so `git add -A` and `git status` don't see the
    change and the agent can't commit it; when it doesn't, it is kept out of git (.git/info/exclude). No backup file
    (it would be an untracked file the agent could commit). → (lines, error line or None)."""
    env = os.environ if env is None else env
    hooks = doctor.c_hooks(path, which=which)
    bad = [h for h in hooks if h['detail'].startswith('unreadable settings')]
    if bad:
        return [], bad[0]['detail']
    base, _ = _base(env, which)
    hooks_missing = any(h['detail'].startswith(('no nightlane hooks', 'missing:')) for h in hooks)
    from nightlane import plan
    test = plan.guess_verify(path)
    allow = _allow_missing(path, init.allow_rules(base, None if test == plan.UNKNOWN_VERIFY else test))
    if not (hooks_missing or allow):
        return [], None
    target = os.path.join(path, init.LOCAL)
    is_tracked = tracked(path)
    err = _write_settings(target, base, hooks_missing, allow, backup=False)
    if err:
        return [], err
    if is_tracked:
        if _git_out(path, 'update-index', '--skip-worktree', '--', init.LOCAL) is None:
            return [], f'{target}: git update-index --skip-worktree failed'
    else:
        init.ensure_ignored(path, [target])
    what = ' and '.join(w for w, on in (('the nightlane hooks', hooks_missing), ('the allow rules', allow)) if on)
    return [f"wired {what} into {whose}{init.LOCAL}"
            + (' (marked skip-worktree, so it is never committed)' if is_tracked else ' (kept out of git)')], None


def _base(env, which):
    """How the hooks call nightlane, and the `fixed:` line when ~/.local/bin is not on PATH."""
    if which('nightlane'):
        return init.base_command(), None
    pipx_bin = os.path.join(_home(env), '.local', 'bin', 'nightlane')
    if os.path.exists(pipx_bin):
        return shlex.quote(pipx_bin), (f'fixed: {trust.short(os.path.dirname(pipx_bin))} is not on PATH, so the '
                                       f'hooks call nightlane by its full path (to type `nightlane` in a new '
                                       f'terminal: pipx ensurepath)')
    return init.base_command(), None


def check(cwd, env=None, which=shutil.which, dry_run=False, backend=None, pr=False):
    """Run the preflight in `cwd`. Returns a Result: `.stop` set means do not plan or start. `pr`: the task asked
    for a draft PR at the end, so `gh` must be there and logged in, and the repo must have a remote (U5)."""
    env = os.environ if env is None else env
    res = Result()
    would = 'would fix' if dry_run else 'fixed'

    g = doctor.c_git(cwd, which=which)
    if g['status'] != doctor.OK:
        res.stop = (f'not a git repository: {cwd} — fix: cd into your project (or `git init` it and commit once); '
                    'a lane only counts work git can see' if which('git') else
                    'git is not installed — fix: install git, then run this again')
        return res
    res.root = g['detail'][len('repo '):]
    root = res.root
    r = subprocess.run(['git', '-C', root, 'rev-parse', '--verify', '-q', 'HEAD'], capture_output=True,
                       stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        res.stop = 'the repository has no commit yet — fix: git add -A && git commit -m "first commit", then again'
        return res

    a = doctor.c_agent(which=which)
    if a['status'] == doctor.FAIL:
        res.stop = f"{a['detail'].split(';')[0]} — fix: {a['fix']}"
        return res
    login = doctor.c_login(env, which)  # U2: the one login check (doctor shows the same line)
    if login and login['status'] == doctor.FAIL:
        res.stop = f"{login['detail']}, then {login['fix']}, then run this again"
        return res

    if pr:
        from nightlane import draftpr
        res.stop = draftpr.gh_check(root, which=which)
        if res.stop:
            return res

    local_tracked = tracked(root)
    if local_tracked:
        line = restore_tracked(root, dry_run=dry_run)
        if line:
            res.lines.append(line)
    hooks = doctor.c_hooks(root, which=which)
    bad = [h for h in hooks if h['detail'].startswith('unreadable settings')]
    if bad:
        res.stop = f"{bad[0]['detail']} — fix: make it valid JSON (nothing was changed)"
        return res

    n = uncommitted(root)
    if n:
        res.lines.append(f'note: your {n} uncommitted change(s) are not included (the lane works on its own copy of '
                         'HEAD); commit them first if the task needs them')

    base, path_line = _base(env, which)
    hooks_missing = any(h['detail'].startswith(('no nightlane hooks', 'missing:')) for h in hooks)
    from nightlane import plan
    test = plan.guess_verify(root)
    allow = _allow_missing(root, init.allow_rules(base, None if test == plan.UNKNOWN_VERIFY else test))
    project = os.path.join(root, init.LOCAL)
    if (hooks_missing or allow) and path_line:
        res.lines.append(path_line if not dry_run else path_line.replace('fixed:', 'would fix:', 1))
    if (hooks_missing or allow) and local_tracked:  # W65: never the user's tracked file
        what = ' and '.join(w for w, on in (('the nightlane hooks', hooks_missing), ('the allow rules', allow)) if on)
        res.lines.append(f"note: your {init.LOCAL} is in git, so {what} go into the lane's own copy when it starts "
                         '(marked so git ignores the change); yours is left as it is')
    elif hooks_missing or allow:
        existed = os.path.exists(project)
        err = None if dry_run else _write_settings(project, base, hooks_missing, allow)
        if err:
            res.stop = f'could not wire nightlane into {err} — fix: nightlane init {shlex.quote(root)}'
            return res
        if not dry_run:
            import glob as globmod
            init.ensure_ignored(root, [project] + globmod.glob(globmod.escape(project) + '.nightlane-bak-*'))
        rel = os.path.relpath(project, root)
        if hooks_missing:
            res.lines.append(f'{would}: wired the nightlane hooks into {rel}'
                             + (' (yours are kept, backup next to it)' if existed else ''))
        if allow:
            what = 'nightlane, local git (never push)' + ('' if test == plan.UNKNOWN_VERIFY else f' and `{test}`')
            res.lines.append(f'{would}: allowed {what} in {rel}, so the lane is not stopped by a permission prompt')
    for h in hooks:
        if h['detail'].startswith('hook program not found'):
            res.lines.append(f"note: {h['detail']} — {h['fix']}")

    is_claude = os.path.basename(doctor.agent_words()[0]) == 'claude'
    if is_claude and backend not in (None, 'headless') and not trust.trusted(root, env) \
            and not trust_note_seen(root, remember=not dry_run):
        res.lines.append('note: Claude Code never trusted this folder; the lane\'s own copy is trusted when it starts '
                         '(your folder is left as it is)')
    return res


TRUST_SEEN = 'trust-note-seen.json'


def trust_note_seen(root, remember=True):
    """W73: the "never trusted this folder" note is said once per folder, not on every start. → True when it was
    already said for `root`; otherwise records it (unless `remember` is False, as in a dry run) and returns False.
    The folders live in a small JSON list in the state dir; an unreadable file counts as empty."""
    from nightlane import worktree
    path = os.path.join(worktree.state_dir(), TRUST_SEEN)
    key = os.path.realpath(root)
    try:
        with open(path) as f:
            seen = json.load(f)
        seen = [s for s in seen if isinstance(s, str)] if isinstance(seen, list) else []
    except (OSError, ValueError):
        seen = []
    if key in seen:
        return True
    if remember:
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = f'{path}.{os.getpid()}.tmp'
            with open(tmp, 'w') as f:
                json.dump(seen + [key], f)
            os.replace(tmp, path)
        except OSError:
            pass
    return False
