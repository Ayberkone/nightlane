"""`nightlane land <lane> [--into <base>] [--dry-run]`: take a finished lane into its base branch in one command.

1. Find the lane: `<lane>` is a goal file, a lane id (its state file name) or a branch (`nightlane/x` or `x`).
2. Find the base: `--into`, else the goal's `Base:` line, else the branch the lane's branch was made from (its
   reflog says "Created from <branch>"), else stop and say how to pass `--into`.
3. Refuse a lane that is still live (running, stalled, paused, blocked, quarantined) and say how to stop it.
4. Merge the lane branch into the base in a temporary worktree on a temporary branch (`git merge --no-ff`), run the
   goal's `Verify-all:` there, and only when it passes move the base: `git merge --ff-only` in the checkout that has
   the base checked out (uncommitted changes there are fine unless the merge changes those files), or
   `git update-ref` guarded by the old value when no checkout has it. Red tests: nothing moves, the failing lines
   and the kept temp worktree are printed.
5. The lane's goal and progress files are left out of the merge result (they stay in the lane branch's history) and
   copied to the archive folder (config `land_archive`), unless the base already tracks them.
6. The untracked start copies `run --worktree` left in the checkout it was started from (and those of older landed
   lanes of this repo) are moved to the archive's `start-copies/`, never deleted; not with `--keep` or `land_tidy = 0`.
7. Then the lane's worktree is removed and its branch deleted (`git branch -d`), only when the worktree holds nothing
   but those archived files; otherwise both are kept and what is there is listed. `--keep` skips this. The lane's
   state record gets "landed into <base> at <sha>" (`status --all`, the report).
8. Then the worktrees older lanes of this repo left behind are removed (`sweep_worktrees`), only when nothing would
   be lost: a lane record names it and none is live or held, its branch is in the base (or it landed squashed with
   no commit since), no tab of it is open or unreadable, and it is clean but for its own archived goal/progress.
   Branches go only via `delete_branch`. Not with `--keep` or `land_tidy = 0`.

`nightlane land --tidy [--into B] [--dry-run]` with no lane runs only steps 6 and 8 for the repo.

Your working tree is never touched except by a fast-forward, which keeps your uncommitted changes. Nothing is
pushed or force-updated.
"""
import argparse
import datetime as dt
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

from nightlane import config, core, goalfile, worktree

TEMP_PREFIX = 'nightlane-land/'
UNIT_SUBJECT_RE = re.compile(r'^(\w+)(?:\([^)]*\))?!?:\s*([UR]\d+(?:[a-z]\d*)*\b.*)$')  # U<n> unit, R<n> review fix
BOOKKEEPING_TYPES = {'progress', 'goal'}  # a lane's own notes about its goal file: not a change to the code


def unit_subject(s):
    """'feat: U2 x' -> 'U2 x'; None for a non-unit commit or a bookkeeping one ('progress: U1 ticked')."""
    m = UNIT_SUBJECT_RE.match(s.strip())
    return m.group(2).strip() if m and m.group(1).lower() not in BOOKKEEPING_TYPES else None
FAIL_LINE_RE = re.compile(r'\b(FAIL|FAILED|ERROR|Error|Traceback|failed|AssertionError)\b')
MSG_MAX = 200
UNION_DEFAULT = 'CHANGELOG.md'


def _git(repo, *args, timeout=120):
    """(ok, stdout or stderr), never raises."""
    try:
        r = subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)
    return r.returncode == 0, (r.stdout if r.returncode == 0 else (r.stderr or r.stdout)).strip()


def _ref_ok(repo, branch):
    return _git(repo, 'rev-parse', '--verify', '-q', f'refs/heads/{branch}')[0]


def _sha(repo, ref):
    ok, out = _git(repo, 'rev-parse', '--verify', '-q', ref + '^{commit}')
    return out if ok and out else None


def _states():
    """[(lane id, state dict)] from the state dir, unreadable files skipped."""
    rows = []
    for f in sorted(glob.glob(os.path.join(core.STATE_DIR, '*.json'))):
        try:
            with open(f) as fh:
                st = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(st, dict) and st.get('goal'):
            rows.append((os.path.basename(f)[:-5], st))
    return rows


def _real(p):
    return os.path.realpath(str(p)) if p else None


def _goal_in(root, branch):
    """A goal file named for `branch` (NIGHTLANE-<slug>.md or <slug>.md, not -PROGRESS) in worktree `root`, or None."""
    want = branch[len(worktree.PREFIX):] if branch.startswith(worktree.PREFIX) else branch
    ok, out = _git(root, 'ls-files', '-co', '--exclude-standard')
    for rel in (out.splitlines() if ok else []):
        if rel.endswith('.md') and not rel.endswith('-PROGRESS.md') and worktree.slug(rel) == want:
            return os.path.join(root, rel)
    return None


def _started(st):
    try:
        return dt.datetime.fromisoformat(str(st.get('started'))).timestamp()
    except (ValueError, TypeError, OverflowError, OSError):
        return 0.0


def _newest(hits):
    """Of several lane records on one goal file or branch (worktree paths and branches are reused): a live or held
    one first, then the latest started; a tie keeps the last by name, as before. None for none. 17 Dec: the last
    state file by name was taken, so `land` could record and archive an older lane's record."""
    if not hits:
        return None
    return max(reversed(hits), key=lambda h: (h[1].get('status') in core.LIVE + core.HELD, _started(h[1])))


def resolve(arg, repo):
    """{'branch', 'goal', 'worktree', 'lane'} for the lane the user named, or {'error'}."""
    states = _states()
    hit = None
    if os.path.isfile(arg):
        goal = _real(arg)
        hit = _newest([(sid, st) for sid, st in states if _real(st['goal']) == goal])
        branch = (hit[1].get('branch') if hit else None) or worktree.branch_for(goal)
        if not _ref_ok(repo, branch):
            return {'error': f'{arg} is a goal file, but its lane branch {branch} does not exist in {repo}'}
        lane = {'branch': branch, 'goal': goal, 'lane': hit[0] if hit else None}
    else:
        for sid, st in states:
            if sid == arg:
                hit = (sid, st)
        if hit and hit[1].get('branch'):
            branch = hit[1]['branch']
        elif _ref_ok(repo, arg):
            branch = arg
        elif _ref_ok(repo, worktree.PREFIX + arg):
            branch = worktree.PREFIX + arg
        else:
            return {'error': f'no lane, goal file or branch called {arg!r} in {repo} '
                             f'(try the branch name: git branch --list "nightlane/*")'}
        if not hit:
            hit = _newest([(sid, st) for sid, st in states if st.get('branch') == branch])
        goal = _real(hit[1]['goal']) if hit and os.path.isfile(str(hit[1]['goal'])) else None
        lane = {'branch': branch, 'goal': goal, 'lane': hit[0] if hit else None}
    wts = [w for w in worktree.worktrees(repo) if w.get('branch') == lane['branch']]
    lane['worktree'] = wts[0]['path'] if wts else None
    if not lane['goal'] and lane['worktree']:
        lane['goal'] = _goal_in(lane['worktree'], lane['branch'])
    return lane


def live_lane(lane):
    """(id, state) of a live lane on this branch, goal file or worktree, else None."""
    wt = _real(lane.get('worktree'))
    for sid, st in _states():
        if st.get('status') not in core.LIVE + core.HELD:
            continue
        if (st.get('branch') == lane['branch'] or (lane.get('goal') and _real(st['goal']) == lane['goal'])
                or (wt and _real(st.get('repo')) == wt) or (lane.get('lane') and sid == lane['lane'])):
            return sid, st
    return None


def created_from(repo, branch):
    """The branch `branch` was made from, from its reflog ("branch: Created from main"); None for HEAD or unknown."""
    ok, out = _git(repo, 'reflog', 'show', '--format=%gs', f'refs/heads/{branch}')
    lines = [x for x in out.splitlines() if x.strip()] if ok else []
    m = re.match(r'^branch: Created from (.+)$', lines[-1]) if lines else None
    src = m.group(1).strip() if m else None
    if src and src.startswith('refs/heads/'):
        src = src[len('refs/heads/'):]
    if not src or src == 'HEAD' or src.startswith(('origin/', 'refs/')) or not _ref_ok(repo, src):
        return None
    return src


