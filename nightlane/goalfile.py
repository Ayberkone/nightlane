"""Goal-file and PROGRESS-file conventions — one parser shared by the hooks, the supervisor and the dashboard.

Goal file: every markdown checkbox line is a unit. The indented lines under it (until the next checkbox or heading)
are its body. Conventions, all optional (an old-style `- [ ] text` goal keeps parsing):

    - [ ] U3 [P] Title after:U1,U2            id `U<n>`; `[P]` = may run in parallel; `after:` = dependencies
      - verify: python3 -m unittest ...       per-unit verify command
      - BLOCKED(owner): which API key? — since 2026-11-27     owner question; the unit is not actionable
      - BLOCKED(dep:U2)                       waits on another unit
    - [x] U1 Title. done: a43ee02             a tick with its commit sha
      - REJECTED(nightlane): tests: … — 2026-11-30   nightlane's own tick checks unticked it (not a question)
      - BLOCKED(nightlane): rejected twice, see above  not retried by the lane; a morning item, not an owner question
      - BLOCKED(wait): until 2026-12-23 (date gate)   waits on a date or an outside event; not workable now
                                              (`until D` / `not before D`: workable again from 00:00 on D)
      - ACCEPTED(owner) a43ee02: …            `nightlane accept` settled the rejections above it (history now)
    - [ ] U4 Hard refactor model:opus          `model:` on the unit line = the model for that unit's cycle

Cheat check: when the goal uses ids, a `[x]` unit without `done: <sha>` is flagged `unverified`.

PROGRESS file: blocks headed `### <date> cycle N — U<n>` (or `## …`, see entry_heads) with `Result:`, `Evidence:`, `Learned:`, `**Next:**` and
`**Ask:**` (an owner question). The open asks are the ones in the LAST block.

Python 3 stdlib only; every reader returns None for an unreadable file and never raises.
"""
import datetime
import re

CHECK_RE = re.compile(r'^(\s*)[-*]\s*\[([ xX])\]\s?(.*)$')
HEAD_RE = re.compile(r'^#{1,6}\s')
UNIT_ID = r'U\d+(?:[a-z]\d*)*'  # U3, a split unit U5a / U7h, or a split of a split U4b3 / U9c4
ID_RE = re.compile(r'^\s*(?:\*\*)?U(\d+(?:[a-z]\d*)*)\b')
R_ID_RE = re.compile(r'^\s*(?:\*\*)?R(\d+)\b')  # R1, a unit the fresh review added (review.py)
AFTER_RE = re.compile(rf'\bafter:\s*({UNIT_ID}(?:\s*,\s*{UNIT_ID})*)', re.I)
PAR_RE = re.compile(r'\[P\]')
# `verify:` written in backticks (prose that names the convention) is not a command
VERIFY_RE = re.compile(r'(?<!`)\bverify:(?!`)\s*`?([^`\n]+?)`?\s*$', re.I | re.M)
VERIFY_ALL_RE = re.compile(r'^Verify-all:\s*`([^`\n]+)`', re.I | re.M)
# `Base: <branch>` (one line, like Verify-all) = the branch this lane's work lands on; other sessions commit there
BASE_RE = re.compile(r'^Base:[ \t]*`?([^\s`]+)`?', re.I | re.M)
# `verify: run Verify-all` (the goal template's wording) means the goal's own Verify-all command
RUN_VERIFY_ALL_RE = re.compile(r'^(?:run\s+)?(?:the\s+)?Verify-all\.?$', re.I)
DONE_RE = re.compile(r'\bdone:\s*`?([0-9a-f]{7,40})\b', re.I)
# A tick's whole `done:` note — `done: <sha>` and the sha refs a lane chains to it (`, tests <sha>`,
# `; verify `<sha>``) with its closing period — so an untick leaves no fragment such as ", tests ccde4df."
_SHA = r'`?[0-9a-f]{7,40}\b`?'
DONE_NOTE_RE = re.compile(r'[ \t]*(\(\s*)?(?:\balready\s+)?\bdone:\s*' + _SHA + r'(?:\s*[,;/+&]\s*(?:[A-Za-z][\w-]*:?\s+)?' + _SHA
                          + r')*(?(1)\s*\)|(?:\.(?=\s|$))?)', re.I)


BARE_BULLET_RE = re.compile(r'^\s*[-*]\s*$')  # a body line left with only its bullet once its note is gone


