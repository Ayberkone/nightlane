"""`nightlane selfcheck` — catch nightlane's own wrong guesses before the owner does.

nightlane decides from text what a turn in a tab is: the owner typing, nightlane's own prompt, a peer session, a
subagent reporting back, a system notice. Each new Claude Code turn shape could fool those guesses, and until 9 Dec
the owner was the only one who noticed (that day a lane's own review subagents reporting back paused lanes 7 times as
"the owner typed in the tab"). Claude Code's transcripts record who really sent every turn (`origin.kind`: human,
peer, task-notification, …), so the guesses can be checked against what happened:

  owner-typed   a turn nightlane would take for the owner typing, whose transcript origin says no person sent it
  false-pause   a lane log line "PAUSED … the owner typed in the tab" with no person's turn in the lane's
                transcripts around that time
  owner-nudge   the owner typed a turn only to make something move ("continue", "keep managing", "why idle",
                "devam") into a lane or manager tab: something should have moved without them

Findings go to one machine-wide file (every state dir's supervisor adds to it). The supervisor runs this hourly and
types new findings into the manager of a nightlane source checkout, when one is registered; elsewhere they wait for
`nightlane selfcheck`.
"""
import datetime as dt
import glob
import hashlib
import json
import os
import re
import sys
import time

try:
    from nightlane import core as ap
except ImportError:  # run as a file
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from nightlane import core as ap

PAUSE_RE = re.compile(r'^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] PAUSED at cycle \d+ \(was \w+\): the owner typed in the tab')
PAUSE_WINDOW = 15  # s: the owner's turn lands in the transcript within this of the hook's pause
DAYS = 2


def findings_path():
    return os.environ.get('NIGHTLANE_SELFCHECK_FILE') or os.path.expanduser('~/.nightlane/selfcheck.json')


def projects_root():
    if os.environ.get('NIGHTLANE_SELFCHECK_PROJECTS'):  # tests: a sandbox, never the owner's real transcripts
        return os.environ['NIGHTLANE_SELFCHECK_PROJECTS']
    base = os.environ.get('CLAUDE_CONFIG_DIR') or os.path.expanduser('~/.claude')
    return os.path.join(base, 'projects')


def project_dir(path):
    """Claude Code's transcript folder for a working directory: every non-alphanumeric character becomes '-'."""
    return os.path.join(projects_root(), re.sub(r'[^A-Za-z0-9]', '-', os.path.abspath(path)))


def _origin(d, a=None):
    o = (a or d).get('origin')
    return o.get('kind') if isinstance(o, dict) else (o if isinstance(o, str) else None)


def turns(files, since):
    """Every prompt-like turn in these transcripts after `since`: {at, text, origin, file}, plus `after_error` (when
    the reply it answers ended on an API error: that error's time). A turn with no recorded origin is skipped (no
    ground truth to check against)."""
    out = []
    for f in files:
        errs = {}  # uuid of a reply that ended on an API error -> its time
        try:
            if os.path.getmtime(f) < since:
                continue
            fh = open(f, errors='replace')
        except OSError:
            continue
        with fh:
            for line in fh:
                if '"origin"' not in line and '"isApiErrorMessage"' not in line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if d.get('isSidechain'):
                    continue
                at = ap.iso_epoch(d.get('timestamp'))
                if at is None or at < since:
                    continue
                if d.get('isApiErrorMessage') is True and d.get('uuid'):
                    errs[d['uuid']] = at
                text = origin = None
                if d.get('type') == 'user' and isinstance((d.get('message') or {}).get('content'), str):
                    text, origin = d['message']['content'], _origin(d)
                elif d.get('type') == 'attachment' and (d.get('attachment') or {}).get('type') == 'queued_command':
                    a = d['attachment']
                    text, origin = a.get('prompt'), _origin(d, a)
                if isinstance(text, str) and origin:
                    out.append({'at': at, 'text': text, 'origin': origin, 'file': f,
                                'after_error': errs.get(d.get('parentUuid'))})
    return out


def _shape(text):
    """A finding's identity: the turn's opening with numbers / ids taken out, so one shape is one finding."""
    head = ' '.join(text.split())[:60]
    return re.sub(r'[0-9a-f]{6,}|\d+', '#', head)


def _fid(kind, *parts):
    return kind + ':' + hashlib.sha1('\x00'.join(parts).encode()).hexdigest()[:12]


