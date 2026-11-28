"""Goal-file and PROGRESS-file conventions (v2 U9) — one parser shared by the hooks, the supervisor and the dashboard.

Goal file: every markdown checkbox line is a unit. The indented lines under it (until the next checkbox or heading)
are its body. Conventions, all optional (an old-style `- [ ] text` goal keeps parsing):

    - [ ] U3 [P] Title after:U1,U2            id `U<n>`; `[P]` = may run in parallel; `after:` = dependencies
      - verify: python3 -m unittest ...       per-unit verify command
      - BLOCKED(owner): which API key? — since 2026-11-27     owner question; the unit is not actionable
      - BLOCKED(dep:U2)                       waits on another unit
    - [x] U1 Title. done: a43ee02             a tick with its commit sha
    - [ ] U4 Hard refactor model:opus          `model:` on the unit line = the model for that unit's cycle (v3 U33)

Cheat check: when the goal uses ids, a `[x]` unit without `done: <sha>` is flagged `unverified`.

PROGRESS file: blocks headed `### <date> cycle N — U<n>` with `Result:`, `Evidence:`, `Learned:`, `**Next:**` and
`**Ask:**` (an owner question). The open asks are the ones in the LAST block.

Python 3 stdlib only; every reader returns None for an unreadable file and never raises.
"""
import re

CHECK_RE = re.compile(r'^(\s*)[-*]\s*\[([ xX])\]\s?(.*)$')
HEAD_RE = re.compile(r'^#{1,6}\s')
ID_RE = re.compile(r'^\s*(?:\*\*)?U(\d+[a-z]?)\b')  # U3, or a split unit U5a / U7h
AFTER_RE = re.compile(r'\bafter:\s*(U\d+[a-z]?(?:\s*,\s*U\d+[a-z]?)*)', re.I)
PAR_RE = re.compile(r'\[P\]')
VERIFY_RE = re.compile(r'\bverify:\s*`?([^`\n]+?)`?\s*$', re.I | re.M)
DONE_RE = re.compile(r'\bdone:\s*`?([0-9a-f]{7,40})\b', re.I)
# BLOCKED only counts at the start of a body line (after its bullet) and outside `code` — prose that merely
# describes the convention (as this repo's own goal file does) must not block the unit.
BLOCK_OWNER_RE = re.compile(r'^(?:[-*]\s+)?\**BLOCKED\(owner\)\**\s*:?\s*(.*)', re.I | re.M)
BLOCK_DEP_RE = re.compile(r'^(?:[-*]\s+)?\**BLOCKED\(dep:\s*(U\d+[a-z]?)\s*\)', re.I | re.M)
CODE_RE = re.compile(r'`[^`\n]*`')
# v3 U33: `model:<name>` on the unit line (outside `code`) picks the headless agent's model for that unit's cycle
MODEL_RE = re.compile(r'(?<![\w`])model:\s*([A-Za-z0-9][\w.:/\[\]-]*)', re.I)
SINCE_RE = re.compile(r'\s*[—–-]+\s*since\s+(\S+)\s*$', re.I)

ENTRY_RE = re.compile(r'^###\s+(.*)$', re.M)
CYCLE_RE = re.compile(r'\bcycle\s+(\d+)', re.I)
UNIT_IN_HEAD_RE = re.compile(r'\bU(\d+[a-z]?)\b')
NEXT_RE = re.compile(r'\*\*Next:\*\*\s*(.*)')
# like BLOCKED: an ask only counts at the start of a line (after its bullet), never inside `code` prose
ASK_RE = re.compile(r'^\s*(?:[-*]\s+)?\*\*Ask:\*\*\s*(.*)', re.M)
RESULT_RE = re.compile(r'^Result:\s*(.*)$', re.M)


def read_text(path):
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            return f.read()
    except (OSError, TypeError):
        return None


def _ids(s):
    return [f'U{n}' for n in re.findall(r'U(\d+[a-z]?)', s)]


def parse_goal_text(text):
    units, cur = [], None
    for line in text.splitlines():
        m = CHECK_RE.match(line)
        if m:
            title = m.group(3).strip()
            idm = ID_RE.match(title)
            cur = {'id': f'U{idm.group(1)}' if idm else None, 'title': title, 'done': m.group(2) in 'xX',
                   'body': []}
            units.append(cur)
        elif HEAD_RE.match(line):
            cur = None
        elif cur is not None and line.strip():
            cur['body'].append(line.strip())
    for u in units:
        _annotate(u)
    return _summarise(units)


