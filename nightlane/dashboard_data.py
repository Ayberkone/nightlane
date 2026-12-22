#!/usr/bin/env python3
"""Dashboard data model: one JSON answering "is anything stuck? does anything need me? what got done?".

    dashboard_data.py [--state-dir DIR] [--out DIR]     prints the model, or writes DIR/status.json + DIR/status.js

`chain-status-page.py --all` calls `write(out_dir)` next to index.html. status.js is `window.__AP=<json>;` (+ a second
line `window.__APV=<fragments>;` from dashboard_page, U11) so a file:// page can load it with a <script> tag (fetch() of
file:// is blocked in browsers).

Model (additive; `schema` bumps only on breaking changes):
    schema, generated_at (ISO), generated_ts (epoch), state_dir
    supervisor  {health: ok|stale|down, age, pid, pid_alive, version, ts}   from supervisor/heartbeat.json
    limits      the statusline tee snapshot {five_hour, seven_day, context_used_percentage, model, ts, age} or None
    attention[] {key, kind, severity, lane, goal, project, since, age, message, command}   most urgent first, then
                oldest; only for lanes that are not done (a merged lane's questions are answered by the merge).
                A question (kind `question`: `nightlane ask`, or `owner_question`: BLOCKED(owner) /
                **Ask:**) also has qid (what `nightlane answer` takes), question, options, recommended
    suggestions[] the manager's open proposals (<state>/inbox/suggestions.json, `nightlane suggest`)
                {id, text, cmd, project, project_name, status, since, age}, oldest first
    lanes[]     live first, then most recent; finished lanes older than 48 h are only counted (hidden_lanes).
                Each has project {key, name, path}, branch, main_branch, worktree, merged, run_units[], superseded and
                phase: now | review | done. One row per lane (worktree, goal file, branch): older runs of it are
                folded in and named in previous_runs[]
    projects[]  {key, name, path, now, review, done, last}: the page shows one project at a time
    timeline[]  every <surface>.events.jsonl line of the last 48 h, newest first {ts, lane, goal, kind, cycle, detail}
    today       counts since local midnight
    can_close[] {surface, workspace, title, why}: the open tabs `nightlane tabs` marks "can close" (finished lanes),
                shown for the owner to decide; nothing here closes them. [] when cmux cannot be read or
                NIGHTLANE_DASH_TABS=off

Read-only: never writes into the state dir, never raises on a broken lane (that lane is skipped). Python 3 stdlib.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime

if not __package__:  # run or loaded as a plain file → make the `nightlane` package importable
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from nightlane import config  # noqa: E402
from nightlane import decide  # noqa: E402
from nightlane import goalfile  # noqa: E402
from nightlane.i18n import t  # noqa: E402

try:
    from nightlane import core as ap  # noqa: E402  (git helpers only)
    from nightlane import report  # noqa: E402  (the same proof as the morning report)
    from nightlane import verify  # noqa: E402  (a tick git proves anywhere in the repo is not red)
except Exception:  # pragma: no cover
    ap = report = None

SCHEMA = 1
RECENT = 48 * 3600
SUP_INTERVAL = config.get_float('NIGHTLANE_SUP_INTERVAL', 60)
HB_STALE = 3 * SUP_INTERVAL    # heartbeat older than this → stale
HB_DOWN = 10 * SUP_INTERVAL    # … older than this (or missing, or pid gone) → down
RL_FRESH = 15 * 60
TIMELINE_CAP = 400
LOG_TAIL = 5
NIGHTLANE_PY = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'core.py')
LIVE = ('running', 'stalled', 'paused')

# severity: 0 = the lane cannot move without the owner, 4 = worth a look
# A claimed-but-unproven unit needs the owner (2): it is the one thing nightlane exists to catch.
SEVERITY = {'needs_input': 0, 'blocked': 0, 'question': 1, 'owner_question': 1, 'quarantined': 1, 'stalled': 2, 'unverified': 2,
            'limit': 3, 'long_turn': 1}


def state_dir_default():
    return config.state_dir()


def _read(path):
    try:
        with open(path, errors='replace') as f:
            return f.read()
    except (OSError, TypeError):
        return ''


def _json(path, default=None):
    try:
        v = json.loads(_read(path) or 'null')
        return v if v is not None else default
    except ValueError:
        return default


def _epoch(v):
    """ISO string or number → epoch, else None."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return datetime.fromisoformat(str(v)).timestamp()
    except ValueError:
        return None


def goal_name(path):
    return re.sub(r'^NIGHTLANE-|\.md$', '', os.path.basename(str(path or '')))


def _pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except PermissionError:
        return True
    except (OSError, ValueError, TypeError):
        return False


def supervisor_health(d, at):
    hb = _json(os.path.join(d, 'supervisor', 'heartbeat.json'), {})
    hb = hb if isinstance(hb, dict) else {}
    ts = _epoch(hb.get('ts'))
    pid = hb.get('pid')
    alive = _pid_alive(pid) if pid else None
    age = None if ts is None else max(0, int(at - ts))
    if age is None or alive is False or age > HB_DOWN:
        health = 'down'
    elif age > HB_STALE:
        health = 'stale'
    else:
        health = 'ok'
    return {'health': health, 'age': age, 'ts': ts, 'pid': pid, 'pid_alive': alive, 'version': hb.get('version')}