def check_owner_typed(ts):
    out = {}
    for t in ts:
        if t['origin'] != 'human' and ap.owner_typed(t['text']):
            fid = _fid('owner-typed', t['origin'], _shape(t['text']))
            out.setdefault(fid, {'id': fid, 'kind': 'owner-typed', 'at': t['at'], 'origin': t['origin'],
                                 'text': ' '.join(t['text'].split())[:160], 'file': t['file']})
    return list(out.values())


def lane_logs(state_dir):
    """(lane id, state, log path) for every lane in the state dir."""
    for f in glob.glob(os.path.join(state_dir, '*.json')):
        try:
            with open(f) as fh:
                st = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(st, dict) and st.get('goal') and 'status' in st:
            s = os.path.basename(f)[:-5]
            yield s, st, os.path.join(state_dir, s + '.log')


def lane_files(st):
    """The transcripts of the places a lane's agent runs in (its worktree, its repo)."""
    files = []
    for p in {st.get('worktree'), st.get('repo')} - {None, ''}:
        files += glob.glob(os.path.join(project_dir(p), '*.jsonl'))
    return sorted(set(files))


def check_pauses(state_dir, since):
    out = []
    for s, st, log in lane_logs(state_dir):
        try:
            with open(log, errors='replace') as fh:
                lines = [m.group(1) for m in map(PAUSE_RE.match, fh) if m]
        except OSError:
            continue
        pauses = [a for a in (dt.datetime.strptime(x, '%Y-%m-%d %H:%M:%S').timestamp() for x in lines) if a >= since]
        if not pauses:
            continue
        files = lane_files(st)
        if not files:
            continue  # no transcripts to judge by
        human = [t['at'] for t in turns(files, since - 60) if t['origin'] == 'human']
        for a in pauses:
            if not any(abs(h - a) <= PAUSE_WINDOW for h in human):
                fid = _fid('false-pause', s, str(int(a)))
                out.append({'id': fid, 'kind': 'false-pause', 'at': a, 'lane': s,
                            'goal': os.path.basename(st.get('goal') or ''),
                            'text': f'lane paused as "the owner typed" at {dt.datetime.fromtimestamp(a):%d %b %H:%M:%S}'
                                    ' with no person\'s turn in its transcripts', 'file': log})
    return out


# owner-nudge: a turn whose only content is "move" — matched by shape (nudge phrases + filler, little else left), not
# by exact strings, so "keep managing please, every tab looks idle" and "devam et lütfen" both count, while "continue
# with the CSV export, but use semicolons" (real work) does not.
_NUDGE_PHRASES = [
    r'(continue|resume|pick up|carry on|go on|keep going)( from)? where (you|we|it) (left|stopped)( off)?',
    r'(keep|go|carry|move|push) (going|on|managing|working|at it|moving)', r'continue', r'proceed', r'resume',
    r'(is|are) (everything|anything|it|you|they|all|the (tabs?|lanes?|panes?|managers?))( still)? '
    r'(stuck|frozen|hung|idle|asleep|dead|happening|moving|running)', r'stuck',
    r'go ahead', r'wake up', r'(are )?you (still )?(there|alive|awake)', r'anyone (there|home)',
    r'why (are )?(you |it |they |everything |all |the tabs? )?(idle|idling|stopped|stuck|waiting|not working|sleeping)',
    r'why (did|do|does|is) (you|it|everything|nothing) ?(stop|idle|wait|stall|move)?(ped|ing)?',
    r'(every|all|each) ?(the )?(tabs?|panes?|lanes?|thing|one)? ?(looks?|is|are|seems?) (idle|stuck|stopped|asleep|dead)',
    r'nothing (is )?(moving|happening|running)', r'what happened', r'hello', r'ping', r'status',
    r'devam( et(in)?| edin| ediyor musun)?', r'hadi', r'(neden|niye|niçin) (durdun(uz)?|duruyor(sun(uz)?|lar)?|bekliyor(sun(uz)?|lar)?|boşta(sın|lar)?)',
    r'(takıldı(n|nız|lar)?|durdu(n|nuz|lar)?) m[ıiuü]',
    r'orada m[ıi]s[ıi]n(ız)?', r'ne oldu', r'uyan', r'(her ?şey|tüm sekmeler|hepsi) (boşta|duruyor|bekliyor|takıldı)',
]
_NUDGE_RE = re.compile(r'\b(' + '|'.join(_NUDGE_PHRASES) + r')\b')
_NUDGE_FILLER = set('please pls plz ok okay now then so and hey hi yes yeah again just still the a you all every tab '
                    'tabs pane panes lane lane\'s managing manager looks look idle lütfen tamam şimdi hadi evet ya '
                    'bak da de her şey herşey'.split())
