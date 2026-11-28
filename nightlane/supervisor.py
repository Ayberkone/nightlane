#!/usr/bin/env python3
"""Nightlane supervisor — a ZERO-TOKEN watchdog for the nightlane lane tabs (owner 26 Nov 2026: "you have to be in
full control… even if I won't come back for 6 hours… without fucking the token usage").

A plain background process (no model call). Every minute it reads the nightlane state files and:
  * stalled lane, or a running lane silent > 50 min, whose tab is IDLE → `nightlane.py resume` (≤5 per cycle, backoff).
    A tab that is still working is never touched (a false stall heals when its cycle ends).
  * finished lane that has a chain → budget ran out with units open: restart the same goal (≤2 times);
    every unit closed: start the NEXT goal of the chain in the same tab.
  * anything that needs judgement (DONE with open units, resumes used up, chain finished, tab unreadable) →
    one Telegram line + ONE prompt typed into the manager tab. That prompt is the only model turn it ever causes.

Robustness (U7): > 4 resumes/restarts of one lane inside 2 h → lane `quarantined` (one alert, nothing automatic until
`nightlane.py resume`); retry gaps grow exponentially with full jitter; every tick writes supervisor/heartbeat.json
{ts, pid, lanes, version} (the dashboard's dead-man switch).

CLI:  nightlane_supervisor.py queue <surface> <goal.md> [--hours 12] [--max-cycles 30]   (append to a tab's chain)
      nightlane_supervisor.py manager <surface> [handoff.md] | status | tick | run | ensure
      nightlane_supervisor.py install-launchd [--dir ~/Library/LaunchAgents]   (writes the plist, does NOT load it)
      nightlane_supervisor.py install-systemd [--dir ~/.config/systemd/user]   (writes the user unit, does NOT enable it)
`ensure` starts the daemon if a lane is live and none runs (wired as a UserPromptSubmit hook → every lane prompt
re-checks it). Files: <nightlane state dir>/supervisor/{queue.json,mem.json,pid,log}.
"""
import contextlib
import datetime as dt
import fcntl
import glob
import hashlib
import json
import os
import plistlib
import random
import re
import subprocess
import sys
import time

if not __package__:  # v3 U4: run or loaded as a plain file → make the `nightlane` package importable
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from nightlane import core as ap  # noqa: E402  (STATE_DIR, notify)
from nightlane import goalfile  # noqa: E402  (U9 goal conventions)
from nightlane.i18n import t  # noqa: E402  (v3 U5b)
from nightlane import backends  # noqa: E402  (v3 U6 terminal backends)

SUP_DIR = os.path.join(ap.STATE_DIR, 'supervisor')
QUEUE, MEM, PID, LOG, HEARTBEAT = (os.path.join(SUP_DIR, n) for n in ('queue.json', 'mem.json', 'pid', 'log', 'heartbeat.json'))
KICK = os.path.join(SUP_DIR, 'kick.json')  # v3 U31: `supervisor kick` (the herdr plugin's event hook) → tick now
NIGHTLANE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'core.py')


def _num(name, default):
    return ap.config.get_float(name, default) if ap.config else float(os.environ.get(name) or default)


SILENT = _num('NIGHTLANE_SUP_SILENT', 3000)        # running lane with no sign of life this long → look at the tab
STALL_GRACE = _num('NIGHTLANE_SUP_STALL_GRACE', 120)
BACKOFF = _num('NIGHTLANE_SUP_BACKOFF', 180)       # base of the exponential backoff (full jitter, see backoff_delay)
BACKOFF_CAP = _num('NIGHTLANE_SUP_BACKOFF_CAP', 3600)
QUAR_WINDOW = _num('NIGHTLANE_SUP_QUAR_WINDOW', 7200)  # restart intensity: more than QUAR_MAX automatic actions
QUAR_MAX = int(_num('NIGHTLANE_SUP_QUAR_MAX', 4))      # (resumes + restarts) on one lane in this window → quarantined
VERSION = 'v2-u12'
LAUNCHD_LABEL = 'dev.nightlane.supervisor'
SETTLE = _num('NIGHTLANE_SUP_SETTLE', 240)         # after `finished`: let the summary reply land first
START_WAIT = _num('NIGHTLANE_SUP_START_WAIT', 300)
SNAP_WAIT = _num('NIGHTLANE_SUP_SNAP_WAIT', 8)
CLEAR_WAIT = _num('NIGHTLANE_SUP_CLEAR_WAIT', 6)
INTERVAL = _num('NIGHTLANE_SUP_INTERVAL', 60)
RECENT = _num('NIGHTLANE_SUP_RECENT', 6 * 3600)
MGR_IDLE = _num('NIGHTLANE_SUP_MGR_IDLE', 900)    # manager tab unchanged this long + its last verdict "Safe to /clear" → clear it    # an unchained finish older than this is history, not news
JITTER_LO = _num('NIGHTLANE_SUP_JITTER_LO', 60)    # after a usage-limit reset: wait a random 60–180 s more
JITTER_HI = _num('NIGHTLANE_SUP_JITTER_HI', 180)
KICK_GAP = _num('NIGHTLANE_SUP_KICK_GAP', 5)       # v3 U31: an early (kicked / herdr event) tick waits this long after the last
SLEEP_GAP = 3                                       # ticks further apart than 3 × INTERVAL = the Mac slept
MAX_RESUMES, MAX_RESTARTS, MAX_START_TRIES = 5, 2, 3
MAX_LIMIT_REWAITS = 3                               # a limit hit again in the same cycle, after the first wait
VERDICT_RE = re.compile(r'(NOT safe|Safe) to /clear')
BUSY_RE = backends.BUSY_RE


def slog(msg):
    os.makedirs(SUP_DIR, exist_ok=True)
    with open(LOG, 'a') as f:
        f.write(f'[{dt.datetime.now():%F %T}] {msg}\n')


