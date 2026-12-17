"""`nightlane accept` / `nightlane reject` — settle a claimed unit in one step.

    nightlane accept <goal.md> U3 --sha <sha>    you checked it: the tick now points at that commit
    nightlane reject <goal.md> U3 [--note TEXT]  untick it and say why, so the next run does it again

Both edit only that unit's lines (its checkbox line and the indented lines under it); every other byte of the goal
file stays as it was, line endings included. accept refuses a sha git does not have and leaves the file unchanged.

Python 3 stdlib only.
"""
import datetime
import os
import re
import shlex
import subprocess
import sys

from nightlane import goalfile, verify
from nightlane.core import commit_size, git_out, repo_root

ACCEPT_USAGE = """usage: nightlane accept <goal.md> U<n> --sha SHA [--repo DIR] [--force]
       (an item with no id: its text, or a unique prefix of it, in quotes instead of U<n>)

You checked a claimed unit and it is done: tick it and point its `done:` at that commit. Refused (exit 1, file
unchanged) when git does not have the commit, or when the commit touches only the goal/progress files or no file
at all (--force accepts it anyway). The flags `nightlane verify` raises for that commit are printed. Only that
unit's lines change. A unit nightlane's checks rejected
keeps its REJECTED lines as history; its BLOCKED(nightlane) line becomes `- ACCEPTED(owner) <sha>: …`. On a lane
branch (nightlane/…) with no other change, the goal file is committed; otherwise accept prints the commit command.

  --sha SHA    the commit that does the unit (short or full)
  --repo DIR   the git repo to look in (default: the repo that holds the goal file)
  --force      accept a commit that touches only the goal/progress files (or nothing); its flag is still printed

exit: 0 accepted · 1 git has no such commit, or a goal/progress-only commit without --force · 2 usage error"""

REJECT_USAGE = """usage: nightlane reject <goal.md> U<n> [--note TEXT]
       (an item with no id: its text, or a unique prefix of it, in quotes instead of U<n>)

A claimed unit is not done: untick it, drop its own `done: <sha>` (a `done:` quoted elsewhere in its text stays),
and add `- rejected <date>: <note>` under it, so the next run does it again. Only that unit's lines change.

  --note TEXT  why (default: "no commit proves it"); a `done: <sha>` in it is written `done - <sha>`

exit: 0 rejected · 1 the unit is not ticked · 2 usage error"""


def _tilde(path):
    """A path as the owner types it (relative, else `~/…`, else absolute), quoted for the shell."""
    return verify.short_arg(os.path.abspath(path))


def _split_eol(line):
    body = line.rstrip('\r\n')
    return body, line[len(body):]


def _read(goal):
    try:
        with open(goal, encoding='utf-8', newline='') as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return None


def _write(goal, lines):
    with open(goal, 'w', encoding='utf-8', newline='') as f:
        f.write(''.join(lines))


def is_uid(key):
    return bool(re.fullmatch(r'U\d+(?:[a-z]\d*)*', key or ''))


def _find_item(lines, text):
    """The checkbox line of the item whose text is `text` (normalised like verify's text match), or
    failing that the one item it is a prefix of. Raises ValueError when none or several are."""
    want = verify.normalise_subject(text)
    items = [(i, m.group(3).strip()) for i, ln in enumerate(lines)
             for m in [goalfile.CHECK_RE.match(ln.rstrip('\r\n'))] if m]
    keys = [(i, t, verify.normalise_subject(t)) for i, t in items]
    hits = [k for k in keys if want and k[2] == want] or [k for k in keys if want and k[2].startswith(want)]
    if not hits:
        raise ValueError(f'no item starts with "{text}" in the goal file; nothing changed')
    if len(hits) > 1:
        names = '; '.join(f'"{verify._short(t, 50)}"' for _, t, _ in hits[:4])
        raise ValueError(f'{len(hits)} items start with "{text}" ({names}): give more of the text; nothing changed')
    return hits[0][0]


def item_names(lines, start, uid):
    """(label, arg): how messages name the unit and how a command line passes it. An id names itself; a plain item
    is "its text" in messages and verify.item_arg's quoted prefix on a command line."""
    if is_uid(uid):
        return uid, uid
    title = goalfile.CHECK_RE.match(lines[start].rstrip('\r\n')).group(3).strip()
    return f'"{verify._short(title, 60)}"', verify.item_arg(title)


