"""`nightlane run --worktree`: the lane works in its own `git worktree` on branch `nightlane/<goal>`.

Your checkout is never touched: the agent commits on the lane branch in a separate directory under
`<state>/worktrees/<repo>-<goal>`, and you review and merge it in the morning (or `git worktree remove` it).

- Idempotent for the same goal: a worktree that already has the branch checked out is reused; an existing branch
  with no worktree is checked out into a new one; otherwise the branch is created from the current HEAD.
  `takeover` refuses a finished lane's worktree or kept branch (its record ended, or the base has its tip) whose
  goal has other units than the one you ran (issue #2): reusing it would keep the old goal with its ticks.
  The same units (resume, a restart line, a run after a crash, the goal the old lane started from) reuse it.
- The goal file maps to the same relative path inside the worktree. It is copied in, together with its
  `-PROGRESS.md`, when the worktree has no copy (not committed), and on a new branch also when the copy
  committed in HEAD differs from the one you ran: the lane works the goal you ran, so ticks and progress land on
  the lane branch. A reused worktree or a kept branch checked out again keeps its own copy.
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
import filecmp
import glob
import os
import re
import shlex
import shutil
import subprocess

PREFIX = 'nightlane/'
TIMEOUT = 30
SETTINGS = ('settings.json', 'settings.local.json')


def _git(repo, *args, timeout=TIMEOUT):
    """(ok, stdout or stderr)."""
    try:
        r = subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, timeout=timeout,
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


def default_path(repo, goal, branch=None):
    """The lane folder: `<repo>-<goal>`, or `<repo>-<branch>` (prefix left out) when a branch is named."""
    name = re.sub(r'[^A-Za-z0-9._-]+', '-', os.path.basename(repo.rstrip(os.sep))) or 'repo'
    tail = slug(goal)
    if branch:
        tail = re.sub(r'[^a-z0-9._-]+', '-', branch[len(PREFIX):] if branch.startswith(PREFIX) else branch,
                      flags=re.I).strip('-.') or tail
    return os.path.join(state_dir(), 'worktrees', f'{name}-{tail}')


def _taken(p):
    return os.path.exists(p) and bool(os.listdir(p))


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
    """{'branch': name or None (detached), 'worktree': True when repo is a linked worktree} — for state/report.
    One git call; an unborn branch (no commit yet) fails it as a whole, and then each part is asked alone."""
    ok, out = _git(repo, 'rev-parse', '--git-dir', '--git-common-dir', '--abbrev-ref', 'HEAD')
    lines = out.splitlines() if ok else []
    if len(lines) == 3:
        gd, cd, br = lines
        ok1 = ok2 = True
    elif 'not a git repository' in out:
        return {'branch': None, 'worktree': False}
    else:
        ok, br = _git(repo, 'rev-parse', '--abbrev-ref', 'HEAD')
        br = br if ok else ''
        ok1, gd = _git(repo, 'rev-parse', '--git-dir')
        ok2, cd = _git(repo, 'rev-parse', '--git-common-dir')
    branch = br if br and br != 'HEAD' else None
    linked = bool(ok1 and ok2) and (os.path.realpath(os.path.join(repo, gd))
                                    != os.path.realpath(os.path.join(repo, cd)))
    return {'branch': branch, 'worktree': linked}


START_REF = 'refs/nightlane/start/'  # + branch; the lane's base commit on a repo that doesn't get its goal file


def own_repo(repo):
    """True for nightlane's own source repo (its lanes commit their goal + progress files, as before)."""
    try:
        with open(os.path.join(repo, 'pyproject.toml'), encoding='utf-8') as f:
            named = re.search(r'(?m)^name\s*=\s*["\']nightlane["\']', f.read())
    except OSError:
        return False
    return bool(named) and os.path.isfile(os.path.join(repo, 'nightlane', '__init__.py'))


def lane_start(repo, branch):
    """The full sha `refs/nightlane/start/<branch>` points at, or None."""
    if not branch:
        return None
    ok, sha = _git(repo, 'rev-parse', '--verify', '-q', f'{START_REF}{branch}^{{commit}}')
    return sha if ok and sha else None