def _annotate(u):
    u['body_lines'] = u.pop('body')
    whole = '\n'.join([u['title'], *u['body_lines']])
    a = AFTER_RE.search(whole)
    u['after'] = _ids(a.group(1)) if a else []
    u['parallel'] = bool(PAR_RE.search(u['title']))
    v = VERIFY_RE.search(whole)
    u['verify'] = v.group(1).strip() if v else None
    d = DONE_RE.search(whole)
    u['sha'] = d.group(1) if d else None
    mo = MODEL_RE.search(CODE_RE.sub('', u['title']))
    u['model'] = mo.group(1).rstrip('.:') or None if mo else None  # 'model:x.' ends a sentence
    u['blocked'] = None
    body = CODE_RE.sub('', '\n'.join(u['body_lines']))
    dep = BLOCK_DEP_RE.search(body)
    own = BLOCK_OWNER_RE.search(body)
    if own:
        q = own.group(1).strip()
        since = SINCE_RE.search(q)
        if since:
            q = q[:since.start()].strip()
        u['blocked'] = {'kind': 'owner', 'question': q, 'since': since.group(1) if since else None}
    elif dep:
        on = dep.group(1)
        u['blocked'] = {'kind': 'dep', 'on': 'U' + on[1:]}
        if u['blocked']['on'] not in u['after']:
            u['after'].append(u['blocked']['on'])
    del u['body_lines']
    if u['done']:
        u['blocked'] = None  # a ticked unit is closed, whatever note is left under it


def _summarise(units):
    uses_ids = any(u['id'] for u in units)
    by_id = {u['id']: u for u in units if u['id']}
    for u in units:
        u['unverified'] = bool(uses_ids and u['done'] and not u['sha'])

    stuck_memo = {}

    def stuck(u, seen=()):
        """BLOCKED(owner) itself, or (transitively) waiting on such a unit. BLOCKED(dep:Ux) on a workable Ux is
        just a dependency: it unblocks once Ux is ticked, so it still counts as open work."""
        key = id(u)
        if key in stuck_memo:
            return stuck_memo[key]
        if u['done']:
            res = False
        elif u['blocked'] and u['blocked']['kind'] == 'owner':
            res = True
        else:
            res = False
            for d in u['after']:
                dep = by_id.get(d)
                if dep is None or dep['done'] or d in seen:
                    continue
                if stuck(dep, seen + (u['id'],)):
                    res = True
                    break
            if not res and u['blocked'] and u['blocked']['kind'] == 'dep':
                res = u['blocked']['on'] not in by_id  # waits on a unit that does not exist → never unblocks
        stuck_memo[key] = res
        return res

    for u in units:
        u['stuck'] = stuck(u)
        u['ready'] = (not u['done'] and not u['stuck']
                      and all(by_id[d]['done'] for d in u['after'] if d in by_id))
    open_ = [u for u in units if not u['done']]
    return {
        'units': units,
        'uses_ids': uses_ids,
        'total': len(units),
        'done': sum(u['done'] for u in units),
        'open': len(open_),
        'blocked': sum(u['stuck'] for u in open_),
        'actionable': sum(not u['stuck'] for u in open_),
        'ready': [u['id'] or u['title'][:60] for u in units if u['ready']],
        'unverified': [u['id'] for u in units if u['unverified']],
        'owner_questions': [{'id': u['id'], 'question': u['blocked']['question'], 'since': u['blocked']['since']}
                            for u in open_ if u['blocked'] and u['blocked']['kind'] == 'owner'],
    }


def next_unit(g):
    """The unit the next cycle should take: the first ready one (goal order), else None."""
    return next((u for u in (g or {}).get('units') or [] if u.get('ready')), None)


def parse_goal(path):
    text = read_text(path)
    return None if text is None else parse_goal_text(text)


def parse_progress_text(text):
    heads = list(ENTRY_RE.finditer(text))
    entries = []
    for i, h in enumerate(heads):
        body = text[h.end():heads[i + 1].start() if i + 1 < len(heads) else len(text)]
        head = h.group(1).strip()
        c = CYCLE_RE.search(head)
        u = UNIT_IN_HEAD_RE.search(head.split('—')[-1]) or UNIT_IN_HEAD_RE.search(head)
        r = RESULT_RE.search(body)
        nx = NEXT_RE.findall(body)
        entries.append({'head': head, 'cycle': int(c.group(1)) if c else None, 'unit': f'U{u.group(1)}' if u else None,
                        'result': r.group(1).strip()[:300] if r else '', 'next': nx[-1].strip()[:300] if nx else '',
                        'asks': [a.strip() for a in ASK_RE.findall(CODE_RE.sub('', body)) if a.strip()]})
    nexts = NEXT_RE.findall(text)
    nxt = nexts[-1].strip()[:300] if nexts else ''
    repeats = 0
    for e in reversed(entries):
        if e['next'] and e['next'] == (entries[-1]['next'] if entries else None):
            repeats += 1
        else:
            break
    return {'entries': entries, 'next': nxt, 'asks': entries[-1]['asks'] if entries else [],
            'next_repeats': repeats}


def parse_progress(path):
    text = read_text(path)
    return None if text is None else parse_progress_text(text)