NUDGE_MAX_WORDS = 12
NUDGE_REASON_WORDS = 4  # a short reason before the nudge: "internet is back, continue", "wifi was down, devam et"
# Words left over (outside the nudge phrases) that turn a "continue" into its opposite: a negation, a stop, a later.
# "don't stop" / "durma" are no such words: "don't stop, keep going" and "durma, devam et" are nudges.
_NUDGE_NOT = set('don\'t dont not never stop stopping pause wait hold halt later tomorrow tonight dur durun bekle '
                 'yarın sonra'.split())
_NUDGE_NOT_RE = re.compile(r"\b(no (more|longer)|etme\w*|etmey\w*)\b")
# A nudge phrase that tells the lane to go (not one that asks whether it moves): asked as a question it is a decision
# for the agent ("continue?", "should I continue?"), not a nudge; "are you there?" and "stuck?" stay nudges.
_NUDGE_GO_RE = re.compile(r'(continue|resume|proceed|pick up|carry on|go on|go ahead|keep|move|push|hadi'
                          r'|devam( et(in)?| edin)?$)')


def is_nudge(text):
    """The owner typed this only to make a tab move: short, made of nudge phrases and filler, no task in it. A short
    reason may come before the nudge (≤ 4 other words); after it at most 1 other word is left, so "continue with the
    CSV export, but use semicolons" stays work. A negation, a stop or a later ("don't continue", "pause, continue
    later", "devam etme") is never a nudge, nor a question whose only nudge is a go-word ("should I continue?").
    One rule for selfcheck's owner-nudge count and for core.hook_prompt, which keeps a lane running on a nudge instead of pausing it (17 Dec: "internet is back, continue" paused a lane)."""
    t = (text or '').strip()
    if not t or ap.prompt_kind(t) or len(t.split()) > NUDGE_MAX_WORDS:
        return False
    low = re.sub(r'[^\w\s\']', ' ', t.lower().replace('\u2019', "'"))  # a typed "don’t" is "don't"
    m = _NUDGE_RE.search(low)
    if not m:
        return False
    def other(part):
        return [w for w in _NUDGE_RE.sub(' ', part).split() if w not in _NUDGE_FILLER]
    rest = re.sub(r"\b(don't|dont|do not|never) stop\b", ' ', _NUDGE_RE.sub(' ', low))  # "don't stop, keep going"
    if _NUDGE_NOT.intersection(rest.split()) or _NUDGE_NOT_RE.search(rest):
        return False  # "don't continue", "stop, don't continue", "devam etme", "continue tomorrow"
    if t.endswith('?') and all(_NUDGE_GO_RE.match(g.group(0)) for g in _NUDGE_RE.finditer(low)):
        return False  # "continue?", "should I continue?": a question for the agent, not a push
    return len(other(low[:m.start()])) <= NUDGE_REASON_WORDS and len(other(low[m.start():])) <= 1


def _queue(state_dir):
    try:
        with open(os.path.join(state_dir, 'supervisor', 'queue.json')) as f:
            q = json.load(f)
    except (OSError, ValueError):
        return {}
    return q if isinstance(q, dict) else {}


def _managers(q):
    """repo → tab of the managers registered in a supervisor queue."""
    return {r: m['surface'] for r, m in (q.get('managers') or {}).items() if isinstance(m, dict) and m.get('surface')}


def manager_repos(state_dir):
    """The repos of the managers registered in this state dir's supervisor queue."""
    return sorted(_managers(_queue(state_dir)))


def tabs(state_dir):
    """(where, label fields, transcript files) for every lane and manager tab of this state dir. A lane's tab is its
    worktree; its repo's transcripts only when it has no worktree of its own (the repo is where the manager and the
    owner's other sessions type)."""
    for s, st, _log in lane_logs(state_dir):
        home = st.get('worktree') or st.get('repo')
        files = sorted(glob.glob(os.path.join(project_dir(home), '*.jsonl'))) if home else []
        yield 'lane', {'lane': s, 'goal': os.path.basename(st.get('goal') or '')}, files
    for repo in manager_repos(state_dir):
        yield 'manager', {'repo': repo}, sorted(glob.glob(os.path.join(project_dir(repo), '*.jsonl')))


