"""`nightlane ask`: a lane's question for the owner, kept as data instead of prose in scrollback.

With nine panes open, it is easy to have two real questions buried in them. A question asked this way lands in the
lane's state, where the page (`nightlane inbox`) and the hand-off show it with its options:

    nightlane ask "<question>" --option "<a>" --option "<b>" [--recommend N] [--lane L]

The lane is NIGHTLANE_LANE / this tab's lane, or --lane. Without options it is a free-text question. It prints the
question's id (q1, q2, … unique across lanes); the agent carries on with its other units.

`st['questions']` (the contract shared with fix-tidy) is a list of
{id, question, options, recommended, since, answered?, answer?}; an item without `answered` is open. `recommended`
is the 1-based number of the recommended option (None when there is none); `since` is local ISO time, seconds.
"""
import contextlib
import datetime as dt
import fcntl
import io
import json
import os
import re
import sys

if not __package__:  # pragma: no cover  run as a plain file
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from nightlane import core as ap  # noqa: E402
from nightlane.i18n import t  # noqa: E402

USAGE = ('usage: nightlane ask "<question>" [--option "<a>" --option "<b>" …] [--recommend N] [--lane L]\n'
         '  a question for the owner, kept in the lane\'s state: the page (nightlane inbox) and the hand-off show it\n'
         '  with its options; prints the question\'s id. Give 2-4 short options and recommend one, or none for a\n'
         '  free-text answer; then carry on with your other units.')


def inbox_dir():
    """<state>/inbox: not the state root, whose *.json files are read as lanes."""
    return os.path.join(ap.STATE_DIR, 'inbox')


@contextlib.contextmanager
def _lock():
    os.makedirs(inbox_dir(), exist_ok=True)
    with open(os.path.join(inbox_dir(), 'lock'), 'w') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        yield


def _next_id():
    """q<n>, one counter for every lane (call under _lock)."""
    p = os.path.join(inbox_dir(), 'next-id')
    try:
        with open(p) as f:
            n = int(f.read().strip() or 1)
    except (OSError, ValueError):
        n = 1
    tmp = p + '.tmp'
    with open(tmp, 'w') as f:
        f.write(str(n + 1))
    os.replace(tmp, p)
    return f'q{n}'


def is_open(q):
    return isinstance(q, dict) and not q.get('answered')


def open_questions(st):
    return [q for q in (st or {}).get('questions') or [] if is_open(q)]


def _norm(text):
    return ' '.join(str(text).split()).casefold()


ID_PREFIX_RE = re.compile(r'^\s*(?:[A-Z]+\d+[a-z]?|\?)\s*:\s+')  # the hand-off's "U3: <question>"


def _same_question(a, b):
    """One question under two ids (an owner **Ask:** about another lane is both ask<i> and a hand-off key): the same
    text once a leading "U3: " is dropped and both are normalised (goalfile.norm_ask)."""
    from nightlane import goalfile
    na, nb = (goalfile.norm_ask(ID_PREFIX_RE.sub('', str(x or ''))) for x in (a, b))
    return bool(na) and na == nb


def _answered_prose(st):
    return [q for q in (st or {}).get('questions') or [] if isinstance(q, dict) and q.get('prose') and q.get('answered')]


def ask(question, options=(), recommended=None, lane=None, at=None):
    """Add one open question to the lane's state and return its id. The same open question (same text and options)
    asked again — lanes re-ask every cycle — returns the id it already has. ValueError on bad input or no lane."""
    question = ' '.join(str(question or '').split())
    options = [' '.join(str(o).split()) for o in options or ()]
    if not question:
        raise ValueError(t('ask.empty'))
    if len(options) == 1 or any(not o for o in options):
        raise ValueError(t('ask.one_option'))
    if recommended is not None:
        if not options:
            raise ValueError(t('ask.recommend_no_options'))
        if not 1 <= recommended <= len(options):
            raise ValueError(t('ask.recommend_range', n=recommended, m=len(options)))
    lane = lane or ap.surface()
    if not lane:
        raise ValueError(t('ask.no_lane'))
    with _lock():
        st = ap.load(lane)  # re-read under the lock: the hooks save this file too
        if not isinstance(st, dict):
            raise ValueError(t('ask.no_state', lane=lane))
        qs = [q for q in st.get('questions') or [] if isinstance(q, dict)]
        for q in qs:
            if is_open(q) and _norm(q.get('question')) == _norm(question) and \
                    [_norm(o) for o in q.get('options') or []] == [_norm(o) for o in options]:
                return q['id']
        qid = _next_id()
        when = (at or ap.now()).replace(microsecond=0).isoformat()
        qs.append({'id': qid, 'question': question, 'options': options, 'recommended': recommended, 'since': when})
        st['questions'] = qs
        ap.save(st, lane)
    ap.log(f'owner question {qid}: {question}', lane)
    return qid