def rate_limits(d, at):
    snap = _json(os.path.join(d, 'ratelimits.json'))
    if not isinstance(snap, dict):
        return None
    ts = _epoch(snap.get('ts'))
    if ts is None or at - ts > RL_FRESH:
        return None
    out = {k: snap.get(k) for k in ('five_hour', 'seven_day', 'context_used_percentage', 'model')}
    out.update(ts=ts, age=int(at - ts))
    return out


def lane_files(d):
    """[(surface, state, last-activity epoch)] for every readable lane json."""
    try:
        names = sorted(f for f in os.listdir(d) if f.endswith('.json'))
    except OSError:
        return []
    out = []
    for f in names:
        st = _json(os.path.join(d, f))
        if not isinstance(st, dict) or 'goal' not in st or 'status' not in st:
            continue
        s = f[:-5]
        seen = [os.path.getmtime(p) for p in (os.path.join(d, f), os.path.join(d, s + '.log'),
                                               os.path.join(d, s + '.events.jsonl')) if os.path.exists(p)]
        seen.append(_epoch(st.get('heartbeat')) or 0)
        out.append((s, st, max(seen)))
    return out


def long_turn(d, s, st, at):
    """The supervisor's long-turn mark for lane `s` (supervisor/mem.json → <s>.long_turn, see
    supervisor.long_turn) as {since, kind, min}, or None. Only a mark of the lane's CURRENT reply counts (same cycle,
    same cycle_started, lane running/stalled), so a stale mark from a supervisor that stopped never shows."""
    if st.get('status') not in ('running', 'stalled'):
        return None
    m = (_json(os.path.join(d, 'supervisor', 'mem.json'), {}) or {}).get(s)
    mark = m.get('long_turn') if isinstance(m, dict) else None
    if not (isinstance(mark, dict) and mark.get('cycle') == str(st.get('cycle'))
            and isinstance(mark.get('since'), (int, float)) and mark['since'] == st.get('cycle_started')):
        return None
    cmd = mark.get('cmd') if mark.get('kind') == 'tests' and mark.get('cmd') else None
    waited = mark.get('waited') if isinstance(mark.get('waited'), (int, float)) else 0  # its test-slot waits
    return {'since': mark['since'], 'kind': mark.get('kind'), 'min': max(0, int((at - mark['since'] - waited) // 60)),
            'cmd': cmd,  # a command in the reply still uses CPU ('tests', 'make', …)
            'alert': not cmd or isinstance(mark.get('told'), (int, float))}  # running tests: no alert before the cap


def long_turn_words(lt, lang_=None):
    """What to call a long-turn mark — `running tests for N min` / `running <cmd> for N min`
    while a command in the reply still uses CPU, else `stuck in one reply · N min`."""
    if lt.get('cmd') == 'tests':
        return t('lane.running_tests', lang_, min=lt['min'])
    if lt.get('cmd'):
        return t('lane.running_cmd', lang_, cmd=lt['cmd'], min=lt['min'])
    return t('lane.long_turn', lang_, min=lt['min'])


def slot_wait(s, st, at, ws=None, reply=False):
    """Lane `s`'s run that waits for a machine-wide test slot now (slots.lane_wait: the agent's `nightlane verify
    --suite`, the start baseline, the tick gate, `land`'s check) as {ahead, running, n, since, min, kind}, or None.
    reply=True: not the start baseline (slots.DETACHED)."""
    from nightlane import slots
    try:
        return slots.lane_wait(s, st, at, ws, reply=reply)
    except (OSError, ValueError, TypeError):  # an unreadable slot folder must not break status or the page
        return None


def _slot_waiters(cache):
    """The slot folder's live waiters, read once per page (kept in `cache`); None reads them per lane."""
    if cache is None:
        return None
    if 'slot_waiters' not in cache:
        from nightlane import slots
        try:
            cache['slot_waiters'] = slots.waiters(slots.slot_dir())
        except (OSError, ValueError, TypeError):
            cache['slot_waiters'] = []
    return cache['slot_waiters']


def slot_wait_words(sw, lang_=None):
    """`waiting for a test slot, 2 ahead (2 of 2 running) · 12 min` (`start baseline waiting …` for the baseline)."""
    key = 'lane.slot_wait_baseline' if sw.get('kind') == 'baseline' else 'lane.slot_wait'
    return t(key, lang_, ahead=sw['ahead'], running=sw['running'], n=sw['n'], min=sw['min'])


def failed_reply(d, s, st, at):
    """The lane's current reply ended on an API error (core.hook_stopfail's mark, same cycle_started, lane
    running/stalled) as {error, n, due, stopped}, or None. `due` is the next try the supervisor worked out at its last
    tick (supervisor/mem.json → <s>.stopfail_due; awake time only, so a sleep moves it), None while unknown or when
    that time is long past (a supervisor that stopped ticking); `stopped`: it is not resumed again."""
    sf = st.get('stopfail')
    if (st.get('status') not in ('running', 'stalled') or not isinstance(sf, dict)
            or sf.get('cycle_started') != st.get('cycle_started') or not isinstance(sf.get('ts'), (int, float))):
        return None
    m = (_json(os.path.join(d, 'supervisor', 'mem.json'), {}) or {}).get(s)
    mark = m.get('stopfail_due') if isinstance(m, dict) else None
    mark = mark if isinstance(mark, dict) and mark.get('ts') == sf['ts'] else {}
    due = mark.get('due') if isinstance(mark.get('due'), (int, float)) and mark['due'] >= at - 600 else None
    return {'error': sf.get('error') or '?', 'n': int(sf.get('n') or 1), 'due': due,
            'stopped': bool(mark.get('stopped'))}


def failed_reply_words(fr, lang_=None):
    """`reply failed (server_error, 2 in a row) · resumes ~17:31` (or `· not resumed again`)."""
    out = t('lane.reply_failed', lang_, error=fr['error'], n=fr['n'])
    if fr.get('stopped'):
        return out + ' · ' + t('lane.reply_failed_stopped', lang_)
    if fr.get('due'):
        return out + ' · ' + t('lane.reply_failed_due', lang_, at=datetime.fromtimestamp(fr['due']).strftime('%H:%M'))
    return out


def lane_state(st, at, claimed=()):
    """One word for the lane: needs-you > limit > status (mirrors nightlane.sidebar_state). A lane that ended with
    units git does not prove is `claimed`, never a green `finished`."""
    status = st.get('status')
    if claimed and status not in LIVE + ('blocked', 'quarantined'):
        return 'claimed'
    if status in LIVE and st.get('attention'):
        return 'needs-you'
    lim = st.get('limit') or {}
    if status in LIVE and (_epoch(lim.get('until')) or 0) > at:
        return 'limit'
    return status if status in LIVE + ('blocked', 'quarantined', 'finished') else 'finished'


def lane_reason(st):
    if st.get('attention'):
        a = st['attention']
        return f"{a.get('kind')}: {a.get('message') or ''}".strip(': ')
    if st.get('limit'):
        return f"limit until {st['limit'].get('until')}"
    if st.get('fallback') and st.get('status') in LIVE:  # the main agent is limited, the fallback works
        fb = st['fallback']
        return f"on fallback {fb.get('agent')} until {fb.get('until')}"
    if st.get('status') == 'quarantined':
        return (st.get('quarantined') or {}).get('reason') or 'quarantined'
    if st.get('status') == 'blocked':
        return (st.get('blocked') or {}).get('error') or 'blocked'
    return decide.current_reason(st)  # a settled "needs you" is not said again


def log_tail(d, s, n=LOG_TAIL):
    lines = [l for l in _read(os.path.join(d, s + '.log')).splitlines() if l.strip() and not l.startswith('OK ')]
    return lines[-n:]


def git_facts(st, at):
    repo, start = st.get('repo'), st.get('start_sha')
    if not (ap and repo and start and os.path.isdir(repo)):
        return None, None
    try:
        rows = ap.commits_since(repo, start)
        stat = ap.diff_shortstat(repo, start)
        end = st.get('head_sha') if st.get('status') not in LIVE else None
        if end and stat is not None:  # what the lane itself changed, not what came after it in that folder
            raw = _git(repo, 'diff', '--shortstat', start, end)
            if raw is not None:
                num = lambda w: int((re.search(rf'(\d+) {w}', raw) or [0, 0])[1])  # noqa: E731
                stat = {'files': num('files? changed'), 'insertions': num(r'insertions?\(\+\)'),
                        'deletions': num(r'deletions?\(-\)'), 'raw': raw}
    except Exception:
        return None, None
    if rows is None:
        return None, stat
    own = rows
    try:  # the count and the recent list: the lane's own commits, not what a merge of its base brought in
        own = report.own_commits(st, rows)[0] if report else rows
    except Exception:
        own = rows
    last = own[0]['ts'] if own and own[0].get('ts') else None
    return {'count': len(own), 'last_ts': last, 'last_age': int(at - last) if last else None,
            'recent': [{'sha': r['sha'][:7], 'ts': r['ts'], 'subject': r['subject'][:200]} for r in own[:5]],
            'rows': rows}, stat


def _git(repo, *args):
    """stdout of a read-only git command, or None. Never raises."""
    try:
        r = subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def _is_ancestor(repo, a, b):
    try:
        return subprocess.run(['git', '-C', repo, 'merge-base', '--is-ancestor', a, b], capture_output=True,
                              timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _main_checkout(repo):
    """The folder of the repo's main checkout: a lane worktree belongs to the project it was made from."""
    common = _git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir')
    if common and os.path.basename(common.rstrip(os.sep)) == '.git':
        return os.path.dirname(common.rstrip(os.sep))
    return _git(repo, 'rev-parse', '--show-toplevel') or (common and os.path.dirname(common))


def project_facts(st, cache=None):
    """Which project a lane belongs to, its branch, and whether that branch is merged into the project's checkout.

    {project: {key, name, path}, branch, main_branch, worktree, merged}. `merged` is True/False only for a lane that
    worked on its own branch (a worktree); None when it worked on the project's own branch or git can't tell.
    One dashboard shows lanes of many repos; the page shows one project at a time, so they never mix."""
    cache = {} if cache is None else cache
    repo = st.get('repo')
    if not (repo and os.path.isdir(repo)):
        g = st.get('goal')
        repo = os.path.dirname(os.path.abspath(g)) if g else None
    root = None
    if repo and os.path.isdir(repo):
        root = cache.get(('root', repo))
        if root is None:
            root = cache[('root', repo)] = _main_checkout(repo) or ''
    if not root:
        return {'project': {'key': '', 'name': '', 'path': ''}, 'branch': st.get('branch'), 'main_branch': None,
                'worktree': bool(st.get('worktree')), 'merged': None, 'repo': st.get('repo')}
    root = os.path.realpath(root)
    if ('main', root) not in cache:
        cache[('main', root)] = (_git(root, 'rev-parse', '--abbrev-ref', 'HEAD'), _git(root, 'rev-parse', 'HEAD'))
    main_branch, main_head = cache[('main', root)]
    on_own = os.path.realpath(repo) != root
    # a finished lane is judged by the branch and last commit it ended on (its folder may have moved on since)
    ended = st.get('status') not in LIVE and st.get('head_sha')
    branch = ((st.get('branch') if ended else None) or (_git(repo, 'rev-parse', '--abbrev-ref', 'HEAD') if on_own
                                                         else main_branch) or st.get('branch'))
    merged = None
    if on_own and main_head:
        head = st['head_sha'] if ended else _git(repo, 'rev-parse', 'HEAD')
        if head and head != st.get('start_sha'):
            merged = _is_ancestor(root, head, main_head)
        elif head:
            merged = True  # nothing was committed: nothing to merge
    return {'project': {'key': root, 'name': os.path.basename(root), 'path': root}, 'branch': branch,
            'main_branch': main_branch, 'worktree': on_own, 'merged': merged, 'repo': repo}


def phase_of(l):
    """Where the page shows a lane: `now` (running or stuck), `review` (finished, and something is left for the owner:
    a branch to merge, a tick git does not prove, a question), or `done` (nothing left to do)."""
    if l['live'] or l['status'] in ('blocked', 'quarantined'):
        return 'now'
    if l.get('superseded'):
        return 'done'
    if l['claimed'] and not l.get('claims_settled'):
        return 'review'
    if l.get('merged') is True:
        return 'done'
    if l['owner_questions'] or l['asks'] or l.get('questions'):
        return 'review'
    if l.get('merged') is False:
        return 'review'
    return 'done'


VERIFY_CACHE = os.path.join('cache', 'verify.json')  # under the state dir: {goal|mtime: {head, proven}}


def repo_proven(st, claimed, cache=None):
    """The ticks of `claimed` that `nightlane verify` proves in the lane's own repo (report.repo_proven,
    the one helper the board, the report and the hand-off share)."""
    return report.repo_proven(st, claimed, cache) if report else set()


def build_lane(d, s, st, last, at, queue, cache=None):
    g = goalfile.parse_goal(st.get('goal')) or goalfile.parse_goal_text('')
    p = goalfile.parse_progress(st.get('progress')) or goalfile.parse_progress_text('')
    commits, diff = git_facts(st, at)
    pf = report.proof(st, g, commits['rows'] if commits else None) if report else {'proven': [], 'unproven': [], 'unproven_sha': {}}
    claimed = ([u for u in pf['unproven'] if u not in g['unverified']]
               + [u for u in g['unverified'] if u not in pf['proven']])  # matched by commit subject
    # One repo check answers the board's claimed list and the unit rows (the report's own claimed list)
    in_repo = repo_proven(st, list(dict.fromkeys(claimed + pf['unproven'])), cache)
    claimed = [u for u in claimed if u not in in_repo]
    proof = {'pf': pf, 'rows': commits['rows'] if commits else None, 'in_repo': in_repo & set(pf['unproven'])}
    chain = [goal_name(x.get('goal') if isinstance(x, dict) else x) for x in (queue.get('chains') or {}).get(s) or []]
    status = st.get('status')
    qs, prose_done = asked_questions(st)
    asks = [(i, goalfile.ask_label(p, a)) for i, a in enumerate(p['asks'])  # each once, "(asked 4 times)"
            if not _is_asked_again(a, st) and _norm(a) not in prose_done and not decide.settled_ask(st, a, p, g)]
    qs = [q for q in qs if not decide.settled_question(st, q['question'], g)]  # settled another way: no card
    oqs = [q for q in g['owner_questions'] if _norm(q.get('question') or '') not in prose_done]
    # s63: a landed lane's questions are history ("landed with U3 open"), not a Needs-you item; so are those of a
    # finished lane whose worktree is gone (`nightlane answer` only records them)
    if decide.questions_history(st):
        qs, asks, oqs = [], [], []
    return {
        'surface': s, 'goal_name': goal_name(st.get('goal')), 'goal': st.get('goal'), 'progress': st.get('progress'),
        'status': status, 'state': lane_state(st, at, claimed), 'reason': lane_reason(st), 'live': status in LIVE,
        'units': {k: g[k] for k in ('total', 'done', 'open', 'blocked', 'actionable')},
        'unverified': g['unverified'], 'proven': pf['proven'], 'claimed': claimed,
        'claimed_sha': pf['unproven_sha'], 'ready': g['ready'], 'next_unit': g['ready'][0] if g['ready'] else None,
        # landed, and git has the commit it landed at: its claimed ticks stay CLAIMED but are history, not a card
        'claims_settled': bool(claimed and report and report.claims_settled(st)),
        'next': p['next'], 'next_repeats': p['next_repeats'],
        'asks': [a for _, a in asks], 'ask_keys': [f'ask{i}' for i, _ in asks],  # the answer key
        'owner_questions': oqs,
        'questions': qs, 'head_sha': (st.get('head_sha') or '')[:7] or None,
        'decided': decide.decided(st.get('progress'), st.get('started')),
        'cycle': int(st.get('cycle') or 0), 'max_cycles': int(st.get('max_cycles') or 0),
        'deadline': st.get('deadline'), 'started': st.get('started'), 'finished_at': st.get('finished_at'),
        'last_activity': last, 'heartbeat': st.get('heartbeat'),
        'commits': {k: v for k, v in commits.items() if k != 'rows'} if commits else None,
        'diffstat': {k: v for k, v in diff.items() if k != 'raw'} if diff else None,
        'tokens': st.get('tokens'), 'cost_usd': st.get('cost_usd'), 'max_tokens': st.get('max_tokens'),
        'max_cost_usd': st.get('max_cost_usd'), 'log_tail': log_tail(d, s), 'chain_queue': chain,
        'long_turn': long_turn(d, s, st, at),
        'slot_wait': slot_wait(s, st, at, _slot_waiters(cache)),  # `waiting for a test slot, 2 ahead`, as status says
        'failed_reply': failed_reply(d, s, st, at),  # `reply failed (…) · resumes ~HH:MM`, as status says
        'doing': (ap.doing_text(st) if ap else '') or None,  # `final check: … since 18:21 (42 min)`, as status says
        'bg_watch': (ap.bg_watch(st) if ap else '') or None,  # `claude attach <id>` for a claude-bg lane
        'va_unproven': va_unproven(d, s, st),  # `Verify-all not run yet`, as status says
        'manager': s in manager_tabs(queue),  # any repo's manager, not only the one registered last
        **project_facts(st, cache), 'run_units': run_units(s, st, proof),
        '_rows': (commits or {}).get('rows') or [], '_st': st,
    }


def manager_tabs(queue):
    """Every registered manager tab: each repo's (`managers`) and the single older registration (`manager_surface`),
    as supervisor.manager_tabs, read here from the queue alone so a lone copy of this module needs no supervisor."""
    tabs = {m.get('surface') for m in (queue.get('managers') or {}).values() if isinstance(m, dict)}
    return {s for s in tabs | {queue.get('manager_surface')} if s}


def va_unproven(d, s, st):
    """rules.verify_all_unproven: the baseline never finished and no full Verify-all has passed yet."""
    try:
        from nightlane import rules
    except Exception:  # a lone copy without rules.py
        return False
    return rules.verify_all_unproven(st, s, d)


def _norm(text):
    return ' '.join(str(text or '').split()).casefold()


def asked_questions(st):
    """(the lane's open `nightlane ask` questions, the normalised texts of prose questions already
    answered with `nightlane answer`). `st['questions']` is the contract shared with fix-tidy (see ask.py)."""
    qs = [q for q in st.get('questions') or [] if isinstance(q, dict) and q.get('id')]
    opened = [{k: q.get(k) for k in ('id', 'question', 'options', 'recommended', 'since')}
              for q in qs if not q.get('answered') and not q.get('prose')]
    for q in opened:
        q['options'] = [str(o) for o in q.get('options') or [] if isinstance(o, (str, int, float))]
        q['question'] = str(q.get('question') or '')
    return opened, {_norm(q.get('question')) for q in qs if q.get('prose') and q.get('answered')}


def open_asked(st):
    """The lane's open `nightlane ask` questions that still wait on the owner (decide.settled_question)."""
    qs = asked_questions(st)[0]
    if not qs:
        return []
    g = goalfile.parse_goal(st.get('goal')) if st.get('status') == 'finished' else None  # parsed once
    return [q for q in qs if not decide.settled_question(st, q['question'], g)]


def _is_asked_again(text, st):
    """An **Ask:** line that starts with an asked question's id (`q3: …`) is that question again (U1 rule)."""
    first = (str(text).replace(':', ' ').split() or [''])[0]
    return any(isinstance(q, dict) and not q.get('prose') and str(q.get('id')) == first
               for q in st.get('questions') or [])


def suggestions(d, at):
    """The manager's open proposals, oldest first (read-only; `nightlane suggest` writes them)."""
    data = _json(os.path.join(d, 'inbox', 'suggestions.json'), {})
    items = data.get('items') if isinstance(data, dict) else None
    out, days = [], config.suggest_stale_days()
    for x in items if isinstance(items, list) else []:
        if not (isinstance(x, dict) and x.get('id') and x.get('text')) or x.get('status', 'open') not in ('open', 'approving'):
            continue
        since = _epoch(x.get('since'))
        proj = str(x.get('project') or '')
        age = int(at - since) if since else None
        out.append({'id': str(x['id']), 'text': str(x['text'])[:600], 'cmd': str(x['cmd']) if x.get('cmd') else None,
                    'project': proj, 'project_name': os.path.basename(proj.rstrip(os.sep)) if proj else '',
                    'status': x.get('status', 'open'), 'since': since, 'age': age,
                    'stale': bool(age is not None and age > days * 86400 and x.get('status', 'open') == 'open'),
                    'stale_days': days})
    return out


def run_units(s, st, proof=None):
    """One row per unit ticked this run (the morning report's rows): id, title, VERIFIED/CLAIMED, commit, size.

    `proof` = {pf, rows, in_repo} from build_lane, so the lane is not proven a second time (the report's
    full lane_report re-read the commits, the diff and ran `nightlane verify` again on every build)."""
    if not report:
        return []
    try:
        if proof:
            pf, in_repo = proof['pf'], proof['in_repo']
            proven = pf['proven'] + [u for u in pf['unproven'] if u in in_repo]
            units = report.run_unit_rows(st, pf, proof['rows'], proven, in_repo)
        else:
            units = report.lane_report(s, st)['claimed']['units']
    except Exception:
        return []
    return [{'id': u['id'], 'title': u['title'], 'status': u['status'],
             'sha': (u['commit'] or {}).get('sha', '')[:7] or u.get('sha') or '',
             'subject': (u['commit'] or {}).get('subject', ''), 'size': u.get('size'), 'missing': u.get('missing')}
            for u in units]


def tilde(path):
    """~/x for a path under the home folder: shorter to read, still works when pasted into a shell."""
    home, path = os.path.expanduser('~'), str(path or '')
    return '~' + path[len(home):] if home != '/' and (path == home or path.startswith(home + os.sep)) else path


def cmd(s, sub):
    """The command that reaches one lane from any shell (what `nightlane run` prints as `control:`)."""
    return f'NIGHTLANE_LANE={s} nightlane {sub}'


def question_stale_days():
    """Days after which a question card says how old it is and asks "still open?" (`question_stale_days`,
    NIGHTLANE_QUESTION_STALE_DAYS; default 3, 0 = never)."""
    return config.get_float('NIGHTLANE_QUESTION_STALE_DAYS', 3)


def attention_items(lane, at):
    st, s, g = lane['_st'], lane['surface'], lane['goal_name']
    items = []
    stale = question_stale_days()

    def add(kind, since, message, command, key='', then=None):
        since = _epoch(since)
        item = {'key': f'{s}:{kind}:{key}', 'kind': kind, 'severity': SEVERITY[kind], 'lane': s, 'goal': g,
                'since': since, 'age': int(at - since) if since else None, 'message': str(message)[:300],
                'command': command}
        if kind in ('question', 'owner_question') and since and stale > 0 and at - since >= stale * 86400:
            item['stale_days'] = max(1, int((at - since) // 86400))  # settled another way? (a knob under a day: 1)
        if then:  # a second command, shown on its own line under the first
            item['then'] = then
        items.append(item)

    live = lane['live']
    a = st.get('attention') or {}
    if live and a:
        kind = 'limit' if str(a.get('kind', '')).startswith('limit') else 'needs_input'
        add(kind, a.get('ts'), f"{a.get('kind')}: {a.get('message') or ''}".strip(': '),
            'open the tab and answer it' if kind == 'needs_input' else cmd(s, 'resume'), a.get('kind'))
    if lane['status'] == 'blocked':
        b = st.get('blocked') or {}
        add('blocked', b.get('ts'), f"{b.get('error') or 'blocked'}: {b.get('raw') or ''}".strip(': '), cmd(s, 'resume'))
    if lane['status'] == 'quarantined':
        q = st.get('quarantined') or {}
        add('quarantined', q.get('ts'), q.get('reason') or 'too many automatic restarts', cmd(s, 'resume'))
    if lane['status'] == 'stalled':
        add('stalled', lane['last_activity'], f"cycle {lane['cycle']}: the resume prompt did not land",
            cmd(s, 'resume'))
    lt = lane.get('long_turn')
    if lt and lt.get('alert', True):  # nothing is typed into it; the owner looks at the tab or Esc
        add('long_turn', lt['since'], long_turn_words(lt), 'open the tab, or press Esc there to end the turn',
            lt['since'])
    lim = st.get('limit') or {}
    if live and lim and not (a and str(a.get('kind', '')).startswith('limit')):
        add('limit', lim.get('ts') or lane['last_activity'], f"{lim.get('kind') or 'rate'} limit until {lim.get('until')}",
            'waits by itself; ' + cmd(s, 'resume') + ' after the reset', lim.get('until'))
    # questions stay open after the lane finished (DONE because blocked on the owner). each says how to
    # answer it with `nightlane answer` (ask.find takes the `qid`), and carries what the page's answer form needs
    if not lane.get('superseded'):
        for q in lane.get('questions') or []:
            how = '<n|text>' if q['options'] else '"<text>"'
            add('question', q.get('since'), q['question'], f"nightlane answer {q['id']} {how}", q['id'])
            items[-1].update(qid=q['id'], question=q['question'][:2000], options=q['options'],
                             recommended=q.get('recommended'))
    for q in lane['owner_questions']:
        add('owner_question', q.get('since'), f"{q.get('id') or ''}: {q.get('question') or ''}".strip(': '),
            f'nightlane answer {s}:{q.get("id")} "<text>"', q.get('id'))
        items[-1].update(qid=f'{s}:{q.get("id")}', question=str(q.get('question') or '')[:2000], options=[],
                         recommended=None)
    for k, ask in zip(lane.get('ask_keys') or [], lane['asks']):
        add('owner_question', lane['last_activity'], ask, f'nightlane answer {s}:{k} "<text>"', k)
        items[-1].update(qid=f'{s}:{k}', question=str(ask)[:2000], options=[], recommended=None)
    # one line per lane and kind, not one per tick: five mail-test ticks with no commit are one thing to look at
    shas = lane.get('claimed_sha') or {}
    for has_sha in (True, False) if not lane.get('claims_settled') else ():  # a landed lane's claims are history
        uids = [u for u in lane['claimed'] if bool(shas.get(u)) == has_sha]
        if not uids:
            continue
        if len(uids) == 1:
            u = uids[0]
            msg = (f'{u} is ticked, but its commit {shas[u]} is not in git' if has_sha
                   else f'{u} is ticked without a commit (no `done: <sha>`)')
        else:
            names = ', '.join(u.split(' — ')[0] for u in uids)
            msg = (f'{names} are ticked, but git does not have their commits' if has_sha
                   else f'{names} are ticked without a commit (no `done: <sha>`)')
        add('unverified', lane['finished_at'] or lane['last_activity'], msg, f'nightlane verify {tilde(lane["goal"])}',
            ','.join(uids), then=f'nightlane reject {tilde(lane["goal"])} {uids[0]}' if len(uids) == 1 else None)
    return items


def timeline(d, lanes, at):
    names = {l['surface']: l['goal_name'] for l in lanes}
    proj = {l['surface']: l['project']['key'] for l in lanes}
    out = []
    try:
        files = [f for f in os.listdir(d) if f.endswith('.events.jsonl')]
    except OSError:
        return []
    for f in files:
        s = f[:-len('.events.jsonl')]
        if s not in names:
            st = _json(os.path.join(d, s + '.json'), {})
            names[s] = goal_name(st.get('goal')) if isinstance(st, dict) else ''
        for line in _read(os.path.join(d, f)).splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            ts = _epoch(e.get('ts')) if isinstance(e, dict) else None
            if ts is None or at - ts > RECENT or ts > at + 60:
                continue
            out.append({'ts': ts, 'lane': s, 'goal': names[s], 'project': proj.get(s, ''), 'kind': e.get('kind'), 'cycle': e.get('cycle'),
                        'detail': str(e.get('detail') or '')[:500]})
    out.sort(key=lambda e: -e['ts'])
    return out[:TIMELINE_CAP]


def midnight(at):
    return datetime.fromtimestamp(at).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def today_counts(lanes, events, at):
    t0 = midnight(at)
    ev = [e for e in events if e['ts'] >= t0]
    n = lambda k: sum(1 for e in ev if e['kind'] == k)  # noqa: E731
    commits = units = tokens = 0
    for l in lanes:
        commits += sum(1 for r in l['_rows'] if (r.get('ts') or 0) >= t0)
        st = l['_st']
        cyc = [c for c in st.get('cycles') or [] if isinstance(c, dict)]
        before = [c for c in cyc if (_epoch(c.get('ended')) or 0) < t0]
        after = [c for c in cyc if (_epoch(c.get('ended')) or 0) >= t0]
        if after:
            base = before[-1].get('units_done') if before else st.get('start_units')
            top = max((c.get('units_done') or 0) for c in after)
            units += max(0, top - (base or 0))
        for c in after:
            for side in ('main', 'side'):
                u = (c.get('tokens') or {}).get(side) or {}
                tokens += sum(v for k, v in u.items() if k in ('input', 'output', 'cache_create')
                              and isinstance(v, (int, float)))
    return {'since': t0, 'cycles': n('cycle_end'), 'finished': n('finish'), 'stalls': n('stall'),
            'resumes': n('resume'), 'attention': n('attention'), 'commits': commits, 'units': units, 'tokens': tokens}


def goal_key(l):
    """One goal file, wherever a run of it worked: a run in the project's checkout and one in a lane worktree read
    the same `.claude/plans/…/X.md`, so they are one lane on the board (the newest run shows), not two."""
    goal, repo, proj = l.get('goal') or '', l.get('repo') or '', (l.get('project') or {}).get('key') or ''
    if proj and repo and os.path.realpath(goal).startswith(os.path.realpath(repo) + os.sep):
        return (proj, os.path.relpath(os.path.realpath(goal), os.path.realpath(repo)))
    return ('', goal)


def build(state_dir=None, at=None):
    d, at = state_dir or state_dir_default(), at or time.time()
    queue = _json(os.path.join(d, 'supervisor', 'queue.json'), {})
    queue = queue if isinstance(queue, dict) else {}
    lanes, hidden, shown = [], 0, []
    vpath = os.path.join(d, VERIFY_CACHE)
    vcache = _json(vpath, {})
    cache = {'verify': vcache if isinstance(vcache, dict) else {}}
    for s, st, last in lane_files(d):
        live = st.get('status') in LIVE + ('blocked', 'quarantined')
        # an open `nightlane ask` question keeps a finished lane on the page whatever its age: hiding the lane
        # would hide the question from Needs you, and nobody would answer it (one settled another way does not)
        if not live and not open_asked(st) and at - (_epoch(st.get('finished_at')) or last) > RECENT:
            hidden += 1
            continue
        shown.append((s, st, last))
    folded = report.fold_runs(shown) if report else [f + ([],) for f in shown]  # one row per lane
    for s, st, last, previous in folded:
        try:
            lanes.append(dict(build_lane(d, s, st, last, at, queue, cache), previous_runs=previous))
        except Exception:
            continue  # one broken lane must not hide the others
    if cache.pop('verify_dirty', None):
        live_keys = cache['verify']
        try:
            os.makedirs(os.path.dirname(vpath), exist_ok=True)
            _atomic(vpath, json.dumps(dict(list(live_keys.items())[-200:])))
        except OSError:
            pass
    lanes.sort(key=lambda l: (not (l['live'] or l['status'] in ('blocked', 'quarantined')), -l['last_activity']))
    newest = {}
    for l in lanes:  # a later run of the same goal file answers the questions of the earlier one
        t0 = _epoch(l['started']) or l['last_activity']
        if l['goal'] and t0 > newest.get(goal_key(l), (0, None))[0]:
            newest[goal_key(l)] = (t0, l['surface'])
    for l in lanes:
        l['superseded'] = bool(l['goal']) and newest.get(goal_key(l), (0, l['surface']))[1] != l['surface']
        l['phase'] = phase_of(l)
    if report:  # two lanes on one goal file name show their branch
        for l, t in zip(lanes, report.tell_apart([(l['goal_name'], l['_st'].get('branch'), l['surface']) for l in lanes])):
            l['goal_name'] = t
    attention = [dict(i, project=l['project']['key']) for l in lanes if l['phase'] != 'done'
                 for i in attention_items(l, at)]
    attention.sort(key=lambda i: (i['severity'], i['since'] if i['since'] is not None else at))
    events = timeline(d, lanes, at)
    today = today_counts(lanes, events, at)
    for l in lanes:
        l.pop('_rows', None)
        l.pop('_st', None)
    return {'schema': SCHEMA, 'generated_at': datetime.fromtimestamp(at).isoformat(timespec='seconds'),
            'generated_ts': at, 'lang': config.lang(), 'state_dir': d, 'supervisor': supervisor_health(d, at), 'limits': rate_limits(d, at),
            'attention': attention, 'lanes': lanes, 'hidden_lanes': hidden, 'timeline': events, 'today': today,
            'projects': projects(lanes), 'can_close': closable_tabs(d), 'suggestions': suggestions(d, at)}


def closable_tabs(d):
    """The "can close" rows of `tabs.classify` (one `cmux tree` read, no ps), or [] (off, no cmux, any error)."""
    if str(config.get('NIGHTLANE_DASH_TABS', 'on')).lower() in ('off', '0', 'no', 'false'):
        return []
    try:
        from nightlane import tabs
        from nightlane.backends.cmux import CmuxBackend
        b = CmuxBackend()
        b.timeout = 5  # a page render never waits long on cmux
        tree = tabs._tree(b)
        if tree is None:
            return []
        q = _json(os.path.join(d, 'supervisor', 'queue.json'), {})
        rows = tabs.classify(tree, tabs.lane_states(d), q if isinstance(q, dict) else {}, claude_ttys=set())
    except Exception:
        return []
    return [{k: r.get(k) for k in ('surface', 'workspace', 'title', 'why')} for r in rows if r['action'] == tabs.CAN_CLOSE]


def projects(lanes):
    """One entry per project (the repo a lane's work lands in), most recently active first."""
    out = {}
    for l in lanes:
        p = l['project']
        e = out.setdefault(p['key'], dict(p, now=0, review=0, done=0, last=0))
        e[l['phase']] += 1
        e['last'] = max(e['last'], l['last_activity'] or 0)
    return sorted(out.values(), key=lambda e: (-(e['now'] + e['review'] > 0), -e['last']))


def _atomic(path, text):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix='.' + os.path.basename(path), suffix='.tmp')
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def to_js(model):
    # `</` would end the <script> element early when a lane detail contains `</script>`
    return 'window.__AP=' + json.dumps(model, ensure_ascii=False).replace('</', '<\\/') + ';\n'


def write(out_dir, state_dir=None, at=None, model=None):
    """status.json + status.js into out_dir (atomic). Returns the model."""
    model = model or build(state_dir, at)
    os.makedirs(out_dir, exist_ok=True)
    _atomic(os.path.join(out_dir, 'status.json'), json.dumps(model, ensure_ascii=False, indent=1))
    js = to_js(model)
    try:  # the page's ready-made fragments ride along (window.__APV); a render error never loses the model
        from nightlane import dashboard_page
        js += dashboard_page.to_js(dashboard_page.views(model))
    except Exception as e:  # pragma: no cover
        print(f'dashboard views: {e!r}', file=sys.stderr)
    _atomic(os.path.join(out_dir, 'status.js'), js)
    return model


def main(argv):
    import argparse
    p = argparse.ArgumentParser(prog='dashboard_data.py', allow_abbrev=False)
    p.add_argument('--state-dir', default=None)
    p.add_argument('--out', default=None)
    a = p.parse_args(argv)
    if a.out:
        write(os.path.expanduser(a.out), a.state_dir)
        print(os.path.join(os.path.expanduser(a.out), 'status.json'))
    else:
        print(json.dumps(build(a.state_dir), ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
