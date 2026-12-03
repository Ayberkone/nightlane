"""`nightlane accept` / `nightlane reject` — settle a claimed unit in one step (wave 6 W11).

    nightlane accept <goal.md> U3 --sha <sha>    you checked it: the tick now points at that commit
    nightlane reject <goal.md> U3 [--note TEXT]  untick it and say why, so the next run does it again

Both edit only that unit's lines (its checkbox line and the indented lines under it); every other byte of the goal
file stays as it was, line endings included. accept refuses a sha git does not have and leaves the file unchanged.

Python 3 stdlib only.
"""
import datetime
import os
import re
import sys

from nightlane import goalfile, verify
from nightlane.core import commit_size

ACCEPT_USAGE = """usage: nightlane accept <goal.md> U<n> --sha SHA [--repo DIR]

You checked a claimed unit and it is done: tick it and point its `done:` at that commit. Refused (exit 1, file
unchanged) when git does not have the commit. Only that unit's lines change.

  --sha SHA    the commit that does the unit (short or full)
  --repo DIR   the git repo to look in (default: the repo that holds the goal file)

exit: 0 accepted · 1 git has no such commit · 2 usage error"""

REJECT_USAGE = """usage: nightlane reject <goal.md> U<n> [--note TEXT]

A claimed unit is not done: untick it, drop its `done: <sha>`, and add `- rejected <date>: <note>` under it, so
the next run does it again. Only that unit's lines change.

  --note TEXT  why (default: "no commit proves it")

exit: 0 rejected · 1 the unit is not ticked · 2 usage error"""

DONE_SUB_RE = re.compile(r'\s*\bdone:\s*`?[0-9a-f]{7,40}\b`?', re.I)
BARE_BULLET_RE = re.compile(r'^\s*[-*]\s*$')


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


def find_unit(lines, uid):
    """(start, end) of the unit's lines: its checkbox line and the lines under it up to the next checkbox or
    heading. Raises ValueError with a message the owner can act on."""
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
    start = starts[0]
    end = start + 1
    while end < len(lines):
        body = lines[end].rstrip('\r\n')
        if goalfile.CHECK_RE.match(body) or goalfile.HEAD_RE.match(body):
            break
        end += 1
    return start, end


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


def accept(goal, uid, sha, repo=None):
    try:
        lines, start, end = _load(goal, uid)
    except ValueError as e:
        print(f'nightlane accept: {e}', file=sys.stderr)
        return 2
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
    new = list(lines)
    head, eol = _split_eol(new[start])
    new[start] = _tick(head, 'x') + eol
    for i in range(start, end):
        body, e = _split_eol(new[i])
        m = goalfile.DONE_RE.search(body)
        if m:
            new[i] = body[:m.start(1)] + short + body[m.end(1):] + e
            break
    else:
        head, eol = _split_eol(new[start])
        new[start] = head.rstrip() + f' done: {short}' + eol
    if new != lines:
        _write(goal, new)
    size = commit_size(ci['repo'], ci['sha'])
    sz = ''
    if size:
        n = size['files']
        sz = f" (+{size['insertions']}/-{size['deletions']}, {n} file{'' if n == 1 else 's'})"
    rows = verify.audit(goal, root).get('units') or []
    row = next((r for r in rows if r['id'] == uid), None)
    others = [r['id'] for r in rows if r['id'] and r['id'] != uid and ci['sha'].startswith((r.get('commit') or {}).get('sha') or '-')]
    vcmd = f'nightlane verify {_tilde(os.path.abspath(goal))}'
    if row and row['status'] == 'VERIFIED':
        print(f'{uid} accepted: its tick now points at {short}{verify.where_text(ci)} {ci["subject"][:80]}{sz}. '
              f'git proves it: VERIFIED.')
        if others:  # one commit may finish two units, so warn, don't refuse
            print(f'  note: {short} is also the commit for {", ".join(others)}; check it really does {uid} too.')
        print(f'  next: nightlane report, or {vcmd} to see every unit')
    else:
        why = (row or {}).get('reason') or 'see the verify output'
        print(f'{uid} accepted (its tick now points at {short}), but nightlane verify still says CLAIMED: {why}.')
        print(f'  next: {vcmd}, or pick a newer commit: nightlane accept {_tilde(os.path.abspath(goal))} {uid} '
              f'--sha <sha>')
    return 0


def _run_hint(goal):
    from nightlane import run  # U10: --worktree on a protected branch (lazy: run imports a lot)
    return run.run_hint(_tilde(os.path.abspath(goal)), os.path.dirname(os.path.abspath(goal)))


def reject(goal, uid, note=None, today=None):
    try:
        lines, start, end = _load(goal, uid)
    except ValueError as e:
        print(f'nightlane reject: {e}', file=sys.stderr)
        return 2
    m = goalfile.CHECK_RE.match(lines[start].rstrip('\r\n'))
    if m.group(2) not in 'xX':
        print(f'nightlane reject: {uid} is not ticked, so there is nothing to reject; nothing changed.',
              file=sys.stderr)
        return 1
    note = ' '.join((note or '').split()) or 'no commit proves it'
    today = today or datetime.date.today().isoformat()
    head, eol = _split_eol(lines[start])
    dropped = []
    out = []
    for i in range(start, end):
        body, e = _split_eol(lines[i])
        if i == start:
            body = _tick(body, ' ')
        shas = [x.group(0).split(':', 1)[1].strip(' `') for x in DONE_SUB_RE.finditer(body)]
        if shas:
            dropped += shas
            body = DONE_SUB_RE.sub('', body).rstrip()
            if i != start and BARE_BULLET_RE.match(body):
                continue
        if i == start:  # the note goes right under the unit line, so that line needs an end even at end of file
            nl = eol or next((_split_eol(x)[1] for x in lines if _split_eol(x)[1]), '\n')
            out.append(body + nl)
            out.append(f'{m.group(1)}  - rejected {today}: {note}' + e)
        else:
            out.append(body + e)
    _write(goal, lines[:start] + out + lines[end:])
    g = goalfile.parse_goal(goal) or {'units': []}
    u = next((x for x in g['units'] if x['id'] == uid), {})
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
    if not um:
        print(f'nightlane {cmd}: {pos[1]!r} is not a unit id (like U3)', file=sys.stderr)
        return 2
    uid = f'U{um.group(1)}{um.group(2).lower()}'
    if cmd == 'accept':
        if not opts.get('--sha'):
            print(f'nightlane accept: say which commit does {uid}: --sha <sha>\n\n{usage}', file=sys.stderr)
            return 2
        return accept(goal, uid, opts['--sha'].strip(), opts.get('--repo'))
    return reject(goal, uid, opts.get('--note'))