NUDGE_EPISODE = 600  # s: nudges into one tab this close together are one episode, one finding
DEAD_BEFORE = 6 * 3600  # s: a lane with no log line or event this long before a turn ...
DEAD_AFTER = 600        # s: ... and none this long after it is a dead record, not the tab the owner typed into
VIEW_BACK = 3600     # s: how far before a nudge the supervisor's view looks in its log
OWNER_LINE = re.compile(r'(UN)?PAUSED at cycle|cycle \d+ scheduled .*after the owner')
LOG_TS = re.compile(r'^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] (.*)')


def _sup_num(name, default):
    """A supervisor setting, read the way supervisor.py does."""
    try:
        return ap.config.get_float(name, default) if ap.config else float(os.environ.get(name) or default)
    except (TypeError, ValueError):
        return float(default)


def _silent():
    """The supervisor's SILENT (a running lane this quiet → it looks at the tab)."""
    return _sup_num('NIGHTLANE_SUP_SILENT', 3000)


def resume_due():
    """Seconds after a reply ends on an API error by which nightlane's own resume of it is due: the supervisor's
    STALL_GRACE (lane and manager tabs alike, once the API answers) plus one tick (INTERVAL)."""
    return _sup_num('NIGHTLANE_SUP_STALL_GRACE', 120) + _sup_num('NIGHTLANE_SUP_INTERVAL', 60)


def beat_the_resume(t):
    """The owner typed this turn in answer to a reply that ended on an API error, before nightlane's own resume of
    it was due: they were faster than nightlane, which is no miss. 17 Dec 18:47: a reply died on "Your computer went
    to sleep mid-response" and the owner typed "internet is back, continue" 17 s later."""
    e = t.get('after_error')
    return isinstance(e, (int, float)) and t['at'] - e < resume_due()


_LOG_CACHE = {}


def log_lines(path):
    """[(epoch, message)] of a `[%F %T] msg` log (the supervisor log, a lane log); read once per file version."""
    try:
        sig = (os.path.getmtime(path), os.path.getsize(path))
    except OSError:
        return []
    if _LOG_CACHE.get(path, (None,))[0] != sig:
        out = []
        with open(path, errors='replace') as fh:
            for line in fh:
                m = LOG_TS.match(line)
                if m:
                    try:
                        out.append((dt.datetime.strptime(m.group(1), '%Y-%m-%d %H:%M:%S').timestamp(),
                                    m.group(2).rstrip()))
                    except ValueError:
                        pass
        _LOG_CACHE[path] = (sig, out)
    return _LOG_CACHE[path][1]


def _event_times(path):
    out = []
    try:
        with open(path, errors='replace') as fh:
            for line in fh:
                try:
                    ts = json.loads(line).get('ts')
                except (ValueError, AttributeError):
                    continue
                if isinstance(ts, (int, float)):
                    out.append(ts)
    except OSError:
        pass
    return out


def _mins(sec):
    return f'{max(0, round(sec / 60))} min'


def _hhmm(at):
    return dt.datetime.fromtimestamp(at).strftime('%H:%M')


def supervisor_down(sup, at):
    """The supervisor was not running at `at`: its last up/exit line before then is an exit."""
    last = None
    for ts, msg in sup:
        if ts > at:
            break
        if msg.startswith('supervisor up') or msg.startswith('supervisor exit'):
            last = (ts, msg)
    if last and last[1].startswith('supervisor exit'):
        return f'supervisor was not running (exit at {_hhmm(last[0])})'
    return None