def keep_plans_out(wt, goal):
    """On another repo the lane's goal + progress files stay out of git: a `/<goal dir>/NIGHTLANE-*.md` line in
    the repo's `info/exclude` (shared by its worktrees, never committed), and `refs/nightlane/start/<branch>` at the
    lane's first commit, so `verify` can date ticks without a `goal:` commit. Returns an error string or None."""
    ok, path = _git(wt, 'rev-parse', '--git-path', 'info/exclude')
    if not ok:
        return path or 'git rev-parse failed'
    path = path if os.path.isabs(path) else os.path.join(wt, path)
    rel = os.path.relpath(os.path.dirname(os.path.realpath(goal)), os.path.realpath(wt))
    line = '/' + ('' if rel == os.curdir else rel.replace(os.sep, '/') + '/') + 'NIGHTLANE-*.md'
    try:
        text = ''
        if os.path.exists(path):
            with open(path, encoding='utf-8') as f:
                text = f.read()
        if line not in text.splitlines():
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'a', encoding='utf-8') as f:
                f.write(('' if not text or text.endswith('\n') else '\n')
                        + '# nightlane: lane goal + progress files, never committed\n' + line + '\n')
    except OSError as e:
        return str(e)
    ok, branch = _git(wt, 'rev-parse', '--abbrev-ref', 'HEAD')
    if ok and branch and branch != 'HEAD' and not lane_start(wt, branch):
        ok, err = _git(wt, 'update-ref', f'{START_REF}{branch}', 'HEAD')
        if not ok:
            return err or 'git update-ref failed'
    return None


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
    named, branch = branch, branch or branch_for(goal)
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
    if not path and named and _taken(p):  # --branch alone: the goal's folder is another branch's (an old lane's)
        p = os.path.abspath(default_path(repo, goal, named))
    if _taken(p):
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
        # Start from the branch name, not HEAD, so the branch's reflog says "Created from <branch>" and
        # `nightlane land` knows the base to land it into
        start = info(pl['repo'])['branch'] or 'HEAD'
        args = ['worktree', 'add', pl['path'], pl['branch']] if pl['action'] == 'checkout' else \
            ['worktree', 'add', '-b', pl['branch'], pl['path'], start]
        ok, err = _git(pl['repo'], *args)
        if not ok:
            return {'error': f'git worktree add failed: {err}'}
    pl['copied'] = []
    g = pl['goal']
    pairs = [(goal, g), (progress_of(goal), progress_of(g))] if g else []
    fresh = len(pairs) if pl['action'] == 'create' else 0  # a new branch: the goal you ran wins over the base's copy
    pairs += [(os.path.join(pl['repo'], '.claude', n), os.path.join(pl['path'], '.claude', n)) for n in SETTINGS]
    if pairs:
        for i, (src, dst) in enumerate(pairs):
            if os.path.exists(src) and (not os.path.exists(dst)
                                        or (i < fresh and not filecmp.cmp(src, dst, shallow=False))):
                try:
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.copy2(src, dst)
                    pl['copied'].append(os.path.relpath(dst, pl['path']))
                except OSError as e:
                    return {'error': f'could not copy {src} into the worktree: {e}'}
    return pl


def _units(text):
    """{id: normalised title} of a goal text's U units (ticks, `done:` notes, a trailing period and R units the
    review added left out). A goal with no U ids gives its id-less units, keyed `#<title>` (ids are optional:
    `verify` names such a unit by its title). None when it has neither."""
    from nightlane import goalfile
    got, bare = {}, {}
    for u in goalfile.parse_goal_text(text or '').get('units', []):
        title = ' '.join(goalfile.strip_done(u['title']).rstrip('.').split())
        if (u.get('id') or '').startswith('U'):
            got[u['id']] = title
        elif not u.get('id'):
            bare['#' + title] = title
    return got or bare or None


def same_units(new, old):
    """True when two goal texts hold the same units: the same ids with the same titles, ticks and `done:` shas
    aside (a goal without U ids: the same titles). A unit the lane split (U5 → U5a, U5b) still matches the
    owner's U5."""
    a, b = _units(new), _units(old)
    if a is None or b is None:
        return a == b

    def split(uid, units):  # an id-less unit (`#<title>`) is never split
        return uid.startswith('U') and any(re.fullmatch(re.escape(uid) + r'[a-z]\w*', k) for k in units)
    return all(b.get(k) == t or (k not in b and split(k, b)) for k, t in a.items()) \
        and all(k in a or any(split(p, {k: 1}) for p in a) for k in b)