def _count_ids():
    try:
        with open(os.path.join(inbox_dir(), 'next-id')) as f:
            return f.read().strip()
    except OSError:
        return ''


NOTIFY_GAP = 300  # at most one "new question" message per lane per 5 minutes


def notify_new(lane, st, qid, question, at=None):
    """One message with the page's link for a new question, through the configured notifiers (core.notify:
    NIGHTLANE_NO_NOTIFY and [notify] apply). A lane that asks again within NOTIFY_GAP s is not sent again (its
    question is on the page anyway). Returns True when sent. Never raises."""
    try:
        at = at or ap.now()
        p = os.path.join(inbox_dir(), 'notified.json')
        with _lock():
            try:
                with open(p) as f:
                    sent = json.load(f)
            except (OSError, ValueError):
                sent = {}
            sent = sent if isinstance(sent, dict) else {}
            try:
                last = dt.datetime.fromisoformat(sent.get(lane) or '')
                if 0 <= (at - last).total_seconds() < NOTIFY_GAP:
                    return False
            except (TypeError, ValueError):
                pass
            sent[lane] = at.replace(microsecond=0).isoformat()
            with open(p + '.tmp', 'w') as f:
                json.dump(sent, f)
            os.replace(p + '.tmp', p)
        from nightlane import dashboard_serve
        url = dashboard_serve.inbox_url()
        name = re.sub(r'^NIGHTLANE-|\.md$', '', os.path.basename(str((st or {}).get('goal') or ''))) or lane
        text = t('inbox.notify', lane=name, id=qid, question=question[:200],
                 where=url or t('inbox.notify_cmd'))
        ap.notify(text, st)
        return True
    except Exception:
        return False


def option_lines(q):
    """'1) blue', '2) green (recommended)' for one question."""
    rec = q.get('recommended')
    return [f"{i}) {o}{' ' + t('ask.recommended_mark') if rec == i else ''}"
            for i, o in enumerate(q.get('options') or [], 1)]


def handoff_line(q):
    """One open question as the hand-off lists it: 'q3: Blue or green? — 1) blue · 2) green (recommended) — answer:
    nightlane answer q3 <n|text>'."""
    opts = option_lines(q)
    how = '<n|text>' if opts else '"<text>"'
    return (f"{q['id']}: {q['question']}" + (f" — {' · '.join(opts)}" if opts else '')
            + f" — answer: nightlane answer {q['id']} {how}")


def cli(argv, at=None):
    if argv[:1] and argv[0] in ('-h', '--help'):
        print(USAGE)
        return 0
    p = ap._parser_class()(prog='nightlane ask', add_help=False)
    p.add_argument('question', nargs='?', default='')
    p.add_argument('--option', action='append', default=[])
    p.add_argument('--recommend', type=int)
    p.add_argument('--lane')
    p.add_argument('-h', '--help', action='store_true')
    try:
        a = p.parse_args(argv)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 2
    if a.help:
        print(USAGE)
        return 0
    try:
        n0 = _count_ids()
        qid = ask(a.question, a.option, a.recommend, lane=a.lane, at=at)
    except ValueError as e:
        print(f'nightlane ask: {e}', file=sys.stderr)
        return 2
    if _count_ids() != n0:  # a new question (not the same one asked again) → one message with the page's link
        lane = a.lane or ap.surface()
        notify_new(lane, ap.load(lane), qid, a.question, at)
    print(f"{qid}  {t('ask.recorded')}")
    return 0



# ---------------------------------------------------------------- nightlane answer
ANSWER_USAGE = ('usage: nightlane answer <id> "<text>"   or   nightlane answer <id> <option number>\n'
                '  answers a lane\'s question and gets it to the agent: an idle agent has it typed, a busy one gets it\n'
                '  with its next cycle, a finished lane has it written into its progress file and is resumed.\n'
                '  <id>: q3 (from nightlane ask), U3 / ask0 for a BLOCKED(owner) unit or an **Ask:** line, or the key of a\n'
                '  manager ask in the hand-off (<!-- nightlane:ask <key> -->). Inside a lane (its tab or worktree) a bare\n'
                '  id is that lane\'s; <lane>:<id> answers any lane.')
LIVE = ('running', 'stalled', 'paused')
KEY_RE = re.compile(r'[0-9a-fA-F]{12}')  # handoff.ask_key: a manager ask in the hand-off file