def lane_view(state_dir, label, st, at, sup):
    """What the supervisor saw of a lane when the owner nudged it: how quiet it was, and why that was not enough."""
    goal = label.get('goal') or ''
    parts = [f"lane status now {st.get('status') or '?'}"]
    before = at - PAUSE_WINDOW  # the hook's own lines about the owner's turn are no lane activity
    seen = [ts for ts, m in log_lines(os.path.join(state_dir, label['lane'] + '.log'))
            if ts <= before and not OWNER_LINE.match(m)]
    seen += [ts for ts in _event_times(os.path.join(state_dir, label['lane'] + '.events.jsonl')) if ts <= before]
    last = max(seen) if seen else None
    resumed = [ts for ts, m in sup if last is not None and last <= ts <= at and goal and goal in m
               and m.startswith('RESUME ')]
    said = [(ts, m) for ts, m in sup if at - VIEW_BACK <= ts <= at and goal and goal in m]
    silent = _silent()
    if last is None:
        parts.append('no lane log or event before it')
    else:
        quiet = at - last
        parts.append(f'last lane activity {_mins(quiet)} before')
        if resumed:
            parts.append(f'resume already used this quiet spell (at {_hhmm(resumed[-1])})')
        elif quiet < silent:
            parts.append(f'no resume because quiet {_mins(quiet)} < SILENT {_mins(silent)}')
        else:
            parts.append(f'quiet {_mins(quiet)} >= SILENT {_mins(silent)} yet no resume logged')
    if said and not resumed:
        parts.append(f'supervisor last said at {_hhmm(said[-1][0])}: {said[-1][1][:100]}')
    return parts


CLEAR_THEN_WAKE = 30  # s: wake_manager logs its own /clear this close before its "manager woken" line


def _lane_repo(st):
    """The repo a lane record names (no git call: the view only matches it against the queue's manager repos)."""
    for k in ('repo', 'landed', 'launch'):
        v = st.get(k)
        v = v.get('repo' if k == 'landed' else 'cwd') if isinstance(v, dict) else v
        if isinstance(v, str) and v:
            return os.path.normpath(v)
    return None


def manager_lines(state_dir, repo, sup):
    """The supervisor log lines about the manager of `repo`. The lines `manager woken: ...` and `manager tab /clear
    (...)` do not name the tab, so with several managers registered each line is matched to one: a wake by the repo
    or a lane goal of that repo its text names; a /clear by the wake logged right after it (wake_manager clears
    first), else to the queue's `manager_surface` (tidy_manager clears only that tab). A line that names no manager
    is nobody's. A line about unsent text in a manager tab's prompt is the manager's whose tab it names; a line that
    the Mac slept is every manager's. With one manager (or none) every line is its own."""
    q = _queue(state_dir)
    regs = _managers(q)
    if len(regs) <= 1:
        return [(ts, m) for ts, m in sup if m.startswith('manager woken') or m.startswith('manager tab /clear')
                or DRAFT_LINE.match(m) or SLEPT_LINE.match(m)]
    goals = {}
    for _s, st, _log in lane_logs(state_dir):
        g, r = os.path.basename(st.get('goal') or ''), _lane_repo(st)
        if g and r:
            goals[g] = r
    by_path = sorted(regs, key=len, reverse=True)  # the longest repo path first: /a/app-2 before /a/app

    def wake_owner(msg):
        for r in by_path:
            if r in msg:
                return r
        hits = {os.path.normpath(r) for g, r in goals.items() if g in msg}
        hits = [r for r in regs if os.path.normpath(r) in hits]
        return hits[0] if len(hits) == 1 else None

    # still meant: the only /clear lines read here are `(refused`, logged before 12 Dec by _idle_clear/wake_manager,
    # which clear only `manager_surface` (per-repo managers' backstop clears came later and name their tab)
    tidy = next((r for r, tab in regs.items() if tab == q.get('manager_surface')), None)
    out = []
    for i, (ts, m) in enumerate(sup):
        d = DRAFT_LINE.match(m)
        if SLEPT_LINE.match(m):
            who = repo  # the Mac slept for every tab
        elif d:
            who = next((r for r, tab in regs.items() if tab == d.group(1)), None)
        elif m.startswith('manager woken'):
            who = wake_owner(m)
        elif m.startswith('manager tab /clear'):
            nxt = next(((t2, m2) for t2, m2 in sup[i + 1:] if t2 - ts <= CLEAR_THEN_WAKE
                        and m2.startswith('manager woken')), None)
            who = wake_owner(nxt[1]) if nxt else tidy
        else:
            continue
        if who == repo:
            out.append((ts, m))
    return out


DRAFT_LINE = re.compile(r'manager tab (\S+): (?:unsent text in its prompt(?: \((.*?)\))? —|the unsent text is gone)')
SLEPT_LINE = re.compile(r'slept (\d+) s — ')