def strip_done(text):
    """`text` without its `done:` note(s) (see DONE_NOTE_RE), trailing blanks dropped."""
    return DONE_NOTE_RE.sub('', text).rstrip()


def quote_done(text):
    """Outside text copied into a unit (a review finding, a rejection reason, an issue task) with each `done: <sha>`
    written `done - <sha>` (`already done:` too): the sha stays readable but never parses as a tick note."""
    return DONE_RE.sub(lambda m: m.group(0)[:4] + ' - ' + m.group(0)[5:].lstrip(), text or '')


def _note_only(line):
    """True when the body line holds a `done:` note and nothing else but its bullet (`  - done: <sha>`)."""
    s = line.strip()
    return bool(DONE_RE.search(s)) and (not strip_done(s) or bool(BARE_BULLET_RE.match(strip_done(s))))


def _outside_code(line, m):
    """True when the `done:` word of `line`'s DONE_NOTE_RE match `m` is outside `code` (a quote in backticks is
    never a note)."""
    word = m.start() + len(m.group(0)) - len(m.group(0).lstrip(' \t('))
    return not any(c.start() <= word < c.end() for c in CODE_RE.finditer(line))


def own_note(lines, fallback=True):
    """Where the unit's own tick note is: (i, m) — `lines[i]` holds it, `m` is its DONE_NOTE_RE match — or None.
    `lines` are the unit's lines, its checkbox line (or title) first. The own note ends the last title line (the
    checkbox line or the last unbulleted line wrapped under it; outside `code`) or the checkbox line itself (nightlane
    and the HARD RULE format tick there even when the title wraps), else it is a body line holding only the note.
    Only a unit with none of these falls back: to the last note outside `code` on its title lines (`done: abc1234 —
    after: U4`, `**done: abc1234**`), else to its first `done: <sha>`. So a `done: <sha>` quoted earlier in the unit (a
    review finding copied into its title) is never its tick."""
    last = 0
    for i in range(1, len(lines)):
        s = lines[i].strip()
        if not s or BULLET_RE.match(s):
            break
        last = i
    for i in dict.fromkeys((last, 0)) if lines else ():
        notes = list(DONE_NOTE_RE.finditer(lines[i]))
        if notes and lines[i][notes[-1].end():].strip(' \t.') == '' and _outside_code(lines[i], notes[-1]):
            return i, notes[-1]
    for i in range(last + 1, len(lines)):
        if _note_only(lines[i]):
            return i, DONE_NOTE_RE.search(lines[i])
    for i in range(last, -1, -1) if fallback and lines else ():
        notes = [m for m in DONE_NOTE_RE.finditer(lines[i]) if _outside_code(lines[i], m)]
        if notes:
            return i, notes[-1]
    for i, ln in enumerate(lines if fallback else ()):
        d = DONE_RE.search(ln)
        if d:
            return i, next(m for m in DONE_NOTE_RE.finditer(ln) if m.start() <= d.start() < m.end())
    return None


def note_sha(m):
    """The sha of a DONE_NOTE_RE match (own_note's `m`)."""
    return DONE_RE.search(m.group(0)).group(1)


def drop_notes(lines):
    """The unit's lines (checkbox line first, no line ends) with its tick notes gone, for an untick: its own note
    (own_note) and every body line holding only a note; a `done: <sha>` quoted in its text stays word for word.
    → (lines, shas dropped); a dropped body line is None."""
    out, shas = list(lines), []
    own = own_note(lines)
    if own:
        i, m = own
        shas.append(note_sha(m))
        out[i] = (lines[i][:m.start()] + lines[i][m.end():]).rstrip()
    for i in range(1, len(lines)):
        if own and i == own[0]:
            if not out[i].strip() or BARE_BULLET_RE.match(out[i]):
                out[i] = None
        elif _note_only(lines[i]):
            shas += [d.group(1) for d in DONE_RE.finditer(lines[i])]
            out[i] = None
    return out, shas