def _lanes():
    """(lane id, state) of every lane in the state dir, by name."""
    try:
        names = sorted(n[:-5] for n in os.listdir(ap.STATE_DIR) if n.endswith('.json'))
    except OSError:
        return []
    out = []
    for s in names:
        st = ap.load(s)
        if isinstance(st, dict) and st.get('goal'):
            out.append((s, st))
    return out


def _prose(st, key):
    """(question, kind) of a lane's old prose question: a unit id (U3) → its BLOCKED(owner) line in the goal, ask<i>
    → the i-th open **Ask:** of the progress file (the page's numbering), a 12-hex key → the manager ask the hand-off
    file marks with it (handoff.ask_key); None when there is no such question."""
    from nightlane import goalfile
    if KEY_RE.fullmatch(key):  # a manager ask's key in the hand-off file
        from nightlane import handoff
        q = next((q for q in handoff.manager_asks(st) if handoff.ask_key(st, q) == key.lower()), None)
        return (q, 'manager') if q else None
    m = re.fullmatch(r'ask(\d+)', key, re.I)
    if m:
        p = goalfile.parse_progress(st.get('progress')) or {}
        asks = p.get('asks') or []
        i = int(m.group(1))
        return (asks[i], 'ask') if i < len(asks) else None
    g = goalfile.parse_goal(st.get('goal')) or {}
    for q in g.get('owner_questions') or []:
        if str(q.get('id') or '').casefold() == key.casefold():
            return q.get('question') or '', 'blocked'
    return None


def caller_lane(lanes, cwd=None):
    """The lane `nightlane answer` runs in: this tab's lane (NIGHTLANE_LANE / surface) when it is a known lane that is
    live or held, else the lane whose worktree holds the current folder (the deepest, then a live one, then the
    newest); None outside. A finished lane's tab id is not trusted: tmux reuses pane ids (%3), so a lane finished long
    ago may carry the id of the tab the caller is in now, the same wrong lane item 3 of issue #2 was about."""
    alive = {s for s, st in lanes if st.get('status') in ap.LIVE + ap.HELD}
    try:
        here = ap.surface()
    except Exception:
        here = ''
    if here in alive:
        return here
    try:
        cwd = os.path.realpath(cwd or os.getcwd())
    except OSError:
        return None
    best = None
    for s, st in lanes:
        wt = st.get('worktree')
        if not wt:  # a lane run in place (no linked worktree) shares the main checkout with the manager: not "inside"
            continue
        wt = os.path.realpath(str(wt))
        if cwd == wt or cwd.startswith(wt.rstrip(os.sep) + os.sep):
            rank = (len(wt), st.get('status') in LIVE, str(st.get('started') or ''))
            if best is None or rank > best[0]:
                best = (rank, s)
    return best[1] if best else None


def open_ids(st):
    """Every id a lane's open questions answer to: q-ids, BLOCKED(owner) units, ask<i>, manager ask keys."""
    from nightlane import goalfile, handoff
    ids = [str(q.get('id')) for q in open_questions(st) if not q.get('prose')]
    said = _answered_prose(st)
    done = {str(q.get('id')).casefold() for q in said}
    g = goalfile.parse_goal(st.get('goal')) or {}
    p = goalfile.parse_progress(st.get('progress')) or {}
    prose = [(str(q.get('id')), q.get('question')) for q in g.get('owner_questions') or [] if q.get('id')]
    prose += [(f'ask{i}', a) for i, a in enumerate(p.get('asks') or [])]
    try:
        prose += [(handoff.ask_key(st, q), q) for q in handoff.manager_asks(st)]
    except Exception:
        pass
    open_ = [i for i, q in prose if i.casefold() not in done and not any(_same_question(q, a.get('question')) for a in said)]
    return ids + list(dict.fromkeys(open_))


