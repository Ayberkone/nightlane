"""The one rule for "decide or wait", in one place.

A lane runs while its owner sleeps. A question it could answer itself must not stop the night, so the agent decides
every choice that stays inside the branch and is cheap to change, and writes one `Decided:` line with the undo. It
waits only on one-way choices, and a waiting question still carries its recommendation.

The goal template (nightlane/templates/goal-template.md and examples/goal-template.md, kept by hand, checked by
tests/test_decide_rule.py), `plan.render`'s HARD RULES, run.py's first prompt and plancheck.AGENT_ASK all carry `RULE`
word for word. No backticks: the first prompt keeps exactly one backticked command (tests/test_first_prompt_parses.py).
"""
import os
import re

RULE = ('Decide, don\'t ask: when a choice stays inside this branch and is cheap to change (names, internal '
        'structure, using what the repo already uses, defaults), take the best-practice answer and write one line '
        'Decided: <choice> (why; to undo: <how>) in the progress block. Wait for the owner only on public API, CLI '
        'or file formats, data or schema migrations, deleting user data, new services, paid APIs or licences, '
        'security settings, or work beyond the task: write BLOCKED(owner): <question> — since <date> under the '
        'unit, add **Ask:** <question> (recommended: <your pick and why>) to the progress block, and move to '
        'another ready unit.')

# Never build what is already built. A side finding one lane left "open for the manager" was fixed and shipped
# by a second lane, but the first lane's note still read open, so a fresh session was sent to build it again. Two
# halves: check before building (and tick with `already done: <sha>`, which rules.py and verify.py accept for a
# commit already on the lane's base), and close the source note in the same branch, so the merge carries the closure.
ALREADY_DONE = ('Check before you build: before starting a unit, look for its work already done (git log of this '
                'branch and its base, the files it names, other lanes\' progress files). If it is done, do not redo '
                'it: tick the unit with already done: <sha> (the existing commit) and write where you found it. When '
                'your unit closes an item another progress file or the handoff file left open, append a line CLOSED: '
                '<item> — done in <sha> to that file in your branch and commit it with the unit, so nobody picks it '
                'up again.')

# A solo goal gets only the first half; the other-lanes half (other lanes' progress files, the
# handoff file, CLOSED lines) goes in the opt-in "Several lanes at once" block. ALREADY_DONE stays the whole rule.
ALREADY_DONE_SOLO = ('Check before you build: before starting a unit, look for its work already done (git log of '
                     'this branch and its base, the files it names). If it is done, do not redo it: tick the unit '
                     'with already done: <sha> (the existing commit) and write where you found it.')
ALREADY_DONE_LANES = ('Before you build, also read the other lanes\' progress files. When your unit closes an item '
                      'another progress file or the handoff file left open, append a line CLOSED: <item> — done in '
                      '<sha> to that file in your branch and commit it with the unit, so nobody picks it up again.')

# The PROGRESS block format line that goes with it (template and plan skeleton).
PROGRESS_LINE = 'Decided: <choice> (why; to undo: <how>), one line each, only when you decided something'


# ---------------------------------------------------------------- Waiting never idles the night
# A unit with `BLOCKED(owner): <q>` (and every unit that waits on it) is waiting. The question is notified once; the
# lane keeps working on the other ready units, and when only waiting units are left it ends at once with
# "needs you: <question>" as its end reason, instead of idling (or spinning) until the deadline.
QUESTION_MAX = 200
NEEDS_YOU = 'needs you: '
PARKED = 'parked: waiting on '  # only units that wait on a date or an outside event (BLOCKED(wait)) are left


def _questions(g):
    return [(f"{q['id']}: {q['question']}" if q.get('id') else q['question'])
            for q in (g.get('owner_questions') or []) + (g.get('manager_questions') or [])]


def _goal(st_or_path):
    from nightlane import goalfile
    path = st_or_path.get('goal') if isinstance(st_or_path, dict) else st_or_path
    return goalfile.parse_goal(path) if path else None