# `already done: <sha>`: the unit's work was on the base before the lane started (another lane or a person did
# it). The tick names that older commit instead of redoing the work; rules/verify accept it when the commit is in the
# lane's history.
ALREADY_RE = re.compile(r'\balready\s+done:\s*`?([0-9a-f]{7,40})\b', re.I)
# BLOCKED only counts at the start of a body line (after its bullet) and outside `code` — prose that merely
# describes the convention (as this repo's own goal file does) must not block the unit. the colon is required
# (a wrapped description line that starts "BLOCKED(owner) on the unit…" is prose) and `answered` closes it.
BLOCK_OWNER_RE = re.compile(r'^(?:[-*]\s+)?\**BLOCKED\(owner\)\**\s*:\**\s*(?!\s|answered\b)(.*)', re.I)
BULLET_RE = re.compile(r'^[-*]\s')
BLOCK_DEP_RE = re.compile(rf'^(?:[-*]\s+)?\**BLOCKED\(dep:\s*({UNIT_ID})\s*\)', re.I | re.M)
CODE_RE = re.compile(r'`[^`\n]*`')
# nightlane's own tick checks write these under a unit (rules.apply); same "start of a body line" rule
NL_REJECTED_RE = re.compile(r'^(?:[-*]\s+)?\**REJECTED\(nightlane\)\**\s*:\**\s*(\S.*)', re.I)
BLOCK_NL_RE = re.compile(r'^(?:[-*]\s+)?\**BLOCKED\(nightlane\)\**\s*:\**\s*(\S.*)', re.I)
# a unit that waits on a date or an outside event (traffic, a deploy window): not workable now, and not a question
BLOCK_WAIT_RE = re.compile(r'^(?:[-*]\s+)?\**BLOCKED\(wait\)\**\s*:\**\s*(\S.*)', re.I)
# the date of a dated wait: `until 2026-12-23` or `not before 2026-12-23` (a wait on an event has none)
WAIT_DATE_RE = re.compile(r'\b(?:until|not\s+before)\s+(\d{4}-\d{2}-\d{2})\b', re.I)


def today():
    """The day a dated wait is judged against (tests pin it)."""
    return datetime.date.today()


def wait_date(text):
    """The ISO date of a `BLOCKED(wait)` text (`until D` / `not before D`), None for a wait on an event."""
    m = WAIT_DATE_RE.search(CODE_RE.sub('', str(text or '')))
    if not m:
        return None
    try:
        return datetime.date.fromisoformat(m.group(1)).isoformat()
    except ValueError:  # 2026-02-30: not a date, so the wait is on an event
        return None
# `nightlane accept` on a unit the checks rejected writes `- ACCEPTED(owner) <sha>: …`; the REJECTED lines above
# it stay as history but no longer count (no BLOCKED, and the gate's count of rejections starts again after it)
ACCEPTED_RE = re.compile(r'^(?:[-*]\s+)?\**ACCEPTED\(owner\)', re.I)
# A body line nightlane or the review wrote, or a block/accept note: never the owner's word on which files a unit may
# change (a rejection names the very judge file it rejected; rules._unit_names skips these)
NOTE_LINE_RE = re.compile(r'^(?:[-*]\s+)?\**(?:REJECTED|BLOCKED|ACCEPTED)\([^)]*\)|^(?:[-*]\s+)?(?:reviewed|closed) by '
                          r'nightlane\b|^[-*]\s+rejected \d{4}-\d{2}-\d{2}\b', re.I)


def since_accepted(lines):
    """The body lines after the unit's last `ACCEPTED(owner)` line (all of them when there is none)."""
    last = max((i for i, line in enumerate(lines) if ACCEPTED_RE.match(_mask_code(line.strip()))), default=-1)
    return lines[last + 1:]


def _mask_code(text):
    """`code` spans blanked to the same length: match on this, then read the words from the original text, so a
    marker inside `code` never counts but the `code` inside a real question is kept."""
    return CODE_RE.sub(lambda m: '\0' * len(m.group(0)), text)


# `model:<name>` on the unit line (outside `code`) picks the headless agent's model for that unit's cycle
MODEL_RE = re.compile(r'(?<![\w`])model:\s*([A-Za-z0-9][\w.:/\[\]-]*)', re.I)
REJECTED_RE = re.compile(r'^[-*]\s+rejected \d{4}-\d{2}-\d{2}\b', re.I | re.M)  # settle.reject's note
SINCE_RE = re.compile(r'\s*[—–-]+\s*since\s+(\S+)\s*$', re.I)

ENTRY_RE = re.compile(r'^###\s+(.*)$', re.M)
ENTRY2_RE = re.compile(r'^##\s+(.*)$', re.M)
CYCLE_RE = re.compile(r'\bcycle\s+(\d+)', re.I)