def _old_goal(pl):
    """The goal text a reused / checked-out worktree would keep: the worktree's file, or the branch's commit."""
    g = pl.get('goal')
    if not g:
        return None  # a goal outside the repo is used where it is
    if pl['action'] == 'reuse':
        from nightlane import goalfile
        return goalfile.read_text(g)
    ok, text = _git(pl['repo'], 'show', f"{pl['branch']}:{os.path.relpath(g, pl['path']).replace(os.sep, '/')}")
    return text if ok else None


def _start_goals(pl, st):
    """The goal texts the old lane may have started from (lanes retitle and add units while they work, so a run of
    the goal they started from must still count as the same goal), read at each start commit there is: the record's
    base/start sha (a restarted lane's record starts later), the branch's start ref, the commit the branch was
    created from. At each, the goal committed there, else its first commit on the branch after it."""
    g = pl.get('goal')
    if not g:
        return
    repo, branch = pl['repo'], pl['branch']
    rel = os.path.relpath(g, pl['path']).replace(os.sep, '/')
    ok, log = _git(repo, 'reflog', 'show', '--format=%H %gs', f'refs/heads/{branch}')
    born = log.splitlines()[-1].split(' ', 1) if ok and log else []
    starts = [born[0] if len(born) == 2 and born[1].startswith('branch: Created from') else None,
              lane_start(repo, branch), (st or {}).get('base_sha'), (st or {}).get('start_sha')]
    for s in dict.fromkeys(x for x in starts if x):
        ok, text = _git(repo, 'show', f'{s}:{rel}')
        if not ok:
            ok, shas = _git(repo, 'log', '--reverse', '--format=%H', f'{s}..refs/heads/{branch}', '--', rel)
            ok, text = _git(repo, 'show', f'{shas.split()[0]}:{rel}') if ok and shas.split() else (False, '')
        if ok:
            yield text


def _lane_record(pl):
    """(id, state) of the newest lane record whose worktree or goal is this plan's, or (None, None)."""
    import json
    real = os.path.realpath
    path, goal = real(pl['path']), real(pl['goal']) if pl.get('goal') else None
    best = (None, None)
    for f in sorted(glob.glob(os.path.join(state_dir(), '*.json'))):
        sid = os.path.basename(f)[:-5]
        if '.' in sid:
            continue  # a sidecar (`.checks.json`, `.baseline.json`)
        try:
            with open(f, encoding='utf-8') as fh:
                st = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(st, dict):
            continue
        mine = (st.get('worktree') and real(str(st['worktree'])) == path) \
            or (goal and st.get('goal') and real(str(st['goal'])) == goal)
        if mine and (best[1] is None or str(st.get('started') or '') >= str(best[1].get('started') or '')):
            best = (sid, st)
    return best