def find(qid, scoped=True):
    """(lane, question dict) for an id; ValueError naming why not. A prose question gets a new dict (not yet saved)
    with `prose` set; one answered before comes back as saved. Inside a lane (caller_lane) a bare id is looked up in
    that lane only: on 14-15 Dec `answer ask0` from lane B went into lane A, finished days before. A manager ask's key
    names its goal, so it is looked up everywhere. scoped=False (the page's server: its folder is not the caller's)
    looks everywhere."""
    qid = str(qid or '').strip()
    if not qid:
        raise ValueError(t('answer.no_id'))
    lanes = _lanes()
    mine = None if not scoped or ':' in qid or KEY_RE.fullmatch(qid) else caller_lane(lanes)
    if mine:
        lanes = [(s, st) for s, st in lanes if s == mine]
    for s, st in lanes:
        for q in st.get('questions') or []:
            if isinstance(q, dict) and str(q.get('id', '')).casefold() == qid.casefold() and not q.get('prose'):
                return s, q
    if ':owner_question:' in qid:  # the page's key: <lane>:owner_question:<U3|ask0>
        lane, key = qid.split(':owner_question:', 1)
        cands = [(s, st) for s, st in lanes if s == lane]
    elif ':' in qid:
        lane, key = qid.rsplit(':', 1)
        cands = [(s, st) for s, st in lanes if s == lane]
    else:
        key, cands = qid, lanes
    hits = []
    for s, st in cands:
        found = _prose(st, key)
        if found:
            said = _answered_prose(st)
            old = (next((q for q in said if str(q.get('id', '')).casefold() == key.casefold()
                         and _norm(q.get('question')) == _norm(found[0])), None)
                   or next((q for q in said if _same_question(q.get('question'), found[0])), None))
            if old:
                hits.append((s, old))
            else:
                hits.append((s, {'id': key, 'question': found[0], 'options': [], 'recommended': None,
                                 'since': None, 'prose': found[1]}))
    if len(hits) > 1:
        raise ValueError(t('answer.ambiguous', id=qid, keys=', '.join(f'{s}:{key}' for s, _ in hits)))
    if not hits and mine:
        ids = open_ids(lanes[0][1]) if lanes else []
        raise ValueError(t('answer.not_here', lane=mine, id=qid, ids=', '.join(ids) or t('answer.none_open')))
    if not hits:
        raise ValueError(t('answer.unknown', id=qid))
    return hits[0]


def answer_text(q, text):
    """The answer itself: an option number picks that option; anything else is kept as typed (one line)."""
    text = ' '.join(str(text or '').split())
    if not text:
        raise ValueError(t('answer.empty'))
    opts = q.get('options') or []
    if opts and text.isdigit():
        n = int(text)
        if not 1 <= n <= len(opts):
            raise ValueError(t('ask.recommend_range', n=n, m=len(opts)).replace('--recommend ', ''))
        return opts[n - 1]
    return text


def message(q):
    """What the agent reads: 'Owner answered q3 (Blue or green?): green'."""
    tail = (' — remove its BLOCKED(owner) line and go on with that unit' if q.get('prose') == 'blocked' else '')
    return f"Owner answered {q['id']} ({q.get('question')}): {q.get('answer')}{tail}"


def _idle_mid_cycle(st, s):
    """The agent sits at its prompt inside a cycle (asked, then stopped to wait): typing is safe and lands now. Between
    cycles the spawn script is about to /clear and paste the resume prompt, so the answer waits for that prompt."""
    if st.get('status') != 'running' or st.get('backend') == 'headless' or not ap.cycle_in_flight(st):
        return False
    b = ap.backend(st)
    try:
        return b.readiness(s) == 'idle' and ap._agent_state(b, s) == 'agent'
    except Exception:
        return False


def _type(st, s, text):
    """core's `type … paste` (the one path into a tab: stopped-lane and shell guards included) → True when typed."""
    with open(os.devnull, 'w') as null, contextlib.redirect_stderr(null):
        return ap.type_cmd([ap.backend(st).name, s, 'paste', text]) == 0


def _append_progress(st, text):
    path = st.get('progress')
    if not path:
        return False
    try:
        with open(path, 'a') as f:
            f.write(f'\n- {text}\n')
    except OSError:
        return False
    return True


def _reopen(st, s, qid, at):
    """A finished lane takes the answer as a new cycle: back to `stalled` (what `nightlane resume` lifts), the
    finish marks that let the supervisor close its tab dropped, then the resume command itself (it writes the
    resume event, keeps the Mac awake and types /clear + the resume prompt through the spawn script)."""
    if st.get('status') == 'finished':  # blocked / quarantined: `resume` lifts those itself
        st['reopened'] = {'at': at.replace(microsecond=0).isoformat(), 'by': qid, 'was': st.get('finished_reason')}
        for k in ('finished_reason', 'finished_at', 'summary_at', 'summary_gaveup_at', 'stopped_in_tab_at', 'spawn'):
            st.pop(k, None)
        st['status'] = 'stalled'
        ap.save(st, s)
    old = os.environ.get('NIGHTLANE_LANE')
    os.environ['NIGHTLANE_LANE'] = s
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            return ap.cli(['resume']) == 0
    finally:
        if old is None:
            os.environ.pop('NIGHTLANE_LANE', None)
        else:
            os.environ['NIGHTLANE_LANE'] = old