def entry_heads(text):
    """The progress blocks' heading matches. Blocks are `###` headings, or `##` ones when the file heads its cycles
    with `##` (`## Cycle 3 — …`, `## Run 2 cycle 1 — …`): then every `##` heading (manager notes too) starts a block
    and a `###` inside one is part of it. Before this, a `##` file was one block from its last `###` on, so an
    **Ask:** the owner had answered stayed open (and was re-sent) for the rest of the run."""
    two = list(ENTRY2_RE.finditer(text or ''))
    if any(CYCLE_RE.search(h.group(1)) for h in two):
        return two
    return list(ENTRY_RE.finditer(text or ''))
UNIT_IN_HEAD_RE = re.compile(r'\bU(\d+(?:[a-z]\d*)*)\b')
# A field that wraps onto following lines (indented or not) is one text. A continuation line is not blank,
# not a bullet, not a heading, not `**…`, and does not start a new `Word:` field (Evidence:, Decided:, Learned: …).
WRAPPED = r'(?:\n(?![ \t]*(?:[-*+] |\d+[.)] |\*\*|#|[A-Z][\w-]*(?:\([\w ]*\))?:(?:[ \t]|$)))[ \t]*\S.*)*'
NEXT_RE = re.compile(r'\*\*Next:\*\*[ \t]*(.*' + WRAPPED + ')')


def joined(raw):
    """A wrapped field's text on one line."""
    return ' '.join(str(raw).split())


def _next_text(raw):
    return ' '.join(raw.split())[:300]
# like BLOCKED: an ask only counts at the start of a line (after its bullet), never inside `code` prose
ASK_RE = re.compile(r'^\s*(?:[-*]\s+)?\*\*Ask:\*\*\s*(.*)', re.M)
RESULT_RE = re.compile(r'^Result:[ \t]*(.*' + WRAPPED + ')', re.M)  # wrapped lines too
# A question for the manager (another lane's files or work), never sent to the owner
MANAGER_ASK_RE = re.compile(r'^\s*(?:[-*]\s+)?\*\*Ask\(manager\):\*\*\s*(.*)', re.M | re.I)


def read_text(path):
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            return f.read()
    except (OSError, TypeError):
        return None


def goal_base(path):
    """The goal file's `Base:` branch, or None (no line, unreadable file)."""
    m = BASE_RE.search(read_text(path) or '')
    return m.group(1) if m else None


def _ids(s):
    return [f'U{n}' for n in re.findall(r'U(\d+(?:[a-z]\d*)*)', s)]


def unit_id(title):
    """`U3` / `U5a`, or `R2` for a unit the review added; None when the title has no id."""
    m = ID_RE.match(title)
    if m:
        return f'U{m.group(1)}'
    m = R_ID_RE.match(title)
    return f'R{m.group(1)}' if m else None


def parse_goal_text(text):
    units, cur = [], None
    for line in text.splitlines():
        m = CHECK_RE.match(line)
        if m:
            title = m.group(3).strip()
            cur = {'id': unit_id(title), 'title': title, 'done': m.group(2) in 'xX',
                   'body': []}
            units.append(cur)
        elif HEAD_RE.match(line):
            cur = None
        elif cur is not None and line.strip():
            cur['body'].append(line.strip())
    va = VERIFY_ALL_RE.search(text)
    for u in units:
        _annotate(u)
        if va and u['verify'] and RUN_VERIFY_ALL_RE.match(u['verify']):
            u['verify'] = va.group(1).strip()
    return _route_blocked(_summarise(units), text)