def waiting_end(goal):
    """'needs you: U1: <question>' (+ ' (+N more)') when the goal has open units and every one waits on the owner;
    None while a unit is still workable, when all are done, or when the goal can't be read."""
    g = _goal(goal)
    if not g or not g['open'] or g['actionable']:
        return None
    qs = _questions(g) + [f"{r['id']}: blocked by nightlane's checks, rejected twice: " + (r['rejections'] or ['see the goal file'])[-1]
                          for r in g.get('rules_blocked') or []]  # a unit blocked by the tick checks
    if not qs and g.get('waits'):  # nothing for the owner: the lane is parked until a date or an event
        w = g['waits']
        first = f"{w[0]['id']}: {w[0]['until']}" if w[0].get('id') else w[0]['until']
        more = f' (+{len(w) - 1} more)' if len(w) > 1 else ''
        room = QUESTION_MAX - len(more)
        return PARKED + (first if len(first) <= room else first[:room - 1].rstrip() + '…') + more
    if not qs:
        return NEEDS_YOU + 'every open unit waits on a unit that is not in the goal'
    more = f' (+{len(qs) - 1} more)' if len(qs) > 1 else ''
    q = qs[0]
    room = QUESTION_MAX - len(more)
    if len(q) > room:
        q = q[:room - 1].rstrip() + '…'
        more = ''
    return NEEDS_YOU + q + more


SETTLED = 'settled since: nothing waits on you now'


# ---------------------------------------------------------------- A landed lane stops asking
# s63: once `nightlane land` took a lane into its base, what it left open is history (since d2e6992 `nightlane
# answer` on a landed lane only records the answer). Its row says "landed with U3 open", never "needs you", and
# its open questions keep no tab open (supervisor.close_blocker, tabs.stays).
LANDED_WITH = 'landed with '
LANDED_SHOWN = 3
LANDED_UNKNOWN = LANDED_WITH + 'units open'  # landed while it waited, and its goal can no longer be read


def landed(st):
    """True for a finished lane `nightlane land` took into its base."""
    ld = st.get('landed') if isinstance(st, dict) else None
    return st.get('status') == 'finished' and isinstance(ld, dict) and bool(ld.get('into'))


def open_ids(g):
    """The ids of a parsed goal's open units, in goal order (a unit without an id by its title)."""
    return [u['id'] or u['title'][:40] for u in g['units'] if not u['done']]


def shown_ids(ids, more=' (+{n} more)'):
    """(the first LANDED_SHOWN ids joined, the '(+N more)' tail or '')."""
    rest = len(ids) - LANDED_SHOWN
    return ', '.join(ids[:LANDED_SHOWN]), (more.format(n=rest) if rest > 0 else '')


def landed_goal(st):
    """A landed lane's parsed goal: its file, else the copy `nightlane land` archived; None when neither reads."""
    g = _goal(st)
    if g is None and st.get('goal'):
        from nightlane import report  # report imports this module: import it here, not at the top
        copy = report.landed_copy(st)
        g = _goal(copy) if copy else None
    return g


def landed_open(st):
    """'landed with U3, U6 open' for a landed lane with open units ('(+N more)' past three); '' when it has not
    landed or nothing is open; None when it landed and its goal (and the goal's landed copy) cannot be read."""
    if not landed(st):
        return ''
    g = landed_goal(st)
    if g is None:
        return None
    ids = open_ids(g)
    if not ids:
        return ''
    head, more = shown_ids(ids)
    return f'{LANDED_WITH}{head} open{more}'


def parked_until(st):
    """The ISO date a finished lane parked on a dated `BLOCKED(wait)` waits for (the earliest one still ahead), or
    None: not parked, landed, only waits on an event, or no wait left in its goal."""
    if (not isinstance(st, dict) or st.get('status') != 'finished' or st.get('landed')
            or not str(st.get('finished_reason') or '').startswith(PARKED)):
        return None
    days = sorted(w['date'] for w in (_goal(st) or {}).get('waits') or [] if w.get('date'))
    return days[0] if days else None


def current_reason(st):
    """A finished lane's reason as it reads now. A landed lane with open units: 'landed with U3 open', whatever
    it said when it ended (its questions are history). A `needs you: …` saved when the lane ended goes stale once
    the owner settles it (`nightlane accept` ticks the blocked unit): then it is said again from the goal file as it
    is, or SETTLED. Any other reason, an unreadable goal, or a goal that still waits: the saved text."""
    why = str(st.get('finished_reason') or '')
    left = landed_open(st)
    if left:
        return left
    if left is None and why.startswith((NEEDS_YOU, PARKED)):  # landed while waiting, goal gone with no copy
        return LANDED_UNKNOWN
    if not why.startswith(NEEDS_YOU) or not _goal(st):
        return why
    return waiting_end(st.get('goal')) or SETTLED