def jload(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def jsave(path, obj):
    os.makedirs(SUP_DIR, exist_ok=True)
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w') as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


@contextlib.contextmanager
def queue_locked():
    """Re-read → change → temp+rename under one lock: the CLI and the daemon both write queue.json."""
    os.makedirs(SUP_DIR, exist_ok=True)
    with open(QUEUE + '.lock', 'w') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        q = jload(QUEUE, {})
        q.setdefault('chains', {})
        yield q
        jsave(QUEUE, q)


def pop_next(s):
    with queue_locked() as q:
        chain = q['chains'].get(s) or []
        return chain.pop(0) if chain else None


def bk(s=None):
    """The terminal backend for tab `s` (v3 U6: every tab call goes through nightlane.backends). v3 U7: a lane
    records the backend it started on (tmux + its socket, or cmux), so each lane is reached through its own one;
    a tab without a lane file (the manager, a v2 lane) gets normal selection (NIGHTLANE_BACKEND / detect / cmux)."""
    st = None
    if s:
        try:
            st = ap.load(s)
        except Exception:
            st = None
        if not st:  # v3 U9b: a tab `nightlane run` opened (or the manager) has its backend in queue.json
            tab = ((jload(QUEUE, {}) or {}).get('tabs') or {}).get(s)
            if isinstance(tab, dict) and tab.get('backend'):
                st = {'backend': tab['backend'], 'backend_socket': tab.get('socket')}
    b = backends.for_lane(st)
    if b.name == 'cmux':
        b.snap_wait = SNAP_WAIT
    return b


def readiness(s, ws=None):
    """'idle' | 'busy' | 'input' (a dialog waits for the owner) | None (the tab cannot be read)."""
    return bk(s).readiness(s, ws)


def idle(s, ws=None):
    """True = the tab sits at a prompt; False = working or waiting on a dialog; None = the tab cannot be read."""
    r = readiness(s, ws)
    return None if r is None else r == 'idle'


def tab_exists(s):
    """True / False (the backend lists its tabs); None when that cannot be read."""
    return bk(s).tab_exists(s)


def lanes():
    for f in glob.glob(os.path.join(ap.STATE_DIR, '*.json')):
        st = jload(f, None)
        if isinstance(st, dict) and 'status' in st and 'goal' in st and 'deadline' in st:
            yield os.path.basename(f)[:-5], st


def ts(iso):
    return dt.datetime.fromisoformat(iso).timestamp()


def last_activity(s, st, woke=0):
    """Latest sign of life; `woke` (the tick after a Mac sleep) counts as one, so quiet timers restart then."""
    seen = [st.get('cycle_started') or 0, st.get('heartbeat') or 0, woke or 0]
    for p in (ap.state_path(s), os.path.join(ap.STATE_DIR, f'{s}.log')):
        with contextlib.suppress(OSError):
            seen.append(os.path.getmtime(p))
    return max(seen)


def goal_facts(goal):
    """The parsed goal (hooks/goalfile.py); an unreadable goal counts as fully closed."""
    g = goalfile.parse_goal(goal) if goal else None
    return g or {'open': 0, 'actionable': 0, 'blocked': 0, 'owner_questions': [], 'unverified': []}


def owner_questions(g):
    return '; '.join(f"{q['id'] or '?'}: {q['question']}" for q in g['owner_questions'])[:400]


def open_units(goal):
    """Open units that can still be worked on — BLOCKED(owner|dep) ones (and their dependants) are excluded."""
    return goal_facts(goal)['actionable']


def alert(m, key, msg, en, tg=True, wake=True):
    """Telegram once per key (`msg`, in the configured language); the manager tab gets ONE prompt (`en`, kept in
    mem until it could be typed)."""
    sent = m.setdefault('alerts', [])
    if key in sent:
        return
    sent.append(key)
    del sent[:-20]
    slog(f'ALERT {key}: {en}')
    if tg:
        ap.notify(t('sup.prefix', text=msg))
    if wake:
        m['wake'] = en


def deliver_wake(s, m, q):
    mgr = q.get('manager_surface')
    if not mgr or mgr == s:
        m.pop('wake', None)
        return
    if not idle(mgr):
        return
    if safe_to_clear(mgr):
        clear_tab(mgr)
    if bk(mgr).paste(mgr, (
            f"SUPERVISOR EVENT — {m['wake']} Read {q.get('handoff') or 'the manager handoff file'}, act on it "
            f"(start what the plan allows without an owner decision), reply in a few plain lines.")):
        slog(f"manager woken: {m['wake']}")
        m.pop('wake')


def safe_to_clear(s):
    """The manager's own last verdict line says so (owner 27 Nov: "you gotta run clear time to time")."""
    a = bk(s).read_screen(s)
    found = VERDICT_RE.findall('\n'.join(a.splitlines()[-40:])) if a is not None else []
    return bool(found) and found[-1] == 'Safe'


def clear_tab(s):
    ok = bk(s).send_text(s, '/clear', submit=True)  # refused while a draft sits in the prompt
    slog(f"manager tab /clear ({'done' if ok else 'refused: draft in prompt'})")
    time.sleep(CLEAR_WAIT)
    return ok


def tidy_manager(q, mem, at):
    """Clear the manager tab once it has sat unchanged MGR_IDLE s after a reply that ended "Safe to /clear"."""
    mgr = q.get('manager_surface')
    if not mgr:
        return
    a = bk(mgr).read_screen(mgr)
    if a is None:
        return
    t = mem.setdefault('~mgr', {})
    h = hashlib.sha1(a.encode()).hexdigest()
    if t.get('h') != h:
        t.update(h=h, since=at)
        return
    if at - t['since'] >= MGR_IDLE and idle(mgr) and safe_to_clear(mgr) and clear_tab(mgr):
        t.clear()


def begin(s, m, at, entry):
    """Start a goal in tab s: /clear, then the same first prompt the launchers use. Confirmed on a later tick."""
    until = (dt.datetime.fromtimestamp(at) + dt.timedelta(hours=entry.get('hours', 12))).strftime('%H:%M')
    prompt = (f"Run: python3 {NIGHTLANE} start {entry['goal']} --until {until} --max-cycles {entry.get('max_cycles', 30)} . "
              f"Then read that goal file and do cycle 1: ONE unit (the first unticked one), following its HARD RULES, "
              f"write the progress file, and end the reply with NIGHTLANE: CONTINUE or NIGHTLANE: DONE.")
    bk(s).send_text(s, '/clear', submit=True)
    time.sleep(CLEAR_WAIT)
    ok = bk(s).paste(s, prompt)
    prev = m.get('pending') or {}
    m['pending'] = {**entry, 'ts': at, 'tries': prev.get('tries', 0) + 1}
    slog(f"START {os.path.basename(entry['goal'])} in {s} (try {m['pending']['tries']}, typed={'yes' if ok else 'REFUSED'})")


def conclude(s, st, m, at, reason):
    name = os.path.basename(st['goal'])
    m['handled'] = st.get('finished_at') or st['deadline']
    g = goal_facts(st['goal'])
    left = g['actionable']
    if reason == 'stopped by command':
        return
    if left and not reason.startswith('model reported DONE'):
        done = m.setdefault('restarts', {})
        if done.get(st['goal'], 0) < MAX_RESTARTS:
            if quarantine_gate(s, st, m, at, name, 'a budget restart'):
                return
            done[st['goal']] = done.get(st['goal'], 0) + 1
            begin(s, m, at, {'goal': st['goal'], 'hours': 10, 'max_cycles': st.get('max_cycles', 25)})
            return
        alert(m, f'budget:{name}', t('sup.budget', name=name, n=MAX_RESTARTS, left=left),
              f'{name} used its budget {MAX_RESTARTS + 1} times and still has {left} open units ({reason}); not restarted.')
        return
    if not left and g['blocked']:
        qs = owner_questions(g) or 'dependency'
        alert(m, f'owner:{name}:{m["handled"]}', t('sup.owner', name=name, n=g['blocked'], qs=qs),
              f'{name} stopped with {g["blocked"]} BLOCKED units waiting on the owner — {qs}; its chain is on hold.')
        return
    if left:
        alert(m, f'blocked:{name}:{m["handled"]}', t('sup.blocked', name=name, left=left),
              f'{name} reported DONE with {left} open units — blocked or needs a decision; its chain is on hold.')
        return
    nxt = pop_next(s)
    if nxt:
        begin(s, m, at, nxt)
        return
    alert(m, f'chain-end:{name}:{m["handled"]}', t('sup.chain_end', name=name),
          f'{name} finished with every unit closed and its chain is empty.')


def handle(s, st, m, q, at, hold=None, woke=0):
    act(s, st, m, q, at, hold, woke)
    if m.get('wake'):
        deliver_wake(s, m, q)


def run_resume(s, name, why):
    r = subprocess.run([sys.executable, NIGHTLANE, 'resume'], env=dict(os.environ, CMUX_SURFACE_ID=s),
                       capture_output=True, text=True)
    slog(f'RESUME {name} {why} → {r.stdout.strip() or r.stderr.strip()}')


def gone_or_unreadable(s, st, m, name, key):
    """Before typing: a closed tab (cmux tree) or an unreadable one → alert once, True."""
    if tab_exists(s) is False:
        alert(m, f'closed:{name}:{key}', t('sup.closed', name=name),
              f'tab {s} of {name} is closed (not in `cmux tree`) while the lane is {st["status"]}.')
        return True
    return False


def limit_step(s, st, m, at, name, lim, ws):
    """A usage-limit episode (state.limit from hook-stopfail): no resumes before `until` + jitter, then ONE resume.
    Outside MAX_RESUMES; the same cycle hitting a limit again is a re-wait (≤ MAX_LIMIT_REWAITS, then alert)."""
    try:
        until = ts(lim['until'])
    except (KeyError, TypeError, ValueError):
        until = at  # unreadable reset: treat as passed — the idle check below still guards the tab
    ep = m.get('limit') or {}
    if ep.get('cycle') != st['cycle']:
        ep = {'cycle': st['cycle'], 'waits': 0}
    if ep.get('until') != lim.get('until'):
        ep.update(until=lim.get('until'), jitter=random.uniform(JITTER_LO, max(JITTER_LO, JITTER_HI)), waits=ep['waits'] + 1)
        slog(f"LIMIT {name} cycle {st['cycle']}: {lim.get('kind') or '?'} limit, no resume before "
             f"{dt.datetime.fromtimestamp(until):%F %T} + {int(ep['jitter'])} s (wait {ep['waits']})")
    m['limit'] = ep
    if ep['waits'] > 1 + MAX_LIMIT_REWAITS:
        alert(m, f"limit:{name}:{st['cycle']}", t('sup.limit_rewaits', name=name, n=MAX_LIMIT_REWAITS),
              f"{name} cycle {st['cycle']} hit the usage limit {ep['waits']} times; no more automatic resumes.")
        return
    if at < until + ep['jitter'] or ep.get('resumed') == lim.get('until'):
        return
    if gone_or_unreadable(s, st, m, name, f"limit{st['cycle']}"):
        return
    r = readiness(s, ws)
    if r is None:
        alert(m, f"unreadable:{name}:{st['cycle']}", t('sup.unreadable', name=name),
              f'tab {s} of {name} cannot be read (closed?) after its usage limit reset.')
        return
    if r != 'idle':
        return  # Claude's own auto-continue already moved it, or a dialog waits — never type over it
    if quarantine_gate(s, st, m, at, name, f"resume after the usage limit (cycle {st['cycle']})"):
        return
    ep['resumed'] = lim.get('until')
    run_resume(s, name, f"after the usage limit (cycle {st['cycle']}, wait {ep['waits']})")


def backoff_delay(n):
    """Wait before the next resume after n tries in this cycle: full jitter over BACKOFF·2^(n-1), capped; never less
    than min(BACKOFF, 60) s so two resumes cannot land back to back."""
    ceiling = min(BACKOFF_CAP, BACKOFF * 2 ** max(n - 1, 0))
    return max(min(BACKOFF, 60), random.uniform(0, ceiling))


def recent_acts(m, at):
    acts = [a for a in (m.get('acts') or []) if isinstance(a, (int, float)) and at - a < QUAR_WINDOW]
    m['acts'] = acts
    return acts


def quarantine_gate(s, st, m, at, name, what):
    """Before an automatic resume/restart: already > QUAR_MAX of them in QUAR_WINDOW → quarantine instead (True).
    Otherwise count this one (False)."""
    acts = recent_acts(m, at)
    if len(acts) > QUAR_MAX:
        quarantine(s, st, m, at, name, f'{len(acts)} resumes/restarts in {int(QUAR_WINDOW // 60)} min, then {what}')
        return True
    acts.append(at)
    return False


def quarantine(s, st, m, at, name, reason):
    """Lane state → `quarantined` (hooks and supervisor leave it alone) until `nightlane.py resume` lifts it."""
    cur = ap.load(s) or st
    if cur.get('status') not in ('running', 'stalled', 'finished'):
        return
    cur['quarantined'] = {'ts': int(at), 'reason': reason, 'from': cur['status']}
    cur['status'] = 'quarantined'
    cur['spawn'] = None
    ap.release_awake(cur)
    ap.save(cur, s)
    ap.log(f'QUARANTINED by the supervisor: {reason}', s)
    ap.event('quarantine', cur, s, reason)
    m['quarantined'] = int(at)
    slog(f'QUARANTINE {name} in {s}: {reason}')
    alert(m, f'quarantine:{name}:{int(at)}', t('sup.quarantine', name=name, reason=reason),
          f'{name} in tab {s} is quarantined ({reason}); nothing automatic until `nightlane.py resume`.')


def act(s, st, m, q, at, hold=None, woke=0):
    status, name = st['status'], os.path.basename(st['goal'])
    ws = st.get('workspace')
    if m.get('quarantined') and status != 'quarantined':
        slog(f'quarantine of {name} lifted (lane is {status}) — restart counter reset')
        m.pop('quarantined')
        m.pop('acts', None)
    if status == 'quarantined':
        return
    pend = m.get('pending')
    if pend:
        if status == 'running' and st['goal'] == pend['goal']:
            slog(f'confirmed running: {name} in {s}')
            m.pop('pending')
        elif at - pend['ts'] >= START_WAIT:
            if pend['tries'] >= MAX_START_TRIES:
                m.pop('pending')
                alert(m, f'start:{pend["goal"]}', t('sup.start_failed', name=os.path.basename(pend['goal']), n=MAX_START_TRIES),
                      f'could not start {pend["goal"]} in tab {s} after {MAX_START_TRIES} tries.')
            elif idle(s, ws):
                begin(s, m, at, {k: v for k, v in pend.items() if k not in ('ts', 'tries')})
        return
    chained = s in q.get('chains', {})
    if status in ('running', 'stalled'):
        quiet = at - last_activity(s, st, woke)
        if at >= ts(st['deadline']):
            if chained and m.get('handled') != st['deadline'] and quiet > 600 and idle(s, ws):
                conclude(s, st, m, at, 'deadline passed while not running')
            return
        att = st.get('attention')
        if isinstance(att, dict) and att:
            # hook-notify already sent the Telegram for this episode; the supervisor only records it and keeps out
            alert(m, f"attention:{name}:{att.get('ts')}", t('sup.attention', name=name, kind=att.get('kind')),
                  f"{name} waits for the owner in tab {s} ({att.get('kind')}: {att.get('message') or '-'}); not typed into.",
                  tg=False, wake=False)
            return
        if st.get('backend') == 'herdr' and readiness(s, ws) == 'input':
            # v3 U31: herdr's own agent state is cheap (no screen scrape) and exact, so a blocked herdr lane is
            # reported at once, not after SILENT; the key matches the polled one below, so it is one alert per cycle
            alert(m, f"input:{name}:{st.get('cycle')}", t('sup.input', name=name),
                  f'pane {s} of {name} is blocked on a dialog (herdr agent state); not typed into.', wake=False)
            return
        if hold:
            return  # slept this tick, or the global limit breaker is on
        lim = st.get('limit')
        if isinstance(lim, dict) and lim:
            limit_step(s, st, m, at, name, lim, ws)
            return
        if quiet < (SILENT if status == 'running' else STALL_GRACE):
            return
        key = str(st['cycle'])
        n = (m.get('resumes') or {}).get(key, 0)
        nxt = m.get('next_resume')
        if at < (nxt if isinstance(nxt, (int, float)) else m.get('last_resume', 0) + BACKOFF * max(n, 1)):
            return
        if gone_or_unreadable(s, st, m, name, key):
            return
        r = readiness(s, ws)
        if r == 'input':
            alert(m, f'input:{name}:{key}', t('sup.input', name=name),
                  f'tab {s} of {name} shows a dialog waiting for input (cmux workspace signals); not typed into.', wake=False)
            return
        state = None if r is None else r == 'idle'
        if state is None:
            alert(m, f'unreadable:{name}:{key}', t('sup.unreadable', name=name),
                  f'tab {s} of {name} cannot be read (closed?) while the lane is {status}.')
            return
        if not state:
            return  # the session is working (long cycle / false stall) — never /clear over it
        if n >= MAX_RESUMES:
            alert(m, f'resume:{name}:{key}', t('sup.resume_failed', name=name, cycle=key, n=MAX_RESUMES),
                  f'{name} cycle {key} did not resume after {MAX_RESUMES} tries (draft or dialog in tab {s}?).')
            return
        if quarantine_gate(s, st, m, at, name, f'resume of cycle {key}'):
            return
        m['resumes'], m['last_resume'] = {key: n + 1}, at
        m['next_resume'] = at + backoff_delay(n + 1)
        run_resume(s, name, f'cycle {key} (was {status}, quiet {int(quiet)} s, try {n + 1})')
        return
    if status == 'finished' and chained and st.get('finished_at') and m.get('handled') != st['finished_at']:
        age = at - ts(st['finished_at'])
        if age < SETTLE:
            return
        if not idle(s, ws):
            if age > 1800:
                alert(m, f'busy-after-finish:{name}:{st["finished_at"]}', t('sup.busy_after_finish', name=name),
                      f'{name} finished but tab {s} is still not idle after 30 min; its chain has not moved.')
            return
        conclude(s, st, m, at, st.get('finished_reason') or '')
        return
    if (status == 'finished' and not chained and s != q.get('manager_surface') and st.get('finished_at')
            and st.get('finished_reason') != 'stopped by command'  # the manager's own stop is not news
            and m.get('handled') != st['finished_at'] and SETTLE <= at - ts(st['finished_at']) < RECENT):
        # a lane with no chain behind it still has a manager: tell it, once (27 Nov "u act dead")
        m['handled'] = st['finished_at']
        qs = owner_questions(goal_facts(st.get('goal')))
        alert(m, f'end:{name}:{st["finished_at"]}', t('sup.end', name=name) + (t('sup.end_qs', qs=qs) if qs else ''),
              f'{name} finished ({st.get("finished_reason") or "?"}) in tab {s} and nothing is queued behind it.'
              + (f' Owner questions: {qs}' if qs else ''))


def limited_until(st, at):
    lim = st.get('limit') if st.get('status') in ('running', 'stalled') else None
    try:
        u = ts(lim['until']) if isinstance(lim, dict) else 0
    except (KeyError, TypeError, ValueError):
        return 0
    return u if u > at else 0


def tick(at=None):
    at = at or time.time()
    q, mem = jload(QUEUE, {}), jload(MEM, {})
    all_lanes = list(lanes())
    hold = None
    # sleep: ticks far apart = the Mac slept → shift the quiet timers to now, no resumes this tick
    clock = mem.get('~tick') if isinstance(mem.get('~tick'), dict) else {}
    gap = at - clock['at'] if isinstance(clock.get('at'), (int, float)) else 0
    woke = clock.get('woke', 0)
    if gap > SLEEP_GAP * INTERVAL:
        slog(f'slept {int(gap)} s — quiet timers shifted, no resumes this tick')
        woke, hold = at, 'slept'
        for m in mem.values():
            if isinstance(m, dict):
                if m.get('last_resume'):
                    m['last_resume'] += gap
                if isinstance(m.get('next_resume'), (int, float)):
                    m['next_resume'] += gap
                if isinstance(m.get('pending'), dict):
                    m['pending']['ts'] = m['pending'].get('ts', at) + gap
    mem['~tick'] = {'at': at, 'woke': woke}
    # global breaker: 2+ lanes in a usage limit at once = the account is limited → no resumes until the earliest reset
    limited = [u for u in (limited_until(st, at) for _, st in all_lanes) if u]
    if len(limited) >= 2:
        u = min(limited)
        if (mem.get('~breaker') or {}).get('until') != u:
            slog(f'BREAKER: {len(limited)} lanes in a usage limit — every resume waits until {dt.datetime.fromtimestamp(u):%F %T}')
        mem['~breaker'] = {'until': u}
    brk = mem.get('~breaker') or {}
    if at < brk.get('until', 0):
        hold = hold or 'breaker'
    elif brk:
        slog('BREAKER off')
        mem.pop('~breaker')
    for s, st in all_lanes:
        if st.get('backend') == 'headless':
            # v3 U8: its runner process owns it (limits, retries); it still counts for the breaker above.
            # v3 U20: but a runner that died (reboot, OOM, killed shell) is restarted by the watchdog.
            try:
                watchdog(s, st, mem.setdefault(s, {}), at, hold)
            except Exception as e:
                slog(f'ERROR watchdog {s}: {e!r}')
            continue
        try:
            handle(s, st, mem.setdefault(s, {}), q, at, hold, woke)
        except Exception as e:  # one broken lane file must not stop the others
            slog(f'ERROR {s}: {e!r}')
        refresh_sidebar(s, mem.setdefault(s, {}))
    try:
        tidy_manager(q, mem, at)
    except Exception as e:
        slog(f'ERROR manager tidy: {e!r}')
    try:
        morning_report(q, mem, at)
    except Exception as e:
        slog(f'ERROR morning report: {e!r}')
    jsave(MEM, {s: m for s, m in mem.items() if m})
    write_heartbeat(at, all_lanes)


WATCHDOG_GRACE = _num('NIGHTLANE_SUP_WATCHDOG_GRACE', 120)  # a dead runner this quiet → restart it


def watchdog(s, st, m, at, hold=None):
    """v3 U20: a live headless lane whose runner process is gone gets `nightlane headless <goal>` again (the runner
    continues at the same cycle and deadline). Not when: the owner pressed ctrl-c (`interrupted`), the deadline is
    past, the heartbeat is fresh (a runner that is just starting, or a live one: see headless.runner_state), the machine just woke / the breaker holds, or
    NIGHTLANE_SUP_WATCHDOG=0. Restarts count toward the quarantine gate, so a runner that keeps dying stops being
    restarted after QUAR_MAX of them in QUAR_WINDOW. Returns the action taken, for tests and the log."""
    from nightlane import headless
    if str(ap._cfg('NIGHTLANE_SUP_WATCHDOG', '1')).lower() in ('0', 'false', 'no', 'off'):
        return None
    if st.get('status') not in ap.LIVE or st.get('interrupted'):
        return None
    # U27: a live pid only counts with a fresh heartbeat (the runner beats during limit waits and pauses too);
    # a stale one on a pid that isn't an nightlane runner is pid reuse after a reboot → the runner is dead.
    state = headless.runner_state(st, s, at, stale=2 * WATCHDOG_GRACE)
    if state == 'alive':
        m.pop('hung', None)
        return None
    if state == 'hung':
        if m.get('hung') != st.get('runner_pid'):
            m['hung'] = st.get('runner_pid')
            slog(f"WATCHDOG {s}: runner pid {st.get('runner_pid')} is alive but silent past {int(2 * WATCHDOG_GRACE)} s"
                 f" — not restarting it (that could run two agents on one lane)")
        return 'hung'
    m.pop('hung', None)
    try:
        if at >= ts(st['deadline']):
            return None
    except (KeyError, TypeError, ValueError):
        return None
    hb = headless.last_beat(st, s)
    if at - hb < WATCHDOG_GRACE or hold:
        return 'wait'
    if isinstance(m.get('next_restart'), (int, float)) and at < m['next_restart']:
        return 'backoff'
    name = os.path.basename(st['goal'])
    if quarantine_gate(s, st, m, at, name, f"restart of the dead runner (pid {st.get('runner_pid')})"):
        return 'quarantined'
    argv = headless.respawn_argv(st)
    m['next_restart'] = at + backoff_delay(len(m.get('acts') or []))
    if os.environ.get('NIGHTLANE_DRY_SPAWN'):
        slog(f"DRY watchdog restart {s}: {' '.join(argv)}")
        return 'restart'
    p, logp = headless.spawn(argv, st.get('cwd'), s)
    slog(f"WATCHDOG restarted {name} ({s}): runner pid {st.get('runner_pid')} was gone, new pid {p.pid}; log {logp}")
    ap.log(f"WATCHDOG: runner pid {st.get('runner_pid')} was gone — restarted (pid {p.pid})", s)
    ap.event('restart', st, s, f"watchdog: dead runner pid {st.get('runner_pid')} → pid {p.pid}")
    alert(m, f'runner:{name}:{int(at)}', t('sup.runner_restarted', name=name, cycle=st.get('cycle')),
          f'{name}: its headless runner died; restarted at cycle {st.get("cycle")}.', wake=False)
    return 'restart'


def morning_report(q, mem, at):
    """U12: once every lane of the night has finished and nothing is pending (no live/held lane, no queued chain,
    no pending start or wake), send ONE Turkish Telegram report. Keyed on the set of finished_at values, so the
    same night is never reported twice and a new finish makes a new report. Also kept in supervisor/report.txt."""
    rows = [(s, st) for s, st in lanes()]
    if any(st.get('status') in ap.LIVE + ap.HELD for _, st in rows):
        return False
    if any(isinstance(m, dict) and (m.get('pending') or m.get('wake')) for m in mem.values()):
        return False
    if any(chain for chain in (q.get('chains') or {}).values()):
        return False
    done = []
    for s, st in rows:
        try:
            fin = ts(st['finished_at']) if st.get('finished_at') else 0
        except (TypeError, ValueError):
            fin = 0
        if fin and at - fin < RECENT:
            if at - fin < SETTLE:
                return False  # the summary reply is still landing
            done.append(st['finished_at'])
    if not done:
        return False
    key = '|'.join(sorted(done))
    if (mem.get('~report') or {}).get('key') == key:
        return False
    from nightlane import report
    started = [ts(st['started']) for _, st in rows if st.get('started') and st.get('finished_at') in done]
    since = max(at - min(started), 3600) + 60 if started else RECENT
    text = report.render(report.build(ap.STATE_DIR, since=since, at=at), report.default_lang(), at)
    mem['~report'] = {'key': key, 'at': int(at)}
    with contextlib.suppress(OSError):
        os.makedirs(SUP_DIR, exist_ok=True)
        with open(os.path.join(SUP_DIR, 'report.txt'), 'w') as f:
            f.write(text + '\n')
    slog(f'REPORT sent ({len(done)} finished lanes)')
    report.send(text, report.default_lang())
    return True


def refresh_sidebar(s, m):
    """U8: every tick re-paints a live/held lane's cmux pill + progress (cmux restarts lose them); a finished lane
    is cleared once (mem `sb_cleared`), not every tick forever. Never raises."""
    try:
        st = ap.load(s)
        if not st:
            return
        if st.get('status') in ap.LIVE + ap.HELD:
            m.pop('sb_cleared', None)
            ap.sidebar(st, s)
        elif not m.get('sb_cleared') and st.get('workspace'):
            ap.sidebar(st, s)
            m['sb_cleared'] = st.get('finished_at') or True
    except Exception as e:
        slog(f'ERROR sidebar {s}: {e!r}')


def write_heartbeat(at, all_lanes):
    """Dead-man switch: the dashboard calls the supervisor stale/down when this file stops moving."""
    try:
        jsave(HEARTBEAT, {'ts': int(at), 'pid': os.getpid(), 'version': VERSION,
                          'lanes': {s: st.get('status') for s, st in all_lanes}})
    except OSError as e:
        slog(f'ERROR heartbeat: {e!r}')


def launchd_plist(state_dir=None):
    env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin:/usr/sbin:/sbin'), 'NIGHTLANE_SUP_FOREVER': '1'}
    if state_dir or os.environ.get('NIGHTLANE_STATE_DIR'):
        env['NIGHTLANE_STATE_DIR'] = state_dir or os.environ['NIGHTLANE_STATE_DIR']
    if os.environ.get('NIGHTLANE_CONFIG'):  # launchd starts with a bare env: carry a non-default config file over
        env['NIGHTLANE_CONFIG'] = os.path.abspath(os.path.expanduser(os.environ['NIGHTLANE_CONFIG']))
    return {'Label': LAUNCHD_LABEL, 'ProgramArguments': [sys.executable, os.path.abspath(__file__), 'run'],
            'RunAtLoad': True, 'KeepAlive': True, 'ThrottleInterval': 30, 'ProcessType': 'Background',
            'EnvironmentVariables': env, 'StandardOutPath': LOG, 'StandardErrorPath': LOG}


def install_launchd(argv):
    import argparse
    p = argparse.ArgumentParser(prog='nightlane supervisor install-launchd')
    p.add_argument('--dir', default=ap._cfg('NIGHTLANE_LAUNCHD_DIR') or os.path.expanduser('~/Library/LaunchAgents'))
    a = p.parse_args(argv)
    os.makedirs(a.dir, exist_ok=True)
    path = os.path.join(a.dir, f'{LAUNCHD_LABEL}.plist')
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'wb') as f:
        plistlib.dump(launchd_plist(), f)
    os.replace(tmp, path)
    print(f'wrote {path} (not loaded). To swap it in for the `ensure` daemon:\n'
          f'  launchctl bootstrap gui/{os.getuid()} {path}\n'
          f'and to take it out again:\n  launchctl bootout gui/{os.getuid()}/{LAUNCHD_LABEL}')
    return 0