def _annotate(u):
    u['body_lines'] = u.pop('body')
    whole = '\n'.join([u['title'], *u['body_lines']])
    a = AFTER_RE.search(whole)
    u['after'] = _ids(a.group(1)) if a else []
    u['parallel'] = bool(PAR_RE.search(u['title']))
    v = VERIFY_RE.search(whole)
    u['verify'] = v.group(1).strip() if v else None
    own = own_note([u['title'], *u['body_lines']])  # the unit's own note, never a `done:` its text quotes
    u['sha'] = note_sha(own[1]) if own else None
    u['already'] = bool(u['done'] and own and ALREADY_RE.match(own[1].group(0).lstrip(' \t(')))
    mo = MODEL_RE.search(CODE_RE.sub('', u['title']))
    u['model'] = mo.group(1).rstrip('.:') or None if mo else None  # 'model:x.' ends a sentence
    u['blocked'] = None
    raw = '\n'.join(u['body_lines'])
    body = _mask_code(raw)
    u['rejected'] = not u['done'] and bool(REJECTED_RE.search(body))  # open again after `nightlane reject`
    dep = BLOCK_DEP_RE.search(body)
    live = since_accepted(u['body_lines'])  # rejections the owner accepted past are history
    u['rules_rejected'] = [line[m.start(1):].strip() for line in live
                           for m in [NL_REJECTED_RE.match(_mask_code(line))] if m]
    nl = next((line[m.start(1):].strip() for line in live
               for m in [BLOCK_NL_RE.match(_mask_code(line))] if m), None)
    wait = next((line[m.start(1):].strip() for line in u['body_lines']
                 for m in [BLOCK_WAIT_RE.match(_mask_code(line))] if m), None)
    day = wait_date(wait) if wait is not None else None
    over = bool(day and day <= today().isoformat())  # its date has come: workable again (else it parks again at once)
    if over:
        u['wait_over'] = {'id': u['id'] or u['title'][:40], 'until': wait, 'date': day}
    q = _owner_question(u['body_lines'])
    if q is not None:
        since = SINCE_RE.search(q)
        if since:
            q = q[:since.start()].strip()
        u['blocked'] = {'kind': 'owner', 'question': q, 'since': since.group(1) if since else None}
    elif nl is not None:
        u['blocked'] = {'kind': 'nightlane', 'reason': nl}
    elif wait is not None and not over:
        u['blocked'] = {'kind': 'wait', 'until': wait, 'date': day}
    elif dep:
        on = dep.group(1)
        u['blocked'] = {'kind': 'dep', 'on': 'U' + on[1:]}
        if u['blocked']['on'] not in u['after']:
            u['after'].append(u['blocked']['on'])
    if u['done']:
        u['blocked'] = None  # a ticked unit is closed, whatever note is left under it


def _owner_question(lines):
    """The unit's own `BLOCKED(owner): <q>` marker line, whole: unbulleted lines right under it are the rest of
    a wrapped question. None when there is no real marker (quoted in `code`, no colon, or `answered`)."""
    for i, line in enumerate(lines):
        m = BLOCK_OWNER_RE.match(_mask_code(line))
        if not m:
            continue
        parts = [line[m.start(1):].strip()]
        for more in lines[i + 1:]:
            if BULLET_RE.match(more) or HEAD_RE.match(more):
                break
            parts.append(more.strip())
        return ' '.join(p for p in parts if p)
    return None


def unit_question(u):
    """The question of a parsed unit's own BLOCKED(owner) line without its `— since` date, ticked or not (a ticked
    unit's u['blocked'] is None whatever note is left under it); None without such a line."""
    q = _owner_question(u.get('body_lines') or [])
    if q is None:
        return None
    since = SINCE_RE.search(q)
    return q[:since.start()].strip() if since else q


def _ask_lines(body, rx=None):
    """`**Ask:**` lines outside `code`, whole line each (a line under an Ask is prose, not more of the question).
    `rx=MANAGER_ASK_RE` → the `**Ask(manager):**` lines, the same way."""
    out = []
    for line in body.splitlines():
        m = (rx or ASK_RE).match(_mask_code(line))
        q = line[m.start(1):].strip() if m else ''
        if q and not NO_ASK_RE.match(q):
            out.append(q)
    return out


# `**Ask:** none.` (a block saying it has no question) is not a question
NO_ASK_RE = re.compile(r'^[*_(]*\s*(?:none|nothing|n/?a|-+|—)(?!\w)[^?]*$', re.I)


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
        elif u['blocked'] and u['blocked']['kind'] in ('owner', 'nightlane', 'wait'):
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
        'waits': [{'id': u['id'] or u['title'][:40], 'until': u['blocked']['until'], 'date': u['blocked']['date']}
                  for u in open_ if u['blocked'] and u['blocked']['kind'] == 'wait'],
        # dated waits whose day has come (no longer blocking): the supervisor tells the manager of a parked lane
        'waits_over': [u['wait_over'] for u in open_ if u.get('wait_over') and not u['stuck']],
        # Units nightlane's checks rejected twice — a morning item, never an owner question
        'rules_blocked': [{'id': u['id'] or u['title'][:40], 'reason': u['blocked']['reason'], 'rejections': u['rules_rejected']}
                          for u in open_ if u['blocked'] and u['blocked']['kind'] == 'nightlane'],
    }