def takeover(pl, goal, worktree_dir=None):
    """The refusal `run --worktree` prints, or None: the planned worktree or branch is a finished lane's (its record
    ended, or the base already has the branch tip) and the new goal's units are not that lane's, so reusing it
    would keep the old goal file with its ticks and report the old lane's work as the new goal's (issue #2).
    A live or held lane is left to `core.lane_in_the_way`; the same units (resume, a restart line, an answered lane
    started again) reuse as before. `worktree_dir` is the run's --worktree-dir: the way out is planned in it, or,
    when that folder is taken (the old lane's), says to leave it out. Reads only: never deletes or overwrites the
    old worktree, branch or goal."""
    if pl.get('action') not in ('reuse', 'checkout'):
        return None
    old = _old_goal(pl)
    from nightlane import core, goalfile
    new = goalfile.read_text(goal)
    if old is None or same_units(new, old):
        return None
    sid, st = _lane_record(pl)
    if any(same_units(new, first) for first in _start_goals(pl, st)):
        return None  # the goal the old lane started from: its own retitles and added units don't make it another
    if st and st.get('status') in core.LIVE + core.HELD:
        return None
    branch, repo = pl['branch'], pl['repo']
    ok, tip = _git(repo, 'rev-parse', '--verify', '-q', f'refs/heads/{branch}')
    if not ok:
        return None
    base = info(repo)['branch'] or 'HEAD'
    landed = _git(repo, 'merge-base', '--is-ancestor', tip, 'HEAD')[0]
    ended = bool(st) and st.get('status') not in core.LIVE + core.HELD
    if not (ended or landed):
        return None  # no finished lane to tell of: today's reuse
    if ended:
        how = f"lane {sid} finished there ({st.get('finished_reason') or st.get('status')}" \
              + (f", {st['finished_at']}" if st.get('finished_at') else '') + ')'
    else:
        how = 'a finished lane worked there'
    where = 'its worktree ' + pl['path'] if pl['action'] == 'reuse' else 'its branch'
    nxt = way = None
    q = shlex.quote
    keep, drop = worktree_dir, ''  # a --worktree-dir that is taken (the old lane's folder) would be a second dead end
    if worktree_dir and _taken(os.path.abspath(worktree_dir)):
        d = os.path.abspath(worktree_dir)
        keep = None
        drop = ' and leave out --worktree-dir (' + (f"{d} is the old lane's worktree" if os.path.realpath(d)
                                                    == os.path.realpath(pl['path']) else f'{d} is not empty') \
            + '; or give an empty folder)'
    for n in range(2, 100):  # the way out must work as given: plan it as `run --branch` would, print its folder
        pl_n = plan(goal, repo, f'{branch}-{n}', keep)
        if pl_n.get('action') == 'create':
            nxt, way = f'{branch}-{n}', pl_n
            break
    rm = (f"git worktree remove {q(pl['path'])} && " if pl['action'] == 'reuse' else '') + f'git branch -d {q(branch)}'
    return (f"worktree: not started: {branch} is an old lane's, with other units than {os.path.basename(goal)}: "
            f"{how}; branch tip {tip[:7]}" + (f', already in {base}' if landed else f', NOT in {base}') + '. '
            f"Running here would keep {where} with the old goal and its ticks, and count the old work as this goal's. "
            + (f"Give the new goal its own branch: --branch {nxt}{drop} (its worktree: {way.get('path') or default_path(repo, goal, nxt)}); "
               f"or remove the old lane first (in {repo}): " if nxt else
               f"No free --branch {branch}-<n> up to 99 (each has a branch or a folder): remove the old lane first (in {repo}): ")
            + f"{rm}" + ('' if landed else ' (its work is not in the base, so git branch -d refuses: land or keep it first)'))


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


# The user's git-ignored dependency dirs come along into every checkout nightlane makes (the lane
# worktree, the baseline's temp worktree, rules.Checkout, the plan check), by copy-on-write clone where the disk
# can (cp -c on APFS, cp --reflink=auto on Linux), else a plain copy. Never a symlink: the agent may `npm i` in it.
DEP_DIRS = ('node_modules', '.venv', 'venv', 'vendor/bundle')
VENVS = ('.venv', 'venv')
# (lockfile, the install command the lane runs when the checkout has no dependency dir)
LOCKS = (('package-lock.json', 'npm ci'), ('npm-shrinkwrap.json', 'npm ci'),
         ('pnpm-lock.yaml', 'pnpm install --frozen-lockfile'), ('yarn.lock', 'yarn install --frozen-lockfile'),
         ('bun.lockb', 'bun install --frozen-lockfile'), ('Gemfile.lock', 'bundle install'))
LOCK_DIR = {'package-lock.json': 'node_modules', 'npm-shrinkwrap.json': 'node_modules', 'pnpm-lock.yaml': 'node_modules',
            'yarn.lock': 'node_modules', 'bun.lockb': 'node_modules', 'Gemfile.lock': 'vendor/bundle'}
DEP_TIMEOUT = 600