SYSTEMD_UNIT = 'nightlane-supervisor.service'


def _sd_quote(v, exec_line=False):
    """One systemd word: double-quoted, with \\, " and % escaped (systemd.syntax / systemd.unit specifiers); on an
    ExecStart= line `$` is escaped too, since only there it expands variables."""
    v = str(v).replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%')
    return '"' + (v.replace('$', '$$') if exec_line else v) + '"'


def systemd_unit(state_dir=None):
    """v3 U20: the launchd plist's twin for Linux — a systemd user service that runs the supervisor forever."""
    env = {'PATH': os.environ.get('PATH', '/usr/local/bin:/usr/bin:/bin'), 'NIGHTLANE_SUP_FOREVER': '1'}
    if state_dir or os.environ.get('NIGHTLANE_STATE_DIR'):
        env['NIGHTLANE_STATE_DIR'] = state_dir or os.environ['NIGHTLANE_STATE_DIR']
    if os.environ.get('NIGHTLANE_CONFIG'):
        env['NIGHTLANE_CONFIG'] = os.path.abspath(os.path.expanduser(os.environ['NIGHTLANE_CONFIG']))
    lines = ['[Unit]', 'Description=nightlane supervisor (zero-token watchdog for agent lanes)', '',
             '[Service]', 'Type=simple',
             'ExecStart=' + ' '.join(_sd_quote(w, True) for w in (sys.executable, os.path.abspath(__file__), 'run'))]
    lines += [f'Environment={_sd_quote(f"{k}={v}")}' for k, v in env.items()]
    lines += ['Restart=always', 'RestartSec=30', f'StandardOutput=append:{LOG}', f'StandardError=append:{LOG}', '',
              '[Install]', 'WantedBy=default.target', '']
    return '\n'.join(lines)


