"""`nightlane run --worktree` (v3 U19b): the lane works in its own `git worktree` on branch `nightlane/<goal>`.

Your checkout is never touched: the agent commits on the lane branch in a separate directory under
`<state>/worktrees/<repo>-<goal>`, and you review and merge it in the morning (or `git worktree remove` it).

- Idempotent: a worktree that already has the branch checked out is reused; an existing branch with no worktree
  is checked out into a new one; otherwise the branch is created from the current HEAD.
- The goal file maps to the same relative path inside the worktree. When it is not committed (so the worktree
  has no copy), it is copied in together with its `-PROGRESS.md`, so ticks and progress land on the lane branch.
  A goal file outside the repo is used where it is.
- An uncommitted `.claude/settings.json` / `settings.local.json` (where `nightlane init` wires the hooks) is copied
  in the same way, so the lane's Stop hook fires in the worktree too.
- `--worktree-copy GLOB…` (U28, off by default): untracked build inputs of the main checkout that match a glob
  (relative to the repo root) are brought into the worktree: files are copied, directories (`node_modules`) are
  symlinked, never copied. A path the worktree already has (tracked, or brought in before) is left alone, so
  reruns are idempotent. A brought-in path git doesn't ignore in the worktree is reported, because the agent could
  commit it (a `node_modules/` pattern does not match a symlink).
- Every git call is failure-tolerant: `ensure` returns {'error': ...} instead of raising.
"""
import glob
import os
import re
import shutil
import subprocess

PREFIX = 'nightlane/'
TIMEOUT = 30
SETTINGS = ('settings.json', 'settings.local.json')


def _git(repo, *args):
    """(ok, stdout or stderr)."""
    try:
        r = subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, timeout=TIMEOUT,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)
    return r.returncode == 0, (r.stdout if r.returncode == 0 else r.stderr).strip()


def slug(goal):
    stem = os.path.splitext(os.path.basename(goal))[0].lower()
    stem = re.sub(r'^nightlane[-_.]+(?=.)', '', stem)  # NIGHTLANE-v3.md → v3 (branch nightlane/v3)
    return re.sub(r'[^a-z0-9._-]+', '-', stem).strip('-.') or 'goal'


def branch_for(goal):
    return PREFIX + slug(goal)


def state_dir():
    from nightlane import core
    return core.STATE_DIR


def default_path(repo, goal):
    name = re.sub(r'[^A-Za-z0-9._-]+', '-', os.path.basename(repo.rstrip(os.sep))) or 'repo'
    return os.path.join(state_dir(), 'worktrees', f'{name}-{slug(goal)}')


def worktrees(repo):
    """[{path, branch, head}] from `git worktree list --porcelain` (branch without refs/heads/; None if detached)."""
    ok, out = _git(repo, 'worktree', 'list', '--porcelain')
    if not ok:
        return []
    rows, cur = [], {}
    for line in out.splitlines() + ['']:
        if not line:
            if cur.get('path'):
                rows.append(cur)
            cur = {}
            continue
        k, _, v = line.partition(' ')
        if k == 'worktree':
            cur = {'path': v, 'branch': None, 'head': None}
        elif k == 'branch':
            cur['branch'] = v[len('refs/heads/'):] if v.startswith('refs/heads/') else v
        elif k == 'HEAD':
            cur['head'] = v
    return rows


def lane_worktrees(repo):
    return [w for w in worktrees(repo) if (w.get('branch') or '').startswith(PREFIX)]


def info(repo):
    """{'branch': name or None (detached), 'worktree': True when repo is a linked worktree} — for state/report."""
    ok, br = _git(repo, 'rev-parse', '--abbrev-ref', 'HEAD')
    branch = br if ok and br and br != 'HEAD' else None
    ok1, gd = _git(repo, 'rev-parse', '--git-dir')
    ok2, cd = _git(repo, 'rev-parse', '--git-common-dir')
    linked = bool(ok1 and ok2) and (os.path.realpath(os.path.join(repo, gd))
                                    != os.path.realpath(os.path.join(repo, cd)))
    return {'branch': branch, 'worktree': linked}


def map_goal(goal, repo, wt):
    """The goal's path inside the worktree (None: the goal is outside the repo, use it as is)."""
    rel = os.path.relpath(os.path.realpath(goal), os.path.realpath(repo))
    if rel == os.pardir or rel.startswith(os.pardir + os.sep):
        return None
    return os.path.join(wt, rel)


def progress_of(goal):
    return re.sub(r'\.md$', '', goal) + '-PROGRESS.md'


def plan(goal, cwd, branch=None, path=None):
    """What `ensure` would do, without touching anything: {repo, branch, path, action, goal} or {'error'}."""
    ok, repo = _git(cwd, 'rev-parse', '--show-toplevel')
    if not ok:
        return {'error': f'--worktree needs a git repo: {cwd} is not one'}
    if not _git(repo, 'rev-parse', '--verify', '-q', 'HEAD')[0]:
        return {'error': f'--worktree needs at least one commit in {repo}'}
    branch = branch or branch_for(goal)
    if not _git(repo, 'check-ref-format', '--branch', branch)[0]:
        return {'error': f'not a valid branch name: {branch!r}'}
    wts = worktrees(repo)
    if wts:  # the first entry is the main checkout, also when we are called from inside a lane worktree
        repo = wts[0]['path']
    for i, w in enumerate(wts):
        if w.get('branch') == branch:
            p = w['path']
            if i == 0:
                return {'error': f'{branch} is checked out in your main checkout ({repo}); switch it to another '
                                 f'branch first, or pass --branch'}
            return {'repo': repo, 'branch': branch, 'path': p, 'action': 'reuse', 'goal': map_goal(goal, repo, p)}
    p = os.path.abspath(path or default_path(repo, goal))
    if os.path.exists(p) and os.listdir(p):
        return {'error': f'{p} exists and is not the worktree of {branch}; remove it or pass --worktree-dir'}
    exists = _git(repo, 'rev-parse', '--verify', '-q', f'refs/heads/{branch}')[0]
    return {'repo': repo, 'branch': branch, 'path': p, 'action': 'checkout' if exists else 'create',
            'goal': map_goal(goal, repo, p)}