def find_unit(lines, uid):
    """(start, end) of the unit's lines: its checkbox line and the lines under it up to the next checkbox or
    heading. `uid` is a unit id, or an item's text or a unique prefix of it. Raises ValueError
    with a message the owner can act on."""
    if not is_uid(uid):
        start = _find_item(lines, uid)
        return start, _unit_end(lines, start)
    starts, ids = [], []
    for i, ln in enumerate(lines):
        m = goalfile.CHECK_RE.match(ln.rstrip('\r\n'))
        if m:
            idm = goalfile.ID_RE.match(m.group(3).strip())
            if idm:
                ids.append(f'U{idm.group(1)}')
                if ids[-1] == uid:
                    starts.append(i)
    if not starts:
        known = ', '.join(dict.fromkeys(ids)) or 'none'
        raise ValueError(f'no unit {uid} in the goal file (its units: {known})')
    if len(starts) > 1:
        raise ValueError(f'{uid} appears {len(starts)} times in the goal file; give each unit its own id first')
    return starts[0], _unit_end(lines, starts[0])


def _unit_end(lines, start):
    end = start + 1
    while end < len(lines):
        body = lines[end].rstrip('\r\n')
        if goalfile.CHECK_RE.match(body) or goalfile.HEAD_RE.match(body):
            break
        end += 1
    return end


def _load(goal, uid):
    text = _read(goal)
    if text is None:
        raise ValueError(f'cannot read goal file: {goal}')
    lines = text.splitlines(keepends=True)
    start, end = find_unit(lines, uid)
    return lines, start, end


def _tick(line, mark):
    m = goalfile.CHECK_RE.match(line)
    i = line.index('[', len(m.group(1)))
    return line[:i + 1] + mark + line[i + 2:]


def _title_end(lines, start, end):
    """The index of the unit's last title line: the checkbox line and the unbulleted lines wrapped under it."""
    last = start
    for i in range(start + 1, end):
        body = lines[i].strip()
        if not body or goalfile.BULLET_RE.match(body):
            break
        last = i
    return last


def _settle_rejections(lines, start, end, short, today):
    """The owner accepted a unit nightlane's checks rejected. Its `BLOCKED(nightlane)` line becomes
    `- ACCEPTED(owner) <sha>: …` (after the last rejection when there is no BLOCKED line); the REJECTED lines stay as
    history. → (lines, how many rejections it settled); unchanged when no rejection is open."""
    body = [goalfile._mask_code(x.strip()) for x in lines[start + 1:end]]
    live = len(body) - len(goalfile.since_accepted(body))  # rejections above an earlier ACCEPTED are settled already
    rej = [start + 1 + i for i in range(live, len(body)) if goalfile.NL_REJECTED_RE.match(body[i])]
    blk = [start + 1 + i for i in range(live, len(body)) if goalfile.BLOCK_NL_RE.match(body[i])]
    if not rej and not blk:
        return lines, 0
    at = blk[0] if blk else rej[-1]
    text, e = _split_eol(lines[at])
    indent = text[:len(text) - len(text.lstrip())]
    e = e or next((_split_eol(x)[1] for x in lines if _split_eol(x)[1]), '\n')
    mark = (f'{indent}- ACCEPTED(owner) {short}: checked by the owner; the rejections above are settled '
            f'— {today}' + e)
    out = list(lines)
    if blk:
        out[at] = mark
    else:
        if not _split_eol(out[at])[1]:
            out[at] += e
        out.insert(at + 1, mark)
    for i in reversed(blk[1:]):
        del out[i]
    return out, len(rej)


LANE_PREFIX = 'nightlane/'  # = worktree.PREFIX: a lane's branch