def install_systemd(argv):
    import argparse
    p = argparse.ArgumentParser(prog='nightlane supervisor install-systemd')
    base = os.environ.get('XDG_CONFIG_HOME') or os.path.expanduser('~/.config')
    p.add_argument('--dir', default=ap._cfg('NIGHTLANE_SYSTEMD_DIR') or os.path.join(base, 'systemd', 'user'))
    a = p.parse_args(argv)
    os.makedirs(a.dir, exist_ok=True)
    os.makedirs(SUP_DIR, exist_ok=True)  # StandardOutput=append: needs the directory
    path = os.path.join(a.dir, SYSTEMD_UNIT)
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w') as f:
        f.write(systemd_unit())
    os.replace(tmp, path)
    print(f'wrote {path} (not enabled). To swap it in for the `ensure` daemon:\n'
          f'  systemctl --user daemon-reload && systemctl --user enable --now {SYSTEMD_UNIT}\n'
          f'to keep it running while you are logged out (servers):\n  loginctl enable-linger "$USER"\n'
          f'and to take it out again:\n  systemctl --user disable --now {SYSTEMD_UNIT}')
    return 0


def live(at=None):
    at = at or time.time()
    q, mem = jload(QUEUE, {}), jload(MEM, {})
    if any(m.get('pending') or m.get('wake') for m in mem.values()):
        return True
    for s, st in lanes():
        if st['status'] in ('running', 'stalled') and at < ts(st['deadline']) + 3600:
            return True
        if st['status'] == 'finished' and s in q.get('chains', {}) and (mem.get(s) or {}).get('handled') != st.get('finished_at'):
            return True
        if (st['status'] == 'finished' and st.get('finished_at') and at - ts(st['finished_at']) < RECENT
                and (mem.get(s) or {}).get('handled') != st['finished_at'] and s != q.get('manager_surface')):
            return True
    return False