def pick_base(lane, repo, into=None):
    """(base, where it came from) or (None, why)."""
    if into:
        return into, '--into'
    b = goalfile.goal_base(lane['goal']) if lane.get('goal') else None
    if b:
        return b, 'the goal\'s Base: line'
    b = created_from(repo, lane['branch'])
    if b:
        return b, f"the branch {lane['branch']} was made from"
    return None, None


def merge_message(repo, base, branch):
    """"Merge <branch>: U1 x, U2 y" from the lane's unit commit subjects (oldest first), cut short."""
    ok, out = _git(repo, 'log', '--reverse', '--format=%s', f'{base}..{branch}')
    units = []
    for s in (out.splitlines() if ok else []):
        u = unit_subject(s)
        if u:
            units.append(u)
    msg = f'Merge {branch}'
    if units:
        tail = ', '.join(units)
        if len(tail) > MSG_MAX:
            tail = tail[:MSG_MAX].rsplit(' ', 1)[0].rstrip(',') + ' …'
        msg += ': ' + tail
    return msg


SUBJECT_MAX = 72
W_LABEL_RE = re.compile(r'^W\d+[a-z]?\b:?\s*')


def clean_subject(s):
    """'feat: U2 W69b: precisedelta handles inf' -> 'Precisedelta handles inf'; None for a non-unit commit."""
    u = unit_subject(s)
    if not u:
        return None
    t = W_LABEL_RE.sub('', re.sub(r'^[UR]\d+(?:[a-z]\d*)*\b:?\s*', '', u)).strip()
    return (t[:1].upper() + t[1:]) if t else None


def squash_message(subjects, title=None):
    """(subject, body lines) for one squashed commit of a lane, from its commit subjects (oldest first) and
    the goal title. Unit labels and bookkeeping commits (progress, goal) are left out. One change: its line is the
    subject. More: the goal title (without a cut-off "(…" tail) is the subject, the changes are the body."""
    changes = [c for c in (clean_subject(s) for s in subjects) if c]
    t = re.sub(r'\s*[(\[][^)\]]*…?$', '', (title or '').strip()).rstrip(' ….:')
    if len(changes) == 1 or (changes and not t):
        head, body = changes[0], changes[1:]
    else:
        head, body = t, changes
    if len(head) > SUBJECT_MAX:
        head = head[:SUBJECT_MAX - 1].rsplit(' ', 1)[0].rstrip(' ,;:') + '…'
    return head, body


def verify_all(goal):
    text = goalfile.read_text(goal) if goal else None
    m = goalfile.VERIFY_ALL_RE.search(text or '')
    return m.group(1).strip() if m else None


def checkout_of(repo, base):
    for w in worktree.worktrees(repo):
        if w.get('branch') == base:
            return w['path']
    return None


def failing_lines(output, n=20):
    lines = output.rstrip().splitlines()
    bad = [x for x in lines if FAIL_LINE_RE.search(x)]
    return (bad or lines)[-n:]