def next_unit(g):
    """The unit the next cycle should take: the first ready one (goal order), else None."""
    return next((u for u in (g or {}).get('units') or [] if u.get('ready')), None)


def parse_goal(path):
    text = read_text(path)
    return None if text is None else parse_goal_text(text)


def parse_progress_text(text):
    heads = entry_heads(text)
    entries = []
    for i, h in enumerate(heads):
        body = text[h.end():heads[i + 1].start() if i + 1 < len(heads) else len(text)]
        head = h.group(1).strip()
        c = CYCLE_RE.search(head)
        u = UNIT_IN_HEAD_RE.search(head.split('—')[-1]) or UNIT_IN_HEAD_RE.search(head)
        r = RESULT_RE.search(body)
        nx = NEXT_RE.findall(body)
        entries.append({'head': head, 'cycle': int(c.group(1)) if c else None, 'unit': f'U{u.group(1)}' if u else None,
                        'result': joined(r.group(1))[:300] if r else '', 'next': _next_text(nx[-1]) if nx else '',
                        'asks': _ask_lines(body), 'manager_asks': _ask_lines(body, MANAGER_ASK_RE)})
    nexts = NEXT_RE.findall(text)
    nxt = _next_text(nexts[-1]) if nexts else ''
    repeats = 0
    for e in reversed(entries):
        if e['next'] and e['next'] == (entries[-1]['next'] if entries else None):
            repeats += 1
        else:
            break
    out = {'entries': entries, 'next': nxt, 'asks': entries[-1]['asks'] if entries else [],
           'manager_asks': entries[-1]['manager_asks'] if entries else [], 'next_repeats': repeats}
    out['asks'], out['ask_info'] = ask_history(entries)  # one entry per question, with how often it was asked
    return out


def parse_progress(path):
    text = read_text(path)
    return None if text is None else parse_progress_text(text)


# ---------------------------------------------------------------- Questions for the manager
# A goal's HARD RULES name the files and lanes this lane must leave alone ("Lanes run in parallel: `fix-x`
# (supervisor.py, …)"). A question about them, or about another lane's work, is for the manager, not the owner.
RULES_HEAD_RE = re.compile(r'^#{1,3}\s*HARD RULES\b.*$', re.I | re.M)
TOP_HEAD_RE = re.compile(r'^#{1,3}\s', re.M)
FILE_NAME_RE = re.compile(r'(?<![\w.~-])((?:[\w-]+/)*[\w-]+\.(?:py|md|json|jsx?|tsx?|toml|ya?ml|cfg|ini|txt|sh|html|css|go|rs|rb))'
                          r'(?![\w])')
LANE_NAME_RE = re.compile(r'`([A-Za-z][\w]*-[\w-]+)`')
SENTENCE_RE = re.compile(r'(?<=[.;])\s+(?=[A-Z])')
# a sentence that hands files to someone else: other lanes, owners, or a plain "do not touch"
OTHERS_RE = re.compile(r"\blanes?\b|\bowns?\b|\banother\b|\bother\b|off[- ]limits|"
                       r"\b(?:not|never|don'?t)\s+(?:touch|edit|change|modify)\b", re.I)
MINE_RE = re.compile(r'^\W*(?:your|my|this lane\'?s)\s+files\b', re.I)
OTHER_LANE_RE = re.compile(r"\b(?:another|other|the\s+[\w-]+)\s+lanes?(?:'s)?\b", re.I)


def _base(name):
    return name.rsplit('/', 1)[-1].lower()


def off_limits(goal_text):
    """{'files': basenames, 'lanes': lane names} the goal's HARD RULES give to others (empty sets without them)."""
    files, lanes, mine = set(), set(), set()
    m = RULES_HEAD_RE.search(goal_text or '')
    if m:
        nxt = TOP_HEAD_RE.search(goal_text, m.end())
        section = goal_text[m.end():nxt.start() if nxt else len(goal_text)]
        items = re.split(r'^\s*[-*]\s+', section, flags=re.M)
        for item in items:
            for sent in SENTENCE_RE.split(' '.join(item.split())):
                names = {_base(f) for f in FILE_NAME_RE.findall(sent)}
                if MINE_RE.match(sent):
                    mine |= names
                elif OTHERS_RE.search(sent):
                    files |= names
                    lanes |= set(LANE_NAME_RE.findall(sent))
    return {'files': files - mine, 'lanes': lanes}