def _kick_mark():
    try:
        return os.stat(KICK).st_mtime_ns
    except OSError:
        return None


def herdr_lanes():
    """{socket: [pane, ...]} of the running/stalled herdr lanes (v3 U31): the panes the loop subscribes to."""
    out = {}
    for s, st in lanes():
        if st.get('backend') == 'herdr' and st.get('status') in ('running', 'stalled'):
            out.setdefault(st.get('backend_socket') or '', []).append(st.get('workspace') or s)
    return out


def kick(pane=None, status=None, at=None):
    """v3 U31: ask a running supervisor loop to tick now. With `pane`, only when that pane is a live lane's (the
    herdr plugin fires for every pane in the session). → True when the kick was written."""
    if pane:
        mine = [s for s, st in lanes() if st.get('status') in ('running', 'stalled', 'finished')
                and pane in (s, st.get('workspace'))]
        if not mine:
            return False
    jsave(KICK, {'ts': at or time.time(), 'pane': pane, 'status': status})
    return True


def wait_next(last, interval=None, now=time.time, sleep=time.sleep, watcher=None):
    """v3 U31: sleep until the next tick (`last` + INTERVAL), but wake early, no sooner than `last` + KICK_GAP, when
    `supervisor kick` writes the kick file or a herdr lane pane turns blocked/idle/done (one `events.subscribe` on
    the first herdr server with live lanes; lanes on other herdr servers are only polled). → 'timeout' | 'kick' |
    'herdr:<pane>:<status>'."""
    interval = INTERVAL if interval is None else interval
    mark = _kick_mark()
    kicked = lambda: _kick_mark() != mark  # noqa: E731
    why = None
    socks = {} if watcher is False else herdr_lanes()
    if socks and watcher is not False:
        sock, panes = next(iter(sorted(socks.items())))
        from nightlane.backends.herdr import HerdrBackend
        w = watcher or HerdrBackend(socket=sock or None).watch
        left = last + interval - now()
        if left > 0:
            hit = w(panes, timeout=left, stop=kicked)
            if hit:
                why = f'herdr:{hit[0]}:{hit[1]}'
    while why is None:
        left = last + interval - now()
        if left <= 0:
            return 'timeout'
        if kicked():
            why = 'kick'
            break
        sleep(min(1.0, left))
    gap = last + KICK_GAP - now()
    if gap > 0:
        sleep(gap)
    return why