def changed_paths(wt):
    """Paths with uncommitted changes (staged or not) in checkout `wt`, untracked files left out; None when git
    status fails."""
    try:  # not _git: its strip() would eat the leading space of ' M file'
        r = subprocess.run(['git', '-C', wt, 'status', '--porcelain', '-z', '--untracked-files=no'],
                           capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    rows, paths, i = r.stdout.split('\0'), set(), 0
    while i < len(rows):
        row = rows[i]
        i += 1
        if len(row) < 4:
            continue
        paths.add(row[3:])
        if row[0] in 'RC' and i < len(rows):
            paths.add(rows[i])  # the rename's old path
            i += 1
    return paths


def overlap(home, old, new):
    """Uncommitted changes in the base checkout `home` that the fast-forward old → new would touch (sorted).
    Changes to other files (e.g. the manager's plan file getting a hand-off mid-land) do not block a land: the
    fast-forward leaves them in the working tree. ['(git status failed)'] when git cannot say."""
    dirty = changed_paths(home)
    if dirty is None:
        return ['(git status failed)']
    if not dirty:
        return []
    ok, out = _git(home, 'diff', '--name-only', '--no-renames', old, new)
    if not ok:
        return sorted(dirty)
    return sorted(dirty & set(out.splitlines()))


def merge_moved(repo, base, old, moved, new):
    """The base moved old → moved while the merge `new` was checked: (sha, line) for the checked merge rebuilt on
    `moved` (same message, parents moved and the lane tip) when no commit of the move touches a file the merge
    changes and the two merge cleanly, else (None, why). The rebuilt tree is moved's plus the checked changes, so
    the check still covers every file the lane touched."""
    if not moved or not _git(repo, 'merge-base', '--is-ancestor', old, moved)[0]:
        return None, f'{base} was rewound or replaced'
    ok1, theirs = _git(repo, 'diff', '--name-only', '--no-renames', old, moved)
    ok2, ours = _git(repo, 'diff', '--name-only', '--no-renames', old, new)
    if not (ok1 and ok2):
        return None, 'git could not list the changed files'
    theirs, shared = theirs.splitlines(), sorted(set(theirs.splitlines()) & set(ours.splitlines()))
    if shared:
        return None, f'it touches {", ".join(shared[:5])}{" …" if len(shared) > 5 else ""}, which this merge changes'
    ok, tree = _git(repo, 'merge-tree', '--write-tree', moved, new)
    tip, msg = _sha(repo, f'{new}^2'), _git(repo, 'log', '-1', '--format=%B', new)[1]
    if not ok or not tree or not tip:
        return None, 'it does not merge cleanly with this merge'
    ok, sha = _git(repo, 'commit-tree', tree.splitlines()[0], '-p', moved, '-p', tip, '-m', msg)
    if not ok or not _sha(repo, sha):
        return None, f'git could not rebuild the merge: {sha.splitlines()[-1] if sha else "?"}'
    _, n = _git(repo, 'rev-list', '--count', f'{old}..{moved}')
    n = int(n) if n.strip().isdigit() else 0
    names = ', '.join(theirs[:4]) + (f' and {len(theirs) - 4} more' if len(theirs) > 4 else '')
    return sha, (f'{base} moved by {n} commit{"s" if n != 1 else ""} touching only {names}; merged '
                 f'{"them" if n != 1 else "it"} in without a new check')


def _remove_temp(repo, wt, tmp_branch, tmp_dir):
    _git(repo, 'worktree', 'remove', '--force', wt)
    shutil.rmtree(tmp_dir, ignore_errors=True)
    _git(repo, 'worktree', 'prune')
    sha = _sha(repo, f'refs/heads/{tmp_branch}')
    if sha:
        _git(repo, 'update-ref', '-d', f'refs/heads/{tmp_branch}', sha)


def union_files():
    """Files whose "both sides added lines" conflicts land keeps both sides of: config `land_union`."""
    return (config.get('NIGHTLANE_LAND_UNION') or UNION_DEFAULT).replace(',', ' ').split()


def handoff_files(repo, roots, ref):
    """The managers' registered hand-off files that are tracked in this repo at `ref`, as repo-relative paths:
    nightlane appends to them (append-only), so land merges them like a union file and keeps uncommitted appends.
    A file outside every checkout in `roots`, or untracked there, is not land's business."""
    from nightlane import handoff
    out = []
    for h in handoff.registered():
        full = _real(h)
        for root in filter(None, (_real(r) for r in roots)):
            rel = os.path.relpath(full, root)
            if rel != '.' and not rel.startswith(os.pardir + os.sep) and not os.path.isabs(rel):
                if _git(repo, 'cat-file', '-e', f'{ref}:{rel}')[0] and rel not in out:
                    out.append(rel)
                break
    return out


def _git_raw(repo, *args):
    """(ok, stdout unstripped): for file contents, where a trailing newline matters."""
    try:
        r = subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, timeout=120,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False, ''
    return r.returncode == 0, r.stdout


def _staged(home, old, rel):
    """None when `rel`'s index entry is the one at `old` (nothing staged), else ('<mode>,<blob>', fully staged:
    the index holds the whole working file)."""
    ok, entry = _git(home, 'ls-files', '-s', '--', rel)
    ok2, at_old = _git(home, 'rev-parse', f'{old}:{rel}')
    parts = entry.split()
    if not (ok and ok2 and len(parts) >= 2) or parts[1] == at_old:
        return None
    return f'{parts[0]},{parts[1]}', _git(home, 'hash-object', '--', rel) == (True, parts[1])


def _rewrite(fh, text):
    """Replace the content of open file `fh` in place (same inode, so writers waiting on its lock still see it)."""
    fh.seek(0)
    fh.truncate()
    fh.write(text)
    fh.flush()


def ff_keeping_tails(home, old, new, rels, say):
    """Fast-forward checkout `home` old → new while the hand-off files `rels` (uncommitted there, and changed by
    the merge) only have lines appended after their committed text: under the hand-off writers' lock, each is set
    back to its committed text, the fast-forward runs, and the appended tail goes after the merged text. On any
    failure the file is put back exactly as it was, its staged part included (a fully staged append is staged
    again after a land). Returns (ok, err, still blocking: the files that are not pure
    appends, when there are any; nothing is touched then)."""
    from nightlane import handoff
    held, blocking, staged = {}, [], {}
    for rel in rels:
        try:
            fh = handoff.open_locked(os.path.join(home, rel), 'r+')
        except OSError:
            blocking.append(rel)
            continue
        ok, committed = _git_raw(home, 'show', f'{old}:{rel}')
        try:
            text = fh.read()
        except (UnicodeDecodeError, OSError):
            text = ''
        # an append adds whole lines: committed text with no newline at the end would let an edit of its last
        # line ("- a" → "- ab") pass as one
        if ok and (committed == '' or committed.endswith('\n')) and len(text) > len(committed) \
                and text.startswith(committed):
            held[rel] = (fh, text, text[len(committed):])
            staged[rel] = _staged(home, old, rel)
        else:
            blocking.append(rel)
            fh.close()
    if blocking:
        for fh, _, _ in held.values():
            fh.close()
        return False, None, blocking
    ok, err = False, 'a hand-off file could not be set aside'
    try:
        for rel, (fh, text, tail) in held.items():
            _rewrite(fh, text[:-len(tail)])
            if staged[rel]:
                _git(home, 'reset', '-q', '--', rel)  # a staged append would stop the fast-forward
        clash = overlap(home, old, new)
        if clash:
            err = f'uncommitted changes appeared in {", ".join(clash)} during the land'
        else:
            ok, err = _git(home, 'merge', '--ff-only', '-q', new)  # other uncommitted changes stay as they are
    except OSError as e:  # disk full, permissions: `land` says ✗ and exits 1 after the file is put back
        ok, err = False, f'a hand-off file could not be set aside ({e})'
    finally:
        for rel, (fh, text, tail) in held.items():  # never drop a line: landed → merged text + tail, else as it was
            try:
                if ok:  # the fast-forward wrote a new file: append to it under its own lock
                    with handoff.open_locked(os.path.join(home, rel), 'a') as nf:
                        nf.write(tail)
                    if staged[rel] and staged[rel][1]:
                        _git(home, 'add', '--', rel)
                else:
                    _rewrite(fh, text)
                    if staged[rel]:  # the index entry as it was, staged part included
                        _git(home, 'update-index', '--cacheinfo', f'{staged[rel][0]},{rel}')
            except OSError as e:
                say(f'✗ could not put back the lines appended to {rel} ({e}); they were:')
                say(tail)
            finally:
                fh.close()  # releases the lock: a writer waiting on the old file reopens the new one
    return ok, err, []


def union_both_added(text):
    """`text` with diff3 conflict markers → both sides kept (ours first) when every conflict only adds lines on
    both sides (its base part is empty); None when a conflict changes or removes a line."""
    out, part, ours, theirs = [], None, [], []
    for line in text.splitlines(True):
        if part is None and re.match(r'^<{7}(?: |$)', line):
            part, ours, theirs = 'ours', [], []
        elif part == 'ours' and re.match(r'^\|{7}(?: |$)', line):
            part = 'base'
        elif part == 'base' and re.match(r'^={7}$', line.rstrip('\r\n')):
            part = 'theirs'
        elif part == 'ours' and re.match(r'^={7}$', line.rstrip('\r\n')):
            return None  # no base section: not a diff3 conflict, can't tell what it did
        elif part == 'theirs' and re.match(r'^>{7}(?: |$)', line):
            out += ours + theirs
            part = None
        elif part == 'ours':
            ours.append(line)
        elif part == 'theirs':
            theirs.append(line)
        elif part == 'base':
            return None  # the common ancestor had lines here: one side changed or removed them
        else:
            out.append(line)
    if part is not None:
        return None  # a conflict that never closed
    return ''.join(out)


def resolve_union(wt, files, extra=()):
    """Resolve the conflicts in `files` that are "both sides added lines" in a union file (`land_union` plus
    `extra`). Returns the files it could not resolve (empty list: all done and staged)."""
    allowed = set(union_files()) | set(extra)
    left = []
    for f in files:
        ok, stages = _git(wt, 'ls-files', '-u', '--', f)
        kinds = {row.split()[2] for row in stages.splitlines() if len(row.split()) >= 4} if ok else set()
        text = None
        if f in allowed and kinds == {'1', '2', '3'} and _git(wt, 'checkout', '--conflict=diff3', '--', f)[0]:
            try:
                with open(os.path.join(wt, f), encoding='utf-8', newline='') as fh:
                    text = union_both_added(fh.read())
            except (OSError, UnicodeDecodeError):
                text = None
        if text is None:
            left.append(f)
            continue
        with open(os.path.join(wt, f), 'w', encoding='utf-8', newline='') as fh:
            fh.write(text)
        _git(wt, 'add', '--', f)
    return left


def archive_dir(repo):
    """Where land copies a lane's goal and progress files: config `land_archive` (relative to the repo root, or
    absolute), default `<state dir>/landed/<repo name>/`."""
    d = config.get('NIGHTLANE_LAND_ARCHIVE')
    if d:
        d = os.path.expanduser(d)
        return d if os.path.isabs(d) else os.path.join(repo, d)
    return os.path.join(core.STATE_DIR, 'landed', os.path.basename(os.path.normpath(repo)))


def lane_files(lane, repo, old):
    """The lane's goal and progress files: [(path from the repo root, file in the lane worktree or None, left out of
    the merge?)]. A file the base does not track and the lane branch committed is left out of the merge; a file the
    base already tracks stays in the merge as it is (third field False), but is still archived: `nightlane run` asks
    for the goal to be committed before the lane starts, and without its copy the report read the landed lane as
    "goal file moved or deleted" once its worktree was gone (13 Dec)."""
    goal, wt, branch = lane.get('goal'), lane.get('worktree'), lane['branch']
    if goal:
        names = {os.path.basename(goal), os.path.basename(worktree.progress_of(goal))}
    else:
        s = worktree.slug(branch[len(worktree.PREFIX):] if branch.startswith(worktree.PREFIX) else branch)
        names = {f'NIGHTLANE-{s}.md', f'NIGHTLANE-{s}-PROGRESS.md'}
    ok, tree = _git(repo, 'ls-tree', '-r', '--name-only', branch)
    committed = {r for r in (tree.splitlines() if ok else []) if os.path.basename(r) in names}
    rels = set(committed)
    if goal and wt and _real(goal).startswith(_real(wt) + os.sep):
        for f in (goal, worktree.progress_of(goal)):
            if os.path.isfile(f):
                rels.add(os.path.relpath(_real(f), _real(wt)))
    rows = []
    for rel in sorted(rels):
        tracked = _git(repo, 'cat-file', '-e', f'{old}:{rel}')[0]  # the base keeps it in git: merged as it is
        src = os.path.join(wt, rel) if wt and os.path.isfile(os.path.join(wt, rel)) else None
        rows.append((rel, src, rel in committed and not tracked))
    return rows


def archive(repo, branch, files):
    """Copy the lane's goal/progress files to the archive folder (the lane worktree's copy, else the branch's).
    Returns (folder, [names copied])."""
    dest = archive_dir(repo)
    done = []
    for rel, src, committed in files:
        target = os.path.join(dest, os.path.basename(rel))
        try:
            os.makedirs(dest, exist_ok=True)
            if src:
                shutil.copyfile(src, target)
            else:
                r = subprocess.run(['git', '-C', repo, 'show', f'{branch}:{rel}'], capture_output=True,
                                   stdin=subprocess.DEVNULL, timeout=60)
                if r.returncode != 0:
                    continue
                with open(target, 'wb') as fh:
                    fh.write(r.stdout)
        except (OSError, subprocess.SubprocessError):
            continue
        done.append(rel)
    return dest, done


START_COPIES = 'start-copies'  # the archive's subfolder for start copies (never next to the lane's own copy)
OFF = {'0', 'false', 'no', 'off'}


def tidy_on():
    """Config `land_tidy` (NIGHTLANE_LAND_TIDY): land sweeps start copies and older worktrees unless 0/false/no/off."""
    return str(config.get('NIGHTLANE_LAND_TIDY', '1')).strip().lower() not in OFF


def _tracked(checkout, rel):
    return _git(checkout, 'ls-files', '--error-unmatch', '--', rel)[0]


def _free_name(folder, name):
    """`name` in `folder`, or `<stem>.<n><ext>` (n = 2, 3, …) when that is taken: an earlier move is never overwritten."""
    stem, ext = os.path.splitext(name)
    target, n = os.path.join(folder, name), 2
    while os.path.lexists(target):
        target, n = os.path.join(folder, f'{stem}.{n}{ext}'), n + 1
    return target


def _move(src, folder):
    """Move file `src` into `folder` under a free name; never overwrites, never removes `src` before a verified copy.
    Returns the target path; raises OSError."""
    import filecmp
    os.makedirs(folder, exist_ok=True)
    target = _free_name(folder, os.path.basename(src))
    try:
        os.link(src, target)  # fails instead of overwriting
    except OSError:
        with open(src, 'rb') as fi, open(target, 'xb') as fo:  # another file system: copy, check, then remove
            try:
                shutil.copyfileobj(fi, fo)
                fo.close()
                shutil.copystat(src, target)
                if not filecmp.cmp(src, target, shallow=False):
                    raise OSError(f'the copy of {src} differs')
            except BaseException:
                fo.close()
                os.unlink(target)  # our own half-made copy, never a start copy: `src` is still in place
                raise
    os.unlink(src)
    return target


SLACK = 2  # seconds: a start copy's mtime may tie the lane's start time


def _since(lane, states):
    """When this lane's start copies were made: its record's `started`, else the time its worktree was added (the
    worktree's `.git` file is written once, by `git worktree add`), else None (no limit)."""
    mine = [(sid, st) for sid, st in states if sid == lane.get('lane')] \
        or [(sid, st) for sid, st in states if st.get('branch') == lane['branch']]
    hit = _newest(mine)
    if hit and _started(hit[1]):
        return _started(hit[1])
    try:
        return os.path.getmtime(os.path.join(lane['worktree'], '.git'))
    except (OSError, TypeError):
        return None


def _landed_since(st):
    """When an older landed lane's start copy was made at the latest: its `started`, else its `landed.at`."""
    if _started(st):
        return _started(st)
    try:
        return dt.datetime.fromisoformat(str(st['landed'].get('at'))).timestamp()
    except (ValueError, TypeError, OverflowError, OSError):
        return 0.0


def _kept_copy(repo, p, rel, copies, base, blobs):
    """True when the file `p` is already kept elsewhere: byte-identical to one of `copies` (the archived copy, the
    lane worktree's copy `archive` writes there), or one of the blobs of `rel` in `base`'s history (`blobs` caches
    them per (base, rel))."""
    import filecmp
    for c in copies:
        try:
            if c and os.path.isfile(c) and filecmp.cmp(p, c, shallow=False):
                return True
        except OSError:
            pass
    if not base:
        return False
    if (base, rel) not in blobs:
        ok, out = _git(repo, 'log', f'refs/heads/{base}', '--format=', '--raw', '--no-abbrev', '--', rel)
        rows = [ln.split() for ln in out.splitlines() if ln.startswith(':')] if ok else []
        blobs[(base, rel)] = {f[3] for f in rows if len(f) > 4 and f[3].strip('0')}  # 0000…: the path deleted
    if not blobs[(base, rel)]:
        return False
    ok, blob = _git(repo, 'hash-object', '--', p)
    return ok and blob in blobs[(base, rel)]


def start_copies(repo, lane, home, dest, names, left=None, base=None):
    """The untracked start copies of landed lanes still in the checkouts `run --worktree` copies goals from (the main
    checkout, and `home` when the base is checked out elsewhere; `land --tidy` passes a list of such checkouts). This
    lane's `names` (its archived goal/progress rels) first, then every older lane of this repo whose state record
    says it landed here and whose copy the archive holds. A file counts only when the lane had its own worktree (not
    one of those checkouts), the file sits at the lane's rel path there, git does not track it, no lane that has not
    landed uses that name, and the file is no newer than the lane's start (an older lane: its start, else its
    landing), so a goal written or edited later (a new goal reusing a landed lane's name) stays, unless its bytes
    equal the archived copy (or, for this lane, its worktree's copy) or a version of that path in the history of the
    base (`base` for this lane, an older lane's `landed.into`): an older nightlane or a manager rewrote the start
    copy, nothing is lost. Files left for that reason are added to `left` as (path, name, checkout, this lane's
    own?). Returns [(path, name, checkout)]."""
    wts = worktree.worktrees(repo)
    main = wts[0]['path'] if wts else repo
    homes = home if isinstance(home, (list, tuple)) else [home]  # `land --tidy`: every base's checkout at once
    checkouts = list(dict.fromkeys(c for c in (_real(main), *map(_real, homes)) if c))
    lane_ids = lambda sid, st: (lane.get('branch') and st.get('branch') == lane['branch']) \
        or (lane.get('lane') and sid == lane['lane'])  # `land --tidy` passes no lane: {}
    states = _states()
    open_names = {os.path.basename(str(f)) for sid, st in states if not st.get('landed') and not lane_ids(sid, st)
                  for f in (st['goal'], worktree.progress_of(str(st['goal'])))}
    wanted = []  # (rel, worktree, start time or None, this lane's own?, base)
    if lane.get('worktree'):
        since = _since(lane, states)
        wanted += [(rel, lane['worktree'], since, True, base) for rel in names]
    for sid, st in states:
        ld, goal, wt = st.get('landed'), str(st['goal']), st.get('worktree')
        if not isinstance(ld, dict) or not ld.get('repo') or _real(ld['repo']) != _real(main) or not wt \
                or lane_ids(sid, st):
            continue
        if _real(goal).startswith(_real(wt) + os.sep):
            rel = os.path.relpath(_real(goal), _real(wt))
        else:  # the goal path was pointed at its archived copy: the start copy sat in the goal folder
            gd = os.path.expanduser(core.GOAL_DIR)
            if os.path.isabs(gd):
                continue
            rel = os.path.join(gd, os.path.basename(goal))
        for r in (rel, worktree.progress_of(rel)):
            if os.path.isfile(os.path.join(dest, os.path.basename(r))):
                wanted.append((r, wt, _landed_since(st), False, ld.get('into')))
    hits, seen, blobs = [], set(), {}
    for rel, wt, since, own, into in wanted:
        if os.path.basename(rel) in open_names or _real(wt) in checkouts:  # a lane that ran in the checkout itself
            continue
        for c in checkouts:
            p = os.path.join(c, rel)
            if p in seen or not os.path.isfile(p) or os.path.islink(p) or _tracked(c, rel):
                continue
            seen.add(p)
            if since is not None and os.path.getmtime(p) > since + SLACK \
                    and not _kept_copy(repo, p, rel, [os.path.join(dest, os.path.basename(rel)),
                                                      os.path.join(wt, rel) if own else None], into, blobs):
                if left is not None:  # written or edited after the lane began, and kept nowhere else
                    left.append((p, os.path.basename(rel), c, own))
                continue
            hits.append((p, os.path.basename(rel), c))
    return hits


def tidy_start_copies(repo, lane, home, dest, names, dry_run=False, base=None):
    """Move the start copies (see start_copies) into `<dest>/start-copies/`. Returns the lines to print."""
    folder = os.path.join(dest, START_COPIES)
    newer = []
    hits = start_copies(repo, lane, home, dest, names, left=newer, base=base)
    kept = [f'left the start copy {p} where it is: changed after the lane started' for p, _, _, own in newer if own]
    older = [p for p, _, _, own in newer if not own]
    if older:
        kept.append(f'left {len(older)} start cop{"y" if len(older) == 1 else "ies"} of older landed lanes where '
                    f'{"it is" if len(older) == 1 else "they are"}: changed after the lane started and equal to no '
                    f'archived or committed copy ({", ".join(older[:10])}'
                    + (f' +{len(older) - 10} more)' if len(older) > 10 else ')'))
    if not hits:
        return kept
    mine = {os.path.basename(r) for r in names}

    def listing(ns):
        ns = [n for n in ns if n in mine] + [f'from older landed lanes: {n}' if i == 0 else n
                                             for i, n in enumerate(n for n in ns if n not in mine)]
        return ', '.join(ns[:10]) + (f' (+{len(ns) - 10} more)' if len(ns) > 10 else '')

    where = ', '.join(dict.fromkeys(c for _, _, c in hits))
    if dry_run:
        return [f'start copies ({listing([n for _, n, _ in hits])}): move out of {where} to {folder}'] + kept
    moved, lines = [], []
    for p, n, _ in hits:
        try:
            _move(p, folder)
            moved.append(n)
        except OSError as e:
            lines.append(f'could not move the start copy {p} to {folder}: {e}')
    if moved:
        lines.insert(0, f'start copies ({listing(moved)}) moved out of {where} to {folder}')
    return lines + kept


def _dirty(wt, safe):
    """What in worktree `wt` would be lost by removing it: ['untracked x', 'changed y'], files in `safe` skipped."""
    try:  # not _git: its strip() would eat the leading space of ' M file'
        r = subprocess.run(['git', '-C', wt, 'status', '--porcelain', '-z', '--untracked-files=all'],
                           capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
        ok, out = r.returncode == 0, r.stdout if r.returncode == 0 else (r.stderr or '?').strip()
    except (OSError, subprocess.SubprocessError) as e:
        ok, out = False, str(e)
    if not ok:
        return [f'git status failed ({out.splitlines()[-1] if out else "?"})']
    rows, left = out.split('\0'), []
    i = 0
    while i < len(rows):
        row = rows[i]
        i += 1
        if len(row) < 4:
            continue
        code, path = row[:2], row[3:]
        if code[0] in 'RC':
            i += 1  # the rename's old path follows
        if path in safe:
            continue
        left.append(('untracked ' if code == '??' else 'changed ') + path)
    return left


def delete_branch(repo, branch, base, where):
    """`git branch -d` (run where `base` is checked out, so git sees it merged); when git still refuses only because
    HEAD is another branch, delete it with a guarded update-ref, but only if `base` has every commit of it."""
    ok, err = _git(where, 'branch', '-d', branch)
    if ok:
        return True, ''
    sha = _sha(repo, f'refs/heads/{branch}')
    if sha and _git(repo, 'merge-base', '--is-ancestor', sha, f'refs/heads/{base}')[0]:
        ok, err2 = _git(repo, 'update-ref', '-m', f'nightlane land: {branch} landed into {base}', '-d',
                        f'refs/heads/{branch}', sha)
        if ok:
            return True, ''
        err = err2
    return False, (err.splitlines()[-1] if err else 'git refused')


def cleanup(repo, lane, base, home, archived):
    """Remove the landed lane's worktree and branch when nothing but the archived files would be lost. Returns
    (worktree removed?, lines to print)."""
    branch, wt = lane['branch'], lane.get('worktree')
    wts = worktree.worktrees(repo)
    if wt and wts and _real(wt) == _real(wts[0]['path']):
        return False, [f'kept {branch}: it is checked out in your main checkout {wt}']
    if wt:
        left = _dirty(wt, set(archived))
        if left:
            more = f' (+{len(left) - 8} more)' if len(left) > 8 else ''
            return False, [f'kept {wt}: ' + ', '.join(left[:8]) + more,
                           f'  the branch {branch} stays too; when you are done with them: '
                           f'git worktree remove {wt} && git branch -d {branch}']
        ok, err = _git(repo, 'worktree', 'remove', '--force', wt)
        if not ok:
            return False, [f'kept {wt}: git could not remove it ({err.splitlines()[-1] if err else "?"})']
    ok, err = delete_branch(repo, branch, base, home or repo)
    if not ok:
        return bool(wt), [(f'removed the worktree {wt}; ' if wt else '') + f'kept the branch {branch}: {err}']
    return bool(wt), [f'removed the worktree {wt} and the branch {branch}' if wt else f'deleted the branch {branch}']


def _iso_ts(s):
    try:
        return dt.datetime.fromisoformat(str(s)).timestamp()
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def _own_archived(wt, records, dest):
    """The goal/progress rel paths in worktree `wt` of the lane records naming it whose archived copy in `dest` is
    identical: removing them loses nothing."""
    import filecmp
    safe = set()
    for _, st in records:
        goal = st.get('goal')
        for p in (goal, st.get('progress'), worktree.progress_of(str(goal)) if goal else None):
            if not p or not _real(p).startswith(_real(wt) + os.sep):
                continue
            copy = os.path.join(dest, os.path.basename(str(p)))
            try:
                if os.path.isfile(p) and os.path.isfile(copy) and filecmp.cmp(p, copy, shallow=False):
                    safe.add(os.path.relpath(_real(p), _real(wt)))
            except OSError:
                continue
    return safe


def judge_worktrees(repo, base, skip_paths=(), skip_branches=(), dest=None):
    """Read-only: every `nightlane/*` worktree of `repo` other than the main checkout, the checkout that has its
    base, and those in `skip_paths`/`skip_branches`, as [{path, branch, base, records, removable, live, merged, why}].
    `base` is a branch name or a function (branch, records) -> branch name or None. Removable only when ALL hold:
    a lane record names it and none is live or held; its branch tip is in the base, or a record says it landed
    (squash) at a sha on the base and the branch has no commit after `landed.at`; no record's tab exists or may
    exist (`supervisor.tab_exists` True or None), and for a headless record (no tab) its `agent_pid` is not alive
    (judged as `core.agent_left_alive` does); nothing in it but those lanes' own goal/progress files with
    identical archived copies. `merged`: git sees the branch in the base (so `delete_branch` can delete it)."""
    from nightlane import supervisor
    wts = worktree.worktrees(repo)
    main = _real(wts[0]['path']) if wts else _real(repo)
    dest = dest or archive_dir(repo)
    states = _states()
    skip_paths = {_real(x) for x in skip_paths if x}
    rows = []
    for w in worktree.lane_worktrees(repo):
        path, branch = w['path'], w['branch']
        if _real(path) == main or _real(path) in skip_paths or branch in skip_branches:
            continue
        recs = [(sid, st) for sid, st in states
                if _real(path) in (_real(st.get('worktree')), _real(st.get('repo')))]
        b = base(branch, recs) if callable(base) else base
        row = {'path': path, 'branch': branch, 'base': b, 'records': [sid for sid, _ in recs], 'removable': False,
               'live': any(st.get('status') in core.LIVE + core.HELD for _, st in recs), 'merged': False, 'why': ''}
        rows.append(row)
        if not recs:
            row['why'] = 'no lane record names it'
            continue
        if row['live']:
            row['why'] = 'its lane is still ' + next(st.get('status') for _, st in recs
                                                     if st.get('status') in core.LIVE + core.HELD)
            continue
        if not b or not _sha(repo, f'refs/heads/{b}'):
            row['why'] = 'no base branch known for it'
            continue
        if checkout_of(repo, b) and _real(checkout_of(repo, b)) == _real(path):
            row['why'] = f'it has the base {b} checked out'
            continue
        tip = _sha(repo, f'refs/heads/{branch}')
        row['merged'] = bool(tip) and _git(repo, 'merge-base', '--is-ancestor', tip, f'refs/heads/{b}')[0]
        if not row['merged']:
            squashed = False
            ok, times = _git(repo, 'log', '--format=%ct', f'refs/heads/{b}..refs/heads/{branch}')
            newest = max((int(x) for x in times.split() if x.isdigit()), default=0) if ok else None
            for _, st in recs:
                ld = st.get('landed')
                at = _iso_ts(ld.get('at')) if isinstance(ld, dict) else None
                if at is None or newest is None or not ld.get('sha') or newest > at:
                    continue
                if _git(repo, 'merge-base', '--is-ancestor', str(ld['sha']), f'refs/heads/{b}')[0]:
                    squashed = True
                    break
            if not squashed:
                row['why'] = f'{branch} has commits {b} does not have'
                continue
        tabs, pids = [], []
        for sid, st in recs:
            if st.get('backend') == 'headless':  # no tab: its agent process is what may still run there
                pid = st.get('agent_pid')
                if core._pid_alive(pid) and not core._started_after(pid, st.get('finished_at')):
                    pids.append(f'{sid} (pid {pid})')
                continue
            try:
                t = supervisor.tab_exists(sid)
            except Exception:
                t = None
            if t is not False:
                tabs.append(sid if t else f'{sid} (cannot tell)')
        if tabs or pids:
            row['why'] = '; '.join((['its tab may still be open: ' + ', '.join(tabs)] if tabs else []) +
                                   (['its agent is still running: ' + ', '.join(pids)] if pids else []))
            continue
        left = _dirty(path, _own_archived(path, recs, dest))
        if left:
            row['why'] = ', '.join(left[:4]) + (f' (+{len(left) - 4} more)' if len(left) > 4 else '')
            continue
        row['removable'] = True
    return rows


def sweep_worktrees(repo, lane, base, home, dry_run=False, kept=False, spare=()):
    """Remove the worktrees older finished lanes of this repo left behind, when nothing would be lost (see
    judge_worktrees); a branch goes only through `delete_branch`. `lane` (the one landing now) is never touched, nor
    the lanes in `spare` (resolved lanes still queued in this `land a b` run). Returns the lines to print: one per
    worktree removed, would be removed, or that git refused to remove; with `kept`, also one per worktree kept and
    why."""
    lines = []
    others = [lane, *spare]
    for row in judge_worktrees(repo, base, skip_paths=[home, *(x.get('worktree') for x in others)],
                               skip_branches=[x.get('branch') for x in others if x.get('branch')]):
        if not row['removable']:
            if kept:
                lines.append(f"kept {row['path']} ({row['branch']}): {row['why']}")
            continue
        wt, branch, b = row['path'], row['branch'], row['base']
        if dry_run:
            lines.append(f'remove the older lane worktree {wt} and its branch {branch}' if row['merged'] else
                         f'remove the older lane worktree {wt} (its branch {branch} stays: it landed squashed, '
                         f'git does not see it merged)')
            continue
        try:
            ok, err = _git(repo, 'worktree', 'remove', '--force', wt)
            if not ok:
                lines.append(f'kept the older lane worktree {wt}: git could not remove it '
                             f'({err.splitlines()[-1] if err else "?"})')
                continue
            ok, err = delete_branch(repo, branch, b, checkout_of(repo, b) or repo)
            if not ok and not row['merged']:
                err = f'it landed squashed into {b}, so git does not see it merged'
            lines.append(f'removed the older lane worktree {wt} and the branch {branch}' if ok else
                         f'removed the older lane worktree {wt}; kept the branch {branch}: {err}')
        except Exception as e:  # one worktree never stops the others
            lines.append(f'could not sweep the older lane worktree {wt}: {e}')
    return lines


def tidy_base(repo, into=None):
    """The base `land --tidy` judges each older lane worktree against, as judge_worktrees' `base` function: `into`
    for all, else the branch that lane would land into (`pick_base`: its newest record's goal `Base:` line, else the
    branch it was made from), else the base a record says it landed into. Never a lane branch or the branch itself."""
    def base(branch, records):
        if into:
            return into
        hit = _newest(records)
        goal = str(hit[1].get('goal') or '') if hit else ''
        b, _ = pick_base({'branch': branch, 'goal': goal if os.path.isfile(goal) else None}, repo)
        if not b:
            b = next((st['landed'].get('into') for _, st in sorted(records, key=lambda r: _started(r[1]),
                                                                    reverse=True)
                      if isinstance(st.get('landed'), dict) and st['landed'].get('into')), None)
        return None if not b or b == branch or b.startswith(worktree.PREFIX) else b
    return base


def tidy(repo, into=None, dry_run=False, out=None):
    """`nightlane land --tidy` with no lane: only the two sweeps a land runs afterwards, for a repo with nothing to
    land right now. Moves older landed lanes' start copies to the archive and removes older finished lanes'
    worktrees that lose nothing (each judged against its own base, see tidy_base); prints what went and what stayed
    and why. Always exit 0: what stays is said, not an error."""
    out = out or sys.stdout

    def say(line=''):
        print(line, file=out)

    if into and not _sha(repo, f'refs/heads/{into}'):
        say(f'✗ the branch {into} (--into) does not exist in {repo}')
        return 2
    say(f'{"dry run: would tidy" if dry_run else "tidying"} {repo}')
    dest = archive_dir(repo)
    wts = worktree.worktrees(repo)
    main = _real(wts[0]['path']) if wts else _real(repo)
    bases = [into] if into else [st['landed'].get('into') for _, st in _states()
                                 if isinstance(st.get('landed'), dict) and st['landed'].get('into')
                                 and _real(st['landed'].get('repo')) == main]
    homes = list(dict.fromkeys(h for h in (checkout_of(repo, b) for b in bases if b) if h and _real(h) != main))
    try:  # the main checkout and every base's checkout in one look, so each copy is named once
        lines = tidy_start_copies(repo, {}, homes, dest, [], dry_run=dry_run)
    except Exception as e:
        lines = [f'could not move the start copies to {os.path.join(dest, START_COPIES)}: {e}']
    try:
        lines += sweep_worktrees(repo, {}, tidy_base(repo, into), None, dry_run=dry_run, kept=True)
    except Exception as e:
        lines.append(f'could not sweep the older lane worktrees: {e}')
    for line in lines:
        say('  ' + line)
    if not lines:
        say('  nothing to tidy: no start copies of landed lanes, no lane worktrees')
    return 0


def proof_at_landing(lane):
    """The ticks (`id or title[:40]`) `nightlane verify` proves right now, before the worktree and branch are
    removed, as {lane id: [ticks]}: one list per state record of this lane, each asked for its own goal (a branch
    can have run more than one goal; one record's list never stands in for another's). A record that cannot be
    asked is left out; None when none could. Kept as `landed.proven`, so no screen later calls a landed lane's
    tick CLAIMED only because git can no longer show its commit."""
    out = {}
    for sid, st in _states():
        if st.get('branch') != lane['branch'] and sid != lane.get('lane'):
            continue
        try:
            from nightlane import verify
            goal = st.get('goal')
            root = core.lane_repo(st, goal) if goal and os.path.isfile(str(goal)) else None
            rows = verify.audit(goal, root, st=st).get('units') if root else None
        except Exception:
            rows = None
        if rows is not None:
            out[sid] = [r['id'] or r['title'][:40] for r in rows if r['status'] == 'VERIFIED']
    return out or None


def record_landed(lane, base, sha, dest, archived, repo=None, proven=None):
    """Mark the lane's state record(s) "landed into <base> at <sha>"; point a goal/progress path that is gone at
    its archived copy so the report can still read it. `landed.repo` keeps the repo it landed into, so the
    proof is still checked there after the worktree is gone, from any folder. `landed.proven` keeps the
    ticks proven at landing; `proven` is proof_at_landing's {lane id: [ticks]} and each record gets only its own
    list (a record not in it gets none: verify.landed_proven then reads it as an older record)."""
    copies = {os.path.basename(r): os.path.join(dest, os.path.basename(r)) for r in archived}
    for sid, st in _states():
        if st.get('branch') != lane['branch'] and sid != lane.get('lane'):
            continue
        st['landed'] = {'into': base, 'sha': sha, 'at': core.now().isoformat(timespec='seconds')}
        if repo:
            st['landed']['repo'] = os.path.abspath(repo)
        if isinstance(proven, dict) and proven.get(sid) is not None:
            st['landed']['proven'] = list(proven[sid])
        for k in ('goal', 'progress'):
            p = st.get(k)
            if p and not os.path.isfile(str(p)) and os.path.isfile(copies.get(os.path.basename(str(p)), '')):
                st[k] = copies[os.path.basename(str(p))]
        try:
            core.save(st, sid)
        except OSError:
            pass


def landed_text(st):
    """'landed into <base> at <sha7>' for a lane state record, '' when it has not landed."""
    ld = st.get('landed') if isinstance(st, dict) else None
    if not isinstance(ld, dict) or not ld.get('into'):
        return ''
    return f"landed into {ld['into']} at {str(ld.get('sha') or '?')[:7]}"


def land(arg, repo, into=None, dry_run=False, out=None, keep=False, spare=()):
    """Land one lane. Returns the exit code: 0 landed (or nothing to land / dry run), 1 failed, 2 refused.
    `spare`: resolved lanes still queued in this run, whose worktrees the sweep afterwards must leave alone."""
    out = out or sys.stdout

    def say(line=''):
        print(line, file=out)

    lane = resolve(arg, repo)
    if 'error' in lane:
        say(f'✗ {lane["error"]}')
        return 2
    branch = lane['branch']
    live = live_lane(lane)
    if live:
        sid, st = live
        say(f"✗ not landing {branch}: lane {sid} is still {st.get('status')} (cycle {st.get('cycle', '?')}). "
            f"Stop it first: NIGHTLANE_LANE={sid} nightlane stop")
        return 2
    base, why = pick_base(lane, repo, into)
    if not base:
        say(f'✗ not landing {branch}: no base branch known (no --into, no Base: line in the goal file, and git does '
            f'not say which branch it was made from). Name it: nightlane land {arg} --into <branch>')
        return 2
    if base == branch:
        say(f'✗ {branch} is its own base; pass --into <branch>')
        return 2
    if why != '--into' and base.startswith(worktree.PREFIX):
        # 16 Dec: another manager had the main checkout on a lane branch when this lane started, so git says it was
        # made from that lane; landing there would hide the work in another lane's branch
        say(f'✗ not landing {branch}: its base {base} ({why}) is another lane\'s branch, not a base. '
            f'Name the real one: nightlane land {arg} --into <branch>')
        return 2
    old = _sha(repo, f'refs/heads/{base}')
    if not old:
        say(f'✗ the base branch {base} ({why}) does not exist in {repo}; pass --into <branch>')
        return 2
    ok, n = _git(repo, 'rev-list', '--count', f'{base}..{branch}')
    if ok and n.strip() == '0':
        say(f'✓ nothing to land: {base} already has every commit of {branch}')
        return 0
    cmd = verify_all(lane.get('goal'))
    msg = merge_message(repo, base, branch)
    home = checkout_of(repo, base)
    extra = lane_files(lane, repo, old)
    drop = [rel for rel, _, committed in extra if committed]
    if dry_run:
        say(f'dry run: would land {branch} into {base} (base from {why})')
        say(f'  {n.strip()} commit{"s" if n.strip() != "1" else ""}, merge message: {msg}')
        say(f'  check: {cmd}' if cmd else '  check: none (the goal has no Verify-all: line), only merge')
        say(f'  then: git merge --ff-only in {home}' if home else
            f'  then: move {base} with git update-ref (no checkout has it)')
        if extra:
            say(f'  goal and progress files: ' + (f'left out of {base} ({", ".join(drop)}), ' if drop else '')
                + f'copied to {archive_dir(repo)}')
        if not keep and tidy_on():
            for line in tidy_start_copies(repo, lane, home, archive_dir(repo), [rel for rel, _, _ in extra],
                                          dry_run=True, base=base):
                say('  then: ' + line)
        if keep:
            say('  then: keep the lane branch, worktree and start copies (--keep)')
        elif lane.get('worktree'):
            say(f"  then: remove the worktree {lane['worktree']} and the branch {branch}, if nothing else is in it")
        else:
            say(f'  then: delete the branch {branch} (git branch -d)')
        if not keep and tidy_on():
            try:
                swept = sweep_worktrees(repo, lane, base, home, dry_run=True, spare=spare)
            except Exception as e:
                swept = [f'could not look at older lane worktrees: {e}']
            for line in swept:
                say('  then: ' + line)
        return 0

    tmp_dir = os.path.realpath(tempfile.mkdtemp(prefix='nightlane-land-'))
    wt = os.path.join(tmp_dir, worktree.slug(branch))
    tmp_branch = TEMP_PREFIX + worktree.slug(branch) + '-' + uuid.uuid4().hex[:6]
    ok, err = _git(repo, 'worktree', 'add', '-q', '-b', tmp_branch, wt, old)
    if not ok:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        say(f'✗ could not make a temporary worktree: {err}')
        return 1
    handoffs = handoff_files(repo, (home, repo), old)  # the managers' append-only hand-off files in this repo
    ok, err = _git(wt, 'merge', '--no-ff', '-m', msg, branch)
    if not ok:
        _, files = _git(wt, 'diff', '--name-only', '--diff-filter=U')
        files = files.splitlines()
        # a conflict on a goal/progress file the land leaves out of the base anyway (a kept lane landed again, its
        # progress edited on the branch: a modify/delete conflict) is settled by leaving it out; nothing else is
        dropped = [f for f in files if f in drop]
        if dropped and not _git(wt, 'rm', '-q', '--', *dropped)[0]:
            dropped = []
        # the lane's own goal/progress file that the base tracks (an earlier hand land put a copy there and changed
        # it) while the kept branch went on ticking units in it (22 Dec): the branch's copy is the newer one
        own = {rel for rel, _, _ in extra} - set(drop)
        theirs = [f for f in files if f in own]
        if theirs and not (_git(wt, 'checkout', '--theirs', '--', *theirs)[0]
                           and _git(wt, 'add', '--', *theirs)[0]):
            theirs = []
        files = [f for f in files if f not in dropped and f not in theirs]
        left = resolve_union(wt, files, handoffs) if files or dropped or theirs else ['(see git)']
        if not left:
            ok, err = _git(wt, 'commit', '--no-edit', '-q', '-m', msg)
            if not ok:
                left = files + dropped + theirs
        if left:
            _git(wt, 'merge', '--abort')
            _remove_temp(repo, wt, tmp_branch, tmp_dir)
            say(f'✗ {branch} does not merge cleanly into {base}; nothing moved. Conflicts in: {", ".join(left)}')
            say(f'  merge it by hand: git merge {branch}')
            return 1
        if files:
            say(f'kept both sides in {", ".join(files)} (both added lines; {base} first)')
        if dropped:
            they = 'they' if len(dropped) > 1 else 'it'
            say(f'left out {", ".join(dropped)} again ({they} changed on the kept branch)')
        if theirs:
            they = 'they' if len(theirs) > 1 else 'it'
            say(f"took the lane's copy of {', '.join(theirs)} ({base} tracks {'them' if they == 'they' else 'it'}; "
                f'{they} changed on both sides)')
    if drop:
        ok, err = _git(wt, 'rm', '-q', '--ignore-unmatch', '--', *drop)
        if ok:
            ok, err = _git(wt, 'commit', '--amend', '--no-edit', '-q')
        if not ok:
            say(f'✗ could not leave the goal and progress files out of the merge: {err}')
            say(f'  the merge is kept in {wt} (branch {tmp_branch})')
            return 1
    new = _sha(wt, 'HEAD')
    if cmd:
        say(f'checking the merge: {cmd}')
        try:
            from nightlane import slots
            # the wait shows on the landed lane (its branch), not on the tab that runs the land, nor on a lane
            # working in the folder `land` was typed in: the run folder is the temp worktree
            with slots.Slot(f'land {branch}: {cmd}', say=lambda m: say('  ' + m), lane=lane.get('lane') or '',
                            cwd=wt, branch=branch):
                t0 = time.monotonic()
                r = subprocess.run(cmd, shell=True, cwd=wt, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True, stdin=subprocess.DEVNULL)
            from nightlane import baseline  # the suite's length here, slot wait left out: the baseline timeout
            baseline.note_run(core.STATE_DIR, repo, time.monotonic() - t0, 'land', cmd)  # follows it
            rc, output = r.returncode, r.stdout or ''
        except OSError as e:
            rc, output = 1, str(e)
        if rc != 0:
            say(f'✗ the check failed (exit {rc}); {base} did not move. Failing lines:')
            for line in failing_lines(output):
                say('  ' + line)
            say(f'  the merge is kept to look at: {wt} (branch {tmp_branch})')
            return 1
    else:
        say(f'no Verify-all: line in the goal file, so nothing was checked; only merged')

    moved = _sha(repo, f'refs/heads/{base}')
    if moved != old:
        # 18 Dec: a manager's plan note committed on the base mid-check failed a 20 min land; a move that shares
        # no file with the merge is merged in, anything else still asks for a new land (and a new check)
        rebuilt, why = merge_moved(repo, base, old, moved, new)
        if not rebuilt:
            say(f'✗ {base} moved during the check ({old[:7]} → {(moved or "?")[:7]}; {why}); {base} did not move '
                f'to the merge. Run the land again: nightlane land {arg}')
            say(f'  the merge is kept in {wt} (branch {tmp_branch})')
            return 1
        say(why)
        old, new = moved, rebuilt
    if home:
        clash = overlap(home, old, new)
        # GitHub issue #2: the supervisor appends hand-offs to the manager's plan file without committing them; a
        # pure append is set aside around the fast-forward and put back after it, anything else still blocks
        tails = [c for c in clash if c in handoffs]
        if tails and len(tails) == len(clash):
            ok, err, clash = ff_keeping_tails(home, old, new, tails, say)
        if clash:
            say(f'✗ {base} is checked out in {home} and has uncommitted changes in files this merge changes '
                f'({", ".join(clash[:8])}{" …" if len(clash) > 8 else ""}); {base} did not move.')
            say(f'  the merge is ready as {new[:7]} in {wt}; commit or stash those changes, then: '
                f'git -C {home} merge --ff-only {new[:12]}')
            return 1
        if not tails:
            ok, err = _git(home, 'merge', '--ff-only', '-q', new)  # other uncommitted changes stay as they are
        elif ok:
            say(f'kept the uncommitted hand-off lines in {", ".join(tails)} (set aside, put back after it)')
    else:
        ok, err = _git(repo, 'update-ref', '-m', f'nightlane land {branch}', f'refs/heads/{base}', new, old)
    if not ok:
        say(f'✗ could not move {base} to {new[:7]}: {err.splitlines()[-1] if err else "git failed"}')
        say(f'  the merge is kept in {wt} (branch {tmp_branch})')
        return 1
    _remove_temp(repo, wt, tmp_branch, tmp_dir)
    say(f'✓ landed {branch} into {base} at {new[:7]}' + (' (check passed)' if cmd else ''))
    from nightlane import lessons  # Learned: lines → the repo's .nightlane/LESSONS.md (before cleanup)
    lp, nl = lessons.promote(worktree.progress_of(lane['goal']) if lane.get('goal') else None, repo)
    if nl:
        say(f'  {nl} lesson{"s" if nl != 1 else ""} from the progress file merged into {lp}')
    proven = proof_at_landing(lane)  # before the worktree and the branch go
    dest, copied = archive(repo, branch, extra) if extra else (archive_dir(repo), [])
    if copied:
        names = ', '.join(os.path.basename(c) for c in copied)
        # name only what was really left out: a goal file the base already tracks stays in it (22 Dec: the line said
        # "left out of main" while main held the lane's goal file)
        out_, in_ = ([os.path.basename(r) for r, _, d in extra if d == want] for want in (True, False))
        where = (f'; left out of {base}' if out_ and not in_ else
                 (f'; {", ".join(out_)} left out of {base}' if out_ else '')
                 + (f'; {", ".join(in_)} kept in {base} (it tracks {"them" if len(in_) > 1 else "it"})'
                    if in_ and out_ else ''))
        say(f'  goal and progress files ({names}) copied to {dest}{where}')
    if not keep and tidy_on():  # the start copy `run --worktree` left in the checkout it was started from
        try:
            tidied = tidy_start_copies(repo, lane, home, dest, copied, base=base)
        except Exception as e:  # the base has moved: never skip the cleanup and the landed record over a tidy
            tidied = [f'could not move the start copies to {os.path.join(dest, START_COPIES)}: {e}']
        for line in tidied:
            say('  ' + line)
    if not keep:
        _, lines = cleanup(repo, lane, base, home, copied)
        for line in lines:
            say('  ' + line)
    if not keep and tidy_on():  # worktrees older finished lanes of this repo left behind, when nothing is lost
        try:
            swept = sweep_worktrees(repo, lane, base, home, spare=spare)
        except Exception as e:  # the base has moved: never skip the landed record over a sweep
            swept = [f'could not sweep the older lane worktrees: {e}']
        for line in swept:
            say('  ' + line)
    record_landed(lane, base, new, dest, copied, repo, proven)
    return 0


def cli(argv, out=None):
    p = core.Parser(prog='nightlane land',
                                description='Merge a finished lane into its base branch, check it, then move the base.')
    p.add_argument('lane', nargs='*', help='a goal file, a lane id, or a branch (nightlane/x or x); several land '
                                           'in the given order, stopping at the first that fails '
                                           '(required unless --tidy)')
    p.add_argument('--into', help="the base branch (default: the goal's Base: line, else the branch the lane was made from)")
    p.add_argument('--dry-run', action='store_true', help='say what would happen, change nothing')
    p.add_argument('--keep', action='store_true', help="keep the lane's branch, worktree and start copies after it lands")
    p.add_argument('--repo', default='.', help='the repo (default: the current directory)')
    p.add_argument('--tidy', action='store_true',
                   help="with no lane: only move landed lanes' start copies to the archive and remove older finished "
                        "lanes' worktrees that lose nothing (a land does both afterwards anyway)")
    a = p.parse_args(argv)
    if not a.lane and not a.tidy:
        p.error('the following arguments are required: lane')
    if not a.lane and a.keep:
        p.error('--tidy with --keep and no lane does nothing: drop --keep')
    ok, top = _git(a.repo, 'rev-parse', '--show-toplevel')
    if not ok:
        print(f'✗ {os.path.abspath(a.repo)} is not a git repo', file=out or sys.stdout)
        return 2
    wts = worktree.worktrees(top)
    repo = wts[0]['path'] if wts else top
    if not a.lane:
        return tidy(repo, into=a.into, dry_run=a.dry_run, out=out)
    if len(a.lane) == 1:
        return land(a.lane[0], repo, into=a.into, dry_run=a.dry_run, out=out, keep=a.keep)
    return land_many(a.lane, repo, into=a.into, dry_run=a.dry_run, out=out, keep=a.keep)


def land_many(lanes, repo, into=None, dry_run=False, out=None, keep=False):
    """Land `lanes` in order; stop at the first that fails and say which landed, which failed, which were not tried."""
    out = out or sys.stdout
    done = []
    queued = [resolve(x, repo) for x in lanes]  # before any land: the sweep after one must spare the ones to come
    for i, arg in enumerate(lanes):
        if i:
            print(file=out)
        name = _name(arg, repo)  # before landing: a cleaned-up lane can no longer be resolved
        spare = [x for x in queued[i + 1:] if 'error' not in x]
        rc = land(arg, repo, into=into, dry_run=dry_run, out=out, keep=keep, spare=spare)
        if rc != 0:
            print(file=out)
            print(f'landed: {", ".join(done) or "none"}', file=out)
            print(f'not landed: {name}', file=out)
            rest = [_name(x, repo) for x in lanes[i + 1:]]
            if rest:
                print(f'not tried: {", ".join(rest)}', file=out)
            return rc
        done.append(name)
    print(file=out)
    print(f'{"would land" if dry_run else "landed"}: {", ".join(done)}', file=out)
    return 0


def _name(arg, repo):
    lane = resolve(arg, repo)
    return lane.get('branch') or arg