def commit_goal(goal, uid, short):
    """After accept changed the goal file, commit it — only it — when it sits on a lane's branch
    (`nightlane/…`) whose tree has no other change. → one line saying what happened: the commit, or why not and the
    command that commits it. Never raises."""
    where = os.path.dirname(os.path.abspath(goal))
    top = repo_root(where)
    msg = f'settle: {uid} accepted at {short} (nightlane accept)'
    if not top:
        return None  # not in git: nothing to commit
    rel = os.path.relpath(os.path.realpath(os.path.abspath(goal)), os.path.realpath(top))
    cmd = f'git -C {_tilde(top)} commit -m {shlex.quote(msg)} -- {shlex.quote(rel)}'
    branch = git_out(['symbolic-ref', '-q', '--short', 'HEAD'], top) or ''
    try:  # raw output: git_out strips the first entry's leading status blank
        r = subprocess.run(['git', '-C', top, 'status', '--porcelain', '-z', '--untracked-files=all'],
                           capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        status = r.stdout if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        status = None
    why = None
    if not branch.startswith(LANE_PREFIX):
        why = f'{branch or "a detached HEAD"} is not a lane branch'
    elif status is None:
        why = 'git status failed'
    else:
        others = [e[3:] for e in status.split('\0') if len(e) > 3 and e[3:] != rel]
        if others:
            why = f'{len(others)} other changed file{"" if len(others) == 1 else "s"} in the tree'
        elif git_out(['ls-files', '--error-unmatch', '--', rel], top) is None:
            why = 'git does not track it'
    if why is None:
        try:
            r = subprocess.run(['git', '-C', top, 'commit', '-q', '-m', msg, '--', rel], capture_output=True,
                               text=True, timeout=60, stdin=subprocess.DEVNULL)
            ok = r.returncode == 0
            err = (r.stderr or r.stdout or '').strip().splitlines()
        except (OSError, subprocess.SubprocessError) as e:
            ok, err = False, [str(e)]
        if ok:
            sha = (git_out(['rev-parse', '--short=7', 'HEAD'], top) or '')
            return f'  committed the goal file on {branch}: {sha} {msg}'
        why = f'git commit failed: {err[-1][:120] if err else "no reason given"}'
    return f'  the goal file needs a commit ({why}): {cmd}'


def bookkeeping_only(goal, ci):
    """Why a commit proves nothing on its own (verify's flag for it), or None. A commit that
    touches no file, or only the goal file and progress files, ticks a box but does no unit."""
    if not ci['files']:
        return 'empty commit (touches no files)'
    rel = os.path.relpath(os.path.realpath(os.path.abspath(goal)), os.path.realpath(ci['repo']))
    if all(verify._bookkeeping(f, rel) for f in ci['files']):
        return 'only touches the goal/progress files'
    return None


def accept(goal, uid, sha, repo=None, today=None, force=False):
    try:
        lines, start, end = _load(goal, uid)
    except ValueError as e:
        print(f'nightlane accept: {e}', file=sys.stderr)
        return 2
    uid, arg = item_names(lines, start, uid)
    text_item = not is_uid(arg)
    root, how = verify.repo_source(goal, repo)
    if how == 'cwd':
        print(f'nightlane accept: checking {_tilde(root)}, {verify.CWD_NOTE}', file=sys.stderr)
    if not root:
        print(f'nightlane accept: not a git repo: {_tilde(repo or os.path.dirname(os.path.abspath(goal)))}'
              + ('' if repo else f' (nor {_tilde(os.getcwd())}, the folder this ran from; no lane repo for it is left)'
                                 ' — pass --repo DIR'), file=sys.stderr)
        return 2
    ci = verify.find_commit(root, sha)  # the root repo or a repo nested in it (frontend/ in ~/app)
    if not ci:
        where = 'this repo' if _tilde(root) == '.' else _tilde(root)
        print(f'nightlane accept: {sha} is not a commit in {where}; nothing changed.\n'
              f'  see the commits: git -C {_tilde(root)} log --oneline', file=sys.stderr)
        return 1
    short = ci['sha'][:7]
    hollow = bookkeeping_only(goal, ci)
    if hollow and not force:
        what = 'is an empty commit' if hollow.startswith('empty') else hollow
        print(f'nightlane accept: {short} ({ci["subject"][:60]}) {what}, so it does not do {uid}; '
              f'nothing changed. Accept it anyway: nightlane accept {_tilde(os.path.abspath(goal))} {arg} '
              f'--sha {short} --force', file=sys.stderr)
        return 1
    new = list(lines)
    head, eol = _split_eol(new[start])
    ticked = goalfile.CHECK_RE.match(head).group(2) in 'xX'
    new[start] = _tick(head, 'x') + eol
    # the unit's own note gets the new sha; an unticked unit has no first-match fallback (its untick dropped the
    # note, so a `done: <sha>` left in its text is a quote, never rewritten)
    own = goalfile.own_note([_split_eol(x)[0] for x in new[start:end]], fallback=ticked)
    if own:
        i, m = start + own[0], own[1]
        body, e = _split_eol(new[i])
        d = goalfile.DONE_RE.search(body, m.start())
        new[i] = body[:d.start(1)] + short + body[d.end(1):] + e
    else:  # `Title. done: <sha>` (the goal template's tick) — after the title's last wrapped line
        last = _title_end(new, start, end)
        body, e = _split_eol(new[last])
        new[last] = body.rstrip() + f' done: {short}' + e
    new, settled = _settle_rejections(new, start, end, short, today or datetime.date.today().isoformat())
    changed = new != lines
    if changed:
        _write(goal, new)
    size = commit_size(ci['repo'], ci['sha'])
    sz = ''
    if size:
        n = size['files']
        sz = f" (+{size['insertions']}/-{size['deletions']}, {n} file{'' if n == 1 else 's'})"
    rows = verify.audit(goal, root).get('units') or []
    title = goalfile.CHECK_RE.match(new[start].rstrip('\r\n')).group(3).strip()[:120]
    row = next((r for r in rows if (r['title'] == title if text_item else r['id'] == uid)), None)
    others = [r['id'] for r in rows if r['id'] and r['id'] != uid and ci['sha'].startswith((r.get('commit') or {}).get('sha') or '-')]
    vcmd = f'nightlane verify {_tilde(os.path.abspath(goal))}'
    if settled:  # the checks' BLOCKED line is gone, so nothing says this unit needs you any more
        print(f"{uid}: nightlane's {settled} rejection{'' if settled == 1 else 's'} kept as history, marked "
              f'ACCEPTED(owner) {short}; it is no longer blocked.')
    flags = (row or {}).get('flags') or []
    if row and row['status'] == 'VERIFIED' and flags:  # found in git but flagged is not a clean "proves it"
        print(f'{uid} accepted: its tick now points at {short}{verify.where_text(ci)} {ci["subject"][:80]}{sz}. '
              f'git has the commit, but nightlane verify flags it:')
        for f in flags:
            print(f'    ! suspicious: {f}')
        if others:
            print(f'  note: {short} is also the commit for {", ".join(others)}; check it really does {uid} too.')
        print(f'  next: check the commit, or pick another: nightlane accept {_tilde(os.path.abspath(goal))} {arg} '
              f'--sha <sha>')
    elif row and row['status'] == 'VERIFIED':
        print(f'{uid} accepted: its tick now points at {short}{verify.where_text(ci)} {ci["subject"][:80]}{sz}. '
              f'git proves it: VERIFIED.')
        if others:  # one commit may finish two units, so warn, don't refuse
            print(f'  note: {short} is also the commit for {", ".join(others)}; check it really does {uid} too.')
        print(f'  next: nightlane report, or {vcmd} to see every unit')
    else:
        why = (row or {}).get('reason') or 'see the verify output'
        print(f'{uid} accepted (its tick now points at {short}), but nightlane verify still says CLAIMED: {why}.')
        for f in flags:
            print(f'    ! suspicious: {f}')
        print(f'  next: {vcmd}, or pick a newer commit: nightlane accept {_tilde(os.path.abspath(goal))} {arg} '
              f'--sha <sha>')
    note = commit_goal(goal, uid, short) if changed else None
    if note:
        print(note)
    return 0


def _run_hint(goal):
    from nightlane import run  # --worktree on a protected branch (lazy: run imports a lot)
    return run.run_hint(_tilde(os.path.abspath(goal)), os.path.dirname(os.path.abspath(goal)))


def reject(goal, uid, note=None, today=None):
    try:
        lines, start, end = _load(goal, uid)
    except ValueError as e:
        print(f'nightlane reject: {e}', file=sys.stderr)
        return 2
    key, (uid, _arg) = uid, item_names(lines, start, uid)
    m = goalfile.CHECK_RE.match(lines[start].rstrip('\r\n'))
    if m.group(2) not in 'xX':
        print(f'nightlane reject: {uid} is not ticked, so there is nothing to reject; nothing changed.',
              file=sys.stderr)
        return 1
    note = goalfile.quote_done(' '.join((note or '').split())) or 'no commit proves it'  # a quoted sha is no tick
    today = today or datetime.date.today().isoformat()
    head, eol = _split_eol(lines[start])
    # the unit's own note goes, with its `, tests <sha>.` tail and any body line that only held a note; a
    # `done: <sha>` its text quotes stays word for word
    kept, dropped = goalfile.drop_notes([_split_eol(x)[0] for x in lines[start:end]])
    out = []
    for i in range(start, end):
        body, e = kept[i - start], _split_eol(lines[i])[1]
        if body is None:
            continue
        if i == start:  # the note goes right under the unit line, so that line needs an end even at end of file
            nl = eol or next((_split_eol(x)[1] for x in lines if _split_eol(x)[1]), '\n')
            out.append(_tick(body, ' ') + nl)
            out.append(f'{m.group(1)}  - rejected {today}: {note}' + e)
        else:
            out.append(body + e)
    _write(goal, lines[:start] + out + lines[end:])
    g = goalfile.parse_goal(goal) or {'units': []}
    title = m.group(3).strip()
    u = next((x for x in g['units'] if (x['title'] == title and not x['id'] if not is_uid(key) else x['id'] == uid)), {})
    what = f'its sha {", ".join(dropped)} dropped, ' if dropped else ''
    print(f'{uid} rejected: unticked, {what}note added: "rejected {today}: {note}".')
    if u.get('ready'):
        print(f'  it is open again; the next run does it: {_run_hint(goal)}')
    else:
        waits = [d for d in u.get('after') or []
                 if not next((x for x in g['units'] if x['id'] == d), {}).get('done', True)]
        print(f'  it is open again{" (it waits for " + ", ".join(waits) + " first)" if waits else ""}; '
              f'the next run picks it up: {_run_hint(goal)}')
    return 0


def cli(cmd, argv):
    usage = ACCEPT_USAGE if cmd == 'accept' else REJECT_USAGE
    if not argv or argv[0] in ('-h', '--help'):
        print(usage)
        return 0
    pos, opts, i = [], {}, 0
    flags = ('--sha', '--repo') if cmd == 'accept' else ('--note',)
    while i < len(argv):
        a = argv[i]
        if a in ('-h', '--help'):
            print(usage)
            return 0
        if cmd == 'accept' and a == '--force':
            opts[a] = True
            i += 1
            continue
        if a in flags:
            if i + 1 >= len(argv):
                print(f'nightlane {cmd}: {a} needs a value\n\n{usage}', file=sys.stderr)
                return 2
            opts[a] = argv[i + 1]
            i += 2
            continue
        if a.startswith('--') and a.split('=', 1)[0] in flags:
            k, v = a.split('=', 1)
            opts[k] = v
        elif a.startswith('-'):
            print(f'nightlane {cmd}: unknown option {a!r}\n\n{usage}', file=sys.stderr)
            return 2
        else:
            pos.append(a)
        i += 1
    if len(pos) != 2:
        print(f'nightlane {cmd}: give the goal file and one unit id, e.g. nightlane {cmd} GOAL.md U3\n\n{usage}',
              file=sys.stderr)
        return 2
    goal, um = pos[0], re.fullmatch(r'[Uu](\d+)([A-Za-z]?)', pos[1])
    if um:
        uid = f'U{um.group(1)}{um.group(2).lower()}'
    elif pos[1].strip():  # a plain checklist item, named by its text (a unique prefix is enough)
        uid = pos[1].strip()
    else:
        print(f'nightlane {cmd}: {pos[1]!r} is not a unit id (like U3) or an item\'s text', file=sys.stderr)
        return 2
    if cmd == 'accept':
        if not opts.get('--sha'):
            print(f'nightlane accept: say which commit does {uid if um else repr(uid)}: --sha <sha>\n\n{usage}', file=sys.stderr)
            return 2
        return accept(goal, uid, opts['--sha'].strip(), opts.get('--repo'), force=bool(opts.get('--force')))
    return reject(goal, uid, opts.get('--note'))