def run():
    os.makedirs(SUP_DIR, exist_ok=True)
    f = open(PID, 'a+')
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return 0  # one supervisor is enough
    f.truncate(0)
    f.write(str(os.getpid()))
    f.flush()
    slog(f'supervisor up (pid {os.getpid()})')
    idle_since = None
    while True:
        last = time.time()
        try:
            tick()
            alive = live()
        except Exception as e:
            slog(f'ERROR tick: {e!r}')
            alive = True
        refresh_page()
        if alive:
            idle_since = None
        else:
            idle_since = idle_since or time.time()
            if time.time() - idle_since > 1800 and not os.environ.get('NIGHTLANE_SUP_FOREVER'):
                slog('supervisor exit: nothing to supervise for 30 min')
                return 0
        try:
            why = wait_next(last)
        except Exception as e:  # the early wake is an optimisation: never let it stop the loop
            slog(f'ERROR wait: {e!r}')
            why = 'timeout'
            time.sleep(max(0.0, last + INTERVAL - time.time()))
        if why != 'timeout':
            slog(f'woke early ({why}): ticking now')


def refresh_page():
    """Rewrite the chain dashboard ($NIGHTLANE_DASHBOARD_DIR/index.html) — it carries the nightlane section (27 Nov)."""
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'chain_status_page.py')
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run([sys.executable, script, '--all'], capture_output=True, timeout=60)