def draft_hold(at, sup):
    """(since, excerpt) when unsent text in the manager's prompt held its wakes at `at`: the run of "unsent text in
    its prompt" lines before `at` with no "the unsent text is gone" after them (a hold the supervisor did not look
    at for a while is logged again, so the run's first line is when it began). None when nothing held it."""
    since = text = None
    for ts, m in sup:
        d = DRAFT_LINE.match(m)
        if ts > at or not d:
            continue
        if 'unsent text is gone' in m:
            since = text = None
        else:
            since = since or ts
            text = d.group(2) or text
    return (since, text) if since else None


def slept_before(at, sup):
    """(seconds asleep in the hour before `at`, when the Mac last woke) from the supervisor's "slept N s" lines,
    or None when it did not sleep then. 17 Dec: the owner typed "internet is back, continue" 14 s after the Mac
    woke from a 38-min sleep, and the view said only "manager not woken in the hour before"."""
    naps = [(ts, int(SLEPT_LINE.match(m).group(1))) for ts, m in sup
            if SLEPT_LINE.match(m) and at - VIEW_BACK <= ts <= at]
    if not naps:
        return None
    asleep = sum(min(n, ts - (at - VIEW_BACK)) for ts, n in naps)
    return min(asleep, VIEW_BACK), naps[-1][0]


def manager_view(repo, at, sup):
    """What the supervisor saw of a manager tab when the owner nudged it: a draft blocking it, the Mac asleep, its
    last wake. `sup` holds only this manager's lines (manager_lines)."""
    back = [(ts, m) for ts, m in sup if at - VIEW_BACK <= ts <= at]
    parts = []
    hold = draft_hold(at, sup)
    if hold:
        parts.append(f'manager wakes held since {_hhmm(hold[0])} by unsent text in its prompt'
                     + (f' ({hold[1]})' if hold[1] else ''))
    nap = slept_before(at, sup)
    if nap:
        parts.append(f'the Mac slept {_mins(nap[0])} of the hour before, woke {_hhmm(nap[1])}, '
                     f'the nudge came {max(0, int(at - nap[1]))} s after')
    refused = [ts for ts, m in back if m.startswith('manager tab /clear (refused')]
    if refused:
        parts.append(f'manager tab had a draft ({len(refused)} /clear refused in the hour before, '
                     f'last {_hhmm(refused[-1])})')
    woken = [ts for ts, m in sup if ts <= at and m.startswith('manager woken')]
    if woken and at - woken[-1] <= VIEW_BACK:
        parts.append(f'manager last woken {_mins(at - woken[-1])} before')
    else:
        parts.append('manager not woken in the hour before')
    return parts


def supervisor_view(state_dir, where, label, st, at, failed=None):
    """One line: why the supervisor did not move the tab itself when the owner nudged it at `at` (`failed`: when the
    reply the nudge answers ended on an API error)."""
    sup = log_lines(os.path.join(state_dir, 'supervisor', 'log'))
    parts = lane_view(state_dir, label, st or {}, at, sup) if where == 'lane' else \
        manager_view(label['repo'], at, manager_lines(state_dir, label['repo'], sup))
    if isinstance(failed, (int, float)):
        parts.insert(0, f'failed reply at {_hhmm(failed)}: nightlane\'s own resume was due by '
                        f'{_hhmm(failed + resume_due())} and none came first')
    down = supervisor_down(sup, at)
    return '; '.join(([down] if down else []) + parts)


def tab_states(state_dir):
    """lane id → its state record, for the view."""
    return {s: st for s, st, _log in lane_logs(state_dir)}


def _reacted(state_dir, lane, at):
    """Seconds between a nudge and the nearest line of this lane's log (several lane records can share a worktree:
    the one whose log reacted to the turn is the tab it was typed into)."""
    near = [abs(ts - at) for ts, _m in log_lines(os.path.join(state_dir, lane + '.log'))]
    return min(near) if near else float('inf')


def _alive(state_dir, lane, st, at):
    """This lane's record can be the tab of the turn at `at`: it is running (a stuck running lane is just where the
    owner types "continue"), or it has a log line or event within DEAD_BEFORE before the turn or DEAD_AFTER after it.
    A retired record whose worktree is a repo the owner still types in has neither."""
    if (st or {}).get('status') == 'running':
        return True
    seen = [ts for ts, _m in log_lines(os.path.join(state_dir, lane + '.log'))]
    seen += _event_times(os.path.join(state_dir, lane + '.events.jsonl'))
    return any(at - DEAD_BEFORE <= ts <= at + DEAD_AFTER for ts in seen)