def reply(s, q, how):
    """The one line `nightlane answer` and the dashboard's answer form print for an answered question."""
    st = ap.load(s) or {}
    goal = os.path.basename(str(st.get('goal') or s))
    why = q.get('not_resumed') if how == 'recorded' else None
    if isinstance(why, dict) and why.get('why') in ('landed', 'no_worktree'):
        line = t(f"answer.{why['why']}", goal=goal, sha=str(why.get('at') or '')[:7] or '?', path=why.get('at') or '')
    else:
        line = t(f'answer.{how}', goal=goal)
    return f"{q['id']}: {q.get('answer')} — {line}"


def answer(qid, text, at=None, scoped=True):
    """Record the owner's answer and get it to the agent → (lane, question, how) with how one of 'typed', 'queued',
    'resumed', 'progress' (written, the lane could not be resumed: its tab is closed or headless) or 'recorded'.
    ValueError on a bad id or answer; LookupError when it was answered already. scoped: see find."""
    at = at or ap.now()
    with _lock():
        s, q = find(qid, scoped)
        if q.get('answered'):
            raise LookupError(t('answer.already', id=q['id'], at=q['answered'][11:16], answer=q.get('answer')))
        ans = answer_text(q, text)
        st = ap.load(s)
        qs = [x for x in st.get('questions') or [] if isinstance(x, dict)]
        if q.get('prose'):
            qs = [x for x in qs if not (x.get('prose') and x.get('id') == q['id'])]
            qs.append(q)
        else:
            q = next(x for x in qs if x.get('id') == q['id'])
        q['answered'] = at.replace(microsecond=0).isoformat()
        q['answer'] = ans
        st['questions'] = qs
        msg = message(q)
        status = st.get('status')
        if status in LIVE:
            if _idle_mid_cycle(st, s):
                ap.save(st, s)
                if _type(st, s, msg):
                    st = ap.load(s)
                    next(x for x in st['questions'] if x.get('id') == q['id'])['delivered'] = 'typed'
                    ap.save(st, s)
                    how = 'typed'
                else:
                    st = ap.load(s)
                    how = None
            else:
                how = None
            if how is None:
                mine = next(x for x in st['questions'] if x.get('id') == q['id'])
                if st.get('backend') == 'headless' and _append_progress(st, msg):
                    mine['delivered'] = 'progress'  # no tab and no prompt hook: its next cycle reads the progress file
                else:
                    st.setdefault('answers_pending', []).append({'id': q['id'], 'text': msg})
                    mine['delivered'] = 'queued'
                ap.save(st, s)
                how = 'queued'
        elif ap.nothing_to_run(st):  # landed / worktree gone: nothing to resume, files are history — record only
            why, where = ap.nothing_to_run(st)
            q['delivered'] = 'recorded'
            q['not_resumed'] = {'why': why, 'at': where}
            ap.save(st, s)
            how = 'recorded'
        else:
            written = _append_progress(st, msg)
            q['delivered'] = 'progress' if written else 'recorded'
            ap.save(st, s)
            how = q['delivered']
    ap.log(f"owner answered {q['id']}: {ans} ({how})", s)
    if how in ('progress', 'recorded') and status in ('finished',) + ap.HELD and not q.get('not_resumed'):
        b = ap.backend(st)
        alive = st.get('backend') != 'headless' and ap._agent_state(b, s) not in ('gone', 'shell')
        if alive and _reopen(ap.load(s), s, q['id'], at):
            how = 'resumed'
    return s, q, how


def take_pending(st):
    """The prompt hook (a resume prompt reached the lane): the queued answers as extra context, once. Clears the
    queue and marks them delivered on `st`; the caller saves."""
    pend = st.pop('answers_pending', None) or []
    if not pend:
        return ''
    ids = {p.get('id') for p in pend}
    for q in st.get('questions') or []:
        if isinstance(q, dict) and q.get('id') in ids:
            q['delivered'] = 'resume prompt'
    return ' ' + ' '.join(str(p.get('text')) + '.' for p in pend) + ' (the owner answered while you worked — use it.)'


def answer_cli(argv, at=None):
    if not argv or argv[0] in ('-h', '--help'):
        print(ANSWER_USAGE)
        return 0 if argv else 2
    try:
        s, q, how = answer(argv[0], ' '.join(argv[1:]), at=at)
    except LookupError as e:
        print(f'nightlane answer: {e.args[0]}', file=sys.stderr)
        return 1
    except ValueError as e:
        print(f'nightlane answer: {e}', file=sys.stderr)
        return 2
    print(reply(s, q, how))
    return 0