def ensure(goal, cwd, branch=None, path=None):
    """Create or reuse the lane worktree; {repo, branch, path, action, goal, copied} or {'error'}."""
    pl = plan(goal, cwd, branch, path)
    if 'error' in pl:
        return pl
    if pl['action'] != 'reuse':
        os.makedirs(os.path.dirname(pl['path']), exist_ok=True)
        args = ['worktree', 'add', pl['path'], pl['branch']] if pl['action'] == 'checkout' else \
            ['worktree', 'add', '-b', pl['branch'], pl['path'], 'HEAD']
        ok, err = _git(pl['repo'], *args)
        if not ok:
            return {'error': f'git worktree add failed: {err}'}
    pl['copied'] = []
    g = pl['goal']
    pairs = [(goal, g), (progress_of(goal), progress_of(g))] if g else []
    pairs += [(os.path.join(pl['repo'], '.claude', n), os.path.join(pl['path'], '.claude', n)) for n in SETTINGS]
    if pairs:
        for src, dst in pairs:
            if os.path.exists(src) and not os.path.exists(dst):
                try:
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.copy2(src, dst)
                    pl['copied'].append(os.path.relpath(dst, pl['path']))
                except OSError as e:
                    return {'error': f'could not copy {src} into the worktree: {e}'}
    return pl


def _bad_glob(pat):
    parts = pat.replace('\\', '/').split('/')
    return not pat or os.path.isabs(pat) or os.pardir in parts or '.git' in parts


def copy_inputs(repo, wt, globs, dry=False):
    """Bring the main checkout's untracked build inputs matching `globs` into worktree `wt`.

    {'copied': [rel], 'linked': [rel], 'skipped': [rel], 'unmatched': [glob], 'unignored': [rel]} or {'error'}.
    Files are copied (copy2), directories are symlinked to the main checkout's copy. Existing paths are skipped.
    dry=True only fills copied/linked/skipped/unmatched, touching nothing."""
    res = {'copied': [], 'linked': [], 'skipped': [], 'unmatched': [], 'unignored': []}
    bad = [g for g in globs if _bad_glob(g)]
    if bad:
        return {'error': f'--worktree-copy wants globs relative to the repo, inside it and outside .git (got {bad[0]!r})'}
    root = os.path.realpath(repo)
    seen, dirs = set(), []
    for pat in globs:
        hits = sorted(glob.glob(os.path.join(glob.escape(root), pat), recursive=True))
        if not hits:
            res['unmatched'].append(pat)
        for src in hits:
            rel = os.path.relpath(src, root)
            if rel in seen or rel == os.curdir or rel.split(os.sep)[0] == '.git' \
                    or any(rel.startswith(d + os.sep) for d in dirs):
                continue
            seen.add(rel)
            dst = os.path.join(wt, rel)
            isdir = os.path.isdir(src)
            if isdir:
                dirs.append(rel)
            if os.path.lexists(dst):
                res['skipped'].append(rel)
                continue
            if dry:
                res['linked' if isdir else 'copied'].append(rel)
                continue
            try:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                if isdir:
                    os.symlink(os.path.realpath(src), dst, target_is_directory=True)
                else:
                    shutil.copy2(src, dst)
            except OSError as e:
                return {'error': f'could not bring {rel} into the worktree: {e}'}
            res['linked' if isdir else 'copied'].append(rel)
    new = res['copied'] + res['linked']
    if new and not dry:
        try:
            r = subprocess.run(['git', '-C', wt, 'check-ignore', '--stdin'], input='\n'.join(new) + '\n',
                               capture_output=True, text=True, timeout=TIMEOUT)
            ignored = set(r.stdout.splitlines()) if r.returncode in (0, 1) else set(new)
        except (OSError, subprocess.SubprocessError):
            ignored = set(new)  # can't tell: don't cry wolf
        res['unignored'] = [r_ for r_ in new if r_ not in ignored]
    return res


def describe_copy(res, dry=False):
    """Lines for `run` to print about copy_inputs' result."""
    bits = []
    if res['copied']:
        bits.append('copied ' + ', '.join(res['copied']))
    if res['linked']:
        bits.append('symlinked ' + ', '.join(res['linked']))
    if res['skipped']:
        bits.append('kept ' + ', '.join(res['skipped']) + ' (already in the worktree)')
    head = 'worktree-copy (dry run, would be): ' if dry else 'worktree-copy: '
    lines = [head + ('; '.join(bits) if bits else 'nothing to bring in')]
    if res['unmatched']:
        lines.append('worktree-copy: no match for ' + ', '.join(res['unmatched']))
    if res['unignored']:
        lines.append('warning: git does not ignore ' + ', '.join(res['unignored']) + ' in the worktree, so the agent '
                     'could commit it (a `dir/` pattern does not match a symlink; use `dir` in .gitignore)')
    return lines