def _claims(state_dir, since, owner):
    """Put every nudge turn a tab of `state_dir` can claim into `owner` ((file, at) -> (where, label, turn, state_dir)).
    A turn already claimed (by this or another state dir's tab) changes hands only from a lane to a lane whose log
    reacted nearer to it."""
    states = tab_states(state_dir)
    for where, label, files in tabs(state_dir):
        for t in turns(files, since):
            if t['origin'] != 'human' or not is_nudge(t['text']) or beat_the_resume(t):
                continue
            if where == 'lane' and not _alive(state_dir, label['lane'], states.get(label['lane']), t['at']):
                continue
            k = (t['file'], t['at'])
            old = owner.get(k)
            if old is None or (where == 'lane' and old[0] == 'lane' and _reacted(state_dir, label['lane'], t['at'])
                               < _reacted(old[3], old[1]['lane'], t['at'])):
                owner[k] = (where, label, t, state_dir)


def check_owner_nudge(state_dir, since):
    """One finding per nudge episode (nudges into one tab within NUDGE_EPISODE of each other), with the supervisor's
    view at the first nudge. A transcript turn belongs to one tab only, also across several state dirs (`state_dir`
    may be a list: `nightlane selfcheck --all`)."""
    owner = {}
    for sd in ([state_dir] if isinstance(state_dir, str) else state_dir):
        _claims(sd, since, owner)
    states = {}
    per_tab = {}
    for where, label, t, sd in owner.values():
        per_tab.setdefault((sd, where, label.get('lane') or label.get('repo')), (label, []))[1].append(t)
    out = []
    for (sd, where, key), (label, ns) in per_tab.items():
        if sd not in states:
            states[sd] = tab_states(sd)
        episodes = []
        for t in sorted(ns, key=lambda t: t['at']):
            if episodes and t['at'] - episodes[-1][-1]['at'] <= NUDGE_EPISODE:
                episodes[-1].append(t)
            else:
                episodes.append([t])
        for ep in episodes:
            first = ep[0]
            fid = _fid('owner-nudge', where, key, str(int(first['at'])))
            out.append(dict(label, id=fid, kind='owner-nudge', where=where, at=first['at'], last_at=ep[-1]['at'],
                            count=len(ep), text=' '.join(first['text'].split())[:160],
                            texts=[' '.join(t['text'].split())[:80] for t in ep[:3]], file=first['file'],
                            view=supervisor_view(sd, where, label, states[sd].get(label.get('lane')), first['at'],
                                                 first.get('after_error'))))
    return sorted(out, key=lambda x: x['at'])


def lane_transcripts(state_dir):
    files = set()
    for _s, st, _log in lane_logs(state_dir):
        files.update(lane_files(st))
    return sorted(files)


def installed_at():
    """When the running nightlane code was installed: a pause before that was made by older code, already fixed or
    already reported, so false-pause looks only after it. (owner-typed re-judges every turn with the code as it is now.)"""
    try:
        return os.path.getmtime(ap.__file__)
    except (OSError, TypeError):
        return 0


def scan(state_dir=None, days=DAYS, at=None):
    """Every finding in the last `days` for the lanes of `state_dir` (default: this process's), or of every state dir
    in the list `state_dir`: each transcript turn and each pause is one finding, however many dirs see it."""
    dirs = [state_dir or ap.STATE_DIR] if not isinstance(state_dir, (list, tuple)) else list(state_dir)
    since = (at or time.time()) - days * 86400
    found, ids = [], set()
    for x in [x for sd in dirs for x in check_owner_typed(turns(lane_transcripts(sd), since))
              + check_pauses(sd, max(since, installed_at()))] + check_owner_nudge(dirs, since):
        if x['id'] not in ids:
            ids.add(x['id'])
            found.append(x)
    return found


def load():
    try:
        with open(findings_path()) as f:
            d = json.load(f)
        return d if isinstance(d, dict) and isinstance(d.get('findings'), dict) else {'findings': {}}
    except (OSError, ValueError):
        return {'findings': {}}


def save(d):
    p = findings_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + f'.{os.getpid()}.tmp'
    with open(tmp, 'w') as f:
        json.dump(d, f, indent=1)
    os.replace(tmp, p)


def record(found, at=None):
    """Add new findings to the machine-wide file; returns the ones not seen before."""
    d = load()
    new = []
    for x in found:
        if x['id'] not in d['findings']:
            d['findings'][x['id']] = dict(x, seen=at or time.time(), told=None)
            new.append(x)
    if new:
        save(d)
    return new