# ---------------------------------------------------------------- A question settled another way
# A finished lane keeps its `nightlane ask` records and **Ask:** lines for good, but the owner may settle a question
# another way: they do it on the live system and tell the manager, who ticks the unit, turns its BLOCKED(owner) line
# into BLOCKED(wait), or removes the line. A question tied to a unit (a BLOCKED(owner) line with its text, open or
# ticked, else the saved "needs you: U2: <q>" end reason) is settled once that unit no longer waits on the owner with
# it. A question tied to no unit stays: nothing says it was settled. A lane whose worktree is gone can never run again
# (since d2e6992 `nightlane answer` only records): its questions are history, as a landed lane's are.
ASK_ID_RE = re.compile(r'^\s*q\d+\b\s*[—–:-]?\s*', re.I)  # `nightlane ask` prints the id; the **Ask:** line leads with it
RECOMMENDED_RE = re.compile(r'\s*\(\s*recommended\b.*$', re.I | re.S)
NEEDS_UNIT_RE = re.compile(r'^(U\d+(?:[a-z]\d*)*|R\d+): (.+?)(?: \(\+\d+ more\))?$', re.S)  # U2 / U5a, or R1 (review)


def ask_text(q):
    """A question as the owner reads it: no leading `q1 —` id, no trailing `(recommended: …)`."""
    return RECOMMENDED_RE.sub('', ASK_ID_RE.sub('', str(q or ''), count=1)).strip()


def _same_question(a, b):
    """True when a and b are the same question by their text (case, spacing, backticks, end mark, a `q1 —` id and a
    `(recommended: …)` tail aside). Not goalfile.same_ask: its word-share and first-60-characters matches tie two
    different questions ("Which port does the bot / the web app listen on?"), and the tie settles the other one."""
    from nightlane import goalfile
    a, b = ask_text(a), ask_text(b)
    if b.endswith('…'):  # an end reason cut at QUESTION_MAX
        a, b = b, a
    if a.endswith('…'):
        head = goalfile.norm_ask(a[:-1])
        return bool(head) and goalfile.norm_ask(b).startswith(head)
    na = goalfile.norm_ask(a)
    return bool(na) and na == goalfile.norm_ask(b)


def questions_history(st):
    """True when a lane's questions are history: it landed, or it finished and its worktree is gone."""
    from nightlane import core
    return landed(st) or (isinstance(st, dict) and st.get('status') == 'finished' and bool(core.nothing_to_run(st)))


def settled_question(st, q, g=None):
    """True when a finished lane's open question `q` (an asked record's text or an **Ask:** line) no longer waits on
    the owner (see above). g: the lane's parsed goal when the caller has it. False for a lane still running or held,
    or a goal that can't be read: gone, or no units (callers pass an empty parse for a goal they couldn't read, and
    "U2 went from the goal" must not be read from a goal that never showed its units)."""
    from nightlane import goalfile
    if not isinstance(st, dict) or st.get('status') != 'finished':
        return False
    if questions_history(st):
        return True
    g = g if g is not None else _goal(st)
    if not g or not g.get('units'):
        return False
    tied = [u for u in g['units'] if _same_question(goalfile.unit_question(u) or '', q)]
    if not tied:
        why = str(st.get('finished_reason') or '')
        m = NEEDS_UNIT_RE.match(why[len(NEEDS_YOU):]) if why.startswith(NEEDS_YOU) else None
        if not (m and _same_question(m.group(2), q)):
            return False  # tied to no unit: nothing says it was settled
        tied = [u for u in g['units'] if u['id'] == m.group(1)]  # none left: the unit went from the goal
    return not any(not u['done'] and u['blocked'] and u['blocked']['kind'] == 'owner'
                   and _same_question(u['blocked']['question'], q) for u in tied)


def settled_ask(st, a, p, g=None):
    """settled_question for an **Ask:** question as the progress parse gives it (one of p['asks']): goalfile.ask_history
    folds a loosely alike line of the last block into the first one, so `a` is settled only when every line folded
    into it is (a different question folded in must not go with it)."""
    from nightlane import goalfile
    last = p['entries'][-1]['asks'] if p.get('entries') else []
    return all(settled_question(st, x, g) for x in [a] + [x for x in last if x != a and goalfile.same_ask(x, a)])


def _key(q):
    return ' '.join(q.lower().split())[:120]


def ask_new(st, s, send=True):
    """Notify the goal's waiting questions not notified before (each once per lane, remembered in st['asked']).
    Returns the new ones. send=False only marks them asked (the lane's end notice carries them)."""
    from nightlane import core
    g = _goal(st)
    if not g:
        return []
    seen = st.setdefault('asked', [])
    new = [q for q in _questions(g) if _key(q) not in seen]
    for q in new:
        seen.append(_key(q))
        if send:
            core.event('ask', st, s, q)
    if new and send:
        core.notify(core.t('decide.waiting', goal=os.path.basename(st['goal']), q='\n'.join(new)), st, asks=True)
    return new