# ---------------------------------------------------------------- nightlane suggest
SUGGEST_USAGE = ('usage: nightlane suggest "<text>" [--cmd "<nightlane command>"] [--project P]\n'
                 '       nightlane suggest --list [--all]   (or: list, ls)\n'
                 '       nightlane suggest approve <id>   |   nightlane suggest skip <id>\n'
                 '       nightlane suggest done <id> [<sha>|<reason>]   (its work is done or out of date: close it)\n'
                 '  the manager\'s proposal for what to do next, waiting for the owner on the page (nightlane inbox).\n'
                 '  Approve with --cmd runs that nightlane command (nothing else is ever run); without --cmd it types\n'
                 '  "Owner approved: <text>" into the project\'s manager tab. Prints the suggestion\'s id (s1, s2, …).')
_SID = re.compile(r'^s\d+$')
# first words that mean a mistyped subcommand, never a proposal (list/ls are --list)
_SUBWORDS = frozenset(('approve', 'skip', 'show', 'status', 'help', 'rm', 'remove', 'delete', 'open', 'all',
                       'inbox', 'done', 'drop'))
SUGGEST_TIMEOUT = 600  # s an approved `nightlane …` command may run


def suggestions_path():
    return os.path.join(inbox_dir(), 'suggestions.json')


def _sload():
    try:
        with open(suggestions_path()) as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict):
        data = {}
    data['next'] = data.get('next') if isinstance(data.get('next'), int) else 1
    data['items'] = [x for x in data.get('items') or [] if isinstance(x, dict) and x.get('id') and x.get('text')]
    return data


def _ssave(data):
    os.makedirs(inbox_dir(), exist_ok=True)
    tmp = suggestions_path() + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    os.replace(tmp, suggestions_path())


def suggestions(all_=False):
    """The open suggestions (status 'open'), oldest first; every one with all_=True."""
    items = _sload()['items']
    return items if all_ else [x for x in items if x.get('status', 'open') == 'open']


def cmd_argv(cmd):
    """`nightlane …` → its argv after `nightlane`; ValueError for anything else (only nightlane commands run, never
    through a shell: `;`, `&&`, `|`, `$(…)` stay plain words for nightlane's own parser)."""
    import shlex
    try:
        argv = shlex.split(str(cmd or ''))
    except ValueError:
        raise ValueError(t('suggest.bad_cmd', cmd=cmd))
    if len(argv) < 2 or argv[0] != 'nightlane':
        raise ValueError(t('suggest.bad_cmd', cmd=cmd))
    if argv[1] == 'suggest':  # an approval that approves another suggestion would loop
        raise ValueError(t('suggest.no_nested'))
    return argv[1:]


def _project(project, cwd=None):
    """The project (main checkout) a suggestion is for: --project by a manager's project name or a path, else the
    repo holding the current folder."""
    from nightlane.backends import cmux_group, cmux_home, cmux_tile
    if project:
        try:
            mgrs = [(s, p) for s, p in cmux_tile.managers() if p]
        except Exception:
            mgrs = []
        return cmux_home.find_project(project, mgrs) or project
    return cmux_group.project_of(cwd or os.getcwd())


def suggest(text, cmd=None, project=None, at=None, cwd=None):
    """Add one open suggestion to <state>/inbox/suggestions.json → its id. The same open text + command again (the
    manager re-suggests after a wake) returns the id it has. ValueError on an empty text or a non-nightlane cmd."""
    text = ' '.join(str(text or '').split())
    if not text:
        raise ValueError(t('suggest.empty'))
    cmd = ' '.join(str(cmd).split()) if cmd else None
    if cmd:
        cmd_argv(cmd)
    project = _project(project, cwd)
    with _lock():
        data = _sload()
        for x in data['items']:
            if x.get('status', 'open') == 'open' and _norm(x['text']) == _norm(text) and x.get('cmd') == cmd:
                return x['id']
        sid = f"s{data['next']}"
        data['next'] += 1
        data['items'].append({'id': sid, 'text': text, 'cmd': cmd, 'project': project, 'status': 'open',
                              'since': (at or ap.now()).replace(microsecond=0).isoformat()})
        _ssave(data)
    return sid


def manager_tab(project):
    """The manager tab of `project` (a registered manager whose project matches). None when managers are registered
    but none for `project`: another project's manager is not this one's (as supervisor.route). With no project, or
    no manager whose project can be told, this supervisor's single older registration; None when there is none."""
    from nightlane.backends import cmux_tile
    from nightlane import supervisor as sup
    try:
        mgrs = cmux_tile.managers()
    except Exception:
        mgrs = []
    for s, p in mgrs:
        if project and p == project:
            return s
    if project and mgrs:
        return None
    return (sup.jload(sup.QUEUE, {}) or {}).get('manager_surface') or None