def for_manager(question, limits):
    """True when `question` is about another lane's files or work (see off_limits), so the manager answers it."""
    q = question or ''
    if OTHER_LANE_RE.search(q):
        return True
    if limits['files'] & {_base(f) for f in FILE_NAME_RE.findall(q)}:
        return True
    return any(re.search(rf'(?<![\w-]){re.escape(n)}(?![\w-])', q) for n in limits['lanes'])


def _route_blocked(g, text):
    """BLOCKED(owner) questions about another lane's files or work move to g['manager_questions']."""
    lim = off_limits(text)
    qs = g['owner_questions']
    g['owner_questions'] = [q for q in qs if not for_manager(q['question'], lim)]
    g['manager_questions'] = [q for q in qs if for_manager(q['question'], lim)]
    return g


def split_for_manager(questions, g, p, goal_path):
    """(owner questions, manager questions) for a lane's report: the open `**Ask(manager):**` lines, the goal's
    manager BLOCKED questions and every owner Ask that is about another lane go to the manager."""
    lim = off_limits(read_text(goal_path) or '')
    owner = [q for q in questions if not for_manager(q, lim)]
    manager = ([f"{q['id'] or '?'}: {q['question']}" for q in g.get('manager_questions') or []]
               + list(p.get('manager_asks') or []) + [q for q in questions if for_manager(q, lim)])
    return owner, manager


# ---------------------------------------------------------------- An open question is asked once
# Lanes copy an open **Ask:** into every later block, often reworded ("(still open from cycle 1) …"). The same question
# = the same text once normalised, the same first 60 characters, or mostly the same words.
STILL_OPEN_RE = re.compile(r'^\s*\((?:still\s+open|open|again|repeat(?:ed)?|unchanged)\b[^)]*\)\s*:?\s*', re.I)
WORD_RE = re.compile(r"[\w.:/'-]+")


def norm_ask(q):
    """A question's text for comparing: no "(still open …)" prefix, no backticks, lower case, single spaces."""
    q = STILL_OPEN_RE.sub('', str(q or '')).replace('`', '')
    return ' '.join(q.lower().split()).rstrip(' .?!')


def _words(n):
    return {w.strip(".:/'-") for w in WORD_RE.findall(n)} - {''}


def same_ask(a, b):
    na, nb = norm_ask(a), norm_ask(b)
    if not na or not nb:
        return False
    if na == nb or (min(len(na), len(nb)) >= 60 and na[:60] == nb[:60]):
        return True
    wa, wb = _words(na), _words(nb)
    return min(len(wa), len(wb)) >= 6 and len(wa & wb) / len(wa | wb) >= 0.6


def ask_history(entries):
    """(open asks, info): the last block's asks, each question once, and per question {'question', 'times' (blocks
    that asked it), 'first_cycle' (the earliest cycle that asked it, or None)}."""
    if not entries:
        return [], []
    asks, info = [], []
    for q in entries[-1]['asks']:
        if any(same_ask(q, a) for a in asks):
            continue
        hits = [e for e in entries if any(same_ask(q, a) for a in e['asks'])]
        cycles = [e['cycle'] for e in hits if e['cycle'] is not None]
        asks.append(q)
        info.append({'question': q, 'times': len(hits), 'first_cycle': min(cycles) if cycles else None})
    return asks, info


def ask_times(p, q):
    """How many progress blocks asked `q` (1 when unknown)."""
    for i in (p or {}).get('ask_info') or []:
        if same_ask(i['question'], q):
            return i['times']
    return 1


ASKED_EN_RE = re.compile(r' \(asked (\d+) times\)$')


def relabel(q, lang):
    """An English "… (asked 4 times)" label in `lang` (the report labels in English, then renders in any language)."""
    m = ASKED_EN_RE.search(q or '')
    if not m or lang in (None, 'en'):
        return q
    try:
        from nightlane.i18n import t
        return f"{q[:m.start()]} {t('ask.times', lang, n=int(m.group(1)))}"
    except Exception:  # pragma: no cover
        return q


def ask_label(p, q, lang=None):
    """`q`, plus " (asked N times)" when the lane asked it in more than one cycle."""
    n = ask_times(p, q)
    if n < 2:
        return q
    q = STILL_OPEN_RE.sub('', q) or q
    try:
        from nightlane.i18n import t
        return f"{q} {t('ask.times', lang, n=n)}"
    except Exception:  # pragma: no cover
        return f'{q} (asked {n} times)'