def end_of_cycle(st, s):
    """The end-reason hook, after each cycle: the 'needs you: …' reason when only waiting units are left (the
    caller ends the lane with it), else None after notifying any new waiting question once."""
    why = waiting_end(st.get('goal'))
    ask_new(st, s, send=not why)
    return why


# ---------------------------------------------------------------- "Decided for you"
# The report and the dashboard list the `Decided:` lines this run of a lane wrote in its progress file, each with its
# undo hint, so the owner sees in the morning what was chosen for them and how to take it back.
def _decided_re():
    from nightlane import goalfile  # a `Decided:` line that wraps onto following lines is one decision
    return re.compile(r'^[ \t]*(?:[-*][ \t]+)?(?:\*\*)?Decided:(?:\*\*)?[ \t]*(\S.*' + goalfile.WRAPPED + ')', re.M)


DECIDED_RE = _decided_re()
HEAD_DATE_RE = re.compile(r'(\d{4}-\d{2}-\d{2})(?:[ T](\d{1,2}:\d{2}))?')
CHOICE_MAX = 300


def parse_decided(text):
    """'<choice> (why: <why>; to undo: <how>)' → {'choice', 'why', 'undo'}; loose: a line without the parts is all
    choice. A '(…)' inside the choice stays in it (the why/undo part is the last parenthesis)."""
    text = text.strip()
    low = text.lower()
    cut = low.rfind('to undo:')
    if cut < 0:
        return {'choice': text.rstrip('.').strip(), 'why': '', 'undo': ''}
    undo = text[cut + len('to undo:'):].strip().rstrip('.').strip()
    if undo.endswith(')'):
        undo = undo[:-1].strip()
    head = text[:cut].rstrip().rstrip(';,').rstrip()
    paren = low.rfind('(why', 0, cut)
    if paren < 0:
        paren = head.rfind('(')
    if paren >= 0:
        choice, why = head[:paren].strip(), head[paren + 1:].strip()
        if why.lower().startswith('why'):
            why = why[3:].lstrip(':').strip()
    else:
        choice, why = head, ''
    return {'choice': choice.rstrip('—–-:').strip() or text, 'why': why, 'undo': undo}


def _head_time(head):
    """A block head's date as (date, time or None), or None when it has none."""
    m = HEAD_DATE_RE.search(head)
    return (m.group(1), m.group(2)) if m else None


def _since(started):
    s = str(started or '').strip()
    m = HEAD_DATE_RE.match(s)
    return (m.group(1), m.group(2)) if m else None


def _in_run(head, since):
    """Whether a progress block belongs to the run that started at `since` (minute precision; a date-only head counts
    from its day; a head without a date is kept, the report would rather show a choice than hide it)."""
    if not since:
        return True
    h = _head_time(head)
    if not h:
        return True
    if h[0] != since[0] or not h[1] or not since[1]:
        return h[0] >= since[0]
    return h[1].zfill(5) >= since[1].zfill(5)


def decided(progress, started=None):
    """The `Decided:` lines of the progress blocks written since `started` (the lane's start, ISO), oldest first, each
    {'unit', 'choice', 'why', 'undo'}; a choice repeated in a later block is listed once. [] when unreadable."""
    from nightlane import goalfile, verify
    text = goalfile.read_text(progress) if progress else None
    if not text:
        return []
    since = _since(started)
    heads = goalfile.entry_heads(text)
    out, seen = [], set()
    for i, h in enumerate(heads):
        if not _in_run(h.group(1), since):
            continue
        body = text[h.end():heads[i + 1].start() if i + 1 < len(heads) else len(text)]
        u = goalfile.UNIT_IN_HEAD_RE.search(h.group(1).split('—')[-1])
        for m in DECIDED_RE.finditer(body):
            d = parse_decided(' '.join(m.group(1).split())[:CHOICE_MAX * 4])
            k = _key(d['choice'])
            if k in seen:
                continue
            seen.add(k)
            d['choice'] = verify.clip(d['choice'], CHOICE_MAX)  # at a word, with …
            out.append(dict(d, unit=f'U{u.group(1)}' if u else None))
    return out


def decided_line(d, lang='en'):
    """One decision in plain words: '<choice> — to undo: <how>' (the undo hint only when there is one)."""
    from nightlane import i18n
    return d['choice'] + (' — ' + i18n.t('report.undo', lang, u=d['undo']) if d.get('undo') else '')