def find_deps(repo):
    """The dependency dirs (relative, '/'-separated) at the top of `repo` that git ignores.
    Asked as `dir/` — a venv from Python 3.13+ ignores itself (`.venv/.gitignore` = `*`), which git only
    reports for the path with its trailing slash."""
    have = [d for d in DEP_DIRS if os.path.isdir(os.path.join(repo, d))]
    if not have:
        return []
    try:
        r = subprocess.run(['git', '-C', repo, 'check-ignore', '--stdin'], input=''.join(d + '/\n' for d in have),
                           capture_output=True, text=True, timeout=TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return []
    ignored = {x.rstrip('/') for x in r.stdout.splitlines()} if r.returncode in (0, 1) else set()
    return [d for d in have if d in ignored]


def install_hint(repo):
    """The install command for a checkout with a lockfile but no dependency dir, or None."""
    for lock, cmd in LOCKS:
        if os.path.isfile(os.path.join(repo, lock)) and not os.path.isdir(os.path.join(repo, LOCK_DIR[lock])):
            return cmd
    return None


def clone_tree(src, dst, platform=None, runner=subprocess.run):
    """Copy dir `src` to `dst` (absent), copy-on-write when the disk can. → 'cloned' or 'copied'."""
    import sys
    platform = platform or sys.platform
    cmd = ['cp', '-c', '-R', '-p', src, dst] if platform == 'darwin' else \
        ['cp', '-R', '-p', '--reflink=auto', src, dst] if platform.startswith('linux') else None
    if cmd:
        try:
            r = runner(cmd, capture_output=True, text=True, timeout=DEP_TIMEOUT, stdin=subprocess.DEVNULL)
            if r.returncode == 0:
                return 'cloned'
        except (OSError, subprocess.SubprocessError):
            pass
        shutil.rmtree(dst, ignore_errors=True)  # half a clone (another disk, no clonefile): copy instead
    shutil.copytree(src, dst, symlinks=True)
    return 'copied'


def count_packages(path, rel):
    """npm packages at the top of node_modules (a @scope counts its members), installed dists in a venv, else None."""
    try:
        if rel == 'node_modules':
            n = 0
            for e in os.listdir(path):
                if e.startswith('.') or not os.path.isdir(os.path.join(path, e)):
                    continue
                n += len([s for s in os.listdir(os.path.join(path, e)) if not s.startswith('.')]) \
                    if e.startswith('@') else 1
            return n
        if rel in VENVS:
            return sum(len([x for x in os.listdir(sp) if x.endswith('.dist-info')]) for sp in _site_packages(path))
    except OSError:
        return None
    return None


def _site_packages(venv):
    return sorted(glob.glob(os.path.join(glob.escape(venv), 'lib', 'python*', 'site-packages')))


def _swap(text, olds, new):
    for old in olds:
        text = re.sub(re.escape(old) + r'(?=[/\\\'"\s]|$)', lambda m: new, text, flags=re.M)
    return text


def fix_venv(venv, old_root, new_root):
    """A venv cloned from checkout `old_root` into `new_root`: its editable installs (*.pth, __editable__*.py,
    direct_url.json) and bin/ scripts still name the old checkout, so the lane would import and test the user's
    unchanged code. Rewrite old → new in those files. → how many files changed."""
    olds = sorted({old_root.rstrip(os.sep), os.path.realpath(old_root)}, key=len, reverse=True)
    new = new_root.rstrip(os.sep)
    files = []
    for sp in _site_packages(venv):
        files += glob.glob(os.path.join(glob.escape(sp), '*.pth'))
        files += glob.glob(os.path.join(glob.escape(sp), '__editable__*.py'))
        files += glob.glob(os.path.join(glob.escape(sp), '*.dist-info', 'direct_url.json'))
    bindir = os.path.join(venv, 'bin')
    if os.path.isdir(bindir):
        files += [os.path.join(bindir, f) for f in os.listdir(bindir)]
    n = 0
    for f in files:
        if os.path.islink(f) or not os.path.isfile(f) or os.path.getsize(f) > 1 << 20:
            continue
        try:
            with open(f, encoding='utf-8') as fh:
                text = fh.read()
        except (OSError, UnicodeDecodeError):
            continue  # a binary launcher: leave it
        got = _swap(text, olds, new)
        if got != text:
            mode = os.stat(f).st_mode
            tmp = f + '.nightlane-tmp'
            with open(tmp, 'w', encoding='utf-8') as fh:
                fh.write(got)
            os.chmod(tmp, mode)
            os.replace(tmp, f)  # a new file: the clone's shared blocks stay the user's
            n += 1
    return n


def bring_deps(repo, dst, platform=None, runner=subprocess.run):
    """Clone `repo`'s git-ignored dependency dirs into checkout `dst` (a dir `dst` already has is kept).
    → {'deps': [{'dir', 'how', 'packages', 'fixed'}], 'kept': [dir], 'install': cmd | None, 'error': str | None}"""
    res = {'deps': [], 'kept': [], 'install': None, 'error': None}
    if os.path.realpath(repo) == os.path.realpath(dst):
        return res
    for rel in find_deps(repo):
        src, to = os.path.join(repo, rel), os.path.join(dst, rel)
        if os.path.lexists(to):
            res['kept'].append(rel)
            continue
        try:
            os.makedirs(os.path.dirname(to), exist_ok=True)
            how = clone_tree(src, to, platform, runner)
            fixed = fix_venv(to, repo, dst) if rel in VENVS else 0
        except (OSError, shutil.Error) as e:
            res['error'] = f'could not bring {rel} into {dst}: {str(e).splitlines()[0][:200]}'
            continue
        res['deps'].append({'dir': rel, 'how': how, 'packages': count_packages(to, rel), 'fixed': fixed})
    if not res['deps'] and not res['kept']:
        res['install'] = install_hint(repo)
    return res


def describe_deps(res):
    """'node_modules cloned (638 packages)', 'not installed; the lane will run `npm ci`', or None (nothing to say)."""
    bits = []
    for d in res.get('deps') or []:
        n = d.get('packages')
        bits.append(f"{d['dir']} {d['how']}" + (f' ({n} package{"" if n == 1 else "s"})' if n is not None else ''))
    bits += [f'{k} already there' for k in res.get('kept') or []]
    if res.get('error'):
        bits.append(res['error'])
    if bits:
        return '; '.join(bits)
    if res.get('install'):
        return f"not installed; the lane will run `{res['install']}`"
    return None


def install_rule(cmd):
    """The goal-file line that tells the agent to install the dependencies first."""
    return (f'- Dependencies are not installed in this worktree: run `{cmd}` once before the first build or test '
            f'(it only writes git-ignored files).')


def venv_of(where):
    """The venv (.venv / venv with bin/python) of the checkout `where` is in, looking up to its root; or None."""
    d = os.path.abspath(where)
    for _ in range(12):
        for v in VENVS:
            p = os.path.join(d, v)
            if os.path.isfile(os.path.join(p, 'pyvenv.cfg')) and os.path.exists(os.path.join(p, 'bin', 'python')):
                return p
        if os.path.exists(os.path.join(d, '.git')):
            return None
        up = os.path.dirname(d)
        if up == d:
            return None
        d = up
    return None


def dep_env(where, env=None):
    """`env` (default os.environ) with the checkout's venv bin/ first on PATH and VIRTUAL_ENV set, so a command run
    there finds that venv's python and pytest without an activated shell. Unchanged when there is no venv."""
    env = dict(os.environ if env is None else env)
    v = venv_of(where)
    if v:
        b = os.path.join(v, 'bin')
        env['PATH'] = b + os.pathsep + env['PATH'] if env.get('PATH') else b
        env['VIRTUAL_ENV'] = v
        env.pop('PYTHONHOME', None)
    return env


def dep_export(where):
    """The same as dep_env, as words for a shell `export` (empty when there is no venv)."""
    import shlex
    v = venv_of(where)
    if not v:
        return ''
    return f" PATH={shlex.quote(os.path.join(v, 'bin'))}:\"$PATH\" VIRTUAL_ENV={shlex.quote(v)}"


class Checkout:
    """A temporary detached `git worktree` of `repo` at `sha` with `repo`'s dependency dirs brought in;
    removed on exit (also after an error). `.path` (None on error, then `.error`), `.deps` (bring_deps' result)."""

    def __init__(self, repo, sha, prefix='nightlane-co-', sub=None):
        self.repo, self.sha, self.prefix, self.sub = repo, sha, prefix, sub
        self.tmp = self.path = self.error = self.deps = None

    def __enter__(self):
        import tempfile
        self.tmp = tempfile.mkdtemp(prefix=self.prefix)
        # a nested repo's commit is checked out at <tmp>/root/<sub>: the root's place, as the goal's commands see it
        wt = os.path.join(self.tmp, 'root', self.sub) if self.sub else os.path.join(self.tmp, 'wt')
        os.makedirs(os.path.dirname(wt), exist_ok=True)
        ok, why = _git(self.repo, 'worktree', 'add', '--detach', '-q', wt, self.sha, timeout=120)
        if ok:
            self.path = wt
            self.deps = bring_deps(self.repo, wt)
        else:
            self.error = (why.splitlines() or ['git worktree add failed'])[-1]
        return self

    def __exit__(self, *exc):
        if self.path:
            _git(self.repo, 'worktree', 'remove', '--force', self.path, timeout=120)
        shutil.rmtree(self.tmp, ignore_errors=True)
        _git(self.repo, 'worktree', 'prune')
        return False
