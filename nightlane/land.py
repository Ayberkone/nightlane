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
6. Then the lane's worktree is removed and its branch deleted (`git branch -d`), only when the worktree holds nothing
   but those archived files; otherwise both are kept and what is there is listed. `--keep` skips this. The lane's
   state record gets "landed into <base> at <sha>" (`status --all`, the report).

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


def land(arg, repo, into=None, dry_run=False, out=None, keep=False):
    """Land one lane. Returns the exit code: 0 landed (or nothing to land / dry run), 1 failed, 2 refused."""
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
        if keep:
            say('  then: keep the lane branch and worktree (--keep)')
        elif lane.get('worktree'):
            say(f"  then: remove the worktree {lane['worktree']} and the branch {branch}, if nothing else is in it")
        else:
            say(f'  then: delete the branch {branch} (git branch -d)')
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
        left = resolve_union(wt, files, handoffs) if files else ['(see git)']
        if not left:
            ok, err = _git(wt, 'commit', '--no-edit', '-q', '-m', msg)
            if not ok:
                left = files
        if left:
            _git(wt, 'merge', '--abort')
            _remove_temp(repo, wt, tmp_branch, tmp_dir)
            say(f'✗ {branch} does not merge cleanly into {base}; nothing moved. Conflicts in: {", ".join(left)}')
            say(f'  merge it by hand: git merge {branch}')
            return 1
        say(f'kept both sides in {", ".join(files)} (both added lines; {base} first)')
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
        say(f'  goal and progress files ({names}) copied to {dest}' + (f'; left out of {base}' if drop else ''))
    if not keep:
        _, lines = cleanup(repo, lane, base, home, copied)
        for line in lines:
            say('  ' + line)
    record_landed(lane, base, new, dest, copied, repo, proven)
    return 0


def cli(argv, out=None):
    p = core.Parser(prog='nightlane land',
                                description='Merge a finished lane into its base branch, check it, then move the base.')
    p.add_argument('lane', nargs='+', help='a goal file, a lane id, or a branch (nightlane/x or x); several land '
                                           'in the given order, stopping at the first that fails')
    p.add_argument('--into', help="the base branch (default: the goal's Base: line, else the branch the lane was made from)")
    p.add_argument('--dry-run', action='store_true', help='say what would happen, change nothing')
    p.add_argument('--keep', action='store_true', help="keep the lane's branch and worktree after it lands")
    p.add_argument('--repo', default='.', help='the repo (default: the current directory)')
    a = p.parse_args(argv)
    ok, top = _git(a.repo, 'rev-parse', '--show-toplevel')
    if not ok:
        print(f'✗ {os.path.abspath(a.repo)} is not a git repo', file=out or sys.stdout)
        return 2
    wts = worktree.worktrees(top)
    repo = wts[0]['path'] if wts else top
    if len(a.lane) == 1:
        return land(a.lane[0], repo, into=a.into, dry_run=a.dry_run, out=out, keep=a.keep)
    return land_many(a.lane, repo, into=a.into, dry_run=a.dry_run, out=out, keep=a.keep)


def land_many(lanes, repo, into=None, dry_run=False, out=None, keep=False):
    """Land `lanes` in order; stop at the first that fails and say which landed, which failed, which were not tried."""
    out = out or sys.stdout
    done = []
    for i, arg in enumerate(lanes):
        if i:
            print(file=out)
        name = _name(arg, repo)  # before landing: a cleaned-up lane can no longer be resolved
        rc = land(arg, repo, into=into, dry_run=dry_run, out=out, keep=keep)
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