def _run_cmd(argv):
    """Run `nightlane <argv>` as its own process (no shell) → (rc, its last output line)."""
    import subprocess
    try:
        r = subprocess.run([sys.executable, '-m', 'nightlane'] + list(argv), capture_output=True, text=True,
                           timeout=SUGGEST_TIMEOUT, stdin=subprocess.DEVNULL,
                           cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    except subprocess.TimeoutExpired:
        return 124, f'timed out after {SUGGEST_TIMEOUT} s'
    except OSError as e:
        return 127, str(e)
    lines = [ln for ln in (r.stdout + '\n' + r.stderr).splitlines() if ln.strip()]
    return r.returncode, (lines[-1].strip() if lines else '')


def _tell_manager(mgr, text, at):
    """'typed' when the manager is an idle agent (core's `type` path: its shell guard included); otherwise a
    reminder due now, which the supervisor types when the tab is idle (and sends to the owner after 15 min):
    'queued'."""
    from nightlane import supervisor as sup
    if sup.agent_state(mgr) == 'agent' and sup.idle(mgr):
        with open(os.devnull, 'w') as dn, contextlib.redirect_stderr(dn):
            if ap.type_cmd([sup.bk(mgr).name, mgr, 'paste', text]) == 0:
                return 'typed'
    from nightlane import remind
    remind.add(at.timestamp(), text, tab=mgr, now=at.timestamp())
    return 'queued'


def decide(sid, approve, at=None, run=None):
    """Approve or skip suggestion `sid` → (item, how). how: 'skipped' | 'ran' | 'failed' (the command's rc ≠ 0) |
    'typed' | 'queued'. LookupError: unknown or already decided; ValueError: approving with no manager tab (the
    suggestion stays open). The approved command runs outside the inbox lock (it may itself ask or answer), with the
    item marked 'approving' meanwhile so a second click cannot run it twice."""
    at = at or ap.now()
    when = at.replace(microsecond=0).isoformat()
    with _lock():
        data = _sload()
        x = next((x for x in data['items'] if x['id'] == sid), None)
        if x is None:
            raise LookupError(t('suggest.unknown', id=sid))
        if x.get('status', 'open') != 'open':
            raise LookupError(t('suggest.already', id=sid, status=x.get('status'), at=x.get('decided') or '?'))
        if not approve:
            x.update(status='skipped', decided=when)
            _ssave(data)
            return x, 'skipped'
        argv = cmd_argv(x['cmd']) if x.get('cmd') else None  # checked again: the file may have been edited by hand
        mgr = None if argv else manager_tab(x.get('project'))
        if not argv and not mgr:
            raise ValueError(t('suggest.no_manager'))
        x.update(status='approving', decided=when)
        _ssave(data)
    if argv:
        rc, last = (run or _run_cmd)(argv)
        how, done = ('ran' if rc == 0 else 'failed'), {'rc': rc, 'result': last}
    else:
        how = _tell_manager(mgr, f"Owner approved: {x['text']}", at)
        done = {'delivered': how, 'tab': mgr}
    with _lock():
        data = _sload()
        for y in data['items']:
            if y['id'] == sid:
                y.update(done, status='approved', decided=when)
                x = y
        _ssave(data)
    return x, how


_SHA_WORD = re.compile(r'^(?=[0-9a-f]*[0-9])[0-9a-f]{7,40}$')  # a commit, as verify reads one (a digit in it)


def close_note(words):
    """`done <id>`'s words → (sha, reason): a first word that is a commit is the sha, the rest the reason."""
    words = [str(w) for w in words if str(w).strip()]
    first = words[0].strip('`').rstrip('.,;:)') if words else ''
    sha = first if _SHA_WORD.match(first) else None
    reason = ' '.join(words[1:] if sha else words).strip() or None
    return sha, reason


def close(sid, sha=None, reason=None, at=None, project=None):
    """Close open suggestion `sid`: its work is done (sha) or it is out of date (reason) → the item. LookupError:
    unknown, decided already (approved, skipped or closed: left as it is), or, with `project`, one of another
    project (a manager's plan closes only its own project's)."""
    when = (at or ap.now()).replace(microsecond=0).isoformat()
    with _lock():
        data = _sload()
        x = next((x for x in data['items'] if x['id'] == sid), None)
        if x is None:
            raise LookupError(t('suggest.unknown', id=sid))
        if project and not (x.get('project') and os.path.realpath(x['project']) == os.path.realpath(project)):
            raise LookupError(t('suggest.other_project', id=sid))
        if x.get('status', 'open') != 'open':
            raise LookupError(t('suggest.already', id=sid, status=x.get('status'), at=x.get('decided') or '?'))
        x.update({k: v for k, v in (('sha', sha), ('reason', reason)) if v}, status='closed', decided=when)
        _ssave(data)
    return x


def _age(x, now):
    """Seconds since suggestion `x` was made, None when its `since` is unreadable."""
    try:
        return max(0.0, (now - dt.datetime.fromisoformat(str(x.get('since')))).total_seconds())
    except (TypeError, ValueError):
        return None


def age_text(sec):
    """'3 d', '5 h', '<1 h'."""
    if sec >= 86400:
        return t('suggest.age_d', n=int(sec // 86400))
    return t('suggest.age_h', n=int(sec // 3600)) if sec >= 3600 else t('suggest.age_new')


def _sline(x, now=None, stale_s=None):
    from nightlane.backends import cmux_group
    proj = f" [{cmux_group.project_name(x['project'])}]" if x.get('project') else ''
    cmd = f" — {x['cmd']}" if x.get('cmd') else ''
    status = x.get('status', 'open')
    if status == 'open':
        age = _age(x, now or ap.now())
        state = '' if age is None else f' · {age_text(age)}' + (
            f", {t('suggest.stale')}" if stale_s is not None and age > stale_s else '')
    else:
        note = ' — '.join(str(x[k]) for k in ('sha', 'reason') if x.get(k)) if status == 'closed' else ''
        state = f" ({status} {x.get('decided') or ''}".rstrip() + (f' — {note}' if note else '') + ')'
    return f"{x['id']}{proj}: {x['text']}{cmd}{state}"


def suggest_cli(argv, at=None, run=None):
    if not argv or argv[0] in ('-h', '--help'):
        print(SUGGEST_USAGE)
        return 0 if argv else 2
    if argv[0] in ('--list', 'list', 'ls'):
        rest = argv[1:]
        if rest not in ([], ['--all']):
            print(SUGGEST_USAGE, file=sys.stderr)
            return 2
        items = suggestions(all_=bool(rest))
        if not items:
            print(t('suggest.none'))
        from nightlane import config
        now, days = at or ap.now(), config.suggest_stale_days()
        stale = [x for x in items if x.get('status', 'open') == 'open' and (_age(x, now) or 0) > days * 86400]
        for x in items:
            print(_sline(x, now, days * 86400))
        if stale:
            print(t('suggest.stale_hint', n=len(stale), days=f'{days:g}'))
        return 0
    if argv[0] == 'done' and len(argv) >= 2 and _SID.match(argv[1]):
        try:
            x = close(argv[1], *close_note(argv[2:]), at=at)
        except LookupError as e:
            print(f'nightlane suggest: {e.args[0]}', file=sys.stderr)
            return 1
        note = ' — '.join(str(x[k]) for k in ('sha', 'reason') if x.get(k))
        print(f"{x['id']}: " + t('suggest.closed') + (f' — {note}' if note else ''))
        return 0
    if argv[0] in ('approve', 'skip') and len(argv) == 2 and _SID.match(argv[1]):
        try:
            x, how = decide(argv[1], argv[0] == 'approve', at=at, run=run)
        except LookupError as e:
            print(f'nightlane suggest: {e.args[0]}', file=sys.stderr)
            return 1
        except ValueError as e:
            print(f'nightlane suggest: {e}', file=sys.stderr)
            return 1
        print(f"{x['id']}: " + t(f'suggest.{how}', cmd=x.get('cmd') or '', rc=x.get('rc'),
                                  result=x.get('result') or '', tab=x.get('tab') or ''))
        return 0 if how != 'failed' else 1
    if ' ' not in argv[0] and argv[0].lower() in _SUBWORDS:  # a mistyped subcommand ("approve" with no id, "show s3") is not a proposal
        print(f'nightlane suggest: "{" ".join(argv)}" looks like a subcommand, not a proposal\n{SUGGEST_USAGE}',
              file=sys.stderr)
        return 2
    p = ap._parser_class()(prog='nightlane suggest', add_help=False)
    p.add_argument('text', nargs='?', default='')
    p.add_argument('--cmd')
    p.add_argument('--project')
    try:
        a = p.parse_args(argv)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 2
    try:
        sid = suggest(a.text, a.cmd, a.project, at=at)
    except ValueError as e:
        print(f'nightlane suggest: {e}', file=sys.stderr)
        return 2
    print(f"{sid}  {t('suggest.recorded')}")
    return 0


if __name__ == '__main__':  # pragma: no cover
    sys.exit(cli(sys.argv[1:]))