def untold():
    return [x for x in load()['findings'].values() if not x.get('told')]


def mark_told(ids, at=None):
    d = load()
    for i in ids:
        if i in d['findings']:
            d['findings'][i]['told'] = at or time.time()
    save(d)


def is_nightlane_source(repo):
    """A checkout of nightlane itself: its manager is the one that fixes what selfcheck finds."""
    return bool(repo) and os.path.isfile(os.path.join(repo, 'nightlane', 'core.py')) and \
        os.path.isfile(os.path.join(repo, 'nightlane', 'selfcheck.py'))


def where_of(x):
    """The tab a finding is about, in a few words: the lane's goal, the manager's repo, or who sent the turn."""
    if x.get('kind') == 'owner-nudge' and x.get('where') == 'manager':
        return 'manager ' + os.path.basename(x.get('repo') or '')
    return x.get('goal') or x.get('origin') or ''


def why_line(x):
    """owner-nudge: one line on why nothing moved without the owner (the supervisor's view at the nudge)."""
    return f"why nothing moved: {x.get('view') or 'no supervisor view found'}" if x.get('kind') == 'owner-nudge' else ''


def _item(x):
    if x['kind'] != 'owner-nudge':
        return f"[{x['kind']}] {where_of(x)}: {x['text'][:120]}"
    times = f" ({x['count']}x in {_mins(x['last_at'] - x['at'])})" if x.get('count', 1) > 1 else ''
    return f"[owner-nudge] {_hhmm(x['at'])} {where_of(x)}: \"{x['text'][:80]}\"{times} — {why_line(x)}"


def wake_text(items):
    lines = '; '.join(_item(x) for x in items[:5])
    more = f' (+{len(items) - 5} more)' if len(items) > 5 else ''
    fixes = []
    if any(x['kind'] != 'owner-nudge' for x in items):
        fixes.append('a wrong guess: fix the class at the source (core.owner_typed and its markers) and add the turn '
                     'shape to the tests')
    if any(x['kind'] == 'owner-nudge' for x in items):
        fixes.append('an owner-nudge (the owner had to type only to make a tab move): make that tab move on its own '
                     'next time — the why names the gap — with a test that fails without the fix')
    return (f"nightlane selfcheck found {len(items)} miss(es) nightlane made about its tabs, checked against "
            f"Claude Code's transcripts: {lines}{more}. For " + '; for '.join(fixes) + '. Run `nightlane selfcheck` '
            f"until it is clean. Details: {findings_path()}.")


def describe(x):
    when = dt.datetime.fromtimestamp(x['at']).strftime('%d %b %H:%M')
    if x['kind'] == 'owner-nudge':
        who = f' ({where_of(x)})' + (f", {x['count']} nudges" if x.get('count', 1) > 1 else '')
    else:
        who = f" (sent by: {x['origin']})" if x.get('origin') else (f" ({x['goal']})" if x.get('goal') else '')
    why = why_line(x)
    return f"{when}  {x['kind']}{who}\n    {x['text']}\n" + (f'    {why}\n' if why else '') + f"    {x['file']}"


def state_dirs(every=False):
    """This process's state dir; with `every` (--all) every nightlane state dir under the home folder (one per
    project config)."""
    dirs = [ap.STATE_DIR]
    if every:
        dirs = sorted(set(dirs + glob.glob(os.path.expanduser('~/.nightlane*/state'))))
    return dirs


def cli(argv):
    days = DAYS
    if '--days' in argv:
        i = argv.index('--days')
        try:
            days = float(argv[i + 1])
        except (IndexError, ValueError):
            print('usage: nightlane selfcheck [--days N] [--json] [--all] [--dry-run]', file=sys.stderr)
            return 2
    found = scan(state_dirs('--all' in argv), days)
    if '--dry-run' not in argv:  # --dry-run: report only, the findings file stays as it is
        record(found)
    if '--json' in argv:
        print(json.dumps(found, indent=1))
    elif not found:
        print(f'selfcheck: clean — every turn nightlane judged in the last {days:g} day(s) matches its transcript, '
              'and the owner never had to nudge a tab')
    else:
        print(f'selfcheck: {len(found)} miss(es) in the last {days:g} day(s):')
        for x in sorted(found, key=lambda x: x['at']):
            print(describe(x))
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(cli(sys.argv[1:]))