def running_pid():
    try:
        with open(PID, 'a+') as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return None
            except OSError:
                f.seek(0)
                return int(f.read().strip() or 0) or -1
    except OSError:
        return None


def ensure():
    if os.environ.get('NIGHTLANE_SUP_NO_DAEMON') or running_pid() or not live():
        return 0
    os.makedirs(SUP_DIR, exist_ok=True)
    subprocess.Popen([sys.executable, os.path.abspath(__file__), 'run'], stdin=subprocess.DEVNULL,
                     stdout=open(LOG, 'a'), stderr=subprocess.STDOUT, start_new_session=True)
    return 0


def _here_socket(name):
    if name == 'tmux':
        from nightlane.backends.tmux import socket_from_env
        return socket_from_env()
    if name == 'herdr':
        from nightlane.backends.herdr import socket_from_env
        return socket_from_env()
    return None


def cli(argv):
    cmd = argv[0] if argv else 'status'
    if cmd == 'run':
        return run()
    if cmd == 'ensure':
        return ensure()
    if cmd == 'tick':
        tick()
        return 0
    if cmd == 'kick':  # v3 U31: `supervisor kick [pane] [status]` (the herdr plugin's event hook)
        kick(argv[1] if argv[1:] else None, argv[2] if argv[2:] else None)
        return ensure()
    if cmd == 'install-launchd':
        return install_launchd(argv[1:])
    if cmd == 'install-systemd':
        return install_systemd(argv[1:])
    if cmd == 'queue':
        import argparse
        p = argparse.ArgumentParser(prog='nightlane supervisor queue')
        p.add_argument('surface')
        p.add_argument('goal')
        p.add_argument('--hours', type=float, default=12)
        p.add_argument('--max-cycles', type=int, default=30)
        a = p.parse_args(argv[1:])
        goal = os.path.abspath(a.goal)
        if not os.path.exists(goal):
            print(f'goal file missing: {goal}')
            return 2
        with queue_locked() as q:
            q['chains'].setdefault(a.surface, []).append({'goal': goal, 'hours': a.hours, 'max_cycles': a.max_cycles})
        print(f'queued {os.path.basename(goal)} after the current lane of {a.surface}')
        return ensure()
    if cmd == 'manager':
        with queue_locked() as q:
            q['manager_surface'] = argv[1]
            here = backends.detect()
            if backends.target_id(here) == argv[1]:  # v3 U9b: a tmux/herdr manager needs no NIGHTLANE_BACKEND
                q.setdefault('tabs', {})[argv[1]] = {'backend': here, 'socket': _here_socket(here),
                                                     'ts': int(time.time())}
            if argv[2:]:
                q['handoff'] = os.path.abspath(argv[2])
        return 0
    q = jload(QUEUE, {})
    print(f"supervisor: {'pid ' + str(running_pid()) if running_pid() else 'NOT running'} · manager tab: {q.get('manager_surface') or '-'}")
    for s, chain in (q.get('chains') or {}).items():
        print(f"chain {s}: {' → '.join(os.path.basename(e['goal']) for e in chain) or '(empty)'}")
    if os.path.exists(LOG):
        with open(LOG) as f:
            print(''.join(f.readlines()[-8:]), end='')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(cli(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as e:  # as a hook it must never break a session
        print(f'nightlane supervisor error: {e}', file=sys.stderr)
        sys.exit(0)
