#!/usr/bin/env python3
"""Nightlane supervisor — a ZERO-TOKEN watchdog for the nightlane lane tabs: full control for hours
without anyone watching, and without spending model tokens.

A plain background process (no model call). Every minute it reads the nightlane state files and:
  * stalled lane, or a running lane silent > 50 min, whose tab is IDLE → `nightlane.py resume` (≤5 per cycle, backoff).
    A tab that is still working is never touched (a false stall heals when its cycle ends).
  * finished lane that has a chain → budget ran out with units open: restart the same goal (≤2 times);
    every unit closed: start the NEXT goal of the chain in the same tab.
  * anything that needs judgement (DONE with open units, resumes used up, chain finished, tab unreadable) →
    one Telegram line + ONE prompt typed into the manager tab. That prompt is the only model turn it ever causes.
  * finished lane, nothing queued, its summary unchanged 10 min, nobody typed in it since, no draft → close its tab
    (no "Safe to /clear" phrase needed). "NOT safe" / "needs you" lanes and reused tabs stay open.

Robustness: > 4 resumes/restarts of one lane inside 2 h → lane `quarantined` (one alert, nothing automatic until
`nightlane.py resume`); retry gaps grow exponentially with full jitter; every tick writes supervisor/heartbeat.json
{ts, pid, lanes, version, code, started} (the dashboard's dead-man switch; `code` fingerprints the
installed files at start, so `status`/`doctor` can say when it runs older code than is installed).

CLI:  nightlane_supervisor.py queue <surface> <goal.md> [--hours 12] [--max-cycles 30]   (append to a tab's chain)
        [--allow-push] [--model M] [--permission-mode P] [--max-agents N] [--no-review] [--pr] …   (the queued lane's flags)
      nightlane_supervisor.py manager <surface> [handoff.md] [--yes] | status | tick | run | ensure
      nightlane_supervisor.py install-launchd [--dir ~/Library/LaunchAgents] [--force]   (writes the plist, does NOT load it; not under cmux)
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
import shlex
import signal
import subprocess
import sys
import time

if not __package__:  # run or loaded as a plain file → make the `nightlane` package importable
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from nightlane import core as ap  # noqa: E402  (STATE_DIR, notify)
from nightlane import goalfile  # noqa: E402  (U9 goal conventions)
from nightlane import i18n  # noqa: E402  (every language's asks: reply_tail)
from nightlane.i18n import t  # noqa: E402
from nightlane import backends  # noqa: E402  (terminal backends)
from nightlane.backends.tmux import PROMPT_RE  # noqa: E402  (where the prompt line is)
from nightlane import handoff  # noqa: E402  (the finished lane's hand-off for the manager)
from nightlane import proctree  # noqa: E402  (busy commands in a lane's session)
from nightlane import turnlog  # noqa: E402  (what the lane's transcript says when its screen looks idle)
from nightlane import netcheck  # noqa: E402  (which link is down while a lane cannot reach the API)
from nightlane import config  # noqa: E402  (close_finished_tabs)
from nightlane import decide  # noqa: E402  (a landed lane stops asking)
from nightlane import statusline  # noqa: E402  (the 7-day window: the weekly hold)
from nightlane import __version__ as VERSION  # noqa: E402  (the package version, not a hand-kept tag)

SUP_DIR = os.path.join(ap.STATE_DIR, 'supervisor')
QUEUE, MEM, PID, LOG, HEARTBEAT = (os.path.join(SUP_DIR, n) for n in ('queue.json', 'mem.json', 'pid', 'log', 'heartbeat.json'))
KICK = os.path.join(SUP_DIR, 'kick.json')  # `supervisor kick` (the herdr plugin's event hook) → tick now
NIGHTLANE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'core.py')


def _num(name, default):
    return ap.config.get_float(name, default) if ap.config else float(os.environ.get(name) or default)


SILENT = _num('NIGHTLANE_SUP_SILENT', 3000)        # running lane with no sign of life this long → look at the tab
STALL_GRACE = _num('NIGHTLANE_SUP_STALL_GRACE', 120)
BACKOFF = _num('NIGHTLANE_SUP_BACKOFF', 180)       # base of the exponential backoff (full jitter, see backoff_delay)
BACKOFF_CAP = _num('NIGHTLANE_SUP_BACKOFF_CAP', 3600)
DOING_CAP = _num('NIGHTLANE_SUP_DOING_CAP', 10800)  # nightlane's own check this old no longer keeps a repo busy
LOAD_FACTOR = _num('NIGHTLANE_SUP_LOAD_FACTOR', 3)  # alert when the 1-min load stays over this × cores (0 = no alert)
LOAD_SECS = _num('NIGHTLANE_SUP_LOAD_SECS', 300)    # ... for this long, once a day
STOPFAIL_CAP = _num('NIGHTLANE_SUP_STOPFAIL_CAP', 600)  # a failed reply (proxy, server error): resume within this
QUAR_WINDOW = _num('NIGHTLANE_SUP_QUAR_WINDOW', 7200)  # restart intensity: more than QUAR_MAX automatic actions
QUAR_MAX = int(_num('NIGHTLANE_SUP_QUAR_MAX', 4))      # (resumes + restarts) on one lane in this window → quarantined
PKG_DIR = os.path.dirname(os.path.abspath(__file__))
_STARTED = None  # {'code': fingerprint, 'at': epoch} of the files this process started with
LAUNCHD_LABEL = 'dev.nightlane.supervisor'
SETTLE = _num('NIGHTLANE_SUP_SETTLE', 240)         # after `finished`: let the summary reply land first
START_WAIT = _num('NIGHTLANE_SUP_START_WAIT', 300)
SNAP_WAIT = _num('NIGHTLANE_SUP_SNAP_WAIT', 8)
CLEAR_WAIT = _num('NIGHTLANE_SUP_CLEAR_WAIT', 6)
INTERVAL = _num('NIGHTLANE_SUP_INTERVAL', 60)
RECENT = _num('NIGHTLANE_SUP_RECENT', 6 * 3600)
FRESH = _num('NIGHTLANE_SUP_FRESH', 2 * 3600)      # an end first seen older than this is history: no hand-off
MGR_NUDGE = _num('NIGHTLANE_SUP_MGR_NUDGE', 900)  # no lane of a manager's repo working this long → that manager is told
MGR_NUDGE_CAP = _num('NIGHTLANE_SUP_MGR_NUDGE_CAP', 7200)  # re-nudge gaps double from MGR_NUDGE up to this
MGR_REST = _num('NIGHTLANE_SUP_MGR_REST', 4 * 3600)  # a resting manager ("nothing can start", or nudges that changed nothing) is asked again after this
WEEKLY_HOLD = _num('NIGHTLANE_SUP_WEEKLY_HOLD', 90)  # the 7-day window at this % with its reset ahead → no idle nudge, wakes name the week (0 = off)
MGR_IDLE = _num('NIGHTLANE_SUP_MGR_IDLE', 900)    # manager tab unchanged this long + its last verdict "Safe to /clear" → clear it    # an unchained finish older than this is history, not news
def _off_or_num(name, default):
    """A knob that also takes `off` (= 0, disabled)."""
    raw = ap.config.get(name, default) if ap.config else (os.environ.get(name) or default)
    return 0 if str(raw).strip().lower() in ('off', 'no', 'false', 'none') else _num(name, default)


MGR_CTX = _off_or_num('NIGHTLANE_SUP_MGR_CTX', 150000)  # an idle manager tab at this context (tokens) is asked ONCE to write its chat-only items down and end "Safe to /clear" (0 = off)
MGR_CMD_CAP = _off_or_num('NIGHTLANE_SUP_MGR_CMD_CAP', 3 * 3600)  # a command in a manager's own tab busy this long (a forgotten dev server, a hung process) no longer counts its repo busy (0/off = it never counts)
MGR_CTX_STEP = _num('NIGHTLANE_SUP_MGR_CTX_STEP', 50000)  # after a "NOT safe" answer it is asked again only once its context grew this much more
MGR_CTX_GRACE = 60  # after that prompt, a "Safe" answer unchanged this long is cleared (not another MGR_IDLE)
JITTER_LO = _num('NIGHTLANE_SUP_JITTER_LO', 60)    # after a usage-limit reset: wait a random 60–180 s more
JITTER_HI = _num('NIGHTLANE_SUP_JITTER_HI', 180)
KICK_GAP = _num('NIGHTLANE_SUP_KICK_GAP', 5)       # an early (kicked / herdr event) tick waits this long after the last
RECOVER_SETTLE = _num('NIGHTLANE_SUP_RECOVER_SETTLE', 30)  # after a terminal restart, no tab change this long…
RECOVER_CAP = _num('NIGHTLANE_SUP_RECOVER_CAP', 180)      # …or this long since the restart was seen → recover
SLEEP_GAP = 3                                       # ticks further apart than 3 × INTERVAL = the Mac slept
CLOSE_GRACE = _num('NIGHTLANE_SUP_CLOSE_GRACE', 600)  # finished lane tab unchanged this long (+ nothing open) → close
CLOSE_RETRY = (600, 3600)                           # a refused close is tried again after 10 min, then 1 h, then given up
MAX_RESUMES, MAX_RESTARTS, MAX_START_TRIES = 5, 2, 3
MAX_LIMIT_REWAITS = 3                               # a limit hit again in the same cycle, after the first wait
VERDICT_RE = re.compile(r'(NOT\s+safe|Safe)\s+to\s+/clear')  # a tab wraps "NOT safe ⏎ to /clear": use verdicts()
# 19 Dec: status read the wake prompt's own "`Safe to /clear`, or `NOT safe to /clear — <what exists only in this
# chat>`" as the manager's NOT safe, its placeholder as the reason. Every reader of a phrase on a tab's screen reads
# reply_tail: only the text after nightlane's last prompt there (found by its fixed asks: each language's verdict ask,
# the context prompt, the nudge's "nothing can start" sentence, the wake's closing suggest lines), matched with all
# whitespace dropped, as a tab wraps a pasted prompt. Review: a verdict of the reply BEFORE that prompt is stale too.
# 22 Dec: a tab also shows a pasted prompt's inline code as plain text, so backticks are dropped with the whitespace,
# in the asks and on the screen alike.
NOTHING_ASK = ('Reply "nothing can start" only if no plan or backlog item has code left, and then list what waits '
               'on the owner in one short list.')
WAKE_TAIL = ('Close a suggestion whose work is done or out of date: `nightlane suggest done <id> <sha|reason>`. '
             'Propose follow-up work to the owner with `nightlane suggest "<what>"`, not only in your reply.')


def _bare(text):
    """`text` with its whitespace and backticks dropped: how an ask is matched however the tab wraps or styles it."""
    return ''.join(text.split()).replace('`', '')


def verdicts(text):
    """Every verdict line's word on `text`, in order: 'Safe' or 'NOT safe' (a wrapped "NOT safe ⏎ to /clear" too)."""
    return [' '.join(v.split()) for v in VERDICT_RE.findall(text or '')]


def _own_asks():
    """Whitespace-free texts nightlane types into a tab and never reads back as the tab's answer."""
    out = {NOTHING_ASK, WAKE_TAIL}
    for lang in i18n.STRINGS:
        out.add(t('sup.verdict_ask', lang_=lang))
        out.update(p for p in re.split(r'\{[a-z_]+\}', t('sup.ctx_prompt', lang_=lang, k='{k}', plan='{plan}'))
                   if len(''.join(p.split())) >= 12)  # its fixed parts; one says "end your reply with `Safe to /clear`"
    return sorted({_bare(x) for x in out}, key=len, reverse=True)


def reply_tail(a, n=40):
    """What the tab wrote after nightlane's last prompt, within the last `n` lines of screen `a` (all of them when no
    prompt of nightlane's is there). A prompt is looked for in a wider window, so one whose start scrolled above the
    tail still ends it; nothing above the tail comes in."""
    lines = (a or '').splitlines()
    top = '\n'.join(lines[-(n + 120):-n]) if len(lines) > n else ''
    text = (top + '\n' if top else '') + '\n'.join(lines[-n:])
    end = len(top) + 1 if top else 0
    pos = [i for i, ch in enumerate(text) if not ch.isspace() and ch != '`']  # as _bare() drops them
    flat = ''.join(text[i] for i in pos)
    for ask in _own_asks():
        k = flat.rfind(ask)
        if k >= 0:
            end = max(end, pos[k + len(ask) - 1] + 1)
    return text[end:]


BUSY_RE = backends.BUSY_RE


def slog(msg):
    os.makedirs(os.path.dirname(LOG), exist_ok=True)  # LOG's own directory: SUP_DIR moved alone leaves LOG where it was
    with open(LOG, 'a') as f:
        f.write(f'[{dt.datetime.now():%F %T}] {msg}\n')


def jload(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def jsave(path, obj):
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w') as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


@contextlib.contextmanager
def queue_locked():
    """Re-read → change → temp+rename under one lock: the CLI and the daemon both write queue.json."""
    os.makedirs(os.path.dirname(QUEUE), exist_ok=True)
    with open(QUEUE + '.lock', 'w') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        q = jload(QUEUE, {})
        q.setdefault('chains', {})
        yield q
        jsave(QUEUE, q)


def chain_dead(s, chain, mem, exists=None):
    """Why the queued chain of tab `s` can never usefully start, else None. Dead = every queued goal is ticked
    (nothing left to run), or the lane in `s` finished, was handled (mem `handled` == its finished_at) and its tab is
    gone, so no finish will ever fire it. A tab that cannot be read (None) is not gone."""
    if not chain:
        return None
    if all(goal_facts(e.get('goal')).get('open', 0) == 0 for e in chain if isinstance(e, dict)):
        return 'every queued goal is ticked or missing'
    st = ap.load(s) if s else None
    if not isinstance(st, dict) or st.get('status') in ap.LIVE + ap.HELD or not st.get('finished_at'):
        return None
    if (mem.get(s) or {}).get('handled') != st['finished_at']:
        return None
    if (exists or tab_exists)(s) is False:
        return 'its lane finished and was handled, and the tab is gone'
    return None


def _gone(_s):
    """morning_report treats every tab as gone: a handled finished lane's chain only fires on a new finish
    in that tab, which is not pending work, and the report must not ask the terminal."""
    return False


def dead_chains(q, mem, exists=None):
    """{tab: why} for every queued chain that can never usefully start (chain_dead)."""
    out = {}
    for s, chain in (q.get('chains') or {}).items():
        with contextlib.suppress(Exception):
            why = chain_dead(s, chain, mem, exists)
            if why:
                out[s] = why
    return out


def drop_chain(s, goal=None):
    """Remove tab `s`'s queued chain (or only the entries whose goal is `goal`, by path or file name) under
    queue_locked. Returns (removed goal paths, the goals left in that chain)."""
    with queue_locked() as q:
        chain = q['chains'].get(s) or []
        if goal is None:
            gone, left = chain, []
        else:
            want = os.path.abspath(goal)
            hit = [e for e in chain if e.get('goal') == want or os.path.basename(e.get('goal') or '') == goal]
            gone, left = hit, [e for e in chain if e not in hit]
        if left:
            q['chains'][s] = left
        else:
            q['chains'].pop(s, None)
    return [e.get('goal') for e in gone], [e.get('goal') for e in left]


def drop_dead(mem, exists=None):
    """Each tick drops the chains that can never usefully start (one log line each). Returns the tabs."""
    dead = dead_chains(jload(QUEUE, {}), mem, exists)
    for s, why in dead.items():
        gone, _ = drop_chain(s)
        slog(f"chain {s} dropped ({why}): {', '.join(os.path.basename(g or '?') for g in gone)}")
    return list(dead)


# the `nightlane start` flags a queued goal may carry: (chain entry key, flag, takes a value)
START_FLAGS = (('allow_push', '--allow-push', False), ('max_agents', '--max-agents', True),
               ('no_review', '--no-review', False), ('review_model', '--review-model', True),
               ('pr', '--pr', False), ('no_baseline', '--no-baseline', False))


def start_words(e):
    """The `nightlane start` flags of chain entry `e`, as words (the chained start types them). start's own
    default --max-agents needs no flag."""
    out = []
    for key, flag, val in START_FLAGS:
        v = e.get(key)
        if key == 'max_agents' and v == ap.DEFAULT_MAX_AGENTS:
            continue
        if val and v not in (None, ''):
            out += [flag, str(v)]
        elif not val and v:
            out.append(flag)
    return out


def chain_words(e):
    """Every run flag of chain entry `e`: --model and --permission-mode, then its start flags."""
    return ((['--model', str(e['model'])] if e.get('model') else [])
            + (['--permission-mode', str(e['permission_mode'])] if e.get('permission_mode') else []) + start_words(e))


def run_line(e, cwd=None):
    """`nightlane run` for chain entry `e`, with its time budget and every flag it was queued with, in `cwd` (the
    tab's repo: a manager copies the line from its own checkout)."""
    mins = max(1, int(round(float(e.get('hours') or 12) * 60)))
    span = f"{mins // 60}h{f'{mins % 60}m' if mins % 60 else ''}" if mins >= 60 else f'{mins}m'
    return ' '.join(['nightlane run', shlex.quote(e['goal']), '--for', span, '--max-cycles', str(e.get('max_cycles', 30))]
                    + [shlex.quote(w) for w in (['--cwd', str(cwd)] if cwd else []) + chain_words(e)])


def queue_line(e, tab='TAB'):
    """`nightlane supervisor queue` that queues chain entry `e` again after `tab`, with its budget and its flags."""
    return ' '.join(['nightlane supervisor queue', tab, shlex.quote(e['goal']), '--hours', f"{float(e.get('hours') or 12):g}",
                     '--max-cycles', str(e.get('max_cycles', 30))] + [shlex.quote(w) for w in chain_words(e)])


def chain_line(s, chain):
    def one(e):
        w = chain_words(e)
        return os.path.basename(e['goal']) + (f" ({' '.join(w)})" if w else '')
    return f"chain {s}: {' → '.join(one(e) for e in chain) or '(empty)'}"


def pop_next(s):
    with queue_locked() as q:
        chain = q['chains'].get(s) or []
        return chain.pop(0) if chain else None


def bk(s=None):
    """The terminal backend for tab `s` (every tab call goes through nightlane.backends). a lane
    records the backend it started on (tmux + its socket, or cmux), so each lane is reached through its own one;
    a tab without a lane file (the manager, a v2 lane) gets normal selection (NIGHTLANE_BACKEND / detect / cmux)."""
    st = None
    if s:
        try:
            st = ap.load(s)
        except Exception:
            st = None
        if not st:  # a tab `nightlane run` opened (or the manager) has its backend in queue.json
            tab = ((jload(QUEUE, {}) or {}).get('tabs') or {}).get(s)
            if isinstance(tab, dict) and tab.get('backend'):
                st = {'backend': tab['backend'], 'backend_socket': tab.get('socket')}
    b = backends.for_lane(st)
    if b.name == 'cmux':
        b.snap_wait = SNAP_WAIT
    return b


def screen_hash(a):
    """The hash the "screen unchanged for N s" timers compare. The status line under the prompt counts up on its
    own (`ctx 8% · 7d 55%`: the weekly-usage figure rises while ANY lane works), so its digits are masked; a tab
    whose own text never moved still counts as unchanged. 10 Dec: two finished feat247 tabs stayed open past
    their 10-min grace: every rise of the shared 7d figure restarted both timers on the same tick."""
    lines = a.rstrip().splitlines()
    for i in range(len(lines) - 1, max(len(lines) - 20, -1), -1):
        if PROMPT_RE.match(lines[i]):
            lines = lines[:i + 1] + [re.sub(r'\d+', '#', x) for x in lines[i + 1:]]
            break
    return hashlib.sha1('\n'.join(lines).encode()).hexdigest()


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
    """The parsed goal (nightlane/goalfile.py); an unreadable goal counts as fully closed."""
    g = goalfile.parse_goal(goal) if goal else None
    return g or {'open': 0, 'actionable': 0, 'blocked': 0, 'owner_questions': [], 'unverified': []}


def owner_questions(g):
    return '; '.join(f"{q['id'] or '?'}: {q['question']}" for q in g['owner_questions'])[:400]


def open_units(goal):
    """Open units that can still be worked on — BLOCKED(owner|dep) ones (and their dependants) are excluded."""
    return goal_facts(goal)['actionable']


def alert(m, key, msg, en, tg=True, wake=True, st=None, head=None, asks=False):
    """Telegram once per key (`msg`, in the configured language); the manager tab gets ONE prompt (`en`, kept in
    mem until it could be typed). With lane `st` on cmux, it also posts it on that lane's tab (see core.notify)."""
    sent = m.setdefault('alerts', [])
    if key in sent:
        return
    sent.append(key)
    del sent[:-20]
    slog(f'ALERT {key}: {en}')
    if tg:
        if st:  # also on the lane's own cmux tab
            ap.notify(t('sup.prefix', text=msg), st=st, head=head or msg, asks=asks)
        else:
            ap.notify(t('sup.prefix', text=msg))
    if wake and key in (m.get('woken') or []):  # this lane + event already reached the manager
        slog(f'wake not repeated — {key}')
    elif wake:
        m['wake'] = en
        m['wake_key'] = key


def _woke(m):
    """Remember the event of a delivered wake (its alert key) apart from the 20-key `alerts` list."""
    key = m.pop('wake_key', None)
    if key:
        done = m.setdefault('woken', [])
        if key not in done:
            done.append(key)
        del done[:-50]
    m.pop('wake', None)


def stale_wake(st):
    """Why a lane's pending wake is no news any more, or None: its state says landed (`nightlane land`), its
    branch is in its base, or its worktree is gone. 2 Dec 01:23: two end wakes waited for a busy manager and reached
    it after it had landed both lanes. A running lane's wake (a dialog, a stuck turn) is only dropped once it landed."""
    if not isinstance(st, dict):
        return None
    from nightlane.land import landed_text
    why = landed_text(st)
    if not why and st.get('status') == 'finished' and st.get('finished_reason') != handoff.SKIP_REASON:
        why = handoff.gone(st)
        why = why if why and not why.startswith('throwaway') else None
    return why or None


def drop_stale(s, m, st):
    """True when `m`'s pending wake was dropped because the lane already landed; logs one line."""
    why = stale_wake(st) if m.get('wake') else None
    if why:
        slog(f"wake dropped — {os.path.basename(str(st.get('goal')))}: {why}")
        m.pop('wake', None)
        m.pop('wake_key', None)
    return bool(why)


def deliver_wake(s, m, q, st=None):
    e = route(q, st)  # only the manager of the lane's own repo
    mgr = e and e['surface']
    if not mgr or mgr == s:
        m.pop('wake', None)
        return
    if drop_stale(s, m, st):
        return
    if wake_manager(mgr, m['wake'], _wake_q(q, e, st)):
        _woke(m)


def save_mem(mem):
    jsave(MEM, {s: m for s, m in mem.items() if m})


@contextlib.contextmanager
def stop_held():
    """Hold a stop signal (SIGTERM, what `ensure` sends an old supervisor) back until the block is done, then act on
    it. A handler swap, not a signal mask: the kernel hands a process-wide SIGTERM to any thread that does not block
    it, so a mask on this thread alone let the stop through mid-block whenever another thread was running."""
    held = []
    try:
        prev = signal.signal(signal.SIGTERM, lambda sig, frame: held.append(sig))
    except (AttributeError, ValueError, OSError):  # not the main thread: nothing to hold with
        prev = False
    try:
        yield
    finally:
        if prev is not False:
            signal.signal(signal.SIGTERM, signal.SIG_DFL if prev is None else prev)
            if held:
                signal.raise_signal(signal.SIGTERM)  # runs the restored handler here and now (default: the stop)


def deliver_wakes(mem, q, states=None, save=None):
    """Every lane wake pending this tick goes to the manager as ONE prompt naming all of them (8 lanes ending
    at once once woke it 8 times, one per tick). Not idle → all stay pending and go together on a later tick.
    `states` (surface → lane state) drops the wake of a lane that landed while it waited.
    3 Dec: a wake typed at 11:29:54 was typed again at 11:31:03 — `ensure` stopped the supervisor in the same second,
    before the tick saved its memory, so the next one read the wake as still pending. `save` (the tick passes
    save_mem) writes the memory as soon as the wake is in the tab, and a stop signal waits for that. → True when a
    wake reached the manager."""
    states = states or {}
    lanes_ = [(s, m) for s, m in mem.items() if not s.startswith('~') and isinstance(m, dict) and m.get('wake')]
    by = {}  # manager tab → (its entry, [(lane, mem)]): each repo's manager hears only its own lanes
    for s, m in lanes_:
        e = route(q, states.get(s))
        mgr = e and e['surface']
        if not mgr or mgr == s:
            m.pop('wake')
        elif not (s in states and drop_stale(s, m, states[s])):
            by.setdefault(mgr, (e, []))[1].append((s, m))
    woke = False
    for mgr, (e, group) in by.items():
        texts = list(dict.fromkeys(m['wake'] for _, m in group))
        text = texts[0] if len(texts) == 1 else (
            f'{len(group)} lanes have news: ' + ' '.join(f'({i}) {x}' for i, x in enumerate(texts, 1)))
        with stop_held():
            if draft_watch(mgr, None, 'lane', len(group)):  # the owner's unsent text: all stay pending
                continue
            if not wake_manager(mgr, text, _wake_q(q, e, states.get(group[0][0]))):
                continue
            for _, m in group:
                _woke(m)
            if save:
                save(mem)
        woke = True
    return woke


def _wake_q(q, e, st):
    """The queue as a lane wake sees it: `handoff` is the file the lane's block went to (its own repo's
    manager's file), not the file of whichever manager registered last — with neither, no file at all."""
    f = (e or {}).get('handoff') or (handoff.target(st) if st else None)
    return dict(q, handoff=f)


def wake_manager(mgr, text, q):
    """Type ONE event prompt into the manager tab when it is idle; True when it got there. `q['handoff']` is the
    file it is told to read: the caller passes that manager's own plan (manager_plan) or, for a lane wake, the file
    the lane's block went to (_wake_q); None → it is told no plan file is registered and how to set one.
    Text in the manager's prompt (the owner's unsent words) is never typed over: the wake stays with its caller and
    is counted for the draft episode (see draft_watch; lane and error wakes are counted by their callers)."""
    if agent_state(mgr) == 'shell':  # a manager tab that came back as a shell waits
        return False
    if draft_watch(mgr, None, None if _COUNTED.pop(mgr, None) else 'wake') or not idle(mgr):
        return False
    if safe_to_clear(mgr):
        clear_tab(mgr)
    plan = q.get('handoff') or f'your plan file (none is registered: {no_plan_hint(mgr)})'
    prompt = (f"SUPERVISOR EVENT — {text} Read {plan}, act on it "
              f"(start what the plan allows without an owner decision; before you start anything from an open item, "
              f"check it is not already done on the base or taken by a running lane, and if it is done, write CLOSED: "
              f"<item> — <sha> where it was left open instead of starting it), reply in a few plain lines. "
              + t('sup.verdict_ask', lang_='en') + ' '  # before the suggest lines: their sentence stays the last, short one
              + WAKE_TAIL)
    if not bk(mgr).paste(mgr, prompt):
        _draft_seen(mgr, None, time.time(), refused=True, join=True)  # a refused paste stays in the open episode
        return False
    _draft_seen(mgr, False, time.time(), refused=False)  # typed: whatever draft there was is gone
    with contextlib.suppress(OSError):  # its text, so a lost Enter is not taken for the owner's draft (_lost_enter)
        jsave(_typed_path(), {**jload(_typed_path(), {}), mgr: {'text': prompt, 'at': time.time()}})
    slog(f"manager woken: {text}")
    return True


# One alert for a repeating error. Every guarded step logs through report_error(); the state lives in
# supervisor/errors.json (it outlives a U2 restart). The same `<where>: <error>` again is not a new log line: one
# "(repeated N times since HH:MM)" line an hour, and on its ERR_ALERT_AFTER-th time ONE alert. A round of the run
# loop without it (errors_round_end) = it works again: logged once, and told when it had been alerted.
ERR_ALERT_AFTER = 3
ERR_LOG_EVERY = 3600
ERR_WAKE_WAIT = _num('NIGHTLANE_SUP_ERR_WAKE_WAIT', 900)  # manager tab never took the alert → the owner gets it
_ROUND = set()


def _errors_path():
    return os.path.join(SUP_DIR, 'errors.json')


def _hhmm(at):
    return f'{dt.datetime.fromtimestamp(at):%H:%M}'


def _error_lane(where):
    """The lane an error's `where` names (its last word is a lane id with a record, e.g. `watchdog s12`), else None."""
    sid = (where or '').split()[-1:] or [None]
    st = jload(os.path.join(ap.STATE_DIR, f'{sid[0]}.json'), None) if sid[0] and os.sep not in sid[0] else None
    return sid[0] if isinstance(st, dict) and 'status' in st and 'goal' in st else None


def _tell(state, msg, en, at, where=None):
    """A manager tab (when any is registered) gets the prompt (typed by deliver_error_wake); else the owner's channels.
    The first lane an alert names is kept, so it goes to that lane's own manager (error_tab)."""
    if manager_tabs(jload(QUEUE, {})):
        state['wake'] = f"{state['wake']} {en}" if state.get('wake') else en
        state.setdefault('wake_at', at)
        lane = _error_lane(where)
        if lane and not state.get('wake_lane'):
            state['wake_lane'] = lane
    else:
        ap.notify(t('sup.prefix', text=msg))


def report_error(where, err, at=None):
    """Log `ERROR <where>: <err>` — once per episode, not once per tick (see above)."""
    at = time.time() if at is None else at
    _ROUND.add(where)
    state = jload(_errors_path(), {})
    errs = state.setdefault('errors', {})
    e = errs.get(where)
    if not e or e.get('err') != err:
        errs[where] = e = {'err': err, 'first': at, 'count': 1, 'logged': at}
        slog(f'ERROR {where}: {err}')
    else:
        e['count'] += 1
        if at - e['logged'] >= ERR_LOG_EVERY:
            e['logged'] = at
            slog(f"ERROR {where}: {err} (repeated {e['count']} times since {_hhmm(e['first'])})")
    if e['count'] >= ERR_ALERT_AFTER and not e.get('alerted'):
        e['alerted'] = at
        kw = dict(where=where, err=err, at=_hhmm(e['first']))
        en = t('sup.err_repeat', lang_='en', **kw)
        slog(f'ALERT error:{where}: {en}')
        _tell(state, t('sup.err_repeat', **kw), en, at, where)
    with contextlib.suppress(OSError):
        jsave(_errors_path(), state)


def errors_round_end(at=None):
    """The end of a run-loop round: a tracked error that did not come back works again."""
    at = time.time() if at is None else at
    seen = set(_ROUND)
    _ROUND.clear()
    state = jload(_errors_path(), {})
    errs = state.get('errors') or {}
    gone = [w for w in errs if w not in seen]
    if not gone:
        return
    for w in gone:
        e = errs.pop(w)
        if e.get('count', 1) >= 2:
            slog(f"{w} works again (after {e['count']} errors since {_hhmm(e['first'])})")
        if e.get('alerted'):
            _tell(state, t('sup.err_ok', where=w), t('sup.err_ok', lang_='en', where=w), at, w)
    with contextlib.suppress(OSError):
        jsave(_errors_path(), state)


def failing():
    """The steps that keep failing right now (alerted, not recovered): one plain line each, for status/doctor."""
    errs = jload(_errors_path(), {}).get('errors') or {}
    return [t('sup.err_now', where=w, err=e.get('err'), n=e.get('count'), at=_hhmm(e.get('first', 0)))
            for w, e in sorted(errs.items()) if e.get('alerted')]


def error_tab(q, lane=None):
    """The manager tab an error alert goes to: the first live one of the named lane's own manager (route), the older
    single registration (`manager_surface`), then every other manager by repo. 21 Dec: alerts went only to
    `manager_surface`, the tab registered last, and waited there (then went to the owner) while other projects'
    managers lived. None live (the backend says each is gone) → the first of them, so the old wait-then-owner path
    runs; None when no manager is registered."""
    st = jload(os.path.join(ap.STATE_DIR, f'{lane}.json'), None) if lane else None
    first = [(route(q, st) or {}).get('surface')] if isinstance(st, dict) else []
    tabs = list(dict.fromkeys(x for x in first + [q.get('manager_surface')]
                              + [m['surface'] for _r, m in sorted(managers(q).items())] if x))
    return next((x for x in tabs if tab_exists(x) is not False), tabs[0] if tabs else None)


def deliver_error_wake(q, at=None):
    """Type the pending error alert into a live manager tab (error_tab); after ERR_WAKE_WAIT s untaken, send it to the
    owner."""
    at = time.time() if at is None else at
    state = jload(_errors_path(), {})
    text = state.get('wake')
    if not text:
        return
    mgr = error_tab(q, state.get('wake_lane'))
    if mgr and draft_watch(mgr, at, 'error'):  # the draft alert tells the owner; the error alert waits for the manager
        return
    if mgr and wake_manager(mgr, text, dict(q, handoff=manager_plan(*manager_of_tab(q, mgr), q))):
        pass
    elif not mgr or at - state.get('wake_at', at) >= ERR_WAKE_WAIT:
        slog('manager did not take the alert: sent to the owner instead')
        ap.notify(t('sup.prefix', text=text))
    else:
        return
    state.pop('wake', None)
    state.pop('wake_at', None)
    state.pop('wake_lane', None)
    with contextlib.suppress(OSError):
        jsave(_errors_path(), state)


def safe_to_clear(s):
    """The manager's own last verdict line says so ."""
    a = bk(s).read_screen(s)
    found = verdicts(reply_tail(a)) if a is not None else []
    return bool(found) and found[-1] == 'Safe'


def clear_tab(s, at=None):
    """/clear the manager tab — never over text in its prompt (tmux would type it in; cmux refuses)."""
    if draft_watch(s, at):
        return False
    at = time.time() if at is None else at
    ok = bk(s).send_text(s, '/clear', submit=True)
    if not ok:  # cmux refuses over a draft its screen did not show: the same episode, not a line per tick (R1)
        _draft_seen(s, None, at, refused=True)
        return False
    _draft_seen(s, False, at, refused=False)
    slog('manager tab /clear (done)')
    time.sleep(CLEAR_WAIT)
    return ok


# Text in the manager's prompt box: the owner's unsent words. 12 Dec: `manager tab /clear (refused: draft in prompt)`
# was logged twice a minute for hours, and the same draft blocked every wake, so the manager never heard of finished
# lanes. Now a draft is an EPISODE (supervisor/drafts.json): one log line when it appears, one when it is gone;
# nothing is typed over it; the wakes it holds stay pending; after DRAFT_ALERT s holding a wake the owner gets ONE
# notification naming the tab and what waits, and `supervisor status` / doctor show it.
DRAFT_ALERT = _num('NIGHTLANE_SUP_DRAFT_ALERT', 900)
DRAFT_FRESH = 600  # a waiting wake not retried this long is no longer counted (it was delivered elsewhere or dropped)
DRAFT_SHOWN = 60  # the draft's first chars the episode keeps: the log, `supervisor status` and the alert show them
LOST_ENTER_WAIT = 150  # a wake's lost Enter is looked for at most this long after it was typed (two ticks; _lost_enter)
_COUNTED = {}  # tab → its caller already counted the wake wake_manager is about to type (lane / error)
_WAIT_KEYS = {'lane': 'sup.wait_lane', 'error': 'sup.wait_error', 'wake': 'sup.wait_wake', 'resume': 'sup.wait_resume'}


def _drafts_path():
    return os.path.join(SUP_DIR, 'drafts.json')


def _typed_path():
    return os.path.join(SUP_DIR, 'typed.json')


def _lost_enter(mgr, at, state):
    """The prompt holds the start of the last wake wake_manager typed into this tab: the paste landed, its Enter did
    not. That text is the supervisor's own, not the owner's: ONE Enter per wake sends it, and no draft episode
    starts. A second time (the Enter did not take either), a paste marker or other text: the owner's draft.
    Only the first look after the wake can find it lost: the record is spent once a readable prompt does not show it
    (the wake went in, or the owner cleared or changed it) and LOST_ENTER_WAIT s after the wake at the latest. 17 Dec
    review: the record outlived the sent wake, so the wake brought back into the prompt (Up-arrow history, the text an
    Esc puts back, the wake trimmed) would have been sent for the owner by the next tick."""
    typed = jload(_typed_path(), {})
    rec = typed.get(mgr)
    if not isinstance(rec, dict):
        return False
    late = at - (rec.get('at') or 0) > max(LOST_ENTER_WAIT, 2.5 * INTERVAL)
    if (state != 'drafted' or late or rec.get('enter') or not rec.get('text')
            or not backends.draft_is_start_of(backends.screen_draft_text(bk(mgr).read_screen(mgr)), rec['text'])):
        if state != 'unknown' or late:  # spent; an unreadable screen proves nothing until the wait is over
            typed.pop(mgr)
            with contextlib.suppress(OSError):
                jsave(_typed_path(), typed)
        return False
    rec['enter'] = at
    with contextlib.suppress(OSError):
        jsave(_typed_path(), typed)
    ok = bk(mgr).send_key(mgr, 'enter')
    slog(f'manager tab {mgr}: the last wake sat unsent in its prompt (its Enter was lost) — Enter '
         + ('sent' if ok else 'refused'))
    return True


def _cleared_path():
    return os.path.join(SUP_DIR, 'cleared.json')


def _reply_rule(tab, lane=None):
    """Say once which rule emptied the prompt when it was the reply rule (the tab's session does not run the
    SubagentStop hook, and the text in its prompt stands word for word in its last reply): one line per text, not
    one per look. The record ends when the prompt holds anything else."""
    rule, text = backends.suggestion_rule(tab)
    seen = jload(_cleared_path(), {})
    said = _excerpt(text) if rule == 'reply' else None
    if seen.get(tab) == said:
        return
    if said:
        seen[tab] = said
        slog(f"{_who(tab, {'lane': lane})}: \"{said}\" in its prompt is Claude Code's prompt suggestion, not unsent "
             f'text (rule: found word for word in the tab\'s last reply, no prompt sent since) — typing goes on')
    else:
        seen.pop(tab, None)
    with contextlib.suppress(OSError):
        jsave(_cleared_path(), seen)


def draft_watch(mgr, at=None, what=None, n=1, lane=None):
    """True when the tab's prompt holds unsent text (backends.prompt_state says 'drafted'). Opens/closes the tab's
    draft episode; `what`/`n` record a wake the draft holds back. `lane` = the lane's name when `mgr` is a lane tab
    (its resume waits: U4), else it is the manager tab. In a manager tab, the supervisor's own wake left unsent holds
    this round without an episode (_lost_enter), and a screen that cannot be read keeps an open episode open: 16 Dec
    20:50, the terminal app went down, the episode logged "gone; wakes go in now", nothing went in, and the same text
    started a new episode with a new clock two minutes later. (A lane tab's resume has its own tries and alerts.)"""
    at = time.time() if at is None else at
    state = backends.prompt_state(bk(mgr), mgr)
    _reply_rule(mgr, lane)
    if not lane and _lost_enter(mgr, at, state):
        return True
    text = backends.screen_draft_text(bk(mgr).read_screen(mgr)) if state == 'drafted' else None
    if state == 'unknown' and not lane and mgr in jload(_drafts_path(), {}):
        state = 'drafted'  # still held: the episode, its clock and what waits go on
    drafted = _draft_seen(mgr, state == 'drafted', at, what, n, lane, text=text)
    if what in ('lane', 'error') and not drafted:
        _COUNTED[mgr] = True
    return drafted


def _who(tab, ep):
    return f"lane {ep['lane']} (tab {tab})" if ep.get('lane') else f'manager tab {tab}'


def _excerpt(text):
    """The draft as the episode keeps it: blanks collapsed, its first DRAFT_SHOWN chars, `…` when cut."""
    text = ' '.join((text or '').split())
    return text[:DRAFT_SHOWN] + ('…' if len(text) > DRAFT_SHOWN else '') if text else None


def _said(ep):
    """The episode's draft in quotes, or '' when none was read (a refused paste over a screen that showed none)."""
    return f'"{ep["text"]}"' if ep.get('text') else ''


def _waiting(ep, at):
    return {k: w['n'] for k, w in (ep.get('waiting') or {}).items() if at - w.get('at', 0) < DRAFT_FRESH and w['n']}


def _waits_text(waiting):
    return ', '.join(t(_WAIT_KEYS.get(k, 'sup.wait_wake') + ('_one' if n == 1 else ''), n=n)
                     for k, n in sorted(waiting.items()))


def _draft_seen(mgr, drafted, at, what=None, n=1, lane=None, refused=None, join=False, text=None):
    """The episode bookkeeping. `drafted`: what the screen says. `refused`: True = the backend refused to type (a
    draft its screen does not show, R1: the episode stays open while the screen reads empty, and the caller may try
    again), False = typing went through (the episode is over). `join`: a refusal only joins an open episode (a paste
    can fail for other reasons). `text`: the draft as the screen shows it; the episode keeps its latest excerpt, so
    a false hold shows what held (16 Dec: a dim prompt suggestion held a manager tab for hours, unseen). Returns True
    only when the screen shows the draft (callers then type nothing)."""
    path = _drafts_path()
    eps = jload(path, {})
    ep = eps.get(mgr)
    if refused and join and not ep:
        return False
    if refused:
        drafted = None
    elif refused is False and ep:
        ep.pop('refused', None)
    hidden = bool(ep and ep.get('refused')) and refused is not False and not drafted
    if ep and (drafted or hidden or refused) and at - ep.get('seen', ep['since']) > DRAFT_FRESH:
        # not looked at for a while (a lane tab is only looked at while its lane is quiet): the text seen now may
        # be new, and the old episode's end was never seen — start over, so a new draft gets its line and alert
        eps.pop(mgr)
        ep, hidden, stale = None, False, True
    else:
        stale = False
    if not drafted and not refused and not hidden:
        if ep:
            eps.pop(mgr)
            w = _waiting(ep, at)
            slog(f"{_who(mgr, ep)}: the unsent text is gone (draft {(_said(ep) + ' ') if _said(ep) else ''}"
                 f"since {_hhmm(ep['since'])})"
                 + (f'; {_waits_text(w)} go in now' if w else ''))
        if ep or stale:
            with contextlib.suppress(OSError):
                jsave(path, eps)
        return False
    said = _excerpt(text) if drafted else None
    if not ep:
        ep = eps[mgr] = {'since': at, 'waiting': {}}
        if lane:
            ep['lane'] = lane
        if said:
            ep['text'] = said
        slog(f'{_who(mgr, ep)}: unsent text in its prompt' + (f' ({_said(ep)})' if said else '')
             + ' — nothing is typed over it; '
             + ('its resume waits' if lane else 'wakes wait') + ' until it is sent or cleared')
    elif said:
        ep['text'] = said  # the owner edited it: the latest words
    if refused:
        ep['refused'] = True
    ep['seen'] = at
    if what:
        ep.setdefault('waiting', {})[what] = {'n': n, 'at': at}
    w = _waiting(ep, at)
    if w and not ep.get('alerted') and at - ep['since'] >= DRAFT_ALERT:
        ep['alerted'] = at
        slog(f"ALERT {_who(mgr, ep)} blocked since {_hhmm(ep['since'])}"
             + (f' by {_said(ep)}' if _said(ep) else '') + ': the owner is told')
        key = 'sup.draft_alert_lane' if ep.get('lane') else 'sup.draft_alert'
        msg = t(key, tab=mgr, name=ep.get('lane'), at=_hhmm(ep['since']), waits=_waits_text(w))
        # the owner's words go after t(), which would turn an English "1 files are" in them into "1 file is"
        ap.notify(t('sup.prefix', text=msg) + (f" {t('sup.draft_said')} {_said(ep)}" if _said(ep) else ''))
    with contextlib.suppress(OSError):
        jsave(path, eps)
    return bool(drafted)


TAB_FILES_EVERY = 3600            # s between sweeps of the files a closed tab leaves in <state>/suggestions/
TAB_FILES_MAX_AGE = 14 * 86400    # a tab file no hook touched this long goes even when the backend cannot tell
TAB_FILES_MAX = 200               # files looked at per sweep (each gone-check may read the terminal's tab tree)


def forget_closed_tabs(mem, at):
    """A closed tab's own files go: `<state>/suggestions/<tab>.session.json` (the session and transcript the tab ran,
    for the reply rule) and `<tab>.txt` (its kept fork lines). One of each per tab id piled up for good (R7). Once
    an hour: a tab the backend says is gone loses them, and so does one whose files no hook touched for
    TAB_FILES_MAX_AGE (the reply rule then finds no reply: the text counts as typed, the safe answer). A tab that is
    there, or that the backend cannot tell about and is recent, keeps them. → the tab ids whose files went."""
    last = mem.get('~tabfiles') if isinstance(mem.get('~tabfiles'), dict) else {}
    if isinstance(last.get('at'), (int, float)) and at - last['at'] < TAB_FILES_EVERY:
        return []
    mem['~tabfiles'] = {'at': at}
    d = os.path.join(ap.STATE_DIR, 'suggestions')
    try:
        names = sorted(n for n in os.listdir(d) if not n.startswith('.') and not n.endswith('.tmp'))
    except OSError:
        return []
    tabs = {}
    for n in names[:TAB_FILES_MAX]:
        tab = n[:-len('.session.json')] if n.endswith('.session.json') else n[:-len('.txt')] if n.endswith('.txt') \
            else None
        if tab:
            tabs.setdefault(tab, []).append(os.path.join(d, n))
    now, gone = time.time(), []
    for tab, paths in sorted(tabs.items()):
        try:
            newest = max(os.path.getmtime(p) for p in paths)
        except OSError:
            continue
        if now - newest < TAB_FILES_MAX_AGE and tab_exists(tab) is not False:
            continue
        for p in paths:
            with contextlib.suppress(OSError):
                os.remove(p)
        gone.append(tab)
    if gone:
        slog(f"closed tabs: their prompt-suggestion files went ({', '.join(gone[:8])}"
             f"{' …' if len(gone) > 8 else ''})")
    return gone


def draft_lines(at=None):
    """One line per manager or lane tab whose unsent prompt text holds wakes back, for `supervisor status` and
    doctor."""
    at = time.time() if at is None else at
    out = []
    for mgr, ep in sorted(jload(_drafts_path(), {}).items()):
        w = _waiting(ep, at)
        if w:
            n = sum(w.values())
            key = 'sup.draft_lane_now' if ep.get('lane') else 'sup.draft_now' + ('_one' if n == 1 else '')
            out.append(t(key, tab=mgr, name=ep.get('lane'), at=_hhmm(ep['since']), n=n, waits=_waits_text(w))
                       + (f': {_said(ep)}' if _said(ep) else ''))
    return out


def tidy_manager(q, mem, at):
    """Clear the manager tab once it has sat unchanged MGR_IDLE s after a reply that ended "Safe to /clear"; then the
    context backstop for every registered manager (context_backstop)."""
    _idle_clear(q, mem, at)
    regs = managers(q)
    book = mem.get('~mctx')
    for tab in list(book) if isinstance(book, dict) else []:  # a tab that is no manager any more
        if not any(m['surface'] == tab for m in regs.values()):
            book.pop(tab)
    for repo, m in sorted(regs.items()):
        try:  # the legacy manager's own "Safe" verdict is _idle_clear's to clear, not a second /clear here
            context_backstop(m['surface'], manager_plan(repo, m, q), mem, at,
                             clear_safe=m['surface'] != q.get('manager_surface'))
        except Exception as e:
            report_error(f"manager context {m['surface']}", repr(e), at)


def _idle_clear(q, mem, at):
    mgr = q.get('manager_surface')
    if not mgr:
        return
    a = bk(mgr).read_screen(mgr)
    if a is None or draft_watch(mgr, at):  # the owner's unsent text: never cleared (one log line per episode)
        return
    t = mem.setdefault('~mgr', {})
    h = screen_hash(a)
    if t.get('h') != h:
        t.update(h=h, since=at)
        return
    if at - t['since'] >= MGR_IDLE and idle(mgr) and safe_to_clear(mgr) and clear_tab(mgr, at):
        t.clear()


# 19 Dec: a manager tab sat at ~300K tokens. Every reply ended "NOT safe to /clear — <lane> in flight", so it was
# never cleared, and every lane event added more. Now a manager idle MGR_IDLE s at a context of MGR_CTX or more gets
# ONE prompt (per session: a /clear starts a new one) to write what is only in its chat to its plan and end
# "Safe to /clear"; that answer is cleared after MGR_CTX_GRACE s. A "NOT safe" answer is the manager's call: one log
# line with its reason, and it is asked again only once its context grew MGR_CTX_STEP more. The episode lives in
# mem['~mctx'][tab] (saved with the supervisor memory), so a restart does not ask again.
NOT_SAFE_RE = re.compile(r'NOT\s+safe\s+to\s+/clear\s*[—–:-]+\s*(.+)')
ASK_PLACEHOLDER_RE = re.compile(r'NOT safe to /clear\s*[—–:-]+\s*(<[^<>]+>)')  # in sup.verdict_ask: its `<…>` slot


def is_ask_placeholder(why):
    """True when NOT-safe reason `why` is only the verdict ask's own `<…>` slot (any language), whole or cut off at a
    line end, with at most closing punctuation after it. Review: a real reason that starts with `<` stays a reason."""
    w = ''.join((why or '').split())
    for lang in i18n.STRINGS:
        m = ASK_PLACEHOLDER_RE.search(t('sup.verdict_ask', lang_=lang))
        slot = ''.join(m.group(1).split()) if m else ''
        if slot and (w == slot[:len(w)] or (w.startswith(slot) and not re.search(r'[^\W_]', w[len(slot):]))):
            return True
    return False


def last_verdict(a):
    """('Safe' | 'NOT safe' | None, the NOT-safe reason or None) of the last verdict line on screen `a`."""
    tail = reply_tail(a)
    found = verdicts(tail)
    if not found:
        return None, None
    why = NOT_SAFE_RE.findall(tail) if found[-1] == 'NOT safe' else []
    why = why[-1].strip() if why else None
    return found[-1], (None if why and is_ask_placeholder(why) else why)


def manager_context(tab):
    """(session id, context tokens or None) of manager tab `tab`, from the transcript its hooks recorded."""
    rec = ap.tab_session(tab)
    return rec.get('session'), (ap.transcript_context(rec['transcript']) if rec.get('transcript') else None)


def context_backstop(tab, plan, mem, at, clear_safe=True):
    """See above. `plan` is the manager's own plan file (manager_plan), or None. `clear_safe`: a big manager whose
    last verdict already says "Safe" is cleared here after MGR_IDLE (False: another step clears it)."""
    if not MGR_CTX or not tab:
        return
    a = bk(tab).read_screen(tab)
    if a is None or draft_watch(tab, at):  # never typed over or cleared over the owner's unsent text
        return
    book = mem.setdefault('~mctx', {})
    st = book.setdefault(tab, {})
    h = screen_hash(a)
    if st.get('h') != h:
        st.update(h=h, since=at)
        return
    sid, ctx = manager_context(tab)
    ep = st.get('ep') if isinstance(st.get('ep'), dict) else {}
    if not sid or ep.get('session') != sid:
        ep = {'session': sid} if sid else {}
    st['ep'] = ep
    if ep.get('cleared') or ctx is None or agent_state(tab) == 'shell':
        return
    verdict, why = last_verdict(a)
    still = at - st['since']
    if ep.get('asked'):
        if h != ep.get('h') and verdict == 'Safe':
            if still >= MGR_CTX_GRACE and idle(tab) and clear_tab(tab, at):
                ep['cleared'] = at
                slog(f'manager {tab} cleared after its context prompt ({ctx // 1000}K)')
            return
        if h != ep.get('h') and verdict == 'NOT safe' and not ep.get('said'):
            ep['said'] = why or '-'
            slog(f'manager {tab} keeps its chat ({ctx // 1000}K): NOT safe to /clear — {why or "(no reason given)"}')
        if ctx < ep['asked'] + MGR_CTX_STEP:
            return
    elif ctx < MGR_CTX:
        return
    if still < MGR_IDLE or not idle(tab):
        return
    if verdict == 'Safe':  # its own verdict already allows it
        if clear_safe and clear_tab(tab, at):
            ep['cleared'] = at
            slog(f'manager {tab} cleared at {ctx // 1000}K (Safe to /clear)')
        return
    where = plan or f'your plan file (none is registered: {no_plan_hint(tab)})'
    prompt = t('sup.ctx_prompt', lang_='en', k=ctx // 1000, plan=where) + ' ' + t('sup.verdict_ask', lang_='en')
    if not bk(tab).paste(tab, prompt):
        _draft_seen(tab, None, at, refused=True, join=True)
        return
    _draft_seen(tab, False, at, refused=False)
    with contextlib.suppress(OSError):  # its text, so a lost Enter is not taken for the owner's draft (_lost_enter)
        jsave(_typed_path(), {**jload(_typed_path(), {}), tab: {'text': prompt, 'at': at}})
    ep.update(asked=ctx, at=at, h=h)
    ep.pop('said', None)
    slog(f'manager {tab} asked to write its chat down and end "Safe to /clear" ({ctx // 1000}K context)')


def context_lines(q):
    """`supervisor status`: each manager's context and its last verdict (nothing for an unreadable transcript)."""
    out = []
    for _repo, m in sorted(managers(q).items()):
        tab = m['surface']
        ctx = manager_context(tab)[1]
        if ctx is None:
            continue
        verdict, why = last_verdict(bk(tab).read_screen(tab))
        tail = (t('sup.ctx_safe') if verdict == 'Safe' else t('sup.ctx_not_safe', why=why or '-')
                if verdict == 'NOT safe' else t('sup.ctx_no_verdict'))
        out.append(t('sup.ctx_now', tab=tab, k=ctx // 1000) + ' · ' + tail)
    return out


CHECKING = ap.CHECKING  # doing labels of nightlane's own work, not the agent's


def nightlane_checking(st, at):
    """nightlane itself is working for this lane (tick checks, the final full Verify-all, a review round: core.set_doing),
    started under DOING_CAP ago. Its tab sits at an idle prompt meanwhile and its log is quiet for the whole suite.
    13 Dec: a lane in its final check since 05:16 had its manager nudged "nothing has run for 15 min" at 05:44."""
    d = st.get('doing')
    if not isinstance(d, dict) or not str(d.get('short') or '').startswith(CHECKING):
        return False
    try:
        t0 = dt.datetime.fromisoformat(str(d.get('since'))).timestamp()
    except ValueError:
        return False
    return 0 <= at - t0 < DOING_CAP


def lane_sign(s, st, mem, at):
    """Does lane s count its repo busy for the idle-manager nudge? A sign name: a start is pending, or a
    running/stalled lane is working — a reply running (working footer, background wait, the API retry loop, a
    command gaining CPU), a sign of life within MGR_NUDGE, a resume sent within MGR_NUDGE, or a tab that cannot be
    read (never guessed idle). A running/stalled lane quiet at an idle prompt returns its last sign of life (a
    timestamp: when its quiet spell began); any other lane None. A `nightlane land` of the lane holding or waiting
    for a test slot counts whatever its status ('land <branch> (checking)'; 18 Dec: a manager was nudged "nothing has
    run for 376 min" during two lands). `supervisor status` shows the sign's name. A turn killed by an API error
    (failed_turn) is no sign of life.
    12 Dec: a lane whose turn had died sat idle 30+ min while "running", and its manager was never nudged."""
    m = mem.get(s) if isinstance(mem.get(s), dict) else {}
    if m.get('pending'):
        return 'start pending'
    from nightlane import slots
    try:  # `nightlane land` checking (or queued for) this lane's merge counts whatever the lane's status
        land = slots.lane_land(s, st)
    except (OSError, ValueError, TypeError):  # an unreadable slot folder: the other signs as before
        land = None
    if land:
        return f'land {land[1]} ({land[0]})'
    if st.get('status') not in ('running', 'stalled'):
        return None
    if isinstance(m.get('last_resume'), (int, float)) and at - m['last_resume'] < MGR_NUDGE:
        return 'resume sent'
    if nightlane_checking(st, at):
        return 'nightlane checking'
    seen = st.get('stopfail', {}).get('ts', 0) if failed_turn(st) else last_activity(s, st)
    if not failed_turn(st) and at - seen < MGR_NUDGE:
        return 'sign of life'
    b = bk(s)
    kind = b.turn_state(s)
    if kind:
        return 'reply running'
    tl = turnlog.read(st, at)
    if tl and tl.get('retrying_since'):  # Claude Code's API retry loop shows no working footer
        return 'API retry'
    if busy_command(s, st, mem.setdefault(s, m), at):
        return 'busy command'
    if kind is None and b.readiness(s, st.get('workspace')) in (None, 'busy'):
        return 'tab unreadable'  # cannot tell what the tab does: keep the old rule
    return seen


# reply_tail already drops the nudge's own `Reply "nothing can start" …` (any wrap); the lookbehind only skips a reply
# that quotes the phrase instead of saying it.
NOTHING_RE = re.compile(r'(?<!")\bnothing can start\b', re.I)


def said_nothing_can_start(tab):
    """The manager's reply after nightlane's last prompt (reply_tail, the same scope safe_to_clear reads its verdict
    in) says "nothing can start". A "nothing can start" above that prompt, or in the nudge itself, is no reply."""
    try:
        a = bk(tab).read_screen(tab)
    except Exception:
        return False
    return a is not None and bool(NOTHING_RE.search(reply_tail(a)))


def plans_changed(repo):
    """Newest mtime of a plan/goal file under <repo>/.claude/plans (0: none, or no repo)."""
    newest = 0
    if not repo:
        return newest
    for d, _, files in os.walk(os.path.join(repo, '.claude', 'plans')):
        for f in files:
            with contextlib.suppress(OSError):
                newest = max(newest, os.path.getmtime(os.path.join(d, f)))
    return newest


PLAN_DIRS = ('.claude/', 'docs/private/')  # a commit touching only these is a plan edit, not code
FRUITLESS_REST = 2  # this many nudges in a row with nothing following → the manager rests


def code_commit_since(repo, sha):
    """A commit after sha in repo touches a file outside PLAN_DIRS: True/False; None when repo or sha is not usable
    (no git repo: nothing tells code from a plan edit). One git call."""
    if not repo or not sha:
        return None
    out = ap.git_out(['log', '--format=', '--name-only', f'{sha}..HEAD'], repo)
    if out is None:
        return None
    return any(f and not f.startswith(PLAN_DIRS) for f in out.splitlines())


def owner_decided(repo):
    """When the owner last decided (`nightlane suggest approve|skip`) a suggestion for this repo's project (0: never).
    A close (`suggest done`, a CLOSED line) is housekeeping, not a decision: it never judges or lifts a nudge."""
    if not repo:
        return 0
    try:
        from nightlane import ask
        items = ask._sload()['items']
    except Exception:
        return 0
    want, newest = os.path.realpath(repo), 0
    for x in items:
        if x.get('decided') and x.get('status') != 'closed' and x.get('project') and \
                os.path.realpath(str(x['project'])) == want:
            with contextlib.suppress(TypeError, ValueError):
                newest = max(newest, ts(str(x['decided'])))
    return newest


def fruitful(e, repo, ended, code):
    """Did the last nudge lead to anything: a lane of the repo ended, a code commit landed (code(): the one cached
    git answer) or the owner decided a suggestion for the project since it went out? (A lane that started or worked
    ended the spell already.)"""
    if (ended or 0) > e['last'] or owner_decided(repo) > e['last']:
        return True
    return bool(code())


def week_held(at):
    """`(used, resets_at)` while the account's 7-day window is at or over WEEKLY_HOLD % with its reset still ahead
    (statusline.weekly_held, a snapshot of any age), else None. Held: the idle nudge types nothing and the end and
    dated-wait wakes say a restart now uses up the rest of the week. Running lanes are not touched (--max-weekly).
    20 Dec: the week sat at 95–99 % from 01:38 to its 16:00 reset and every nudge reply spent more of it."""
    return statusline.weekly_held(WEEKLY_HOLD, ap.STATE_DIR, at)


def week_when(until, at):
    """The reset as HH:MM, with the day in front when it is not today."""
    d = dt.datetime.fromtimestamp(until)
    return f'{d:%H:%M}' if d.date() == dt.datetime.fromtimestamp(at).date() else f'{d:%a %d %b %H:%M}'


def week_note(at):
    """One sentence for a wake that asks for a restart while the week is held; '' otherwise."""
    held = week_held(at)
    return (f" The account's 7-day window is at {held[0]:.0f} % until {week_when(held[1], at)}: a restart now uses up "
            f"the rest of the week, so wait for the reset unless the owner says otherwise." if held else '')


def nudge_due(e, repo, ended, at):
    """When the next nudge of a quiet spell is due. First: MGR_NUDGE after the spell began. Then the gap doubles
    from MGR_NUDGE (15, 30, 60 min) up to MGR_NUDGE_CAP (2 h). When the next step is due and the manager sits idle,
    the last nudge is judged once: a reply saying "nothing can start" rests it at once (rest True); otherwise a
    nudge nothing followed (no lane ended, no code commit, no owner decision: `fruitful`) counts, and
    FRUITLESS_REST of them in a row rest it (rest 'fruitless') — decided from what the nudge led to, not from its
    wording. A rested manager is asked again MGR_NUDGE after a lane of its repo ends, a code commit lands, the owner
    decides a suggestion for its project or (phrase rest only) a plan file changes; else after MGR_REST (4 h).
    The screen is read only while the manager sits idle:
    13 Dec review — read mid-reply, the "nothing can start" still being written was missed and cached as no rest.
    A change counts only after that read (rest_at): its own reply to the nudge often edits a plan file first.
    13 Dec: a manager answered every nudge "nothing is executable by me" plus a plan commit and was nudged six times.
    13 Dec review: a refused wake (an owner draft) re-read the same nudge each tick and counted it again, so one
    fruitless nudge rested the manager; a nudge now counts once (e['judged'] is the nudge it was counted for)."""
    if 'last' not in e:
        return e['since'] + MGR_NUDGE
    seen = {}  # one `git log` per call: judging the nudge and checking for a lift ask the same question

    def code():
        if 'v' not in seen:
            seen['v'] = code_commit_since(repo, e.get('head'))
        return seen['v']
    due = e['last'] + min(MGR_NUDGE * 2 ** max(e.get('step', 1) - 1, 0), MGR_NUDGE_CAP)
    if 'rest' not in e:
        if at < due or idle(e['tab']) is not True:  # mid-reply: its answer is not on the screen yet, read it later
            return due
        e['rest'] = said_nothing_can_start(e['tab'])
        e.setdefault('rest_at', at)  # kept across a refused wake: a change seen since the first read still lifts
        if not e['rest'] and e.get('head'):  # a git repo: judge the nudge by what followed it
            if fruitful(e, repo, ended, code):
                e['fruitless'] = 0
            elif e.get('judged') != e['last']:  # a nudge counts once, however often a refused wake re-reads it
                e['fruitless'] = e.get('fruitless', 0) + 1
            e['judged'] = e['last']
            if e.get('fruitless', 0) >= FRUITLESS_REST:
                e['rest'] = 'fruitless'
    if not e['rest']:
        return due
    since = e.get('rest_at', e['last'])
    changes = [c for c in (ended, owner_decided(repo)) if c and c > since]
    if e['rest'] is True:
        changes += [c for c in (plans_changed(repo),) if c and c > since]
    if 'code_at' not in e and code():
        e['code_at'] = at  # a commit carries no time on the supervisor's clock: count it from when it was seen
    if 'code_at' in e:
        changes.append(e['code_at'])
    return min([e['last'] + MGR_REST] + [c + MGR_NUDGE for c in changes])


# A manager that finishes a suggestion writes `CLOSED: s<n> — <sha>` (or `— <reason>`) in its hand-off file
_CLOSED = re.compile(r'\bCLOSED[*`]*:[*`\s]*(s\d+)\b')
PLAN_NOTE_MAX = 200


def closed_lines(text):
    """[(sid, sha, reason)] for each `CLOSED: s<n> …` in a plan's text, several on one line too: the words after the
    id (a `(what it was)` and the dash skipped) up to `;`, the next CLOSED or the line's end; a first word that is a
    commit is the sha (ask.close_note), the rest the reason."""
    from nightlane import ask
    out = []
    for line in text.splitlines():
        hits = list(_CLOSED.finditer(line))
        for i, h in enumerate(hits):
            note = line[h.end():hits[i + 1].start() if i + 1 < len(hits) else len(line)].split(';')[0]
            note = re.sub(r'^\s*\([^)]*\)', '', note).strip().lstrip('—–-:=*` ').strip().rstrip('*` ')
            sha, reason = ask.close_note(note.split())
            out.append((h.group(1), sha, (reason or '')[:PLAN_NOTE_MAX] or None))
    return out


def close_planned(q, mem, at):
    """Each registered manager's hand-off file closes the open suggestions of its own project it names in a
    `CLOSED: s<n> — <sha|reason>` line: once each, one log line each. A file is read again only when it changed
    (mem `~plans`: its stat and the ids it named); an id acts only the first time it shows up in that file, so a
    line written before a suggestion with that id existed never closes it. One of another project, or one the owner
    decided, is left alone."""
    from nightlane import ask
    old = mem.get('~plans') if isinstance(mem.get('~plans'), dict) else {}
    plans = {}
    for repo, m in managers(q).items():
        path = m.get('handoff')
        try:
            st = os.stat(path)
        except (OSError, TypeError):
            continue
        rec = old.get(path) if isinstance(old.get(path), dict) else {}
        sig = [st.st_mtime_ns, st.st_size]
        plans[path] = rec
        if rec.get('sig') == sig:
            continue
        try:
            with open(path, errors='replace') as f:
                text = f.read()
        except OSError:
            continue
        seen, retry = set(rec.get('seen') or []), False
        for sid, sha, reason in closed_lines(text):
            if sid in seen:
                continue
            try:
                ask.close(sid, sha, reason, at=dt.datetime.fromtimestamp(at), project=repo)
            except LookupError:  # unknown, another project's, or decided already
                pass
            except Exception as e:
                retry = True  # read again next tick
                report_error(f'suggestion close {sid}', repr(e), at)
                continue
            else:
                slog(f"suggestion {sid} closed — {sha or reason or '(no note)'} (CLOSED line in {path})")
            seen.add(sid)
        plans[path] = {'sig': None if retry else sig, 'seen': sorted(seen, key=lambda s: int(s[1:]))}
    mem['~plans'] = plans


def manager_tabs(q):
    """Every registered manager tab (per-repo registrations and the single older one)."""
    tabs = [m['surface'] for m in managers(q).values()]
    if (q or {}).get('manager_surface') and q['manager_surface'] not in tabs:
        tabs.append(q['manager_surface'])
    return tabs


def resume_failed_managers(q, mem, at, slept=False):
    """16 Dec (owner: "continue after an 'api error' or 'err connection refused'"): a manager tab whose reply ended
    on an API/network error (core.manager_fail, written by hook-stopfail) gets ONE short "continue" typed in, after
    STALL_GRACE, with the lane path's backoff (stopfail_next), probe (stopfail_net_wait) and alerts (stopfail_told).
    Never a /clear (its context is its work), never into a shell or over a draft, only at an idle prompt; one try
    per failure (a continue that fails again is the next failure). Billing / sign-in / usage limits: one alert,
    nothing typed (a usage limit with a readable reset: the mark goes at the reset and the idle nudge resumes).
    After MAX_RESUMES failures in a row: one alert naming the error, nothing more typed. A tool use
    ends the run (core.clear_manager_fail); a continue answered without a new failure ends it here. Nothing is typed
    on a tick after the Mac slept (`slept`): with the lid closed that is a dark wake of a few seconds, and a continue
    typed there dies again ("went to sleep mid-response") and uses up a try."""
    book = mem.setdefault('~mgrfail', {})
    tabs = manager_tabs(q)
    for gone in set(book) - set(tabs):
        book.pop(gone)
    for tab in tabs:
        f = ap.manager_fail(tab)
        if not f or not isinstance(f.get('ts'), (int, float)):
            book.pop(tab, None)
            continue
        m = book.get(tab)
        if not isinstance(m, dict) or m.get('since') != f.get('since'):
            m = book[tab] = {'since': f.get('since')}
        name, sfn = f'manager tab {tab}', int(f.get('n') or 1)
        why = f"{f.get('error')}: {str(f.get('raw') or '')[:160]}"
        m['show'] = ('wait', f['ts'] + STALL_GRACE)  # what `supervisor status` says (nudge_lines)
        if f.get('blocking'):
            until = f.get('until')
            if isinstance(until, (int, float)) and at >= until:  # the usage limit reset: the idle nudge owns it again
                ap.clear_manager_fail(tab, 'the usage limit reset')
                book.pop(tab, None)
                continue
            m['show'] = ('limit', until) if isinstance(until, (int, float)) else ('owner', None)
            alert(m, f"stopfail-block:{name}:{f.get('since')}", t('sup.mgr_stopfail_block', tab=tab, why=why[:120]),
                  f'{name}: its reply failed on {why}; that needs the owner (billing, sign-in or usage limit), '
                  f'so nothing is typed into it.', wake=False)
            continue
        stopfail_told(m, name, f, sfn)
        if at - f['ts'] < STALL_GRACE:
            continue
        if m.get('tried') == sfn:  # the continue for this failure went in and no new failure came back
            m['show'] = ('sent', m.get('tried_at'))
            if at - m.get('tried_at', at) >= STALL_GRACE and idle(tab) is True:
                ap.clear_manager_fail(tab, 'the continue was answered')
                book.pop(tab, None)
            continue
        if slept:
            continue
        if stopfail_net_wait(m, name, name, f, sfn, at - f['ts'], f.get('net'), 'mgr'):
            m['show'] = ('api', None)
            continue
        if at < m.get('next', 0):
            m['show'] = ('wait', m['next'])
            continue
        if sfn >= MAX_RESUMES:
            m['show'] = ('stopped', None)
            alert(m, f"resume:{name}:{f.get('since')}", t('sup.mgr_stopfail_stop', tab=tab, n=sfn, why=why[:120]),
                  f'{name}: its reply failed {sfn} times in a row ({why}); not resumed again. Check the network or '
                  f'proxy, then type "continue" in it.', wake=False)
            continue
        if agent_state(tab) == 'shell' or draft_watch(tab, at, 'resume') or idle(tab) is not True:
            m['show'] = ('prompt', None)
            continue
        text = t('sup.mgr_continue', lang_='en', error=f.get('error'), n=sfn)
        if not bk(tab).paste(tab, text):
            _draft_seen(tab, None, at, refused=True, join=True)
            continue
        _draft_seen(tab, False, at, refused=False)
        m.update(tried=sfn, tried_at=at, next=stopfail_next(at, sfn), show=('sent', at))
        slog(f"manager {tab} resumed after reply failure {sfn} ({why[:160]})")


def nudge_idle_managers(q, mem, at, all_lanes):
    """A manager whose repo has had no lane working or starting for MGR_NUDGE s is woken: start the next lane its
    plan allows (an owner question is no reason to idle: build the default, or pull backlog code), close finished
    tabs, and put what waits on the owner in one list. Still nothing working? Asked again with backoff (15, 30, 60
    min, then every 2 h; see nudge_due); a reply "nothing can start" rests it until something changes. A lane of its
    repo working resets the spell, and so does a command in the manager's own tab gaining CPU (a release, a hand-run
    suite, a build; see manager_command) or waiting for or holding a test slot (a release queued for one) until it
    has been busy MGR_CMD_CAP s (NIGHTLANE_SUP_MGR_CMD_CAP): past that cap it no longer counts, and the nudge names
    it. At most one prompt per backoff step, never one per tick.
    8 Dec: the owner found three managers sitting idle with their lanes finished hours earlier; only a lane's end woke
    a manager, so once a manager answered that wake and stopped, nothing ever asked it again.
    12 Dec: a manager nudged once answered, idled, and was never asked again ("keep managing please")."""
    regs = managers(q)
    if not regs and q.get('manager_surface'):
        regs = {None: {'surface': q['manager_surface'], 'handoff': q.get('handoff') or None}}
    if not regs:
        mem.pop('~mgrstat', None)
        return
    held, was = week_held(at), mem.get('~weekhold')
    if held and not was:
        slog(f"weekly hold on: the week is at {held[0]:.0f} % until {week_when(held[1], at)}; "
             f"no idle nudge until the reset (NIGHTLANE_SUP_WEEKLY_HOLD={WEEKLY_HOLD:g})")
    elif was and not held:
        slog('weekly hold off: the idle nudge runs on its schedule again')
    if held:
        mem['~weekhold'] = list(held)
    else:
        mem.pop('~weekhold', None)
    busy, quiet, ended, rows = {}, {}, {}, []
    for s, st in all_lanes:
        tab = (route(q, st) or {}).get('surface')
        with contextlib.suppress(TypeError, ValueError):
            if st.get('finished_at'):
                ended[tab] = max(ended.get(tab, 0), ts(st['finished_at']))
        sign = lane_sign(s, st, mem, at)
        if isinstance(sign, str):
            busy.setdefault(tab, [s, sign])
        elif isinstance(sign, (int, float)):  # a "running" lane gone quiet: the quiet spell started at its last sign
            quiet[tab] = max(quiet.get(tab, 0), sign)
    n = mem.setdefault('~nudge', {})
    seen = mem.setdefault('~mgrstat', {})  # what `supervisor status` shows per manager
    cmds = mem.setdefault('~mgrcmd', {})  # manager_command's last read per manager tab
    for gone in set(seen) - {r['surface'] for r in regs.values()}:  # a manager no longer registered
        seen.pop(gone)
    for gone in set(cmds) - {r['surface'] for r in regs.values()}:
        cmds.pop(gone)

    def table():  # the process table at most once per tick, however many managers look at it
        if not rows:
            rows.append(proctree.table())
        return rows[0]
    for repo, m in regs.items():
        tab = m['surface']
        mc = None if tab in busy else manager_command(tab, mem, at, table)
        if mc and not mc[1]:  # 19 Dec: a release's suite in the manager's own tab got it nudged "nothing has run"
            busy[tab] = [None, f'manager command {mc[0]}']
        row = seen[tab] = {'repo': repo, 'at': at, 'last': (seen.get(tab) or {}).get('last'), 'busy': busy.get(tab)}
        if mc and mc[1]:  # the cap this supervisor applied, for `supervisor status` (another process, maybe another env)
            row['cmd_cap'] = [mc[0], MGR_CMD_CAP]
        if tab in busy:
            n.pop(tab, None)
            continue
        if ap.manager_fail(tab):  # its failed reply owns the tab (resume_failed_managers); a new spell after it
            n.pop(tab, None)
            row.update(since=at, due=None, rest=False, failed=True)
            continue
        e = n.setdefault(tab, {'since': min(at, quiet.get(tab) or at)})
        e['tab'] = tab
        if 'done' in e:  # a record from before the backoff: its one nudge counts as the first step
            e.update(last=e.pop('done'), step=1)
        if held:  # nothing typed, no step, no nudge judged; the spell keeps its start, so the reset nudges at once
            row.update(since=e['since'], due=held[1], rest=e.get('rest') or False, held=[*held, WEEKLY_HOLD])
            continue
        due = nudge_due(e, repo, ended.get(tab), at)
        row.update(since=e['since'], due=due, rest=e.get('rest') or False)  # True: the phrase; 'fruitless'
        if at < due:
            continue
        where = f'in {repo} ' if repo else ''
        own = (f"Your own tab's command {mc[0]} has been busy past the {cap_text(MGR_CMD_CAP)} cap, so it no longer "
               f"counts as work: stop it if it is stuck or forgotten. " if mc and mc[1] else '')  # it sees it running
        text = (f"nothing has run {where}for {int((at - e['since']) // 60)} min. {own}Start the next lane your plan "
                f"allows now; close finished lane tabs whose hand-off is recorded. An open owner question does not "
                f"block code: build the safe default behind an off switch and leave only the go-live to the owner, "
                f"or start code work from the parked backlog. Only a push, deploy, secret or payment may wait. "
                + NOTHING_ASK)
        head = ap.head_sha(repo) if repo else None  # before the prompt: what follows the nudge is judged from here
        if wake_manager(tab, text, dict(q, handoff=manager_plan(repo, m, q))):
            e.update(last=at, step=e.get('step', 0) + 1, head=head)
            e.pop('rest', None), e.pop('rest_at', None), e.pop('code_at', None)
            row.update(last=at, due=nudge_due(e, repo, ended.get(tab), at), rest=False)
        else:  # the prompt did not get there: read its reply again next tick, never act on a stale "no rest"
            e.pop('rest', None)  # rest_at and the fruitless count stay: the same nudge is re-read, not counted again


def nudge_lines(mem=None, at=None):
    """`supervisor status`, one line per manager the last tick looked at: why its repo counts busy (which lane,
    which sign), or how long nothing has run; when it was last nudged and when the next nudge is due; a resting
    manager says why (its "nothing can start" reply, or FRUITLESS_REST nudges that changed nothing) and what lifts it."""
    mem = jload(MEM, {}) if mem is None else mem
    at = time.time() if at is None else at
    hm = lambda x: dt.datetime.fromtimestamp(x).strftime('%H:%M') if isinstance(x, (int, float)) else '-'
    out = []
    for tab, r in sorted((mem.get('~mgrstat') or {}).items()):
        if not isinstance(r, dict):
            continue
        f = ap.manager_fail(tab) if r.get('failed') else None
        if f:  # 16 Dec: its failed reply owns the tab (resume_failed_managers); no nudge is due meanwhile
            out.append(f"  nudge {tab}{' · repo ' + r['repo'] if r.get('repo') else ''} · "
                       f"{mgrfail_line(f, (mem.get('~mgrfail') or {}).get(tab), hm)}")
            continue
        if r.get('busy'):
            sign = str(r['busy'][1])
            now = (f'busy: {sign}' if sign.startswith('land ') or r['busy'][0] is None
                   else f"busy: lane {r['busy'][0]} ({sign})")
            nxt = 'none while busy'
        else:
            now = f"nothing working for {max(int((at - r.get('since', at)) // 60), 0)} min"
            if r.get('cmd_cap'):
                cc = r['cmd_cap'] if isinstance(r['cmd_cap'], list) else [r['cmd_cap'], MGR_CMD_CAP]  # older: a name
                now += f" (manager command {cc[0]} busy past the {cap_text(cc[1])} cap)"
            nxt = hm(r.get('due'))
            if isinstance(r.get('held'), list) and len(r['held']) == 3:
                u, until, level = r['held']
                # the next nudge is the reset; say its day when it is not today, and say the time once
                nxt = (f"{week_when(until, at)} (held: the week is at {u:.0f} % until then, "
                       f"NIGHTLANE_SUP_WEEKLY_HOLD={level:g})")
            elif r.get('rest') == 'fruitless':
                nxt = (f'{nxt} (resting: {FRUITLESS_REST} nudges changed nothing; lifts on a lane, a code commit, '
                       f'an owner decision or at {nxt})')
            elif r.get('rest'):
                nxt += ' (resting: said "nothing can start")'
        out.append(f"  nudge {tab}{' · repo ' + r['repo'] if r.get('repo') else ''} · {now} · "
                   f"last nudge {hm(r.get('last'))} · next {nxt}")
    return out


def mgrfail_line(f, m, hm):
    """`supervisor status` for a manager whose reply failed: the error, how many in a row, and what happens next."""
    n = int(f.get('n') or 1)
    kind, when = (m or {}).get('show') or ('wait', (f.get('ts') or 0) + STALL_GRACE)  # not ticked yet: the grace
    nxt = {'owner': 'needs you (billing, sign-in or usage limit); nothing is typed',
           'limit': f'usage limit until {hm(when)}; nothing is typed, the idle nudge takes over after it',
           'api': 'waiting for the API (resumed once it answers)',
           'stopped': f'not resumed again after {n} failures; type "continue" in it',
           'prompt': 'next try once its prompt is idle (no draft, not a shell)',
           'sent': f'continue typed at {hm(when)}, waiting for its reply',
           'wait': f'next try {hm(when)}'}.get(kind, f'next try {hm(when)}')
    return f"reply failed: {f.get('error')} ({n} in a row) · {nxt}"


def manager_alive(q=None):
    """A registered manager tab still exists ("cannot tell" counts as there): the supervisor stays up for it."""
    q = jload(QUEUE, {}) if q is None else q
    tabs = {m['surface'] for m in managers(q).values()} | ({q['manager_surface']} if q.get('manager_surface') else set())
    return any(tab_exists(t) is not False for t in tabs)


def begin(s, m, at, entry):
    """Start a goal in tab s: /clear, then the same first prompt the launchers use. Confirmed on a later tick."""
    until = (dt.datetime.fromtimestamp(at) + dt.timedelta(hours=entry.get('hours', 12))).strftime('%H:%M')
    flags = ''.join(' ' + shlex.quote(w) for w in start_words(entry))  # --allow-push etc., as queued
    prompt = (f"Run this command: `python3 {NIGHTLANE} start {entry['goal']} --until {until} "
              f"--max-cycles {entry.get('max_cycles', 30)}{flags}`, "
              f"then read that goal file and do cycle 1: ONE unit (the first unticked one), following its HARD RULES, "
              f"write the progress file, and end the reply with NIGHTLANE: CONTINUE or NIGHTLANE: DONE.")
    bk(s).send_text(s, '/clear', submit=True)
    time.sleep(CLEAR_WAIT)
    if entry.get('model'):  # the tab's agent session goes on after /clear: switch its model first
        bk(s).send_text(s, f"/model {entry['model']}", submit=True)
        time.sleep(CLEAR_WAIT)
    ok = bk(s).paste(s, prompt)
    prev = m.get('pending') or {}
    m['pending'] = {**entry, 'ts': at, 'tries': prev.get('tries', 0) + 1}
    slog(f"START {os.path.basename(entry['goal'])} in {s} (try {m['pending']['tries']}, typed={'yes' if ok else 'REFUSED'})")


def conclude(s, st, m, at, reason):
    name = os.path.basename(st['goal'])
    hp = handoff.pointer(st)
    m['handled'] = st.get('finished_at') or st['deadline']
    g = goal_facts(st['goal'])
    left = g['actionable']
    if reason == 'stopped by command':
        return
    # a lane blocked on --allow-push would hit the same guard again: no restart, the blocked alert below
    if left and not reason.startswith(('model reported DONE', 'blocked: needs --allow-push')):
        done = m.setdefault('restarts', {})
        if done.get(st['goal'], 0) < MAX_RESTARTS:
            if quarantine_gate(s, st, m, at, name, 'a budget restart'):
                return
            done[st['goal']] = done.get(st['goal'], 0) + 1
            # the same lane again: it keeps its own start flags (--allow-push included: it was given to this lane)
            own = {k: st[k] for k, _, _ in START_FLAGS if st.get(k)}
            begin(s, m, at, {'goal': st['goal'], 'hours': 10, 'max_cycles': st.get('max_cycles', 25), **own})
            return
        alert(m, f'budget:{name}', t('sup.budget', name=name, n=MAX_RESTARTS, left=left),
              f'{name} used its budget {MAX_RESTARTS + 1} times and still has {left} open units ({reason}); not restarted.' + hp)
        return
    if not left and g['blocked']:
        qs = owner_questions(g) or 'dependency'
        alert(m, f'owner:{name}:{m["handled"]}', t('sup.owner', name=name, n=g['blocked'], qs=qs),
              f'{name} stopped with {g["blocked"]} BLOCKED units waiting on the owner — {qs}; its chain is on hold.' + hp,
              st=st, head=t('cmux.waiting', n=g['blocked']), asks=True)
        return
    if left:
        alert(m, f'blocked:{name}:{m["handled"]}', t('sup.blocked', name=name, left=left),
              f'{name} reported DONE with {left} open units — blocked or needs a decision; its chain is on hold.' + hp,
              st=st, asks=True)
        return
    nxt = pop_next(s)
    if nxt:
        chain_start(s, st, m, at, nxt)
        return
    alert(m, f'chain-end:{name}:{m["handled"]}', t('sup.chain_end', name=name),
          f'{name} finished with every unit closed and its chain is empty.' + hp, st=st)


def chain_start(s, st, m, at, nxt):
    """Start queued entry `nxt` in tab s after lane `st` finished there. The tab's agent session goes on after
    /clear, so its model and permission mode carry over by themselves; with no --max-agents the entry keeps the
    earlier lane's (a cap: safe to keep), never its --allow-push, --pr or --no-review. A --permission-mode other
    than the one the tab's agent runs with (or one nightlane cannot tell) cannot be switched in place and is never
    raised by typed keys: nothing is typed, the entry leaves the chain and the manager gets its `nightlane run`.
    The goals queued after it leave with it (that tab would start none of them), each with its `supervisor queue`
    line for the new lane's tab, so the manager can rebuild the chain in its order."""
    if nxt.get('max_agents') is None and st.get('max_agents'):
        nxt = dict(nxt, max_agents=st['max_agents'])
    want, have = nxt.get('permission_mode'), st.get('permission_mode')
    if not want or want == have:
        begin(s, m, at, nxt)
        return
    with queue_locked() as q:
        rest = q['chains'].get(s) or []
        q['chains'][s] = []
    name = os.path.basename(nxt['goal'])
    runs = f'runs in {have} mode' if have else 'runs in a mode nightlane cannot tell'
    where = st.get('worktree') or st.get('repo') or (st.get('launch') or {}).get('cwd')  # where the tab worked
    names = ', '.join(os.path.basename(e['goal']) for e in rest)
    more = (f" The {len(rest)} goal(s) queued after it left the chain with it ({names}): that tab starts none of them. "
            f"Once it runs, queue them after its tab (TAB: the tab `nightlane run` opened) in this order: "
            + '; '.join(f'`{queue_line(e)}`' for e in rest) + '. A goal not queued again does not run.') if rest else ''
    alert(m, f'chain-mode:{name}:{m["handled"]}',
          t('sup.chain_mode', name=name, mode=want) + (' ' + t('sup.chain_mode_rest', n=len(rest), names=names) if rest else ''),
          f"{name} was queued after {os.path.basename(st['goal'])} in tab {s} with --permission-mode {want}, but "
          f"that tab's agent {runs}; nothing was typed and it left the chain. Start it with `{run_line(nxt, where)}`."
          + more, st=st)


def handle(s, st, m, q, at, hold=None, woke=0, deliver=True):
    act(s, st, m, q, at, hold, woke)
    if deliver and m.get('wake'):
        deliver_wake(s, m, q, st)


def resume_cwd(st):
    """A directory that exists for a `nightlane resume` child: the lane's repo, its launch cwd, then $HOME.
    The launch cwd is `launch.cwd` in a tab lane (core.launch_record) and top-level `cwd` in a headless one.
    The supervisor's own cwd may be gone (a removed worktree): a child started there printed
    `shell-init: getcwd: cannot access parent directories` on every resume (issue #1)."""
    st = st if isinstance(st, dict) else {}
    launch = st.get('launch') if isinstance(st.get('launch'), dict) else {}
    for d in (st.get('repo'), launch.get('cwd'), st.get('cwd'), os.path.expanduser('~')):
        if isinstance(d, str) and d and os.path.isdir(d):
            return d
    return '/'


def run_resume(s, name, why, crash_at=None):
    env = dict(os.environ, CMUX_SURFACE_ID=s)
    if crash_at:  # after a terminal crash, a cut cycle's resume prompt says so
        env[ap.CRASH_ENV] = str(int(crash_at))
    r = subprocess.run([sys.executable, NIGHTLANE, 'resume'], env=env, capture_output=True, text=True,
                       cwd=resume_cwd(ap.load(s)))
    slog(f'RESUME {name} {why} → {r.stdout.strip() or r.stderr.strip()}')


def gone_or_unreadable(s, st, m, name, key, at=None):
    """Before typing: a closed tab (cmux tree), or one where only a shell is left → alert once, True.
    A shell tab is first a sign the terminal restarted — the next tick's auto_recover brings the agent back;
    the alert comes only when automatic recovery is off or already tried on this lane in the last RECOVER_CAP×2."""
    if tab_exists(s) is False:
        alert(m, f'closed:{name}:{key}', t('sup.closed', name=name),
              f'tab {s} of {name} is closed (not in `cmux tree`) while the lane is {st["status"]}.')
        return True
    if agent_state(s) == 'shell':  # the agent died (terminal crash); typing would hit the shell
        now = at if at is not None else time.time()
        if auto_recover_on() and now - (m.get('recover_tried') or 0) > 2 * RECOVER_CAP:
            m['shell'] = int(now)
            return True
        alert(m, f'agentgone:{name}:{key}', t('sup.agent_gone', name=name),
              f'{name}: the agent in tab {s} is gone — only a shell is left there (the terminal restarted?). Not '
              'typed into; `nightlane recover` restarts it.')
        return True
    return False


def agent_state(s):
    """'agent' | 'shell' | 'gone' | None for tab `s`; None when the backend cannot tell (or fails)."""
    try:
        return bk(s).agent_state(s)
    except Exception:
        return None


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
    if gone_or_unreadable(s, st, m, name, f"limit{st['cycle']}", at):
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


def long_turn_secs(st=None):
    """One reply busy longer than this (NIGHTLANE_LONG_TURN_MIN, config `long_turn_min`, minutes,
    default 30) is a long turn; for a lane whose start baseline measured its Verify-all, at least
    NIGHTLANE_LONG_TURN_SUITES (default 2) times that suite's length, since a healthy cycle runs the suite (and a
    rerun) inside one reply. 13 Dec: a 15–20 min suite tripped the 30-min alert five times in one night, every one
    a healthy reply."""
    base = max(1.0, _num('NIGHTLANE_LONG_TURN_MIN', 30)) * 60
    b = st.get('baseline') if isinstance(st, dict) else None
    d = b.get('duration') if isinstance(b, dict) and b.get('status') == 'done' else None
    if isinstance(d, (int, float)) and not isinstance(d, bool) and d > 0:
        return max(base, _num('NIGHTLANE_LONG_TURN_SUITES', 2) * d)
    return base


def api_down_secs():
    """A retry streak this long (NIGHTLANE_API_DOWN_MIN, config `api_down_min`, minutes, default 5) is alerted as
    the API being unreachable — well before the long-reply limit: unanswered requests are not a slow reply."""
    return max(1.0, _num('NIGHTLANE_API_DOWN_MIN', 5)) * 60


def api_watch(all_lanes, mem, at):
    """One alert for every live lane whose reply sits in the API retry loop past api_down_secs, naming them and
    the link that is down (netcheck.probe on the lane's own path), and one note when the API answers again.
    11 Dec: a lane lost 34 min behind a dead proxy upstream and DNS; the alert came only at the 30-min limit and
    could not say which link was down."""
    stuck = []
    for s, st in all_lanes:
        if st.get('status') not in ap.LIVE:
            continue
        tl = turnlog.read(st, at)
        if tl and tl.get('retrying_since'):
            stuck.append((s, st, tl))
    api = mem.get('~api') if isinstance(mem.get('~api'), dict) else {}
    if not stuck:
        if api.get('alerted'):
            mins = max(1, int((at - api.get('since', at)) // 60))
            names = ', '.join(api.get('lanes') or []) or '?'
            slog(f'API back: {names} after {mins} min of retries')
            ap.notify(t('sup.prefix', text=t('sup.api_back', lanes=names, min=mins)))
        mem.pop('~api', None)
        return None
    since = min(tl['retrying_since'] for _, _, tl in stuck)
    names = [os.path.basename(st.get('goal') or s) for s, st, _ in stuck]
    api.update(since=min(since, api.get('since', since)), lanes=sorted(set(names) | set(api.get('lanes') or [])))
    mem['~api'] = api
    if api.get('alerted') or at - api['since'] < api_down_secs():
        return None
    s0, st0, _ = stuck[0]
    kind, detail = netcheck.probe(st0.get('net') or netcheck.path_from_env())
    mins = int((at - api['since']) // 60)
    lanes_txt = ', '.join(names)

    def text(lang=None):
        return t('sup.api_down', lang, lanes=lanes_txt, min=mins, why=t(f'net.{kind}', lang, detail=detail))
    api['alerted'], api['probe'] = True, kind
    slog(f'API DOWN for {lanes_txt}: retrying {mins} min — probe {kind}: {detail}')
    alert(mem.setdefault(s0, {}), f"api:{int(api['since'])}", text(), text('en'), st=st0)
    return kind


LONG_TURN_PRIME = 300  # the process table is first read this long before the limit
# A long reply whose busy command (tests, a build) was last seen this recently is not alerted yet: the lane is writing
# up what the command gave. 20 Dec: weekly-hold's Verify-all ended at ~31 min and the alert ("press Esc") fired at
# 32 min, 3 s before the lane said DONE. The hard cap still alerts.
LONG_TURN_TAIL = 300


def long_turn_cap_secs(st=None):
    """Past this (NIGHTLANE_LONG_TURN_CAP_MIN, config `long_turn_cap_min`, minutes, default
    3× the lane's long-turn limit) a long reply is alerted even while a command in it is still busy: a hung test
    still surfaces."""
    lim = long_turn_secs(st)
    return max(lim, _num('NIGHTLANE_LONG_TURN_CAP_MIN', 3 * lim / 60) * 60)


def lane_roots(s, st, rows):
    """The pids the lane's session runs under — a headless runner's pid, a claude-bg session's
    pid, or the top of the tab's terminal (its tty in the cmux tree) — or [] when none can be found."""
    pid = st.get('runner_pid')
    if isinstance(pid, int) and pid > 0:
        return [pid]
    b = bk(s)
    if getattr(b, 'name', None) == 'claude-bg':
        from nightlane.backends import claude_bg
        row = claude_bg.find(s, claude_bg.list_sessions(st.get('cwd') or getattr(b, 'cwd', None)))
        pid = (row or {}).get('pid')
        return [pid] if isinstance(pid, int) and pid > 0 else []
    from nightlane import recover as rc
    mine = next((x for x in rc.tree(b) or () if s in (x.get('id'), x.get('ref'))), None)
    return proctree.tty_roots(rows, mine['tty']) if mine else []


def busy_command(s, st, m, at, table=None):
    """The short name of a command the lane's session runs that gained CPU time since the
    last read ('tests' for a test runner, else e.g. 'make'), or None (nothing busy, or the process table / the
    lane's pid cannot be read: then the long-turn alert works as before). A test slot the lane holds for its reply
    counts too, wherever its holder runs (a suite started with `&` leaves the tab's tree). The last read is kept in
    mem['long_turn_cpu'] = {'at', 'since', 'cpu': {pid: seconds}, 'cmd', 'busy_at'}; reads closer than proctree.MIN_GAP
    reuse it. `busy_at` = the last read in this reply that saw a command busy (long_turn's LONG_TURN_TAIL)."""
    last = m.get('long_turn_cpu') if isinstance(m.get('long_turn_cpu'), dict) else {}
    if last.get('since') != st.get('cycle_started'):
        last = {}  # a read from an earlier reply says nothing about this one
    if isinstance(last.get('at'), (int, float)) and 0 <= at - last['at'] < proctree.MIN_GAP:
        return last.get('cmd')
    from nightlane import slots
    try:  # a suite the lane holds a test slot for counts wherever it runs (slots.lane_holders: 20 Dec, `( … ) &`)
        held = slots.lane_holders(s, st)
    except (OSError, ValueError, TypeError):
        held = []
    known = isinstance(st.get('runner_pid'), int) or getattr(bk(s), 'name', None) in ('cmux', 'claude-bg')
    if not (known or held):
        return None  # no way to find the lane's pids: do not read the process table at all
    rows = (table or proctree.table)()
    roots = lane_roots(s, st, rows) if rows and known else []
    if not rows or not (roots or held):
        m.pop('long_turn_cpu', None)
        return None
    row, now = proctree.busy(rows, roots, last.get('cpu') if last else None, held)
    cmd = proctree.short_name(row['cmd']) if row else None
    m['long_turn_cpu'] = {'at': at, 'since': st.get('cycle_started'), 'cpu': now, 'cmd': cmd,
                          'busy_at': at if cmd else last.get('busy_at')}
    return cmd


def cap_text(sec):
    """A cap in seconds as the status line says it: whole hours as `3 h`, else minutes (`10 min`, `90 min`), and
    seconds below a minute (`30 s`)."""
    sec = int(round(float(sec)))
    if sec < 60:
        return f'{sec} s'
    return f'{sec // 3600} h' if sec % 3600 == 0 else f'{round(sec / 60)} min'


def manager_command(tab, mem, at, table=None):
    """(short name, past MGR_CMD_CAP) of a command the manager tab's own tool shell runs that gained CPU since the
    last read (a release's test suite → 'tests'), or None: nothing busy, the sign is off (MGR_CMD_CAP 0), the backend
    is not cmux, or the process table / the tab's tty cannot be read (then the idle-manager nudge works as before;
    the first-busy times are kept, only the CPU baseline goes, so a read failing now and then never restarts the cap).
    The cap counts from the first read that saw a command busy under that tool shell (proctree.tool_shell), so a
    forgotten dev server, a hung process or a command that keeps restarting its children stops holding the nudge
    off; the busiest command under its cap wins over a busier one past it. The last read is kept in
    mem['~mgrcmd'][tab] = {'at', 'cpu': {pid: seconds}, 'cmd', 'pid': its tool shell, 'first': {tool shell pid: at}};
    reads closer than proctree.MIN_GAP reuse it, a read older than 10 min is no baseline. A command that waits for
    or holds a test slot (slot_rows) counts busy without a CPU gain: a release's suite queued for a slot sleeps
    between polls (R3 of release-in-slots: its 30-min wait brought the 19 Dec nudge back); the cap still applies."""
    if not MGR_CMD_CAP:
        return None
    allm = mem.setdefault('~mgrcmd', {})
    last = allm.get(tab) if isinstance(allm.get(tab), dict) else {}
    if not (isinstance(last.get('at'), (int, float)) and 0 <= at - last['at'] < proctree.MIN_GAP):
        b = bk(tab)
        if getattr(b, 'name', None) != 'cmux':
            allm.pop(tab, None)
            return None  # no tty to look under: do not read the process table at all
        rows = (table or proctree.table)()
        from nightlane import recover as rc
        surfaces = rc.tree(b) if rows else None
        mine = next((x for x in surfaces or () if tab in (x.get('id'), x.get('ref'))), None)
        roots = proctree.tty_roots(rows, mine['tty']) if mine and mine.get('tty') else []
        if not roots:
            if surfaces and not mine:  # the tab is gone from a readable tree: forget it
                allm.pop(tab, None)
            else:  # cannot tell this time: keep when each pid was first busy, so a read failing now and then
                allm[tab] = {'first': last.get('first') or {}}  # never restarts the cap (R2); drop the baseline
            return None
        fresh = isinstance(last.get('at'), (int, float)) and 0 <= at - last['at'] <= 600
        prev = last.get('cpu') if fresh else None
        cmds = proctree.commands(rows, roots)
        cpu = {str(r['pid']): r['cpu'] for r in cmds}
        gain = lambda r: r['cpu'] - (prev or {}).get(str(r['pid']), 0.0)
        gained = [r for r in cmds if prev is not None and gain(r) >= proctree.MIN_GAIN]  # as proctree.busy counts
        slotted = slot_rows(cmds)  # a release waiting for (or holding) a test slot gains no CPU but is busy (R3)
        gained += [r for r in cmds if str(r['pid']) in slotted and r not in gained]
        alive = {str(r['pid']) for r in rows}
        first = {p: t for p, t in (last.get('first') or {}).items() if p in alive}  # tool shells still alive
        top = lambda r: str(proctree.tool_shell(rows, r['pid']))  # a respawned child keeps its command's cap (R6)
        for r in gained:
            first.setdefault(top(r), at)
        # the busiest one under the cap: a forgotten dev server past it must not hide a suite started since (R1)
        under = [r for r in gained if at - first[top(r)] < MGR_CMD_CAP]
        row = max(under or gained, key=gain, default=None)
        pid = top(row) if row else None
        name = (slotted.get(str(row['pid'])) or proctree.short_name(row['cmd'])) if row else None
        last = allm[tab] = {'at': at, 'cpu': cpu, 'cmd': name,
                            'pid': pid, 'first': first}
    if not last.get('cmd'):
        return None
    return last['cmd'], at - (last.get('first') or {}).get(last.get('pid'), at) >= MGR_CMD_CAP


def slot_rows(cmds):
    """{pid (str): name} of the command rows that wait for or hold a machine-wide test slot (a release's
    `python3 -m nightlane.slots`, a hand-run `nightlane verify --suite`): 'release 3.7.0 (waiting for a test slot)'
    or 'release 3.7.0'. An unreadable slot folder → {}."""
    if not cmds:
        return {}
    from nightlane import slots
    try:
        held = slots.pids()
    except (OSError, ValueError, TypeError):
        return {}
    out = {}
    for r in cmds:
        label, how = held.get(str(r['pid'])) or (None, None)
        if how:
            label = label or 'a test slot'
            out[str(r['pid'])] = f'{label} (waiting for a test slot)' if how == 'waiting' else label
    return out


def long_turn(s, st, m, at):
    """The lane's current reply has run longer than long_turn_secs() and its screen still shows a
    reply running (the working footer, or `Waiting for background work`) → mem['long_turn'] = {'cycle', 'since',
    'kind'} and that mark is returned; otherwise the mark is dropped and None returned. The reply starts at
    `cycle_started` (set at the cycle start and again when a resume prompt lands), so a Stop / new cycle / resume
    clears the mark. The screen is read only once the reply is old enough; an unreadable screen keeps the mark."""
    mark, key, since = m.get('long_turn'), str(st.get('cycle')), st.get('cycle_started')
    if mark and (mark.get('cycle') != key or mark.get('since') != since):
        m.pop('long_turn')
        m.pop('long_turn_cpu', None)
        slog(f"LONG TURN over: {os.path.basename(st['goal'])} cycle {mark.get('cycle')}")
        mark = None
    waited = slot_waited(m, key, since, at)  # time spent waiting for a test slot is no part of the reply's length
    if not isinstance(since, (int, float)) or at - since - waited < long_turn_secs(st):
        if isinstance(since, (int, float)) and at - since - waited >= long_turn_secs(st) - LONG_TURN_PRIME:
            busy_command(s, st, m, at)  # a first CPU read, so the limit compares two
        return None
    kind = bk(s).turn_state(s)
    if not kind:
        tl = turnlog.read(st, at)
        if tl and tl['retrying_since']:  # Claude Code's API retry loop shows no working footer
            kind = 'retrying'
            if mark:
                mark['retries'] = tl['retries']
    if kind is None:
        return mark
    if not kind:
        if mark:
            m.pop('long_turn')
            slog(f"LONG TURN over: {os.path.basename(st['goal'])} cycle {key} (the tab shows no reply running)")
        return None
    cmd = busy_command(s, st, m, at)
    if cmd:
        kind = 'tests'  # a command in the reply is still using CPU — not a stuck reply
    if not mark:
        mark = m['long_turn'] = {'cycle': key, 'since': since, 'kind': kind}
        told = (m.get('slot_wait') or {}).get('told')
        if isinstance(told, (int, float)):
            mark['told'] = told  # alerted before a slot wait dropped the mark: no second alert for the same reply
        if kind == 'retrying':
            mark['retries'] = (turnlog.read(st, at) or {}).get('retries', 0)
        slog(f"LONG TURN {os.path.basename(st['goal'])} in {s}: cycle {key} has been inside one reply for "
             f"{int((at - since - waited) // 60)} min ({kind}{' ' + cmd if cmd else ''}) — not typed into")
    mark['kind'] = kind
    if waited:
        mark['waited'] = int(waited)
    if cmd:
        mark['cmd'] = cmd
        if at - since - waited < long_turn_cap_secs(st):
            return mark  # running tests / a build: no alert until it goes idle or the hard cap passes
    else:
        mark.pop('cmd', None)
        busy_at = (m.get('long_turn_cpu') or {}).get('busy_at')
        if (isinstance(busy_at, (int, float)) and 0 <= at - busy_at < LONG_TURN_TAIL
                and at - since - waited < long_turn_cap_secs(st)):
            return mark  # a command ended moments ago: the reply is writing up its result (ticks, commit, summary)
    tell_long_turn(s, st, m, mark, at)
    return mark


def slot_waited(m, key, since, at):
    """Seconds of the current reply (cycle `key`, started `since`) spent waiting for a test slot, from
    mem['slot_wait'] (slot_wait_step): the waits that ended plus the one going on now."""
    rec = m.get('slot_wait')
    if not (isinstance(rec, dict) and rec.get('cycle') == key and rec.get('reply') == since):
        return 0
    cur = rec.get('from')
    return max(0, (rec.get('secs') or 0) + (at - cur if isinstance(cur, (int, float)) else 0))


def slot_wait_step(s, st, m, at):
    """True while a run of the lane that is part of its reply waits for a machine-wide test slot
    (slots.lane_wait(reply=True): its `nightlane verify --suite`, the tick gate; not the start baseline, a detached
    run that keeps nothing of the reply busy): neither a long turn nor a stall, so nothing is alerted, resumed
    or typed into; one log line says "waiting for a test slot". mem['slot_wait'] = {'cycle', 'reply', 'secs',
    'from', 'seen', 'ticket', 'pid', 'told'} keeps the reply's waited seconds, which long_turn leaves out of its length.
    16 Dec: a lane queued 10+ min behind three suites was called a long turn; overnight lanes waited 30-85 min."""
    from nightlane import dashboard_data, slots
    key, since, name = str(st.get('cycle')), st.get('cycle_started'), os.path.basename(st['goal'])
    rec = m.get('slot_wait')
    if not (isinstance(rec, dict) and rec.get('cycle') == key and rec.get('reply') == since):
        rec = {'cycle': key, 'reply': since, 'secs': 0}
    try:
        sw = slots.lane_wait(s, st, at, reply=True)
    except (OSError, ValueError, TypeError):  # an unreadable slot folder: the watchers work as before
        sw = None
    ticket = sw.get('since') if sw else None
    if isinstance(rec.get('from'), (int, float)) and (not sw or ticket != rec.get('ticket')):
        # the wait ended (somewhere after it was last seen; count only what was seen, so a real stall still shows)
        this = max(0, rec.get('seen', rec['from']) - rec['from'])
        rec['secs'] = (rec.get('secs') or 0) + this
        rec.pop('from')
        pid = rec.pop('pid', None)
        try:  # R9: a killed waiter (Esc, a hook timeout) took no slot; say so, and this wait's own length
            got = isinstance(pid, int) and slots.holds(pid)
        except (OSError, ValueError, TypeError):
            got = False
        slog(f'SLOT WAIT over: {name} cycle {key} got its test slot after {int(this // 60)} min' if got else
             f'SLOT WAIT over: {name} cycle {key} stopped waiting after {int(this // 60)} min, holding no slot '
             f'(stopped, or its run already ended)')
    if sw:
        if not isinstance(rec.get('from'), (int, float)):
            start = ticket if isinstance(ticket, (int, float)) else at
            rec['from'] = max(start, since) if isinstance(since, (int, float)) else start
            rec['ticket'], rec['pid'] = ticket, sw.get('pid')
            slog(f'SLOT WAIT {name} in {s}: cycle {key} is {dashboard_data.slot_wait_words(sw, "en")} '
                 f'({sw.get("label") or "?"}) — not a long turn or a stall, not typed into')
        rec['seen'] = at
        mark = m.pop('long_turn', None)
        if isinstance(mark, dict) and isinstance(mark.get('told'), (int, float)):
            rec['told'] = mark['told']
    if sw or rec.get('secs') or 'told' in rec:
        m['slot_wait'] = rec
    else:
        m.pop('slot_wait', None)  # no wait in this reply: nothing kept per tick
    return bool(sw)


LONG_TURN_REPEAT = _num('NIGHTLANE_LONG_TURN_REPEAT', 7200)  # the alert again at most this often


def tell_long_turn(s, st, m, mark, at):
    """One alert per long turn (manager tab + notifier, like every other alert), again only after
    LONG_TURN_REPEAT (2 h) while the same reply still runs. `mark['told']` = when it was last said."""
    told = mark.get('told')
    if isinstance(told, (int, float)) and at - told < LONG_TURN_REPEAT:
        return
    if mark.get('kind') == 'retrying':  # api_watch already said it, sooner, with the link that is down
        return
    mark['told'] = at
    name, mins = os.path.basename(st['goal']), int((at - mark['since'] - (mark.get('waited') or 0)) // 60)

    def screen(lang_=None):
        if mark.get('kind') == 'tests' and mark.get('cmd'):  # past the hard cap
            return t('sup.long_turn_cmd', lang_, cmd=mark['cmd'], cap=int(long_turn_cap_secs(st) // 60))
        if mark.get('kind') == 'retrying':
            return t('sup.long_turn_retry', lang_, n=mark.get('retries') or '?')
        return t('sup.long_turn_bg' if mark.get('kind') == 'background' else 'sup.long_turn_busy', lang_)
    alert(m, f"long:{name}:{mark['cycle']}:{mark['since']}:{int(at)}",
          t('sup.long_turn', name=name, min=mins, screen=screen()),
          t('sup.long_turn', lang_='en', name=name, min=mins, screen=screen('en')) + f' (tab {s})', st=st)


def running_lines(mem=None, at=None):
    """`supervisor status` lists each lane whose long reply is a command still using CPU:
    `  running tests for 42 min: NIGHTLANE-x.md (tab S)` — no alert for it until the command goes idle or the cap —
    and each lane whose run waits for a test slot: `  waiting for a test slot, 2 ahead (…) · 12 min: NIGHTLANE-x.md`."""
    from nightlane import dashboard_data
    mem = jload(MEM, {}) if mem is None else mem
    at, out = time.time() if at is None else at, []
    for s, m in sorted((mem or {}).items()):
        if isinstance(m, dict) and isinstance((m.get('slot_wait') or {}).get('from'), (int, float)):
            st = jload(os.path.join(ap.STATE_DIR, s + '.json'), None)
            sw = dashboard_data.slot_wait(s, st, at, reply=True) if isinstance(st, dict) and st.get('goal') else None
            if sw:  # read again now: the mark only says where to look, the slot folder says whether it still waits
                out.append(f"  {dashboard_data.slot_wait_words(sw)}: {os.path.basename(st['goal'])} (tab {s})")
                continue
        mark = m.get('long_turn') if isinstance(m, dict) else None
        if not (isinstance(mark, dict) and mark.get('kind') == 'tests' and mark.get('cmd')):
            continue
        st = jload(os.path.join(ap.STATE_DIR, s + '.json'), None)
        lt = dashboard_data.long_turn(ap.STATE_DIR, s, st, at) if isinstance(st, dict) and st.get('goal') else None
        if lt and lt.get('cmd'):
            out.append(f"  {dashboard_data.long_turn_words(lt)}: {os.path.basename(st['goal'])} (tab {s})")
    return out


def deferral_overdue(st, at):
    """The cycle ended but its /clear has waited on a background task longer than core.DEFER_CAP: nothing will end
    it by itself (9 Dec: a forgotten shell kept a lane at its prompt), so an idle tab gets the resume after
    STALL_GRACE instead of SILENT. A deferral written before deferred_since existed (or by an older nightlane)
    counts from the later of the cycle start and the last heartbeat, so it is never exempt from the cap."""
    since = st.get('deferred_since')
    if not isinstance(since, (int, float)):
        known = [v for v in (st.get('cycle_started'), st.get('heartbeat')) if isinstance(v, (int, float)) and v > 0]
        since = max(known) if known else None
    return (bool(st.get('deferred_end')) and isinstance(since, (int, float))
            and st.get('deferred_cycle_started') == st.get('cycle_started') and at - since >= ap.DEFER_CAP)


def failed_turn(st):
    """The current reply ended on an API/proxy error (core.hook_stopfail recorded it, and no prompt has landed since):
    the tab sits idle at its prompt and nothing will move it by itself, so an idle tab gets the resume after
    STALL_GRACE instead of SILENT, once the API answers. 12 Dec: three such failures each cost ~50 min, the last one
    until the owner typed "continue", and the "running" lane kept its manager from ever being nudged."""
    f = st.get('stopfail')
    return (isinstance(f, dict) and f.get('cycle_started') == st.get('cycle_started')
            and isinstance(f.get('ts'), (int, float)))


def stopfail_told(m, name, sf, sfn, st=None):
    """A failed reply (lane or manager tab): one alert once it failed twice in a row, naming the error."""
    if sfn < 2:
        return
    why = f"{sf.get('error')}: {str(sf.get('raw') or '')[:160]}"
    alert(m, f"stopfail:{name}:{sf.get('since')}", t('sup.stopfail', name=name, n=sfn, why=why[:120]),
          f'{name}: its reply failed {sfn} times in a row ({why}); nightlane resumes it within '
          f'{int(STOPFAIL_CAP // 60)} min each time. Check the network or proxy if it keeps failing.',
          st=st, wake=False)


def stopfail_net_wait(m, name, who, sf, sfn, quiet, net, tag, st=None):
    """True while the API is unreachable from the tab's own network path (the probe api_watch uses): a resume now
    would only fail again and use up a try. One log line per episode and link, one alert after STOPFAIL_CAP."""
    kind, detail = netcheck.probe(net or netcheck.path_from_env())
    if kind == 'ok':
        return False
    said = f"{tag}:{sf.get('since')}:{kind}"
    if m.get('api_wait') != said:
        m['api_wait'] = said
        slog(f"NOT RESUMED {who}: its turn ended on an API error ({sf.get('error')}) and "
             f"the API is still unreachable ({kind}: {detail}) — resumed once it answers")
    if quiet >= STOPFAIL_CAP:
        alert(m, f"stopfail-net:{name}:{sf.get('since')}",
              t('sup.stopfail', name=name, n=sfn, why=f'{kind}: {detail}'[:120]),
              f'{name}: its reply failed and the API is still unreachable from its network path '
              f'({kind}: {detail}) after {int(quiet // 60)} min; it is resumed once the API answers. '
              f'Check the network or proxy.', st=st, wake=False)
    return True


def stopfail_next(at, sfn):
    """When the next resume after reply failure `sfn` may go: the backoff, capped at STOPFAIL_CAP."""
    return at + min(STOPFAIL_CAP, backoff_delay(sfn))


def awake_since(at, mono, wall0, mono0):
    """Seconds the Mac was awake since wall time `wall0`, when `ap.mono_now()` read `mono0`: that clock stops while
    the Mac sleeps. No stamp (an older mark) or a reboot (monotonic went back): the wall time."""
    if not isinstance(mono0, (int, float)) or mono < mono0:
        return max(0, at - wall0)
    return mono - mono0


def stopfail_quiet(st, sf, at, mono):
    """How long a failed reply has waited, in awake time (16 Dec: a reply died as the lid closed; the sleep restarted
    its quiet timer at every dark wake and the lane waited 2 h). A hook after the failure (the owner typed into the tab)
    starts the wait again, as any sign of life does."""
    quiet = awake_since(at, mono, sf['ts'], sf.get('mono'))
    hb = st.get('heartbeat')
    if isinstance(hb, (int, float)) and hb > sf['ts']:
        quiet = min(quiet, at - hb)
    return quiet


def resume_due(m, n):
    """The earliest wall time of the next resume try: the backoff since the last one. A slept tick moves it by the
    time slept (tick), so it counts awake time."""
    nxt = m.get('next_resume')
    return nxt if isinstance(nxt, (int, float)) else m.get('last_resume', 0) + BACKOFF * max(n, 1)


def stopfail_due(m, st, sf, sfn, n, at, mono):
    """What `nightlane status` and the dashboard say about a failed reply (dashboard_data.failed_reply): the wall
    time the next try goes if the Mac stays awake, or that it is not resumed again. Written every tick, slept or not."""
    if sfn >= MAX_RESUMES:
        m['stopfail_due'] = {'ts': sf['ts'], 'stopped': True}
        return
    left = max(0, STALL_GRACE - stopfail_quiet(st, sf, at, mono), resume_due(m, n) - at)
    m['stopfail_due'] = {'ts': sf['ts'], 'due': int(at + left)}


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
    if status not in ('running', 'stalled'):
        m.pop('long_turn', None)  # the reply ended with the cycle
        m.pop('long_turn_cpu', None)
        m.pop('slot_wait', None)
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
            # herdr's own agent state is cheap (no screen scrape) and exact, so a blocked herdr lane is
            # reported at once, not after SILENT; the key matches the polled one below, so it is one alert per cycle
            alert(m, f"input:{name}:{st.get('cycle')}", t('sup.input', name=name),
                  f'pane {s} of {name} is blocked on a dialog (herdr agent state); not typed into.', wake=False)
            return
        sf = st['stopfail'] if failed_turn(st) else None  # a mark from an earlier cycle counts for nothing
        sfn = int(sf.get('n') or 1) if sf else 0
        key = str(st['cycle'])
        n = (m.get('resumes') or {}).get(key, 0)
        mono = ap.mono_now()
        if sf:  # its wait counts awake time only: a sleep neither restarts it (`woke`) nor counts toward it
            quiet = stopfail_quiet(st, sf, at, mono)
            stopfail_due(m, st, sf, sfn, n, at, mono)
        else:
            m.pop('stopfail_due', None)
        if hold:
            return  # slept this tick, or the global limit breaker is on
        lim = st.get('limit')
        if isinstance(lim, dict) and lim:
            limit_step(s, st, m, at, name, lim, ws)
            return
        # its run waits for a test slot — no long turn, no stall, never typed into. Not after a failed reply: that
        # reply is over and the tab sits at its prompt, so a waiter left in the background keeps nothing busy and the
        # failed-reply alert and resume below still go (review R2)
        if not sf and slot_wait_step(s, st, m, at):
            return
        if long_turn(s, st, m, at):
            return  # a reply is still running — never typed into, no resume try counted
        if not sf and nightlane_checking(st, at):
            # nightlane's own tick checks / final Verify-all run for this lane: its tab sits at an idle prompt and its
            # log stays quiet for the whole suite by design. 21 Dec: move-one-agent's tick check ran 82 min (load
            # 200), passed SILENT, and the supervisor typed a cycle-6 RESUME into the tab at 21:08; the agent re-ran
            # Verify-all beside the check, and the check's end then scheduled cycle 7 behind that reply. Past DOING_CAP
            # the stall rule below applies again (a check that died without clearing its label).
            return
        if sf:
            stopfail_told(m, name, sf, sfn, st=st)
        if quiet < (STALL_GRACE if status != 'running' or sf or deferral_overdue(st, at) else SILENT):
            return
        if sf:
            # a resume while the API is still unreachable would only fail again and use up a try: wait until the
            # lane's own network path answers (the same probe api_watch uses), and say so once
            if stopfail_net_wait(m, name, f"{name} cycle {st['cycle']}", sf, sfn, quiet, st.get('net'),
                                 str(st['cycle']), st=st):
                return
        if at < resume_due(m, n):
            return
        if gone_or_unreadable(s, st, m, name, key, at):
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
        tl = turnlog.read(st, at)
        if tl and (tl['queued'] or tl['retrying_since']):
            # the screen looks idle but the reply is still open: typing would only queue behind it (11 Dec: five
            # /clear + resume prompts piled up behind a reply stuck 8 h in the API retry loop)
            why = (f"retrying the API ({tl['retries']} tries)" if tl['retrying_since']
                   else f"{tl['queued']} typed input(s) still queued")
            said = f"{key}:{'retrying' if tl['retrying_since'] else 'queued'}"
            if m.get('not_typed') != said:
                m['not_typed'] = said
                slog(f'NOT RESUMED {name} cycle {key}: the screen looks idle but its transcript shows the reply open '
                     f'({why}) — not typed into')
            return
        if draft_watch(s, at, 'resume', lane=name):
            return  # the owner's unsent text: nothing typed over it, no resume try spent (one log line per episode)
        # a failed reply counts its own failures in a row (work in between starts over), not the cycle's resumes
        if (sfn if sf else n) >= MAX_RESUMES:
            en = (f"{name} cycle {key}: its reply failed {sfn} times in a row ({sf.get('error')}: "
                  f"{str(sf.get('raw') or '')[:160]}); not resumed again. Check the network or proxy, then "
                  f"`nightlane resume`." if sf else
                  f'{name} cycle {key} did not resume after {MAX_RESUMES} tries (draft or dialog in tab {s}?).')
            alert(m, f'resume:{name}:{key}' + (f":{sf.get('since')}" if sf else ''),
                  t('sup.resume_failed', name=name, cycle=key, n=MAX_RESUMES), en, st=st)
            return
        if quarantine_gate(s, st, m, at, name, f'resume of cycle {key}'):
            return
        m['resumes'], m['last_resume'] = {key: n + 1}, at
        m['next_resume'] = stopfail_next(at, sfn) if sf else at + backoff_delay(n + 1)
        run_resume(s, name, f'cycle {key} (was {status}, quiet {int(quiet)} s, try {n + 1}'
                            + (f", after reply failure {sfn}: {sf.get('error')})" if sf else ')'))
        return
    backup_handoff(s, st, m, at)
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
    if not chained:
        end_alert(s, st, m, q, at)


def backup_handoff(s, st, m, at):
    """The finish writes the hand-off block; this only fills one the finish could not write (keyed, so never
    twice). Tab and headless lanes alike."""
    if (st.get('status') == 'finished' and st.get('finished_at') and m.get('handoff') != st['finished_at']
            and at - ts(st['finished_at']) < RECENT):
        m['handoff'] = st['finished_at']
        p = handoff.target(st)
        if not p and not handoff.throwaway(st) and st.get('finished_reason') != handoff.SKIP_REASON:
            slog(f"HANDOFF {os.path.basename(st['goal'])} kept in its report: no manager for repo {lane_home(st)}, "
                 f"nobody woken")
        elif p and handoff.write(s, st):
            slog(f"HANDOFF {os.path.basename(st['goal'])} written to {p}")


def end_gate(s, st, m, q, at, prev):
    """A lane end is handed off (block + wake) only when it is news. Judged once, the first tick that sees
    this finish: new when it is at most FRESH old and not older than the last tick before this one (`prev`, None on
    a first start), i.e. the supervisor that ran before never saw it. Until it is handled, a branch merged into its
    base or a removed worktree also makes it no news. No news → marked handled quietly (the chain of a chained lane
    still moves: only its hand-off is skipped). Returns 'old', the reason, or None."""
    fin = st.get('finished_at')
    if st.get('status') != 'finished' or not fin or st.get('finished_reason') == handoff.SKIP_REASON:
        return None
    chained = s in (q.get('chains') or {})
    if m.get('handoff') == fin and (chained or m.get('handled') == fin):
        return None
    try:
        f = ts(fin)
    except (TypeError, ValueError):
        return None
    why = None
    if m.get('end_seen') != fin:
        m['end_seen'] = fin
        if at - f > FRESH or (isinstance(prev, (int, float)) and f < prev - INTERVAL):
            why = 'old'
    if not why:
        why = handoff.gone(st)
        if why:
            slog(f"hand-off skipped — {os.path.basename(str(st.get('goal')))}: {why}")
    if why:
        m['handoff'] = fin
        if not chained:
            m['handled'] = fin
    return why


def end_alert(s, st, m, q, at):
    """A finished lane with no chain behind it still has a manager: tell it, once."""
    if (st.get('status') == 'finished' and not is_manager(q, s) and st.get('finished_at')
            and st.get('finished_reason') != 'stopped by command'  # the manager's own stop is not news
            and m.get('handled') != st['finished_at'] and SETTLE <= at - ts(st['finished_at']) < RECENT):
        m['handled'] = st['finished_at']
        name = os.path.basename(st['goal'])
        where = 'headless' if st.get('backend') == 'headless' else f'in tab {s}'
        qs = owner_questions(goal_facts(st.get('goal')))
        left = work_left(st)
        head = t('sup.end_left', name=name, n=left) if left else t('sup.end', name=name)
        what = (f'{name} ended with work left ({left} units open): restart? It finished ({st["finished_reason"]}) '
                f'{where} while still moving, and nothing is queued behind it; `{restart_cmd(st)}` gives it a fresh '
                f'window.{week_note(at)}') if left else \
            f'{name} finished ({st.get("finished_reason") or "?"}) {where} and nothing is queued behind it.'
        alert(m, f'end:{name}:{st["finished_at"]}', head + (t('sup.end_qs', qs=qs) if qs else ''),
              what + (f' Owner questions: {qs}' if qs else '') + handoff.pointer(st), st=st, head=head, asks=True)


_CUT_RE = re.compile(r'(deadline \S+ reached|max cycles reached)')
STILL_MOVING = 2  # a lane whose last 2 cycles both moved nothing is stuck, not cut short


def work_left(st):
    """Open units (that can still be worked on) of a lane the clock cut short: it finished on its deadline or max
    cycles while one of its last STILL_MOVING cycles still moved. 0 for any other end. (finished-but-wanted U2d:
    4 lanes ended "deadline reached" with 1–5 units open and only the owner's own "continue" brought them back.)"""
    if not _CUT_RE.match(str(st.get('finished_reason') or '')) or int(st.get('no_progress') or 0) >= STILL_MOVING:
        return 0
    return open_units(st.get('goal'))


def restart_cmd(st):
    goal = st.get('goal') or '<goal>'
    return f'nightlane headless {goal}' if st.get('backend') == 'headless' else f'nightlane start {goal} (in its tab)'


def parked_cmd(st):
    """The command that starts a parked lane again. It is `finished`, which `nightlane resume` refuses, and its tab may
    be closed: `nightlane run` in its worktree (or repo) opens it anew. It is the same lane, so it keeps the flags its
    state records (as headless.respawn_argv and a budget restart do), --allow-push included: without its
    --permission-mode it would stop at the first permission prompt. A tab lane records no --model. A lane headless
    only because its tab backend did not answer (`wants_tab`) gets no --backend: a headless rerun while the terminal
    answers would start it without that record, out of sight for good; plain `nightlane run` opens a tab, or falls
    back to headless with the record while the terminal still does not answer."""
    where = st.get('worktree') or st.get('repo')
    words = (['--backend', 'claude-bg' if st.get('via') == 'claude-bg' else 'headless']
             if st.get('backend') == 'headless' and not st.get('wants_tab') else [])
    words += ['--cwd', str(where)] if where else []
    mode = st.get('permission_mode') or (st.get('launch') or {}).get('permission_mode')
    for key, v in (('model', st.get('model')), ('permission_mode', mode), ('agent', st.get('agent')),
                   ('agent_cmd', st.get('agent_cmd')), ('fallback_agent', st.get('fallback_agent')),
                   ('fallback_agent_cmd', st.get('fallback_agent_cmd')), ('fallback_model', st.get('fallback_model'))):
        if v:
            words += ['--' + key.replace('_', '-'), str(v)]
    words += start_words({k: st[k] for k, _, _ in START_FLAGS if st.get(k)})
    return ' '.join(['nightlane run', shlex.quote(str(st.get('goal') or '<goal>'))] + [shlex.quote(w) for w in words])


def waits_over(all_lanes, mem, at):
    """A lane parked on a dated `BLOCKED(wait)` (`until D` / `not before D`) has nothing that wakes it: on the first
    tick on or after 00:00 of D its manager hears it once, with the command that starts it again, and decides (the
    date usually stands for an outside condition to check first; the supervisor never resumes it itself). Only the
    newest record of a goal counts, and none while a record of it still runs; a landed lane, a merged branch or a
    removed worktree is no news; a wait on an event never wakes. Told once per goal, unit and date (mem['~waits'])."""
    from nightlane import decide
    today = dt.date.fromtimestamp(at)
    runs = {}
    for s, st in all_lanes:
        if st.get('goal'):
            runs.setdefault(os.path.realpath(str(st['goal'])), []).append((s, st))
    told = mem.setdefault('~waits', [])
    for key, recs in runs.items():
        if any(st.get('status') != 'finished' for _, st in recs):
            continue  # a run of this goal is on: it is not parked
        s, st = max(recs, key=lambda r: str(r[1].get('finished_at') or ''))
        if not str(st.get('finished_reason') or '').startswith(decide.PARKED) or stale_wake(st):
            continue
        g = goalfile.parse_goal(st['goal']) or {}
        for w in (g.get('waits') or []) + (g.get('waits_over') or []):
            day = w.get('date')
            tag = f"{key}:{w.get('id')}:{day}"
            if not day or day > today.isoformat() or tag in told:
                continue
            told.append(tag)
            del told[:-200]
            d = dt.date.fromisoformat(day)
            said = f"{d.day} {d:%b}" + (f' {d.year}' if d.year != today.year else '')
            name = os.path.basename(str(st['goal']))
            alert(mem.setdefault(s, {}), f'wait:{tag}', t('sup.wait_over', unit=w['id'], name=name, day=said),
                  f"{w['id']} of {name} waited until {said} (BLOCKED(wait): {w.get('until')}); the date has come and "
                  f"the lane is parked (finished). Check the condition, then resume it with `{parked_cmd(st)}` or "
                  f"re-plan the unit in its goal file.{week_note(at)}" + handoff.pointer(st), st=st)


def headless_finish(s, st, m, q, at, deliver=True):
    """A headless lane's runner owns it while it runs, but its finish is news for the manager like a tab
    lane's: the backup block and the one `end:` wake (same keys as `act`). Never reads, resumes or clears its "tab"."""
    if st.get('status') != 'finished':
        return
    backup_handoff(s, st, m, at)
    end_alert(s, st, m, q, at)
    if deliver and m.get('wake'):
        deliver_wake(s, m, q, st)


def limited_until(st, at):
    lim = st.get('limit') if st.get('status') in ('running', 'stalled') else None
    try:
        u = ts(lim['until']) if isinstance(lim, dict) else 0
    except (KeyError, TypeError, ValueError):
        return 0
    return u if u > at else 0


def ended_mark(st):
    """The mark that lets a finished tab be closed: its summary ran, its summary spawn gave up, or `nightlane stop`
    was typed in it (R2: a stop runs no summary, so its tab was never closed and its goal stayed refused), or it moved
    to headless (`moved_to`: its agent was ended by the move and the lane goes on headless; 21 Dec the three moved tabs
    sat idle until the manager closed them by hand)."""
    return (st.get('summary_at') or st.get('summary_gaveup_at') or st.get('stopped_in_tab_at')
            or (st.get('moved_to') and st.get('finished_at')))


def closable(s, st, m, q):
    """A finished lane tab nobody needs: its summary ran (or its summary spawn gave up, or it was stopped from its own
    tab: no summary follows a stop), nobody typed in it since, nothing queued or pending."""
    return bool(st.get('status') == 'finished' and ended_mark(st)
                and not st.get('human_at')
                and not is_manager(q, s) and not (q.get('chains') or {}).get(s)
                and not m.get('pending') and not m.get('wake') and m.get('closed') != st.get('finished_at'))


def open_questions(st):
    """What a finished lane still asks the owner: structured `st['questions']` items without `answered`
    (the fix-inbox contract), `st['owner_questions']`, the goal's BLOCKED(owner) units, and the `**Ask:**` lines of
    the progress file's last block. A list of short texts; empty = nothing open. The cards' answer (decide): a
    question settled another way (decide.settled_question) is not open, nor anything of a lane whose questions are
    history (decide.questions_history: landed, or its worktree is gone)."""
    if decide.questions_history(st):
        return []
    goal = st.get('goal')
    g = goal_facts(goal)  # parsed once; an unreadable goal settles nothing (no units)
    out = [str(x.get('question') or x.get('id') or '?') for x in st.get('questions') or []
           if isinstance(x, dict) and not x.get('answered')]
    oq = st.get('owner_questions')
    out += [str(x) for x in (oq if isinstance(oq, list) else [oq] if oq else [])]
    out = [q for q in out if not decide.settled_question(st, q, g)]
    out += [q['question'] for q in g['owner_questions']]  # an open BLOCKED(owner) unit waits by definition
    text = goalfile.read_text(re.sub(r'\.md$', '', goal) + '-PROGRESS.md') if goal else None
    if text:  # the last block, whether its heading is `##` (lane progress files) or `###`
        out += [a for a in goalfile._ask_lines(re.split(r'^#{2,3}\s', text, flags=re.M)[-1])
                if not decide.settled_question(st, a, g)]  # one line each: nothing folded (decide.settled_ask)
    return out


def question_hold(st):
    """Why a finished lane's tab stays open for a question, or None: the one answer close_blocker and tabs.stays
    share, and the cards' (decide). An open question (open_questions) or a "needs you" end that still reads so now
    (decide.current_reason: one settled another way reads SETTLED) holds it; a lane whose questions are history
    (landed, worktree gone) holds nothing."""
    if decide.questions_history(st):  # s63: a landed lane's open questions and "needs you" end are history
        return None
    qs = open_questions(st)
    if qs:
        return f'open question: {qs[0][:80]}'
    why = decide.current_reason(st)
    if why.startswith(decide.NEEDS_YOU):  # the lane ended because only the owner can move it on, and still waits
        return why[:100]
    return None


def close_blocker(s, st, m):
    """SAFETY: why this finished tab must stay open, or None. Only a tab `nightlane run` opened for the lane,
    after its hand-off went out, with no question open (question_hold, shared with tabs.stays); the config switch
    turns closing off."""
    if not config.close_finished_tabs():
        return 'close_finished_tabs is off'
    if st.get('launcher') != 'run':
        return 'not a tab nightlane opened'
    if m.get('handoff') != st.get('finished_at'):
        return 'hand-off not written yet'
    return question_hold(st)


def _kept(s, st, m, why):
    """One log line per reason a finished tab stays open (not one per tick)."""
    if m.get('close_kept') != why:
        m['close_kept'] = why
        slog(f"finished tab {s} ({os.path.basename(str(st.get('goal')))}) stays open: {why}")


def _kept_tab_gone(s, st, m, at):
    """A kept tab closed by hand, or lost in a cmux crash, is closed for good: without this it stayed in
    `status` as "stays open" forever. Asks the backend at most every CLOSE_GRACE s; only a sure "not there" counts."""
    if at - (m.get('gone_checked') or 0) < CLOSE_GRACE:
        return False
    m['gone_checked'] = at
    if tab_exists(s) is not False:
        return False
    m['closed'] = st.get('finished_at')
    for k in ('close_h', 'close_since', 'close_kept', 'gone_checked', 'close_refused'):
        m.pop(k, None)
    slog(f"finished tab {s} ({os.path.basename(str(st.get('goal')))}) is already gone")
    return True


def kept_lines(mem=None):
    """`tab <s> (<goal>) stays open: <why>` for each finished lane tab the close rule keeps open (its last
    logged reason), so `supervisor status` says which tabs stay and why. A closed tab or a re-used one is not listed."""
    mem = jload(MEM, {}) if mem is None else mem
    out = []
    for s, st in sorted(lanes()):
        m = mem.get(s) if isinstance(mem.get(s), dict) else {}
        if st.get('status') != 'finished' or m.get('closed') == st.get('finished_at'):
            continue
        name, r = os.path.basename(str(st.get('goal'))), close_refused(st, m)
        if m.get('close_kept'):  # a refusal drops close_kept, so a kept reason here came after it: it is the news
            out.append(f"tab {s} ({name}) stays open: {m['close_kept']}")
        elif r:
            when = (f"next try {_hhmm(r['next'])}" if r.get('next')
                    else f"gave up after {r.get('n')} tries: close it by hand")
            out.append(f"tab {s} ({name}) could not be closed: {r.get('error')} · {when}")
    return out


def close_refused(st, m):
    """The record of this finish's refused closes ({n, error, next: next try or None = given up}), or None."""
    r = m.get('close_refused')
    return r if isinstance(r, dict) and r.get('finished_at') == st.get('finished_at') else None


def close_waits(s, st, m, at):
    """True while a refused close of this finish waits for its next try (CLOSE_RETRY) or was given up: no screen read
    and no close until then. 15 Dec: cmux refused one split lane's close (the last surface of its workspace) and the
    supervisor tried again every minute for a day, 782 log lines. A tab closed by hand meanwhile is still noticed."""
    r = m.get('close_refused')
    if r is None:
        return False
    if not close_refused(st, m):  # the tab finished again since: a new count, and its screen sits CLOSE_GRACE s anew
        for k in ('close_refused', 'close_h', 'close_since'):
            m.pop(k, None)
        return False
    if r.get('next') and at >= r['next']:
        return False
    _kept_tab_gone(s, st, m, at)
    return True


def close_tab(s, st, m, at, ws, note=''):
    """Close finished tab `s` (the one close call of close_finished / close_superseded). A refusal is logged once
    with the backend's own error text and tried again after 10 min, then 1 h, then given up (close_waits)."""
    b = bk(s)
    ok = b.close_tab(s, ws)
    name = os.path.basename(str(st.get('goal')))
    if ok:
        slog(f"CLOSE finished tab {s} ({name}): done{note}")
        m['closed'] = st.get('finished_at')
        for k in ('close_h', 'close_since', 'close_kept', 'close_refused'):
            m.pop(k, None)
        return True
    err = str(getattr(b, 'close_error', None) or 'no reason given')[:120]  # tmux/herdr give no error text
    last = close_refused(st, m) or {}
    n = int(last.get('n') or 0) + 1
    nxt = at + CLOSE_RETRY[n - 1] if n <= len(CLOSE_RETRY) else None
    m['close_refused'] = {'finished_at': st.get('finished_at'), 'n': n, 'error': err, 'at': at, 'next': nxt}
    m.pop('close_kept', None)  # the refusal is now the newest reason; a later "stays open" reason wins over it again
    said = f': {err}' if err != last.get('error') else ' again'
    tail = f' · next try {_hhmm(nxt)}' if nxt else f' · gave up after {n} tries: close it by hand'
    slog(f"CLOSE finished tab {s} ({name}): refused{said}{note}{tail}")
    return False


def keep_screen(s, text):
    """What the tab said last, kept beside the lane state (`<lane>.screen.txt`) for the hand-off/Done view."""
    with contextlib.suppress(OSError):
        with open(os.path.join(ap.STATE_DIR, f'{s}.screen.txt'), 'w') as f:
            f.write('\n'.join(text.rstrip().splitlines()[-80:]) + '\n')


_ROOTS = {}


def goal_id(st):
    """One goal file wherever a run of it worked: a run in the project's checkout and one in a lane worktree read the
    same `.claude/plans/…/X.md`, so both give (main checkout, path inside it). None when the goal is not in its repo."""
    goal, repo = st.get('goal') or '', st.get('repo') or ''
    if not (goal and repo):
        return None
    g, r = os.path.realpath(goal), os.path.realpath(repo)
    if not g.startswith(r + os.sep):
        return None
    if r not in _ROOTS:
        from nightlane import dashboard_data
        _ROOTS[r] = os.path.realpath(dashboard_data._main_checkout(r) or r) if os.path.isdir(r) else r
    return (_ROOTS[r], os.path.relpath(g, r))


def newer_runs(all_lanes):
    """{surface: the surface of a later run of the same goal file} for every run a newer one replaced.
    9 Dec: a lane ended "blocked: needs --allow-push" and its summary asked the owner; the manager re-ran the goal
    with --allow-push in a new tab and it finished — but the old tab sat on its stale question for hours, its title
    still "1/3", and the owner's "yes" there found the work "already done by another session".
    A tab that moved to headless (`moved_to`) is not replaced: the headless lane is the same run (it copies
    `started`), so the tie made it close as superseded, past the owner's typing, only on some ticks; it closes by
    close_finished's own checks."""
    best, out = {}, {}
    all_lanes = [(s, st) for s, st in all_lanes if not st.get('moved_to')]
    for s, st in all_lanes:
        k = goal_id(st)
        if k and (k not in best or str(st.get('started') or '') > best[k][0]):
            best[k] = (str(st.get('started') or ''), s)
    for s, st in all_lanes:
        k = goal_id(st)
        if k and best[k][1] != s:
            out[s] = best[k][1]
    return out


def close_superseded(s, st, m, q, at, by):
    """A finished tab whose goal a newer run took over: its questions are the newer run's now, and someone having
    typed in it does not keep it (the owner answered a question that was already moot). Still closed only when
    nightlane opened it, the switch is on, it is idle at an empty prompt and its screen sat unchanged CLOSE_GRACE s."""
    if (st.get('status') != 'finished' or m.get('closed') == st.get('finished_at') or is_manager(q, s)
            or (q.get('chains') or {}).get(s) or not config.close_finished_tabs() or st.get('launcher') != 'run'):
        return False
    if close_waits(s, st, m, at):
        return False
    a = bk(s).read_screen(s)
    if a is None:
        if tab_exists(s) is False:
            m['closed'] = st.get('finished_at')
            slog(f"finished tab {s} ({os.path.basename(st['goal'])}) is already gone")
        return False
    h = screen_hash(a)
    if m.get('close_h') != h:
        m.update(close_h=h, close_since=at)
        return False
    ws = st.get('workspace')
    if at - m['close_since'] < CLOSE_GRACE or not idle(s, ws):
        return False
    if backends.unsent(bk(s), s, a) is not False:
        _kept(s, st, m, 'draft in the prompt')
        return False
    keep_screen(s, a)
    return close_tab(s, st, m, at, ws, f' (a newer run of its goal is in tab {by})')


def close_finished(s, st, m, q, at, newer=None):
    """Finished lane tabs pile up and stay open for hours unless something closes them: close the lane tab once its summary sat unchanged CLOSE_GRACE s (10 min) at an idle
    prompt, its hand-off is written, no question is open, and nightlane opened the tab. The summary
    need not end "Safe to /clear" (nightlane's own summary prompt never asks for it, so five finished tabs stayed
    open for hours); a summary that says "NOT safe to /clear" still keeps the tab, as does a "needs you" end.
    A screen that cannot be read is "gone" only when the backend says the tab is not there: on 2 Dec one failed
    read marked five live tabs closed for good. A run a newer run of the same goal replaced closes by
    close_superseded (`newer` = that run's surface). Returns True when it closed the tab."""
    if newer:
        return close_superseded(s, st, m, q, at, newer)
    if not closable(s, st, m, q):
        if (st.get('status') == 'finished' and st.get('human_at') and m.get('closed') != st.get('finished_at')
                and ended_mark(st)):
            if not _kept_tab_gone(s, st, m, at):
                _kept(s, st, m, 'someone typed in it after it finished')
        return False
    why = close_blocker(s, st, m)
    if why:
        if not _kept_tab_gone(s, st, m, at):
            _kept(s, st, m, why)
        return False
    if close_waits(s, st, m, at):
        return False
    a = bk(s).read_screen(s)
    if a is None:
        if tab_exists(s) is False:
            m['closed'] = st.get('finished_at')
            slog(f"finished tab {s} ({os.path.basename(st['goal'])}) is already gone")
        return False
    h = screen_hash(a)
    if m.get('close_h') != h:
        m.update(close_h=h, close_since=at)
        return False
    ws = st.get('workspace')
    if at - m['close_since'] < CLOSE_GRACE or not idle(s, ws):
        return False
    draft = backends.unsent(bk(s), s, a)
    if st.get('summary_at'):
        said = verdicts(reply_tail(a))
        if draft is True or (said and said[-1] == 'NOT safe'):
            nsafe = 'its summary says "NOT safe to /clear"'  # a landed lane's leftovers are history: no "needs you"
            _kept(s, st, m, 'draft in the prompt' if draft is True else nsafe if decide.landed(st) else f'needs you: {nsafe}')
            return False
    elif draft is not False:  # the summary never ran, so no verdict; the prompt must be seen empty
        return False
    keep_screen(s, a)
    return close_tab(s, st, m, at, ws)


# ---------------------------------------------------------------- what an ended lane left running
# 22 Dec: the Mac ran at load 30–75, partly on processes that had outlived the lane that started them (dev servers
# 17–18 days, a simulator driver 12 h after its lane ended). Every child of a lane inherits its mark (NIGHTLANE_LANE for
# a headless lane, the tab id for a tab lane) and an orphan (ppid 1) keeps it, so once the lane has ended a while ago
# the supervisor ends those orphans and tells the lane's manager what it ended. Nothing found by name, port or folder
# alone is ever ended (`nightlane doctor` lists those).
LEFTOVER_GRACE = 600  # a lane ended this long ago before its orphans are ended
LEFTOVER_EVERY = 300  # the sweep reads `ps -E` of every process (~0.2 s)
LEFTOVER_TERM_GRACE = 5.0  # seconds between SIGTERM and SIGKILL for what is still listed
_LIVE = ('running', 'stalled', 'paused')
_NIGHTLANE_CMD = re.compile(r'(?:^|[\s/])nightlane(?:$|[\s/.])|-m\s+nightlane\b')


def end_leftovers_on():
    """Config `[sup] end_leftovers` / NIGHTLANE_SUP_END_LEFTOVERS (default on); off = the sweep only tells."""
    v = str(ap._cfg('NIGHTLANE_SUP_END_LEFTOVERS', '1') or '1').strip().lower()
    return v not in ('0', 'off', 'false', 'no', 'never')


def is_nightlane_cmd(cmd):
    """A nightlane process: the module or its script (supervisor, headless runner, rules-end, slots, dashboard…)."""
    return bool(_NIGHTLANE_CMD.search(cmd or ''))


def _age_words(sec):
    if not isinstance(sec, (int, float)):
        return 'age unknown'
    return (f'{int(sec // 86400)} d' if sec >= 86400 else f'{int(sec // 3600)} h' if sec >= 3600
            else f'{int(sec // 60)} min')


def _ended_long_ago(st, at):
    if st.get('status') in _LIVE:
        return False
    try:
        return at - ts(str(st['finished_at'])) >= LEFTOVER_GRACE
    except (KeyError, TypeError, ValueError):
        return False


def leftover_tie(all_lanes, q, at):
    """→ tie(process row): the id of the ONE lane record of this state dir, ended at least LEFTOVER_GRACE ago, that the
    process's environment ties it to, else None. Tied: NIGHTLANE_LANE is the record's id, or a tab variable of the
    record's backend (on its server) is its `surface` and the process started before that record ended (its `age`
    known). Never tied when any tab variable it carries is a tab a running lane, a lane ended within the grace or a
    registered manager uses."""
    recs = dict(all_lanes)
    old = {s for s, st in recs.items() if _ended_long_ago(st, at)}
    busy = {st.get('surface') for s, st in recs.items() if s not in old} | set(manager_tabs(q))
    every = tuple(v for vs in ap.TAB_ENV.values() for v in vs)
    tabbed = []
    for s in old:
        st = recs[s]
        if st.get('surface') and st['surface'] not in busy:
            name = str(st.get('backend') or '')
            keys = next((v for k, v in ap.TAB_ENV.items() if name.startswith(k)), None) or every
            sock_var = next((v for k, v in ap.TAB_SOCKET_ENV.items() if name.startswith(k)), None)
            tabbed.append((s, st['surface'], keys, sock_var, st.get('backend_socket')))

    def tie(p):
        env = p.get('env') or {}
        if any(env.get(v) in busy for v in every if env.get(v)):
            return None
        own = env.get('NIGHTLANE_LANE')
        if own:
            return own if own in old else None  # a live lane's, another install's, or no record here: never ours
        # a tab outlives its lane: whatever the owner (or another lane) started in it later carries the same tab id,
        # so a tab ties only a process known to have started before that run ended (review R2)
        age = p.get('age')
        if not isinstance(age, (int, float)):
            return None
        hits = [s for s, sf, keys, var, sock in tabbed
                if any(env.get(k) == sf for k in keys) and ap._same_server(env, var, sock)
                and age >= at - ts(str(recs[s]['finished_at']))]
        # one tab, several ended runs (all past the grace): the newest one owns it, its manager hears it
        return max(hits, key=lambda s: str(recs[s].get('finished_at') or '')) if hits else None
    return tie


def _args(p, clean):
    """Row `p`'s command for the sweep's checks: without the environment (`clean`, core.plain_cmds) when it was read,
    else the whole row, whose environment can only make a check skip more (fail-safe)."""
    return clean.get(p.get('pid'), p.get('cmd') or '')


def leftovers(all_lanes, q, at, procs):
    """The orphans the sweep may end, as ([(lane id, row)], tie, clean): a process of this user (`ps -x`) whose parent
    is launchd/init, tied to an ended lane (leftover_tie), that is not this process or its group, not a nightlane
    process and not the agent of a tab that may still be open. Those two checks read the command without the
    environment (macOS `ps -E` rows carry it): `clean`, one core.plain_cmds call for the tied orphans and the other
    members of the groups they lead, made only when an orphan is tied."""
    tie = leftover_tie(all_lanes, q, at)
    recs = dict(all_lanes)
    me, mine = os.getpid(), os.getpgrp()
    tied = []
    for p in procs:
        pid, pgid = p.get('pid'), p.get('pgid')
        if not (isinstance(pid, int) and isinstance(pgid, int)) or min(pid, pgid) <= 1 or pid == me or \
                pgid == mine or p.get('ppid') != 1:
            continue
        s = tie(p)
        if s:
            tied.append((s, p))
    if not tied:
        return [], tie, {}
    ids = [p['pid'] for _s, p in tied]
    leads = {p['pgid'] for _s, p in tied if p['pid'] == p['pgid']}
    ids += [m['pid'] for m in procs if m.get('pgid') in leads and m.get('pid') not in ids]
    clean = ap.plain_cmds(ids)  # read before anything is signalled: an ended process can no longer be read
    found = []
    for s, p in tied:
        cmd = _args(p, clean)
        if is_nightlane_cmd(cmd):
            continue
        sf = recs[s].get('surface')
        if sf and ap._is_agent(cmd, ap._agent_names(recs[s])) and tab_exists(sf) is not False:
            continue  # its tab may still be open: close_finished and the owner own that tab
        found.append((s, p))
    return found, tie, clean


def _leftover_targets(found, procs, tie, clean):
    """[(lane id, row, target)]: ('pg', pgid) for an orphan leading its own group when every member of that group is
    tied to the same lane (none of them nightlane's or this process), else ('pid', pid). An orphan inside a group
    signalled whole is not signalled again."""
    me = os.getpid()
    groups = {}
    for p in procs:
        if isinstance(p.get('pgid'), int):
            groups.setdefault(p['pgid'], []).append(p)
    whole = {p['pgid'] for s, p in found if p['pid'] == p['pgid'] and all(
        m.get('pid') != me and not is_nightlane_cmd(_args(m, clean)) and tie(m) == s
        for m in groups.get(p['pgid'], [p]))}
    out = []
    for s, p in found:
        if p['pgid'] in whole:
            if p['pid'] == p['pgid']:
                out.append((s, p, ('pg', p['pgid'])))
        else:
            out.append((s, p, ('pid', p['pid'])))
    return out


def _shown_cmd(p, clean):
    """Row `p`'s command for a log line or a message, cut to 100 chars, never with the environment (macOS `ps -E`
    rows carry it, secrets included, after the arguments): `clean` (core.plain_cmds) when it has the pid, else only
    the program's name."""
    cmd = clean.get(p.get('pid'))
    if cmd is None:
        first = (p.get('cmd') or '').split(None, 1)
        cmd = (os.path.basename(first[0]) + ' …') if first else '?'
    return cmd[:100]


def _signal(target, sig):
    """→ None when sent, else 'gone' or 'refused' (any other OSError too: one failed kill must not stop the sweep
    after it signalled others, or they would go unreported)."""
    kind, n = target
    try:
        (ap.killpg if kind == 'pg' else ap.kill)(n, sig)
    except ProcessLookupError:
        return 'gone'
    except OSError:
        return 'refused'
    return None


def end_lane_leftovers(all_lanes, mem, q, at):
    """At most every LEFTOVER_EVERY s: end the orphans ended lanes left (leftovers), SIGTERM, then SIGKILL after
    LEFTOVER_TERM_GRACE for what is still listed; one log line each; each lane's manager hears once, in one prompt
    per manager, what was ended (`[sup] end_leftovers = off`: what would be, and nothing is signalled)."""
    if os.environ.get('NIGHTLANE_TEST_NO_LEFTOVER_SWEEP'):  # the test sandbox: no real process is read or signalled
        return
    rec = mem.setdefault('~leftovers', {})
    if at - rec.get('at', 0) < LEFTOVER_EVERY:
        return
    rec['at'] = at
    procs = ap.proc_table()
    found, tie, clean = leftovers(all_lanes, q, at, procs)  # clean: commands without the environment, for the report
    if not found:
        return
    on = end_leftovers_on()
    words = {}
    if on:
        targets = _leftover_targets(found, procs, tie, clean)
        sent = {tg: _signal(tg, signal.SIGTERM) for _s, _p, tg in targets}
        if None in sent.values():
            time.sleep(LEFTOVER_TERM_GRACE)
            # still there = still tied to the same lane: a pid or group id the system handed to another process
            # within the grace is not this lane's (review U6)
            now = ap.proc_table()
            alive = {(x.get('pid'), x.get('cmd'), tie(x)) for x in now}
            groups = {(x.get('pgid'), tie(x)) for x in now}
            for s, p, tg in targets:
                if sent[tg] is None and ((tg[1], s) in groups if tg[0] == 'pg'
                                         else (p['pid'], p.get('cmd'), s) in alive):
                    # 'gone': it exited between the re-read and the SIGKILL, so it ended (reported 'ended')
                    sent[tg] = {None: 'killed', 'gone': 'gone'}.get(_signal(tg, signal.SIGKILL), 'refused')
        for s, p, tg in targets:
            words[p['pid']] = {'refused': 'could not end', 'killed': 'killed (SIGKILL)'}.get(sent[tg], 'ended')
    told = rec.setdefault('told', [])
    by_lane = {}
    for s, p in found:
        word = words.get(p['pid'], 'ended (its group)') if on else 'would end'
        line = f"pid {p['pid']} ({_age_words(p.get('age'))}): {_shown_cmd(p, clean)}"
        if f"{s}:{p['pid']}" not in told:  # logged and told once: report-only finds the same pids every sweep
            slog(f'leftover of lane {s}: {word} {line}')
            told.append(f"{s}:{p['pid']}")
            by_lane.setdefault(s, []).append(f'{word} {line}')
    del told[:-500]
    recs = dict(all_lanes)
    pend = rec.setdefault('queued', {})
    head = ('orphaned processes of ended lanes (they carry the lane mark), '
            + ('ended by the supervisor' if on else 'NOT ended because `[sup] end_leftovers` is off'))
    for s, ls in by_lane.items():
        mgr = (route(q, recs[s]) or {}).get('surface') or ''
        e = pend.setdefault(mgr, {'at': at, 'lanes': []})
        e['lanes'].append(f'lane {s}: ' + '; '.join(ls))
        e['text'] = f"{head}: " + ' | '.join(e['lanes']) + '.'


def deliver_leftover_wakes(mem, q, at):
    """Type each pending leftover report into its manager; untaken after ERR_WAKE_WAIT s, or no manager → the
    owner's channels."""
    pend = (mem.get('~leftovers') or {}).get('queued') or {}
    for mgr, e in list(pend.items()):
        if mgr and wake_manager(mgr, e['text'], dict(q, handoff=manager_plan(*manager_of_tab(q, mgr), q))):
            pend.pop(mgr)
        elif not mgr or at - e.get('at', at) >= ERR_WAKE_WAIT:
            slog('leftover report: no manager took it, sent to the owner instead')
            ap.notify(t('sup.prefix', text=e['text']))
            pend.pop(mgr)


def slept_for(clock, gap, mono):
    """How much of a tick gap the Mac really slept. `ap.mono_now()` stops while the Mac sleeps and is shared by every
    process since boot, so wall gap − monotonic gap = sleep; a gap with the Mac awake is the supervisor not running,
    when lanes could work. No `mono` saved yet (older memory) or a reboot (monotonic went back): the whole gap."""
    m = clock.get('mono')
    if not isinstance(m, (int, float)) or mono < m:
        return gap
    return max(0, gap - (mono - m))


def slept_deadline(s, st, gap, at=None):
    """The Mac slept `gap` s: no lane could work then, so a live lane's deadline moves by the gap. Lanes revived after a
    sleep found their window used up and ended "deadline reached" one cycle later with units open (7 + 12 Dec).
    Only the part of the sleep after the lane started counts: a lane started after a weekend asleep keeps its window."""
    cur = ap.load(s) or st
    if cur.get('status') not in ap.LIVE + ap.HELD or not cur.get('deadline'):
        return
    t0 = ap.iso_epoch(cur['started']) if cur.get('started') else None
    if t0:
        gap = min(gap, max(0, (at or time.time()) - t0))
    if gap < SLEEP_GAP * INTERVAL:
        return
    new = ap.shift_deadline(cur, gap)
    st['deadline'] = cur['deadline']
    if isinstance(cur.get('stopfail'), dict):  # the dead-reply time (core.clear_attention) must not count it twice
        cur['stopfail']['slept'] = (cur['stopfail'].get('slept') or 0) + int(gap)
    ap.save(cur, s)
    ap.log(f'deadline moved to {new:%H:%M} (slept {int(gap // 60)} min)', s)


def retry_deadline(all_lanes, mem, at, slept=False):
    """A reply that sat in Claude Code's API retry loop (turnlog streak) could not work: when the streak ends, its
    length goes back on the lane's deadline. Counted tick by tick (`m['retry_dl']`), so a sleep tick adds nothing
    (slept_deadline moved the deadline for it). 12 Dec: lanes lost hours of their window to a proxy outage."""
    for s, st in all_lanes:
        m = mem.get(s) if isinstance(mem.get(s), dict) else None
        r = m.get('retry_dl') if m else None
        if st.get('status') not in ap.LIVE:
            if r is not None:
                m.pop('retry_dl', None)
            continue
        tl = turnlog.read(st, at)
        if tl is None:
            continue  # transcript unreadable: keep what we counted
        sf = st.get('stopfail') if isinstance(st.get('stopfail'), dict) else None
        if tl.get('retrying_since'):
            m = mem.setdefault(s, {})
            if not isinstance(r, dict):
                r = m['retry_dl'] = {'lost': 0 if slept else max(0, at - tl['retrying_since']), 'seen': at,
                                     'start': tl['retrying_since']}
            else:
                r['lost'] = r.get('lost', 0) + (0 if slept else max(0, at - r.get('seen', at)))
                r['seen'] = at
            if sf and sf.get('since'):
                r['sf_since'] = sf['since']  # this streak overlaps a StopFailure run: clear_attention counts that part
            continue
        if not isinstance(r, dict):
            continue
        m.pop('retry_dl', None)
        lost = r.get('lost', 0)
        cur = ap.load(s) or st
        csf = cur.get('stopfail') if isinstance(cur.get('stopfail'), dict) else None
        since = r.get('sf_since') or (csf or {}).get('since')
        # the same dead minutes must move the deadline once (review R2): the part of the streak inside a StopFailure
        # run goes to `stopfail.slept` while the run is open (clear_attention skips it), and is dropped when the run
        # was already cleared and counted
        both = min(lost, max(0, r.get('seen', at) - max(r.get('start') or 0, since))) if since else 0
        if both and csf and csf.get('since'):
            csf['slept'] = (csf.get('slept') or 0) + int(both)
            ap.save(cur, s)
        elif both:
            lost -= both
        if cur.get('fresh_at'):  # a revive past the deadline gave a fresh window: streak time before it is in there
            lost = min(lost, max(0, r.get('seen', at) - cur['fresh_at']))
        if lost < ap.DEAD_MIN:
            continue
        new = ap.shift_deadline(cur, lost) if cur.get('status') in ap.LIVE else None
        if new:
            st['deadline'] = cur['deadline']
            ap.save(cur, s)
            ap.log(f'deadline moved to {new:%H:%M} ({int(lost // 60)} min lost to API retries)', s)


def watch_load(all_lanes, mem, at, load=None, cores=None):
    """The machine's load, watched so nobody has to (s43: "check load stays < 3× cores while 4 lanes run"). Keeps
    today's peak 1-min load with the lanes running then, and the load at the most lanes at once, in mem['~load'];
    alerts once a day when the load stays over LOAD_FACTOR × cores for LOAD_SECS (13 Dec 00:03: load 463 on 14 cores
    from seven full suites at once, before the machine-wide test slots). Returns mem['~load']."""
    if load is None:
        try:  # NIGHTLANE_SUP_LOAD: a fixed load in place of the machine's (the test suite sets 0: 16 Dec, four
            # supervisor tests got a real "load 114" notice while lanes ran beside the suite)
            v = os.environ.get('NIGHTLANE_SUP_LOAD')
            load = float(v) if v not in (None, '') else os.getloadavg()[0]
        except (OSError, ValueError):
            return mem.get('~load')
    cores = cores or os.cpu_count() or 1
    n = sum(1 for _, st in all_lanes if isinstance(st, dict) and st.get('status') == 'running')
    day = dt.date.fromtimestamp(at).isoformat()
    w = mem.get('~load') if isinstance(mem.get('~load'), dict) else {}
    if w.get('day') != day:
        w = {'day': day}
    if load > w.get('peak', -1):
        w.update(peak=round(load, 2), peak_at=at, peak_lanes=n)
    if n > w.get('most_lanes', -1) or (n == w.get('most_lanes') and load > w.get('most_lanes_load', -1)):
        w.update(most_lanes=n, most_lanes_load=round(load, 2))
    w['cores'] = cores
    limit = LOAD_FACTOR * cores if LOAD_FACTOR > 0 else None
    if limit and load > limit:
        w.setdefault('over_since', at)
        if at - w['over_since'] >= LOAD_SECS and not w.get('alerted'):
            w['alerted'] = at
            mins = max(1, int((at - w['over_since']) // 60))
            slog(f'ALERT load: {load:.1f} on {cores} cores, over {LOAD_FACTOR:g}× for {mins} min with {n} lanes running')
            ap.notify(t('sup.prefix', text=t('sup.load_high', load=f'{load:.0f}', cores=cores, factor=f'{LOAD_FACTOR:g}',
                                             mins=mins, n=n)))
    else:
        w.pop('over_since', None)
    mem['~load'] = w
    return w


def load_line(mem=None):
    """`load today: peak 11.2 at 09:14 (4 lanes running) · most lanes at once: 4 (load 11.2) · alert over 42 (3× 14
    cores)`, or None before the first tick of the day."""
    mem = jload(MEM, {}) if mem is None else mem
    w = mem.get('~load') if isinstance(mem.get('~load'), dict) else {}
    if w.get('day') != dt.date.today().isoformat() or 'peak' not in w:
        return None
    cores = w.get('cores') or os.cpu_count() or 1
    alert_part = (f'alert over {LOAD_FACTOR * cores:g} ({LOAD_FACTOR:g}× {cores} cores)' if LOAD_FACTOR > 0
                  else 'load alert off')
    hit = f" · ALERTED at {_hhmm(w['alerted'])}" if w.get('alerted') else ''
    n = w.get('peak_lanes', 0)
    return (f"load today: peak {w['peak']:g} at {_hhmm(w['peak_at'])} ({n} lane{'' if n == 1 else 's'} running) · "
            f"most lanes at once: {w.get('most_lanes', 0)} (load {w.get('most_lanes_load', 0):g}) · {alert_part}{hit}")


def tick(at=None):
    at = at or time.time()
    mem = jload(MEM, {})
    try:
        drop_dead(mem)  # a dead chain can never fire and only blocks the morning report
    except Exception as e:
        report_error('dead chains', repr(e), at)
    q = jload(QUEUE, {})
    all_lanes = list(lanes())
    hold = None
    # sleep: ticks far apart = the Mac slept → shift the quiet timers to now, no resumes this tick
    clock = mem.get('~tick') if isinstance(mem.get('~tick'), dict) else {}
    gap = at - clock['at'] if isinstance(clock.get('at'), (int, float)) else 0
    woke = clock.get('woke', 0)
    mono = ap.mono_now()
    # only the part of the gap the Mac really slept: a gap with it awake (a slow or stopped supervisor) is no sleep,
    # and a dark wake (5-15 s awake with the lid closed) is still one, so a reply typed there does not die again
    slept = slept_for(clock, gap, mono) if gap > SLEEP_GAP * INTERVAL else 0
    asleep = slept > SLEEP_GAP * INTERVAL
    if asleep:
        slog(f'slept {int(slept)} s — quiet timers shifted, no resumes this tick')
        woke, hold = at, 'slept'
        for m in mem.values():
            if isinstance(m, dict):
                if m.get('last_resume'):
                    m['last_resume'] += slept
                if isinstance(m.get('next_resume'), (int, float)):
                    m['next_resume'] += slept
                if isinstance(m.get('pending'), dict):
                    m['pending']['ts'] = m['pending'].get('ts', at) + slept
        for r in (mem.get('~backend') or {}).values():  # the sleep is not time the terminal was down
            if isinstance(r, dict) and isinstance(r.get('since'), (int, float)):
                r['since'] += slept
        for s, st in all_lanes:
            try:
                slept_deadline(s, st, slept, at)
            except Exception as e:
                report_error(f'sleep deadline {s}', repr(e), at)
    prev = clock.get('at') if isinstance(clock.get('at'), (int, float)) else None
    mem['~tick'] = {'at': at, 'woke': woke, 'mono': mono}
    try:
        watch_load(all_lanes, mem, at)
    except Exception as e:
        report_error('load watch', repr(e), at)
    try:
        forget_closed_tabs(mem, at)
    except Exception as e:  # noqa: BLE001 — housekeeping never stops a tick
        report_error('closed tab files', repr(e), at)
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
    old = 0
    for s, st in all_lanes:
        try:
            old += end_gate(s, st, mem.setdefault(s, {}), q, at, prev) == 'old'
        except Exception as e:
            report_error(f'hand-off check {s}', repr(e), at)
    if old:
        slog(f"skipped {old} old hand-off{'' if old == 1 else 's'} (ended before this supervisor's last tick or "
             f"over {int(FRESH // 3600)} h ago)")
    moved = set()
    try:
        moved = watch_backends(all_lanes, mem, at, hold)
    except Exception as e:
        report_error('terminal check', repr(e), at)
    try:
        moved |= move_back_to_tab(all_lanes, mem, at, hold)
    except Exception as e:
        report_error('move back', repr(e), at)
    try:
        moved |= auto_recover(all_lanes, mem, at, hold)
    except Exception as e:
        report_error('crash recovery', repr(e), at)
    tabs = []
    for s, st in all_lanes:
        if s in moved:
            continue  # it is a headless lane now (or recover just brought it back); the next tick sees it as it is
        if st.get('backend') == 'headless':
            # Its runner process owns it (limits, retries); it still counts for the breaker above.
            # But a runner that died (reboot, OOM, killed shell) is restarted by the watchdog.
            try:
                watchdog(s, st, mem.setdefault(s, {}), at, hold)
                headless_finish(s, st, mem[s], q, at, deliver=False)  # one wake below
            except Exception as e:
                report_error(f'watchdog {s}', repr(e), at)
            continue
        try:
            handle(s, st, mem.setdefault(s, {}), q, at, hold, woke, deliver=False)
            tabs.append((s, st))
        except Exception as e:  # one broken lane file must not stop the others
            report_error(s, repr(e), at)
        refresh_sidebar(s, mem.setdefault(s, {}))
    try:
        tend_lane_tabs(all_lanes, mem)
    except Exception as e:
        report_error('lane tabs', repr(e), at)
    try:
        tend_home(q, all_lanes)
    except Exception as e:
        report_error('manager workspace', repr(e), at)
    try:
        failed_starts(mem, at)
    except Exception as e:
        report_error('start check', repr(e), at)
    try:
        api_watch(all_lanes, mem, at)
    except Exception as e:
        report_error('api check', repr(e), at)
    try:
        retry_deadline(all_lanes, mem, at, slept=asleep)
    except Exception as e:
        report_error('retry deadline', repr(e), at)
    try:
        waits_over(all_lanes, mem, at)  # a lane parked on a date: its manager hears when the date has come
    except Exception as e:
        report_error('dated waits', repr(e), at)
    try:
        deliver_wakes(mem, q, dict(all_lanes), save=save_mem)
    except Exception as e:
        report_error('manager wake', repr(e), at)
    from nightlane import launcher
    for s, st in all_lanes:  # the tab that ran `nightlane run` hears the end and the land too
        try:
            launcher.tend(s, st, mem.setdefault(s, {}), q, at)
        except Exception as e:
            report_error(f'launcher note {s}', repr(e), at)
    closed = 0
    try:
        replaced = newer_runs(all_lanes)
    except Exception as e:
        replaced = {}
        report_error('newer runs', repr(e), at)
    for s, st in tabs:  # after the wake: a tab whose news is still waiting for the manager stays open
        try:
            closed += bool(close_finished(s, st, mem[s], q, at, newer=replaced.get(s)))
        except Exception as e:
            report_error(s, repr(e), at)
    try:
        end_lane_leftovers(all_lanes, mem, q, at)
    except Exception as e:
        report_error('leftover processes', repr(e), at)
    try:
        deliver_leftover_wakes(mem, q, at)
    except Exception as e:
        report_error('leftover report', repr(e), at)
    if closed:  # the panes changed — re-tile the lanes still running now, not a tick later
        (mem.get('~tiles') or {}).pop('sig', None)
        try:
            tend_lane_tabs(all_lanes, mem)
        except Exception as e:
            report_error('lane tabs', repr(e), at)
    try:
        tidy_manager(q, mem, at)
    except Exception as e:
        report_error('manager tidy', repr(e), at)
    try:
        resume_failed_managers(q, mem, at, slept=asleep)
    except Exception as e:
        report_error('manager resume', repr(e), at)
    try:
        nudge_idle_managers(q, mem, at, all_lanes)
    except Exception as e:
        report_error('manager nudge', repr(e), at)
    try:
        close_planned(q, mem, at)
    except Exception as e:
        report_error('suggestion close', repr(e), at)
    try:
        deliver_error_wake(q, at)
    except Exception as e:
        report_error('manager alert', repr(e), at)
    try:
        from nightlane import remind  # durable reminders, into the manager tab (or their own --tab)
        remind.deliver(q, at)
    except Exception as e:
        report_error('reminders', repr(e), at)
    try:
        morning_report(q, mem, at)
    except Exception as e:
        report_error('morning report', repr(e), at)
    try:
        selfcheck_round(q, mem, at)
    except Exception as e:
        report_error('selfcheck', repr(e), at)
    save_mem(mem)
    after = fallback_after()
    write_heartbeat(at, all_lanes, {k: dict(r, move_at=r['since'] + after * 60 if after and r.get('state') == 'down'
                                            else None) for k, r in (mem.get('~backend') or {}).items()})


SELFCHECK_EVERY = _num('NIGHTLANE_SUP_SELFCHECK_EVERY', 3600)


def selfcheck_round(q, mem, at):
    """Hourly: check this state dir's lanes' turns against Claude Code's transcripts (selfcheck.py), so nightlane
    finds its own wrong guesses before the owner does (9 Dec: the owner found ~10 a day by hand). Findings not yet
    told go, every tick until one lands, to the manager of a nightlane source checkout when one is registered."""
    from nightlane import selfcheck
    sc = mem.setdefault('~selfcheck', {})  # every mem entry is a dict: live() and tick() read them all as one
    if at - sc.get('at', 0) >= SELFCHECK_EVERY:
        sc['at'] = at
        new = selfcheck.record(selfcheck.scan(ap.STATE_DIR, at=at), at)
        if new:
            slog(f'selfcheck: {len(new)} new wrong guess(es) — ' + '; '.join(x['kind'] for x in new))
    mgrs = q.get('managers') if isinstance(q.get('managers'), dict) else {}
    repo = next((r for r, m in sorted(mgrs.items()) if isinstance(m, dict) and m.get('surface')
                 and selfcheck.is_nightlane_source(r)), None)
    items = selfcheck.untold() if repo else []
    if items and wake_manager(mgrs[repo]['surface'], selfcheck.wake_text(items),
                              dict(q, handoff=manager_plan(repo, mgrs[repo], q))):
        selfcheck.mark_told([x['id'] for x in items], at)


def failed_starts(mem, at):
    """One alert per tab `run` launched that has no lane file a minute later (the launch never ran or died)."""
    from nightlane import run
    for tab, e in run.check_starts(at):
        goal = os.path.basename(str(e.get('goal')))
        kw = dict(goal=goal, backend=e.get('backend'), tab=tab, secs=run.START_GRACE, script=e.get('launch'))
        alert(mem.setdefault('~starts', {}), f'nostart:{tab}:{e.get("ts")}', t('sup.no_start', **kw),
              t('sup.no_start', 'en', **kw))


WATCHDOG_GRACE = _num('NIGHTLANE_SUP_WATCHDOG_GRACE', 120)  # a dead runner this quiet → restart it


def watchdog(s, st, m, at, hold=None):
    """A live headless lane whose runner process is gone gets `nightlane headless <goal>` again (the runner
    continues at the same cycle and deadline). Not when: the owner pressed ctrl-c (`interrupted`), the deadline is
    past, the heartbeat is fresh (a runner that is just starting, or a live one: see headless.runner_state), the machine just woke / the breaker holds, or
    NIGHTLANE_SUP_WATCHDOG=0. Restarts count toward the quarantine gate, so a runner that keeps dying stops being
    restarted after QUAR_MAX of them in QUAR_WINDOW. Returns the action taken, for tests and the log."""
    from nightlane import headless
    if str(ap._cfg('NIGHTLANE_SUP_WATCHDOG', '1')).lower() in ('0', 'false', 'no', 'off'):
        return None
    if st.get('status') not in ap.LIVE or st.get('interrupted'):
        return None
    if st.get('move_back_ready'):  # its runner left for a tab (move_back_to_tab): restarting it makes two agents
        return None
    # A live pid only counts with a fresh heartbeat (the runner beats during limit waits and pauses too);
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


# A tab lane whose terminal program is gone for good moves to the headless backend. Once a tick, each
# tab backend a running lane uses is pinged. "down" (connection refused / no socket / not found: backends.down_reason)
# starts a clock in mem['~backend']; any answer stops it. After FALLBACK_AFTER minutes of "down" a running lane is
# stopped like `nightlane stop` does and its goal goes on headless, from the same cycle, deadline and limits.
# "refused" (Access denied: cmux only talks to processes started inside one of its tabs) is never a reason to move a
# lane: it says the supervisor itself is in the wrong place, and status/doctor say so. A timeout or another error is
# neither: the clock is left as it was.
REFUSED_RE = re.compile(r'access denied|only processes started inside', re.I)
MOVABLE = ('running', 'stalled')  # a paused lane stays paused: the owner paused it
TAB_ONLY = ('workspace', 'backend_socket', 'shares_workspace', 'spawn', 'attention', 'human_at', 'summary_at',
            'summary_gaveup_at', 'stopped_in_tab_at',
            'limit', 'interrupted', 'runner_pid', 'caffeinate_pid', 'launcher', 'last_stop_key', 'deferred_end',
            'deferred_cycle_started', 'deferred_since', 'deferred_stops', 'ended_session', 'ended_cycle_started', 'paused_from', 'paused_at', 'paused_end')


def fallback_after():
    """Minutes a tab backend may stay down before its lanes move to headless (config `[sup] fallback_after`,
    default 15); None when it is `off` (or 0)."""
    v = str(ap._cfg('NIGHTLANE_SUP_FALLBACK_AFTER', '15') or '15').strip().lower()
    if v in ('off', 'false', 'no', 'never'):
        return None
    try:
        n = float(v)
    except ValueError:
        return 15.0
    return n if n > 0 else None


def backend_answer(b):
    """('ok' | 'down' | 'refused' | 'other', why) for one ping of backend `b`."""
    why = b.ping()
    if not why:
        return 'ok', None
    if getattr(b, 'down', None):
        return 'down', b.down
    if REFUSED_RE.search(str(why)):
        return 'refused', str(why)
    return 'other', str(why)


def watch_backends(all_lanes, mem, at, hold=None):
    """Ping the backend of every running tab lane (once per backend), keep the down/refused record, move the lanes
    of a backend down for FALLBACK_AFTER minutes. A backend with a record but no running tab lane left (the move took
    them all) is still pinged, so its answer is seen, said once and the record clears (21 Dec: `~backend` said
    "down" an hour after cmux answered, and the restart path never ran). Returns the ids of the lanes moved this
    tick."""
    seen = mem.setdefault('~backend', {})
    after = fallback_after()
    asked, moved = set(), set()

    def ask(b, key):
        asked.add(key)
        state, why = backend_answer(b)
        note_answer(mem, key, state, at)  # the steady window move_back_to_tab waits for
        prev = seen.get(key) or {}
        if state in ('down', 'refused') and prev.get('state') != state:
            seen[key] = {'state': state, 'why': why, 'since': at, 'name': b.name}
            slog(f'{b.name} is not answering ({why})' + (
                f' — its lanes move to headless after {after:g} min' if after else ' — moving to headless is off')
                if state == 'down' else f'{b.name} refuses the supervisor ({why}): it cannot watch tab lanes there')
        elif state == 'ok' and prev:
            if prev.get('state') == 'down':
                slog(f"{b.name} answers again (it did not from {_hhmm(prev.get('since', at))})")
                restart_seen(mem, at, f'{b.name} answers again', b.name, crash=prev.get('since', at))
            seen.pop(key, None)
    for s, st in all_lanes:
        if st.get('backend') == 'headless' or st.get('status') not in MOVABLE or st.get('interrupted'):
            continue
        try:
            if at >= ts(st['deadline']):
                continue
        except (KeyError, TypeError, ValueError):
            continue
        b = bk(s)
        key = f"{b.name}:{st.get('backend_socket') or ''}"
        if key not in asked:
            ask(b, key)
        cur = seen.get(key) or {}
        if cur.get('state') != 'down' or after is None or hold or at - cur['since'] < after * 60:
            if cur.get('state') != 'down' and isinstance(mem.get(s), dict):
                for k in ('move_hold', 'move_tries'):  # it answered before the move: a later outage starts afresh
                    mem[s].pop(k, None)
            continue
        m = mem.setdefault(s, {})
        if m.get('moved'):
            continue
        if move_to_headless(s, st, m, at, cur):
            moved.add(s)
    for key, rec in list(seen.items()):  # no running tab lane asked for it this tick
        if key in asked or not isinstance(rec, dict):
            continue
        name, _, sock = key.partition(':')
        try:
            ask(backends.get(rec.get('name') or name or None, sock or None), key)
        except Exception as e:
            report_error(f'backend {key}', repr(e), at)
    if not seen:
        mem.pop('~backend', None)
    return moved


def auto_recover_on():
    """Config `[sup] auto_recover` / NIGHTLANE_SUP_AUTO_RECOVER (default on)."""
    v = str(ap._cfg('NIGHTLANE_SUP_AUTO_RECOVER', '1') or '1').strip().lower()
    return v not in ('0', 'off', 'false', 'no', 'never')


def restart_seen(mem, at, why, backend='cmux', crash=None):
    """Note that the terminal app restarted (first sign wins; `crash` = when it went down, when known);
    auto_recover acts once the tabs settle."""
    r = mem.setdefault('~recover', {})
    if r.get('since'):
        return
    r.update(since=at, crash=crash or at, why=why, backend=backend, fp=None, still=None)
    slog(f'terminal restart seen ({why}) — `nightlane recover` runs once the tabs settle')


_BOOT = {}


def booted():
    """This computer's boot time, read once per supervisor process (it cannot change while we run)."""
    if 'at' not in _BOOT:
        from nightlane import recover as rc
        _BOOT['at'] = rc.boot_time()
    return _BOOT['at']


def after_boot(mem, at, boot):
    """The first tick after a reboot (launchd starts the supervisor at login): live tab lanes whose heartbeat
    predates the boot lost their agents → the same recovery as after a cmux crash (crash time = their last
    heartbeat). Their terminal not running yet → said once; the headless fallback rule (watch_backends) applies."""
    from nightlane import recover as rc
    r = mem.setdefault('~recover', {})
    if not boot or r.get('boot') == boot:
        return
    r['boot'] = boot
    old = rc.before_boot(boot, at)
    if not old:
        return
    last = max(rc.last_beat(st) or boot for _, st in old)
    name = old[0][1].get('backend') or 'cmux'
    slog(f'the computer restarted at {_hhmm(boot)}: {len(old)} lane(s) last heard of before it')
    restart_seen(mem, at, f'the computer restarted at {_hhmm(boot)}', name, crash=last)
    down = [x for x in (mem.get('~backend') or {}).values() if isinstance(x, dict) and x.get('state') == 'down']
    if not down:
        return  # the terminal answers: auto_recover brings the lanes back once its tabs settle
    after = fallback_after()
    kw = dict(at=_hhmm(boot), backend=down[0].get('name') or name, n=len(old))
    if after:
        msg = t('sup.reboot_down', move=_hhmm(down[0].get('since', at) + after * 60), **kw)
    else:
        msg = t('sup.reboot_down_stay', **kw)
    alert(r, f'reboot:{int(boot)}', msg, f'The computer restarted at {_hhmm(boot)}: {msg}', wake=False)


def auto_recover(all_lanes, mem, at, hold=None):
    """A terminal restart was seen (it answers again after being down, the cmux app pid changed, or a lane
    tab turned into a bare shell) → wait until the tabs settle (tree unchanged RECOVER_SETTLE s, at most
    RECOVER_CAP s after the restart), then run `nightlane recover` once, each lane counted by the quarantine gate,
    and send ONE notify. → the tab ids recover handled (the tick leaves them alone this round)."""
    if not auto_recover_on():
        mem.pop('~recover', None)
        return set()
    from nightlane import recover as rc
    r = mem.setdefault('~recover', {})
    after_boot(mem, at, booted())
    pid = rc.app_pid()
    if pid:
        if r.get('pid') and pid != r['pid']:
            restart_seen(mem, at, f"the cmux app restarted (pid {r['pid']} → {pid})")
        r['pid'] = pid
    for s, st in all_lanes:
        m = mem.get(s)
        if isinstance(m, dict) and m.pop('shell', None):
            restart_seen(mem, at, f'the agent in tab {s} is gone, a shell is left')
    if not r.get('since') or hold:
        return set()
    live = rc.live_lanes(at)
    b = bk(live[0][0] if live else None)
    surfaces = rc.tree(b)
    fp = rc.tree_print(b, surfaces)
    if fp is not None and fp != r.get('fp'):
        r.update(fp=fp, still=at)
    settled = fp is not None and at - r['still'] >= RECOVER_SETTLE
    if not settled and at - r['since'] < RECOVER_CAP:
        return set()
    return run_recovery(mem, at, r, b, surfaces)


def run_recovery(mem, at, r, b, surfaces=None):
    """One pass of `nightlane recover` from the supervisor + one notify. → tab ids it touched."""
    from nightlane import recover as rc
    mem['~recover'] = {'pid': r.get('pid'), 'done': int(at), 'boot': r.get('boot')}
    steps = rc.plan(at)
    since = r.get('crash') or r.get('since', at)
    done, fails, mgr, lanes_total = set(), [], None, 0
    for step in steps:
        if step['action'] not in ('relaunch', 'open'):
            if step['action'] != 'none':
                slog(f'RECOVER {rc.describe(step)}')
            continue
        name, tab = step['name'], step['tab']
        if step['kind'] == 'lane':
            lanes_total += 1
            m = mem.setdefault(tab, {})
            m['recover_tried'] = int(at)
            m.pop('shell', None)
            if quarantine_gate(tab, step['st'], m, at, name, 'its recovery after the terminal restart'):
                done.add(tab)
                fails.append(t('sup.recover_quarantined', name=name))
                continue
        step['crash_at'] = since
        try:
            line = rc.run_step(step, resume=lambda s, c=None, n=name: run_resume(s, n, 'after the terminal restart',
                                                                                 crash_at=c))
        except Exception as e:
            line = f'{name}: {e}'
        slog(f'RECOVER {line}')
        done.add(tab)
        if step['kind'] == 'manager':
            mgr = bool(step.get('ok'))
            if not mgr:
                fails.append(line)
        elif not step.get('ok'):
            fails.append(line)
    if not lanes_total and mgr is None:
        slog('RECOVER: nothing to bring back')
        return done
    back = lanes_total - sum(1 for s in steps if s['kind'] == 'lane' and s['action'] in ('relaunch', 'open')
                             and not s.get('ok'))
    skip = {s['tab'] for s in steps} | rc.nightlane_tabs()  # the same tabs `recover --chats` would offer
    try:
        others = rc.other_shells(b, skip, surfaces)
    except Exception:
        others = 0
    key = 'sup.recovered' if back == lanes_total else 'sup.recovered_some'
    parts = [t(key, backend=r.get('backend') or b.name, at=_hhmm(since), n=back, total=lanes_total)]
    if mgr:
        parts[0] += ', ' + t('sup.recovered_mgr')
    if others:
        parts.append(t('sup.recovered_chat') if others == 1 else t('sup.recovered_chats', n=others))
    msg = '; '.join(parts + fails)
    alert(mem['~recover'], f'recovered:{int(since)}', msg,
          f"The terminal restarted at {_hhmm(since)} ({r.get('why')}); nightlane recover ran: {msg}", wake=False)
    return done


def tab_agent_cleared(s, cur, m, at, name):
    """Before tab lane `s` moves to headless its tab's agent must be gone, so one worktree never has two agents.
    21 Dec: cmux refused connections for an hour while every tab kept running; three moved lanes' tab agents went on
    working beside the new headless agents (one committed a unit 42 min after the move). Closing the tab goes through
    the terminal app, which is what was down, so the agent is found by the tab id in its environment (core.tab_agents).
    While its turn is in flight it is left to finish, up to the lane's long-turn limit from the cycle's start; then it
    is ended (core.end_tab_agent: SIGTERM, SIGKILL on a later try). → 'gone' (no agent carries the tab id) or 'ended';
    None = hold the move this tick (one log line per reason, kept in mem `move_hold`)."""
    import signal

    def hold(reason, text):
        if m.get('move_hold') != reason:
            m['move_hold'] = reason
            slog(f'not moving {name} ({s}) to headless yet: {text}')
        return None
    agents = ap.tab_agents(cur, s)
    if not agents:
        return 'gone'
    started = cur.get('cycle_started')
    cap = started + long_turn_secs(cur) if isinstance(started, (int, float)) and not isinstance(started, bool) else at
    if ap.cycle_in_flight(cur) and at < cap:
        return hold('turn', f"the tab's agent is mid-turn (cycle {cur.get('cycle')}) — waiting for the turn to end, "
                            f'at most until {_hhmm(cap)}')
    tries = m.get('move_tries') or 0
    m['move_tries'] = tries + 1
    sig = signal.SIGKILL if tries else signal.SIGTERM
    word, left = ap.end_tab_agent(cur, s, sig)
    if word == 'alive':
        what = ', '.join(f'{k} {n}' for k, n in left)
        return hold('alive', f"the tab's agent ({what}) still runs after {sig.name} — trying again each tick")
    slog(f"{name} ({s}): the tab's agent " + ('was already gone' if word == 'gone' else
                                              f"ended ({sig.name}{', the turn ran past the cap' if ap.cycle_in_flight(cur) else ''})"))
    return word


def move_to_headless(s, st, m, at, down):
    """Stop tab lane `s` (its state ends as after `nightlane stop`) and start its goal headless from the same cycle,
    deadline and limits: the headless lane file is written first, so `nightlane headless` continues it. Once per lane
    (mem `moved`). Returns the new runner pid, or None when it did not move (and says why in the log)."""
    from nightlane import headless
    cur = ap.load(s) or st
    name = os.path.basename(cur.get('goal') or '?')
    if cur.get('status') not in MOVABLE:
        return None
    hid = headless.lane_id(cur['goal'])
    cwd = cur.get('cwd') or cur.get('repo')
    hit = ap.lane_in_the_way(cur['goal'], cwd, me=s)
    if hit or not cwd:  # another live lane has this goal or checkout (maybe a headless one already): not twice
        m['moved'] = int(at)  # never a second try for this lane
        why = ap.lane_in_the_way_text(hit) if hit else 'the lane has no working directory on record'
        slog(f'not moving {name} ({s}) to headless: {why}')
        return None
    agent = tab_agent_cleared(s, cur, m, at, name)
    if not agent:
        return None  # the tab's agent still runs: held, tried again next tick
    m['moved'] = int(at)  # whatever happens next, never a second try for this lane
    for k in ('move_hold', 'move_tries'):
        m.pop(k, None)
    cur = ap.load(s) or cur  # ending the agent may have run its hooks
    new = {k: v for k, v in cur.items() if k not in TAB_ONLY}
    new.update(status='running', surface=hid, backend='headless', cwd=cwd, moved_from=s, workspace=None,
               heartbeat=int(at))  # the watchdog's grace covers the runner's first seconds
    reason = f"{down.get('name') or 'its terminal'} stopped answering — moved to headless ({hid})"
    ap.release_awake(cur)  # stop it the way `nightlane stop` does, minus the "finished" news: the lane goes on
    cur.update(status='finished', finished_reason=reason, finished_at=ap.now().isoformat(timespec='seconds'),
               spawn=None, moved_to=hid)
    ap.save(cur, s)
    ap.log(f'FINISHED: {reason}', s)
    ap.event('finish', cur, s, reason)
    m['handled'] = m['handoff'] = cur['finished_at']  # not "finished, nothing queued": it did not finish
    ap.save(new, hid)
    argv = headless.respawn_argv(new)
    if os.environ.get('NIGHTLANE_DRY_SPAWN'):
        slog(f"DRY move {s} to headless: {' '.join(argv)}")
        pid = 0
    else:
        p, logp = headless.spawn(argv, cwd, hid)
        pid = p.pid
    ap.log(f'moved here from tab {s}: {reason}', hid)
    ap.event('start', new, hid, f'{name} moved from tab {s} to headless (pid {pid})')
    msg = t('sup.moved_headless', backend=down.get('name') or 'cmux', at=_hhmm(down.get('since', at)), name=name,
            pid=pid) + ' ' + t(f'sup.moved_agent_{agent}')
    slog(f'MOVE {name} ({s}) → headless lane {hid}: {msg}')
    alert(m, f'moved:{name}:{int(at)}', msg, msg + f' Control it: NIGHTLANE_LANE={hid} nightlane status|stop.', st=new)
    return pid or True


# A lane move_to_headless moved goes back into a tab once its old tab's terminal has answered for MOVE_BACK_STEADY s
# in a row (21 Dec: four moved lanes ran headless, out of sight, all night after cmux came back). One agent per
# worktree at every step: the supervisor marks the headless record (`move_back`), the runner leaves at the top of its
# loop (`move_back_ready`, headless.Runner.run), and only once neither its runner nor its agent is alive does a tab
# open with a fresh agent. The new tab gets the normal resume prompt once its agent idles at a prompt (the wait spans
# ticks); if the tab does not open or its prompt never comes, the lane goes back to headless, once per answer streak.
# A lane born headless only because its tab backend did not answer (`nightlane run` gave it a `wants_tab` record: 22 Dec,
# 23 lanes ran out of sight that way) takes the same trip, its record standing in for the old tab. A lane started
# headless by choice (no `moved_from`, no record) is never touched; `[sup] move_back = off` keeps every such lane
# headless.
MOVE_BACK_STEADY = 600  # s of answers in a row before a moved lane moves back
MOVE_BACK_PROMPT_WAIT = 180  # s for the new tab's agent to reach an idle prompt
MOVE_BACK_MIN_LEFT = 600  # a lane this close to its deadline stays headless
MOVE_BACK_DROP = ('runner_pid', 'agent_pid', 'agent_session', 'move_back', 'move_back_ready', 'moved_to',
                  'finished_at', 'finished_reason', 'interrupted')  # caffeinate_pid follows the lane (keep_awake)


def move_back_on():
    """Config `[sup] move_back` / NIGHTLANE_SUP_MOVE_BACK (default on)."""
    v = str(ap._cfg('NIGHTLANE_SUP_MOVE_BACK', '1') or '1').strip().lower()
    return v not in ('0', 'off', 'false', 'no', 'never')


def note_answer(mem, key, state, at):
    """Keep when backend `key` started answering (`mem['~backend_ok'][key]`): any other answer, or a gap of ticks
    (a stopped supervisor, a sleep), starts the window again. A not-ok answer leaves `{'not_ok_at': at}`, so this
    tick's answer is known and the backend is not pinged again for every moved lane."""
    ok = mem.setdefault('~backend_ok', {})
    r = ok.get(key)
    if state != 'ok':
        ok[key] = {'not_ok_at': at}
    elif isinstance(r, dict) and isinstance(r.get('at'), (int, float)) and at - r['at'] <= 3 * INTERVAL:
        r['at'] = at
    else:
        ok[key] = {'since': at, 'at': at}


def answer_since(mem, b, key, at):
    """Since when backend `b` has answered without a break (pinged here unless watch_backends did this tick); None
    while it does not answer."""
    r = (mem.get('~backend_ok') or {}).get(key)
    if not (isinstance(r, dict) and at in (r.get('at'), r.get('not_ok_at'))):
        note_answer(mem, key, backend_answer(b)[0], at)
        r = (mem.get('~backend_ok') or {}).get(key)
    return r.get('since') if isinstance(r, dict) else None


def lane_pid_alive(st):
    """The lane's headless runner (its pid still a nightlane runner) or its agent (its pid still the agent) lives."""
    from nightlane import headless
    rp, gp = st.get('runner_pid'), st.get('agent_pid')
    if rp and headless.pid_alive(rp) and headless.looks_like_runner(headless.cmdline(rp)):
        return True
    if gp and headless.pid_alive(gp):
        cmd = headless.cmdline(gp)
        return cmd is None or ap._is_agent(cmd, ap._agent_names(st))  # unreadable: count it (never two agents)
    return False


def move_back_to_tab(all_lanes, mem, at, hold=None):
    """Move each lane move_to_headless moved back into a tab of its project's workspace (see above). Returns the ids
    to leave alone this tick (a lane mid-move, a new tab waiting for its prompt)."""
    on, skip = move_back_on(), set()
    for s, st in all_lanes:
        m = mem.get(s) if isinstance(mem.get(s), dict) else None
        if m and isinstance(m.get('move_back_wait'), dict) and st.get('backend') != 'headless':
            skip.add(s)
            try:
                move_back_wait(s, st, m, mem, at, hold)
            except Exception as e:  # one lane's trouble never stops the others (it stays left alone this tick)
                report_error(f'move back {s}', repr(e), at)
            continue
        if st.get('backend') != 'headless' or not (st.get('moved_from') or st.get('wants_tab')):
            continue
        try:
            step = move_back_step(s, st, mem, at, hold, on)
        except Exception as e:  # one lane's trouble never stops the others
            report_error(f'move back {s}', repr(e), at)
            continue
        if step:
            skip.add(s)
    for key, r in list((mem.get('~backend_ok') or {}).items()):  # nobody asked this tick: no window to keep
        if not isinstance(r, dict) or r.get('at') != at:  # (a not-ok marker never outlives its tick)
            mem['~backend_ok'].pop(key, None)
    if not mem.get('~backend_ok'):
        mem.pop('~backend_ok', None)
    return skip


def tab_to_go_to(s, st):
    """The tab record headless lane `s` goes (back) into: the old tab move_to_headless left (it names `s` in
    `moved_to`) or, for a lane born headless only because its tab backend did not answer, its `wants_tab` record
    ({backend, backend_socket, workspace}). None: no tab to go to."""
    if st.get('moved_from'):
        old = ap.load(st['moved_from']) or {}
        if old.get('moved_to') != s:
            return None
    else:
        old = st.get('wants_tab')
        old = dict(old) if isinstance(old, dict) else {}
    return old if old.get('backend') and old.get('backend') != 'headless' else None


def move_back_step(s, st, mem, at, hold, on):
    """One moved (or born-headless, `wants_tab`) headless lane, one tick → True while it is mid-move (its runner left
    for the tab)."""
    from nightlane import headless, run, trust
    old = tab_to_go_to(s, st)
    if not old:
        if st.get('move_back') or st.get('move_back_ready'):  # no tab to go back to: it goes on headless (watchdog)
            cur = ap.load(s) or st
            for k in ('move_back', 'move_back_ready'):
                cur.pop(k, None)
            ap.save(cur, s)
        return False
    m = mem.setdefault(s, {})
    pending, ready = st.get('move_back'), st.get('move_back_ready')
    try:
        left = ts(st['deadline']) - at
    except (KeyError, TypeError, ValueError):
        left = 0
    cwd = (st.get('launch') or {}).get('cwd') or st.get('cwd') or st.get('repo')
    stay = (not on or st.get('status') not in MOVABLE or st.get('interrupted') or left < MOVE_BACK_MIN_LEFT
            or recover_line(st) is None
            # a lane born headless may run where the Stop hook is not wired (a tab there would stop after one cycle),
            # or in a folder Claude Code never trusted (a tab there would wait on the trust prompt, and every answer
            # streak would end in a failed move); a moved lane ran in a tab there before
            or (not st.get('moved_from') and (run.hooks_wired(cwd) is not True or trust.trusted(cwd) is not True)))
    b = backends.get(old['backend'], old.get('backend_socket'))
    key = f"{b.name}:{old.get('backend_socket') or ''}"
    since = None if stay else answer_since(mem, b, key, at)
    wait = (stay or hold or since is None or at - since < MOVE_BACK_STEADY or m.get('move_back_failed') == since)
    if ready and not pending and wait:  # it left but its mark was lost: not now, so it goes on headless (watchdog)
        cur = ap.load(s) or st
        cur.pop('move_back_ready', None)
        ap.save(cur, s)
        return False
    if not pending and not ready:  # (a runner that left with its mark lost, at a good time, goes on below)
        if wait:
            return False
        cur = ap.load(s) or st
        cur['move_back'] = int(at)
        ap.save(cur, s)
        if m.get('move_back_asked') != since:  # once per answer streak (a mark the runner wrote over is set again)
            m['move_back_asked'] = since
            slog(f"MOVE BACK {os.path.basename(st['goal'])} ({s}): {b.name} has answered since {_hhmm(since)} — its "
                 f"runner leaves at its next cycle boundary, then the lane goes back into a tab")
        return False
    if not ready:
        if stay or since is None:  # the runner has not left yet: it simply goes on headless
            cur = ap.load(s) or st
            cur.pop('move_back', None)
            ap.save(cur, s)
        return False
    if lane_pid_alive(st):
        return True  # its runner or agent is still on its way out: never a second agent
    if stay:  # called off after the runner left (off, paused, near the deadline): the watchdog restarts it as usual
        cur = ap.load(s) or st
        for k in ('move_back', 'move_back_ready'):
            cur.pop(k, None)
        ap.save(cur, s)
        slog(f"move back of {s} called off — its runner is restarted the usual way")
        return True
    if since is None:
        back_to_headless(s, ap.load(s) or st, m, at, b.name, since, f'{b.name} stopped answering again')
        return True
    cur = ap.load(s) or st
    line = recover_line(cur)
    cwd = (cur.get('launch') or {}).get('cwd') or cur.get('cwd') or cur.get('repo')
    tab = b.new_tab(cwd=cwd, command=line, name=lane_title(cur))
    if not tab:
        back_to_headless(s, cur, m, at, b.name, since, f'{b.name} opened no tab')
        return True
    open_moved_back(s, cur, old, b, tab, mem, at, since, hold)
    return True


def recover_line(st):
    """The fresh agent line for a lane coming back into a tab (recover.relaunch_line), None for another agent."""
    from nightlane import recover
    return recover.relaunch_line(st, fresh=True)[0]


def lane_title(st):
    from nightlane import recover
    return recover.lane_name(st)


def open_moved_back(hid, cur, old, b, tab, mem, at, since, hold=None):
    """The tab opened: the lane's files follow it, it becomes a tab lane like one `nightlane run` started, and the
    headless record ends `finished` with `moved_to`."""
    from nightlane import recover, run
    name = os.path.basename(cur['goal'])
    recover.move_lane(hid, tab)
    ws = None
    try:
        ws = b.workspace_of(tab) if hasattr(b, 'workspace_of') else None
    except Exception:
        ws = None
    new = {k: v for k, v in cur.items() if k not in MOVE_BACK_DROP + ('wants_tab',)}  # it has its tab now
    new.update(status='running', backend=old['backend'], backend_socket=old.get('backend_socket'),
               workspace=ws or old.get('workspace'), launcher='run', surface=tab, moved_from=hid, heartbeat=int(at))
    ap.save(new, tab)
    reason = f'{b.name} answers again — moved back into tab {tab}'
    fin = {k: v for k, v in cur.items()
           if k not in ('runner_pid', 'agent_pid', 'caffeinate_pid', 'move_back', 'move_back_ready')}
    fin.update(status='finished', finished_reason=reason, finished_at=ap.now().isoformat(timespec='seconds'),
               moved_to=tab)
    ap.save(fin, hid)
    hm = mem.setdefault(hid, {})
    hm['handled'] = hm['handoff'] = fin['finished_at']  # not news: the lane goes on in the tab
    try:
        run.record_tab(tab, old['backend'], old.get('backend_socket'), cur['goal'])
    except Exception as e:  # the lane file names its backend; only the queue's lookup is lost
        report_error(f'move back {tab} queue', repr(e), at)
    ap.log(f'moved back here from headless {hid}: {reason}', tab)
    ap.event('start', new, tab, f'{name} moved back from headless {hid} into tab {tab}')
    m = mem[tab] = {}  # fresh: a tab id can come again (tmux pane ids restart at %0), and an old `moved` there
    # would make watch_backends skip this lane in every later outage
    m['move_back_wait'] = {'until': at + MOVE_BACK_PROMPT_WAIT, 'from': hid, 'tab': cur.get('moved_from'),
                           'backend': b.name, 'since': since}
    if not cur.get('moved_from') and isinstance(cur.get('wants_tab'), dict):  # born headless: the tab lane drops
        m['move_back_wait']['wants'] = dict(cur['wants_tab'])  # its record, so a failed wait puts it back from here
    slog(f'MOVE BACK {name} ({hid}) → tab {tab}: waiting up to {MOVE_BACK_PROMPT_WAIT} s for its prompt')
    try:  # the tab is open and recorded: trouble here never sends the finished headless record to the watchdog
        move_back_wait(tab, new, m, mem, at, hold)
    except Exception as e:
        report_error(f'move back {tab}', repr(e), at)


def move_back_wait(s, st, m, mem, at, hold=None):
    """The moved-back tab `s`: the resume prompt once its agent idles at a prompt; after MOVE_BACK_PROMPT_WAIT, the
    lane goes back to headless (its tab's agent ended first). While the tick holds resumes (`hold`: the Mac slept, or
    the usage-limit breaker) nothing is typed and the wait starts again from now, so neither the limit nor a sleep
    ends a tab whose prompt simply was not read yet."""
    w = m['move_back_wait']
    if st.get('status') not in MOVABLE:  # stopped or paused in the tab before its prompt came: left as it is
        for k in ('move_back_wait', 'move_back_kills'):
            m.pop(k, None)
        return
    if hold and not m.get('move_back_kills'):  # (an agent already being ended is ended through)
        w['until'] = max(w.get('until', 0), at + MOVE_BACK_PROMPT_WAIT)
        return
    name = os.path.basename(st.get('goal') or '?')
    b = bk(s)
    try:
        ready = b.agent_state(s) == 'agent' and b.readiness(s, st.get('workspace')) == 'idle'
    except Exception:
        ready = False
    if ready:
        m.pop('move_back_wait', None)
        m['last_resume'] = at
        run_resume(s, name, 'moved back into a tab')
        msg = t('sup.moved_back', backend=w.get('backend') or 'cmux', at=_hhmm(w.get('since') or at), name=name, tab=s)
        alert(m, f'moved_back:{name}:{int(at)}', msg, msg + f' Control it: NIGHTLANE_LANE={s} nightlane status|stop.',
              st=st)
        return
    if at < w.get('until', 0):
        return
    tries = m.get('move_back_kills') or 0
    m['move_back_kills'] = tries + 1
    word, left = ap.end_tab_agent(st, s, signal.SIGKILL if tries else signal.SIGTERM)
    if word == 'alive':
        return  # never a runner beside a live tab agent: tried again next tick, then with SIGKILL
    hid = w.get('from')
    try:
        b.close_tab(s, st.get('workspace'))
    except Exception:
        pass
    from nightlane import recover
    with queue_locked() as q:  # the tab entry goes; chains follow the lane back
        (q.get('tabs') or {}).pop(s, None)
    recover.move_lane(s, hid)
    cur = ap.load(hid) or st
    for k in ('move_back_wait', 'move_back_kills'):
        m.pop(k, None)
    back_to_headless(hid, cur, mem.setdefault(hid, {}), at, w.get('backend') or 'cmux', w.get('since'),
                     f'its agent never reached a prompt within {MOVE_BACK_PROMPT_WAIT} s', moved_from=w.get('tab'),
                     wants=w.get('wants'))


def back_to_headless(hid, cur, m, at, backend, since, why, moved_from=None, wants=None):
    """The move back failed (or was called off after the runner left): the lane is a running headless lane again
    and its runner is respawned. No second try in the same answer streak; one alert. `wants`: the `wants_tab` record
    of a lane born headless, when `cur` is its moved-back tab's state (which dropped it, and whose `moved_from`
    names the headless lane itself)."""
    from nightlane import headless
    name = os.path.basename(cur.get('goal') or '?')
    new = {k: v for k, v in cur.items() if k not in TAB_ONLY + MOVE_BACK_DROP}
    if cur.get('caffeinate_pid'):  # the lane goes on: its keep-awake process stays with it
        new['caffeinate_pid'] = cur['caffeinate_pid']
    new.update(status='running', backend='headless', surface=hid, workspace=None,
               moved_from=moved_from or cur.get('moved_from'), cwd=cur.get('cwd') or cur.get('repo'),
               heartbeat=int(at))
    if wants:  # born headless: its record says where it goes next streak, not a pointer to itself
        new.pop('moved_from', None)
        new['wants_tab'] = dict(wants)
    ap.save(new, hid)
    m['move_back_failed'] = since
    argv = headless.respawn_argv(new)
    if os.environ.get('NIGHTLANE_DRY_SPAWN'):
        slog(f"DRY move back {hid} failed, headless again: {' '.join(argv)}")
        pid = 0
    else:
        p, _ = headless.spawn(argv, new.get('cwd'), hid)
        pid = p.pid
    ap.log(f'not moved back into a tab ({why}) — headless again (pid {pid})', hid)
    msg = t('sup.move_back_failed', name=name, backend=backend, why=why, pid=pid)
    alert(m, f'move_back_failed:{name}:{int(at)}', msg, msg + f' Control it: NIGHTLANE_LANE={hid} nightlane status|stop.',
          st=new)


def reach_lines(hb=None):
    """What the running supervisor saw of the terminal programs (from its heartbeat): one line per backend that is
    down or refuses it, for `supervisor status` and `doctor`."""
    hb = jload(HEARTBEAT, {}) if hb is None else hb
    out = []
    for r in ((hb or {}).get('backends') or {}).values():
        if not isinstance(r, dict):
            continue
        name = r.get('name') or 'cmux'
        if r.get('state') == 'refused':
            out.append(t('sup.backend_refused', backend=name))
        elif r.get('state') == 'down':
            out.append(t('sup.backend_down', backend=name, why=r.get('why') or '?', at=_hhmm(r.get('since') or 0))
                       + (t('sup.backend_move_at', at=_hhmm(r['move_at'])) if r.get('move_at') else
                          t('sup.backend_move_off')))
    return out


def morning_report(q, mem, at):
    """Once every lane of the night has finished and nothing is pending (no live/held lane, no queued chain,
    no pending start or wake), send ONE Turkish Telegram report. Keyed on the set of finished_at values, so the
    same night is never reported twice and a new finish makes a new report. Also kept in supervisor/report.txt."""
    rows = [(s, st) for s, st in lanes()]
    if any(st.get('status') in ap.LIVE + ap.HELD for _, st in rows):
        return False
    if any(isinstance(m, dict) and (m.get('pending') or m.get('wake')) for m in mem.values()):
        return False
    if any(chain and not chain_dead(s, chain, mem, exists=_gone) for s, chain in (q.get('chains') or {}).items()):
        return False  # a chain that can never start (ticked, or its lane finished and was handled) waits on nothing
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
    """Every tick re-paints a live/held lane's cmux pill + progress (cmux restarts lose them); a finished lane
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
        report_error(f'sidebar {s}', repr(e))


def tend_lane_tabs(all_lanes, mem):
    """Tab titles and layout self-heal, after the pills are painted (fresh units), with ONE `cmux tree` read: put back the `name · d/t`
    title of every tiled lane tab Claude retitled, then self-heal the layout (split off lanes stacked while a pane
    slot is free, move a lane out of another project's manager workspace) — skipped when the panes did not change
    since the last tick that had nothing to fix. Nothing is read when no running lane shares a workspace (cmux), nor
    when no lane is tiled and the layout is not `tile` (stack/workspace never heal)."""
    from nightlane.backends import cmux_split, cmux_tile
    recs = [cmux_split.lane(s) for s, st in all_lanes if st.get('status') in ap.LIVE + ap.HELD]
    recs = [r for r in recs if r]
    tiled = any(r.get('layout') == 'tile' for r in recs)
    if not recs or not (tiled or cmux_split.layout() == 'tile'):
        return []  # no tiled lane and no healing (stack/workspace layout): nothing to read
    b = bk(next(s for s, st in all_lanes if st.get('status') in ap.LIVE + ap.HELD and cmux_split.lane(s)))
    if getattr(b, 'name', None) != 'cmux':
        return []
    tree = cmux_split._tree(b)
    if not tree:
        return []
    renamed = cmux_tile.keep_titles(b, tree) if tiled else []
    m = mem.setdefault('~tiles', {})
    sig = cmux_tile.layout_sig(tree)
    if cmux_split.layout() != 'tile' or m.get('sig') == sig:
        return renamed
    moves = cmux_tile.heal(b, tree)
    for mv in moves:  # each move happens (or is refused) once: a refused one is not tried again
        slog(f"tile: {'moved' if mv['ok'] else 'could not move'} {mv['name']} ({mv['surface']}) → {mv['kind']}")
    if moves:
        m.pop('sig', None)  # the panes changed: look again next tick
    else:
        m['sig'] = sig
    return renamed


_PROJECTS = {}


def _project(path):
    """cmux_group.project_of, remembered per folder (a tick asks for every lane)."""
    from nightlane.backends import cmux_group
    if path not in _PROJECTS:
        _PROJECTS[path] = cmux_group.project_of(path)
    return _PROJECTS[path]


def home_counts(project, all_lanes):
    """(running lanes, owner questions) of `project`'s lanes: running = live; questions = the open owner questions
    in the goals of its live and held lanes."""
    running = questions = 0
    for _, st in all_lanes:
        c = st.get('repo') or st.get('cwd')
        if st.get('status') not in ap.LIVE + ap.HELD or not isinstance(c, str) or not c or _project(c) != project:
            continue
        running += st.get('status') in ap.LIVE
        questions += len(goal_facts(st.get('goal'))['owner_questions'])
    return running, questions


def tend_home(q, all_lanes):
    """Each registered manager's cmux workspace keeps its name `<project> ★ talk here`, its tab `★ manager`, its
    live description (`2 lanes running · 1 question for you` / `all quiet`) and its place (first in its pinned group
    `<project> ★`). One `cmux tree` + one group list read a tick per manager registered on cmux; only those
    workspaces and their groups are touched. Each fix is logged."""
    from nightlane.backends import cmux_home
    if not cmux_home.enabled():
        return []
    done = []
    for v in cmux_home.views(q):  # every repo's manager, not only the one registered last
        done += _tend_one_home(v, all_lanes)
    return done


def _tend_one_home(q, all_lanes):
    from nightlane.backends import cmux_home
    mgr = q.get('manager_surface')
    project = cmux_home.manager_project(q)
    if not mgr or not project:
        return []
    b = bk(mgr)
    if getattr(b, 'name', None) != 'cmux':
        return []
    done = cmux_home.keep_home(b, q, *home_counts(project, all_lanes), lanes=all_lanes, project_of=_project)
    left = next((x for x in done if x.startswith('group-left')), None)
    if left != _GROUP_LEFT.get(project):  # one line when the group is left alone, not one a tick
        _GROUP_LEFT[project] = left
        if left:
            slog(f"manager workspace: group not touched, not sure it is this project's — {left.split(': ', 1)[1]}")
    quiet = {'description'}  # the live line changes as lanes run: not news for the log
    fixed = [x for x in done if x not in quiet and not x.startswith('group-left')]
    if fixed:
        slog(f"manager workspace ({os.path.basename(project)}): put back {', '.join(fixed)}")
    return done


_GROUP_LEFT = {}  # project → the last 'group-left: …' said in the log


def code_fingerprint(root=None):
    """A short fingerprint of the installed nightlane code — path, size and mtime of every .py file under the
    package (no file is read, so it is cheap enough for every tick). A `pipx install --force` or a `git pull` of an
    editable install changes it."""
    root = root or PKG_DIR
    h = hashlib.sha1()
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x != '__pycache__')
        for name in sorted(files):
            if name.endswith('.py'):
                p = os.path.join(d, name)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                h.update(f'{os.path.relpath(p, root)}\0{st.st_size}\0{st.st_mtime_ns}\n'.encode())
    return h.hexdigest()[:12]


def started_code(at=None):
    """The fingerprint of the code this process runs, taken the first time it is asked (run() asks at startup)."""
    global _STARTED
    if _STARTED is None:
        _STARTED = {'code': code_fingerprint(), 'at': int(at or time.time())}
    return _STARTED


def old_code(pid=None):
    """The warning line when the running supervisor's heartbeat names other code than is on disk now, else
    None (no heartbeat, or one from before U1, says nothing). A heartbeat written by another process than the one
    holding the supervisor lock (`pid`, else running_pid()) says nothing about the running code: on 11 Dec a fresh
    supervisor had not beaten yet, its predecessor's heartbeat read "older code", and the next `ensure` killed it."""
    hb = jload(HEARTBEAT, {})
    if not isinstance(hb, dict) or not hb.get('code'):
        return None
    holder = running_pid() if pid is None else pid
    if holder and holder > 0 and hb.get('pid') and hb.get('pid') != holder:
        return None
    # Compare with the files of the copy the supervisor runs from (heartbeat `pkg`), not the caller's copy
    pkg = hb.get('pkg') if isinstance(hb.get('pkg'), str) and os.path.isdir(hb['pkg']) else None
    if hb['code'] == code_fingerprint(pkg):
        return None
    when = dt.datetime.fromtimestamp(hb.get('started') or hb.get('ts') or 0).strftime('%d %b %H:%M')
    return t('sup.old_code', when=when)


def new_code_due(seen, now_code=None):
    """True when the installed files differ from the ones this process started with, and showed the same new
    fingerprint at the previous check too (so a half-done install, still changing, is not caught). `seen` is the
    caller's dict between checks."""
    cur = now_code or code_fingerprint()
    if cur == started_code()['code']:
        seen.pop('code', None)
        return False
    if seen.get('code') == cur:
        return True
    seen['code'] = cur
    return False


LOCK_FD_ENV = 'NIGHTLANE_SUP_LOCK_FD'


def restart_self(lock):
    """Replace this process with a fresh `supervisor.py run` on the new code — same pid (so the pid file and
    the launchd/systemd job stay right) and the same open pid-file lock, handed over by fd number so no second
    supervisor can slip in between. Only called between ticks: no lane or queue lock is held then."""
    slog('new nightlane code installed: restarting')
    script = _script()
    if os.path.isfile(script):
        argv = [sys.executable, script, 'run']
    else:  # started from a lane's worktree that was removed — python would only say "can't open file"
        argv = installed_runner()
        if not argv:
            restart_gone(script, 'no installed nightlane was found')
        slog(f'{script} is gone: restarting from the installed nightlane {argv[1]}')
    fd = lock.fileno()
    os.set_inheritable(fd, True)
    os.environ[LOCK_FD_ENV] = str(fd)
    try:
        os.execv(argv[0], argv)
    except OSError as e:  # still the old process: undo the hand-over, the caller logs it
        os.environ.pop(LOCK_FD_ENV, None)
        os.set_inheritable(fd, False)
        if argv[1] != script:
            restart_gone(script, f'starting the installed nightlane failed: {e!r}')
        raise


def _script():
    return os.path.abspath(__file__)


def restart_gone(script, why):
    """The code to restart on is gone and nothing else can take over: ONE alert to the owner, then exit (the
    pid-file lock goes with the process, so a later `nightlane supervisor ensure` starts a fresh one). Retrying every
    tick would only repeat the alert."""
    slog(f'ALERT restart-gone: {script} is gone and {why}; supervisor stopped')
    ap.notify(t('sup.prefix', text=t('sup.restart_gone', path=script, why=why)))
    sys.exit(1)


def _inherited_lock():
    """The pid-file lock handed over by `restart_self`, or None (a fresh start, or an fd that is not our pid file)."""
    raw = os.environ.pop(LOCK_FD_ENV, '')
    if not raw.isdigit():
        return None
    fd = int(raw)
    try:
        a, b = os.fstat(fd), os.stat(PID)
    except OSError:
        return None
    if (a.st_dev, a.st_ino) != (b.st_dev, b.st_ino):
        return None
    os.set_inheritable(fd, False)
    return os.fdopen(fd, 'a+')


def claim_heartbeat(code):
    """At start, before the first (minutes-long) tick: the heartbeat names this process and its code at once, so
    `doctor`/`status` never read the predecessor's as ours. The lanes and backends of the last beat are kept."""
    hb = jload(HEARTBEAT, {})
    hb = hb if isinstance(hb, dict) else {}
    hb.update(ts=int(time.time()), pid=os.getpid(), version=VERSION, code=code['code'], started=code['at'],
              pkg=PKG_DIR)
    try:
        jsave(HEARTBEAT, hb)
    except OSError as e:
        report_error('heartbeat', repr(e))


def write_heartbeat(at, all_lanes, reach=None):
    """Dead-man switch: the dashboard calls the supervisor stale/down when this file stops moving. it also
    names the code the supervisor runs (package version + fingerprint of the files, as they were at its start)."""
    try:
        run_code = started_code(at)
        jsave(HEARTBEAT, {'ts': int(at), 'pid': os.getpid(), 'version': VERSION, 'code': run_code['code'],
                          'started': run_code['at'], 'pkg': PKG_DIR,
                          'lanes': {s: st.get('status') for s, st in all_lanes}, 'backends': reach or {}})
    except OSError as e:
        report_error('heartbeat', repr(e))


def launchd_plist(state_dir=None):
    env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin:/usr/sbin:/sbin'), 'NIGHTLANE_SUP_FOREVER': '1'}
    if state_dir or os.environ.get('NIGHTLANE_STATE_DIR'):
        env['NIGHTLANE_STATE_DIR'] = state_dir or os.environ['NIGHTLANE_STATE_DIR']
    if os.environ.get('NIGHTLANE_CONFIG'):  # launchd starts with a bare env: carry a non-default config file over
        env['NIGHTLANE_CONFIG'] = os.path.abspath(os.path.expanduser(os.environ['NIGHTLANE_CONFIG']))
    return {'Label': LAUNCHD_LABEL, 'ProgramArguments': [sys.executable, os.path.abspath(__file__), 'run'],
            'RunAtLoad': True, 'KeepAlive': True, 'ThrottleInterval': 30, 'ProcessType': 'Background',
            'EnvironmentVariables': env, 'StandardOutPath': LOG, 'StandardErrorPath': LOG}


CMUX_TAB_VARS = ('CMUX_SURFACE_ID', 'CMUX_WORKSPACE_ID', 'CMUX_PANEL_ID', 'CMUX_TAB_ID', 'CMUX_SOCKET_PATH')


def under_cmux(env=None):
    """Is cmux the terminal here — a cmux tab's own variables, or `NIGHTLANE_BACKEND = cmux`? (A bare
    CMUX_BUNDLED_CLI_PATH only says where the cmux program is.) With `env` given, only `env` is read."""
    real = env is None
    env = os.environ if real else env
    if any(env.get(k) for k in CMUX_TAB_VARS):
        return True
    name = (ap._cfg('NIGHTLANE_BACKEND') if real else env.get('NIGHTLANE_BACKEND')) or ''
    return name.strip().lower() == 'cmux'


def launchd_undo(path):
    """The command that takes the launchd supervisor out again (stop the job, delete its plist)."""
    import shlex
    return f'launchctl bootout gui/{os.getuid()}/{LAUNCHD_LABEL}; rm {shlex.quote(path)}'


def shell_installed(env=None):
    """The shell rc file (from $SHELL) when it has the install-shell block, else None."""
    env = os.environ if env is None else env
    _, path = shell_rc(env.get('SHELL', ''))
    text = _rc_text(path) if path else None
    return path if text is not None and _strip_block(text) is not None else None


def install_launchd(argv):
    p = ap.Parser(prog='nightlane supervisor install-launchd',
                  description='Start the supervisor at login and keep it running (macOS launchd).')
    p.add_argument('--dir', default=ap._cfg('NIGHTLANE_LAUNCHD_DIR') or os.path.expanduser('~/Library/LaunchAgents'),
                   help='where the .plist goes (default: ~/Library/LaunchAgents)')
    p.add_argument('--force', action='store_true',
                   help='write it even under cmux (cmux refuses a supervisor that launchd starts)')
    a = p.parse_args(argv)
    path = os.path.join(a.dir, f'{LAUNCHD_LABEL}.plist')
    cmux = under_cmux()
    if cmux and not a.force:  # launchd starts it outside every cmux tab, and cmux refuses it there
        print(t('sup.launchd_cmux'))
        if os.path.exists(path):
            print(t('sup.launchd_cmux_old', path=path, undo=launchd_undo(path)))
        return 1
    os.makedirs(a.dir, exist_ok=True)
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'wb') as f:
        plistlib.dump(launchd_plist(), f)
    os.replace(tmp, path)
    print(f'wrote {path} (not loaded). To swap it in for the `ensure` daemon:\n'
          f'  launchctl bootstrap gui/{os.getuid()} {path}\n'
          f'and to take it out again:\n  launchctl bootout gui/{os.getuid()}/{LAUNCHD_LABEL}')
    if cmux:
        print(t('sup.launchd_cmux_forced'))
    return 0


SHELL_START, SHELL_END = '# >>> nightlane supervisor >>>', '# <<< nightlane supervisor <<<'
FISH_FILE = 'nightlane-supervisor.fish'


def shell_rc(shell=None):
    """(kind, rc file) for the login shell — zsh: $ZDOTDIR/.zshrc, bash: ~/.bashrc, fish: a conf.d file of
    its own — or (None, None) for any other shell."""
    kind = os.path.basename(shell if shell is not None else os.environ.get('SHELL', ''))
    home = os.path.expanduser('~')
    if kind == 'zsh':
        return kind, os.path.join(os.environ.get('ZDOTDIR') or home, '.zshrc')
    if kind == 'bash':
        return kind, os.path.join(home, '.bashrc')
    if kind == 'fish':
        cfg = os.environ.get('XDG_CONFIG_HOME') or os.path.join(home, '.config')
        return kind, os.path.join(cfg, 'fish', 'conf.d', FISH_FILE)
    return None, None


def shell_block(kind):
    """The rc block: only in a cmux tab (cmux lets only programs started in its tabs talk to it), only when
    `nightlane` is on PATH; `ensure` runs in the background with no output, so the prompt never waits, and it does
    nothing when a supervisor already runs (its pid lock)."""
    head = [SHELL_START,
            '# Starts the nightlane supervisor from a cmux tab: cmux refuses programs started outside its tabs.',
            '# Remove with: nightlane supervisor uninstall-shell']
    if kind == 'fish':
        body = ['if set -q CMUX_SURFACE_ID; and command -q nightlane',
                '    command nightlane supervisor ensure >/dev/null 2>&1 &',
                '    disown 2>/dev/null',
                'end']
    else:  # zsh, bash and any sh: a subshell keeps the job out of the job table (no "[1] 1234" line)
        body = ['if [ -n "${CMUX_SURFACE_ID:-}" ] && command -v nightlane >/dev/null 2>&1; then',
                '  (command nightlane supervisor ensure >/dev/null 2>&1 &)',
                'fi']
    return '\n'.join(head + body + [SHELL_END]) + '\n'


def _rc_text(path):
    try:
        with open(path) as f:
            return f.read()
    except FileNotFoundError:
        return None


def _strip_block(text):
    """`text` without the marked block (marker lines included), or None when there is no block."""
    lines = text.splitlines(keepends=True)
    starts = [i for i, ln in enumerate(lines) if ln.rstrip('\n') == SHELL_START]
    if not starts:
        return None
    i = starts[0]
    j = next((k for k in range(i, len(lines)) if lines[k].rstrip('\n') == SHELL_END), None)
    if j is None:
        return None
    return ''.join(lines[:i] + lines[j + 1:])


def _shell_args(argv, prog, what):
    p = ap.Parser(prog=f'nightlane supervisor {prog}', description=what)
    p.add_argument('--rc', help='the shell startup file (default: from $SHELL — ~/.zshrc, ~/.bashrc or '
                                '~/.config/fish/conf.d/nightlane-supervisor.fish)')
    p.add_argument('--dry-run', action='store_true', help='show what would change, write nothing')
    a = p.parse_args(argv)
    if a.rc:
        path = os.path.abspath(os.path.expanduser(a.rc))
        kind = 'fish' if path.endswith('.fish') else (shell_rc()[0] or 'sh')
        return a, kind, path
    kind, path = shell_rc()
    return a, kind, path


def install_shell(argv):
    """Under cmux, start the supervisor from the shell of any cmux tab (cmux has no startup-command
    setting, and refuses a launchd supervisor)."""
    a, kind, path = _shell_args(argv, 'install-shell', 'Start the supervisor from any new cmux tab (adds one '
                                                      'marked block to your shell startup file).')
    if not path:
        print(t('sup.shell_unknown', shell=os.environ.get('SHELL') or '?'))
        return 2
    text = _rc_text(path)
    if text is not None and _strip_block(text) is not None:
        print(t('sup.shell_already', path=path))
        return 0
    block = shell_block(kind)
    print(t('sup.shell_adding' if not a.dry_run else 'sup.shell_would_add', path=path))
    print(block, end='')
    if a.dry_run:
        return 0
    real = os.path.realpath(path)  # a dotfiles symlink stays a symlink
    os.makedirs(os.path.dirname(real), exist_ok=True)
    with open(real, 'a') as f:
        f.write(('\n' if text and not text.endswith('\n') else '') + block)
    print(t('sup.shell_added', path=path))
    return 0


def uninstall_shell(argv):
    a, kind, path = _shell_args(argv, 'uninstall-shell', 'Remove the block `install-shell` added.')
    if not path:
        print(t('sup.shell_unknown', shell=os.environ.get('SHELL') or '?'))
        return 2
    text = _rc_text(path)
    rest = _strip_block(text) if text is not None else None
    if rest is None:
        print(t('sup.shell_absent', path=path))
        return 0
    if a.dry_run:
        print(t('sup.shell_would_remove', path=path))
        return 0
    real = os.path.realpath(path)
    if not rest.strip() and os.path.basename(real) == FISH_FILE:  # our own conf.d file: nothing else in it
        os.remove(real)
    else:
        tmp = f'{real}.{os.getpid()}.tmp'
        with open(tmp, 'w') as f:
            f.write(rest)
        with contextlib.suppress(OSError):
            os.chmod(tmp, stat_mode(real))
        os.replace(tmp, real)
    print(t('sup.shell_removed', path=path))
    return 0


def stat_mode(path):
    import stat
    return stat.S_IMODE(os.stat(path).st_mode)


SYSTEMD_UNIT = 'nightlane-supervisor.service'


def _sd_quote(v, exec_line=False):
    """One systemd word: double-quoted, with \\, " and % escaped (systemd.syntax / systemd.unit specifiers); on an
    ExecStart= line `$` is escaped too, since only there it expands variables."""
    v = str(v).replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%')
    return '"' + (v.replace('$', '$$') if exec_line else v) + '"'


def systemd_unit(state_dir=None):
    """The launchd plist's twin for Linux — a systemd user service that runs the supervisor forever."""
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
    p = ap.Parser(prog='nightlane supervisor install-systemd',
                  description='Start the supervisor at login and keep it running (systemd user unit).')
    base = os.environ.get('XDG_CONFIG_HOME') or os.path.expanduser('~/.config')
    p.add_argument('--dir', default=ap._cfg('NIGHTLANE_SYSTEMD_DIR') or os.path.join(base, 'systemd', 'user'),
                   help='where the unit file goes (default: ~/.config/systemd/user)')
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
    if any(isinstance(m, dict) and (m.get('pending') or m.get('wake')) for m in mem.values()):
        return True
    for s, st in lanes():
        if st['status'] in ('running', 'stalled') and at < ts(st['deadline']) + 3600:
            return True
        if st['status'] == 'finished' and s in q.get('chains', {}) and (mem.get(s) or {}).get('handled') != st.get('finished_at'):
            return True
        if (st['status'] == 'finished' and st.get('finished_at') and at - ts(st['finished_at']) < RECENT
                and (mem.get(s) or {}).get('handled') != st['finished_at'] and not is_manager(q, s)):
            return True
        r = close_refused(st, mem.get(s) or {})
        if (closable(s, st, mem.get(s) or {}, q) and st.get('finished_at') and at - ts(st['finished_at']) < RECENT
                and not close_blocker(s, st, mem.get(s) or {}) and not (r and not r.get('next'))):
            return True  # stay up until its tab is closed (or its close was given up)
    return False


def _kick_mark():
    """What tells one kick from the next. The inode too: each kick renames a new file in, and the filesystem clock
    is coarse (a few ms on Linux), so two kicks close together could share an mtime and the second went unseen."""
    try:
        st = os.stat(KICK)
        return st.st_ino, st.st_mtime_ns
    except OSError:
        return None


def herdr_lanes():
    """{socket: [pane, ...]} of the running/stalled herdr lanes: the panes the loop subscribes to."""
    out = {}
    for s, st in lanes():
        if st.get('backend') == 'herdr' and st.get('status') in ('running', 'stalled'):
            out.setdefault(st.get('backend_socket') or '', []).append(st.get('workspace') or s)
    return out


def kick(pane=None, status=None, at=None):
    """Ask a running supervisor loop to tick now. With `pane`, only when that pane is a live lane's (the
    herdr plugin fires for every pane in the session). → True when the kick was written."""
    if pane:
        mine = [s for s, st in lanes() if st.get('status') in ('running', 'stalled', 'finished')
                and pane in (s, st.get('workspace'))]
        if not mine:
            return False
    jsave(KICK, {'ts': at or time.time(), 'pane': pane, 'status': status})
    return True


def wait_next(last, interval=None, now=time.time, sleep=time.sleep, watcher=None):
    """Sleep until the next tick (`last` + INTERVAL), but wake early, no sooner than `last` + KICK_GAP, when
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
    f = _inherited_lock() or open(PID, 'a+')
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return 0  # one supervisor is enough
    with f:  # held (and the lock with it) for the life of the loop; closed however the loop ends
        return _loop(f)


def _loop(f):
    """run()'s loop, with the supervisor lock `f` held."""
    f.truncate(0)
    f.write(str(os.getpid()))
    f.flush()
    code = started_code()
    slog(f"supervisor up (pid {os.getpid()}, nightlane {VERSION}, code {code['code']})")
    claim_heartbeat(code)
    idle_since = None
    seen = {}
    while True:
        last = time.time()
        errors_round_end(last)  # what failed last round and not again works again
        try:
            if new_code_due(seen):  # at the start of a tick, never inside one
                restart_self(f)
        except Exception as e:  # a failed exec leaves the old code running, as before U2
            report_error('restart', repr(e))
        try:
            tick()
            alive = live()
        except Exception as e:
            report_error('tick', repr(e))
            alive = True
        keep_inbox()  # also with no lane running: a finished lane's question still waits for an answer
        refresh_page()
        if alive:
            idle_since = None
        else:
            idle_since = idle_since or time.time()
            if (time.time() - idle_since > 1800 and not os.environ.get('NIGHTLANE_SUP_FOREVER')
                    and not _safe(manager_alive)):
                slog('supervisor exit: nothing to supervise for 30 min')
                return 0
        try:
            why = wait_next(last)
        except Exception as e:  # the early wake is an optimisation: never let it stop the loop
            report_error('wait', repr(e))
            why = 'timeout'
            time.sleep(max(0.0, last + INTERVAL - time.time()))
        if why != 'timeout':
            slog(f'woke early ({why}): ticking now')


def _safe(f):
    """f(), or True when it fails: a check that cannot run must not stop the supervisor."""
    try:
        return f()
    except Exception as e:
        report_error('manager check', repr(e))
        return True


def keep_inbox():
    """While the supervisor runs, the loopback inbox server runs too (it outlives the supervisor): the page's Answer
    button then sends the answer, also for a finished lane's open question."""
    try:
        from nightlane import dashboard_serve
        dashboard_serve.keep_up()
    except Exception as e:
        report_error('inbox', repr(e))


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


def stop_old(pid, wait=10.0):
    """`ensure` stops a supervisor that runs older code than is installed, so a fresh one can start."""
    slog(f'ensure: supervisor pid {pid} runs older code than is installed; stopping it')
    with contextlib.suppress(OSError):
        os.kill(pid, signal.SIGTERM)
    end = time.time() + wait
    while running_pid() and time.time() < end:
        time.sleep(0.2)


def may_replace(env=None):
    """Only the same installed copy may replace a running supervisor on new code. A lane's own process
    (NIGHTLANE_LANE), or nightlane imported from another folder than the one the supervisor runs from (a lane's
    checkout of nightlane itself, a test), would otherwise stop it and start unmerged code: on 30 Nov the supervisor
    flipped between the installed copy and two lane checkouts four times in three minutes."""
    env = os.environ if env is None else env
    if env.get('NIGHTLANE_LANE'):
        return False
    hb = jload(HEARTBEAT, {})
    pkg = hb.get('pkg') if isinstance(hb, dict) else None
    return not pkg or os.path.realpath(pkg) == os.path.realpath(PKG_DIR)


def lane_copy(pkg=None):
    """True when the package folder sits in a linked git worktree (a lane's checkout: its `.git` is a file,
    not a folder). A supervisor started from there dies when the manager removes the worktree after the merge."""
    root = os.path.dirname(os.path.abspath(pkg or PKG_DIR))
    return os.path.isfile(os.path.join(root, '.git'))


def _package_of(py):
    """The nightlane package folder that the python `py` imports, or None. -I: no PYTHONPATH, no current folder, so
    the answer is the installed copy, never the caller's checkout."""
    try:
        r = subprocess.run([py, '-I', '-c', 'import os, nightlane; print(os.path.dirname(os.path.abspath('
                            'nightlane.__file__)))'], capture_output=True, text=True, timeout=20, cwd='/')
    except (OSError, subprocess.SubprocessError):
        return None
    out = r.stdout.strip().splitlines()
    return out[-1] if r.returncode == 0 and out else None


def _pipx_venvs():
    home = os.path.expanduser('~')
    roots = [os.environ.get('PIPX_HOME') or '', os.path.join(home, '.local', 'pipx'),
             os.path.join(home, '.local', 'share', 'pipx'), os.path.join(home, 'Library', 'Application Support', 'pipx')]
    return [os.path.join(r, 'venvs', 'nightlane') for r in roots if r]


def installed_runner():
    """Argv for the installed nightlane's `supervisor.py run` — the python next to the `nightlane` command on
    PATH (a pipx or venv install), else a pipx venv — or None when there is none, or it is a lane's copy too."""
    import shutil
    venvs = []
    cmd = shutil.which('nightlane')
    if cmd:
        venvs.append(os.path.dirname(os.path.dirname(os.path.realpath(cmd))))
    for venv in venvs + _pipx_venvs():
        py = os.path.join(venv, 'bin', 'python')
        if not os.access(py, os.X_OK):
            continue
        pkg = _package_of(py)
        script = os.path.join(pkg, 'supervisor.py') if pkg else ''
        if pkg and os.path.isfile(script) and not lane_copy(pkg):
            return [py, script, 'run']
    return None


def runner():
    """(argv, note) for starting a supervisor: this copy's own `supervisor.py run`, unless this copy is a lane's
    worktree — then the installed one, or (None, why) when nothing is installed."""
    if not lane_copy():
        return [sys.executable, os.path.abspath(__file__), 'run'], ''
    argv = installed_runner()
    if argv:
        return argv, t('sup.ensure_installed', lane=PKG_DIR, path=argv[1])
    return None, t('sup.ensure_lane_none', lane=PKG_DIR)


def down_line(at=None):
    """`supervisor: not running — nightlane supervisor ensure` when no supervisor heartbeat is fresh (missing, or
    older than 3 ticks) and no process holds the supervisor lock, else None. The caller shows it only while a lane is
    live. A lock holder with an old beat is running, just in a long tick: 22 Dec, one tick at load ~96 (an alert, then
    a manager wake) ran past 3 ticks, and `status --all` told the owner to start a supervisor that was running.
    That says `supervisor: running (pid N), but its last tick ended M min ago …`; no beat yet says nothing."""
    hb = jload(HEARTBEAT, {})
    beat = hb.get('ts') if isinstance(hb, dict) else None
    try:
        age = (at or time.time()) - float(beat)
    except (TypeError, ValueError):
        age = None
    if age is not None and age <= 3 * INTERVAL:  # the dashboard's "stale" too (HB_STALE)
        return None
    pid = running_pid()  # the lock goes with its process, so a holder is alive (-1: its pid could not be read)
    if pid:
        return t('sup.slow', pid=pid if pid > 0 else '?', min=round(age / 60)) if age is not None else None
    return t('sup.not_running')


def ensure():
    if os.environ.get('NIGHTLANE_SUP_NO_DAEMON'):
        return 0
    pid = running_pid()
    replaced = False
    if pid and pid > 0 and old_code(pid) and may_replace():
        stop_old(pid)
        pid, replaced = running_pid(), True
    if pid:
        return 0
    if not live() and not _safe(manager_alive):  # a manager tab is reason enough: it is nudged when idle
        if replaced:  # s5: say so, or the log reads as if a new one started
            slog('ensure: nothing to watch now; the next lane start or hook starts the new code')
        return 0
    argv, note = runner()
    if note:  # stderr: as a UserPromptSubmit hook, stdout would land in the agent's prompt
        print(note, file=sys.stderr)
    if not argv:
        return 0
    os.makedirs(SUP_DIR, exist_ok=True)
    if note:
        slog(f'ensure: {note}')
    with open(LOG, 'a') as log:  # the child keeps its own copy; ours is closed (no ResourceWarning)
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                         start_new_session=True)
    return 0


def top_up_hooks(root):
    """A project wired by an older nightlane gets the hooks added since (init.top_up), said once in the log.
    Silent on stdout (as a UserPromptSubmit hook it would land in the agent's prompt); never raises."""
    try:
        from nightlane import init
        found = init.top_up(root) if root else None
        if found:
            slog(init.top_up_line(found))
        return found
    except Exception:
        return None


def _here_socket(name):
    if name == 'tmux':
        from nightlane.backends.tmux import socket_from_env
        return socket_from_env()
    if name == 'herdr':
        from nightlane.backends.herdr import socket_from_env
        return socket_from_env()
    return None


def repo_of(path, folder=False):
    """The repo a file (or, with `folder`, a folder) belongs to — its main checkout (a worktree resolves
    to the checkout it was made from), looked up like cmux_home.manager_project does. None for an empty path."""
    if not isinstance(path, str) or not path:
        return None
    from nightlane.backends import cmux_group
    return cmux_group.project_of(path if folder else os.path.dirname(os.path.abspath(path)))


def lane_home(st):
    """The repo a lane belongs to: its base repo (the main checkout of its worktree), from the lane's
    record (core.lane_repo), else from its goal file's folder. None when nothing names a folder."""
    if not isinstance(st, dict):
        return None
    try:
        top = ap.lane_repo(st, st.get('goal'))
    except Exception:
        top = None
    return repo_of(top, folder=True) if top else repo_of(st.get('goal'))


def managers(q):
    """The registered managers, one per repo: {repo: {'surface': tab, 'handoff': file or None}} (+ 'session', the
    manager's Claude session id, once its hook recorded one). A single
    registration from before per-repo managers (`manager_surface` with no `managers`) counts for the repo of its hand-off file,
    else for the project saved when it was set, with its top-level `manager_session`; one with neither has no repo
    and is left out."""
    q = q or {}
    out = {}
    for repo, m in (q.get('managers') or {}).items():
        if isinstance(m, dict) and m.get('surface'):
            out[repo] = {'surface': m['surface'], 'handoff': m.get('handoff') or None}
            if m.get('session'):
                out[repo]['session'] = m['session']
    mgr = q.get('manager_surface')
    if mgr and not any(m['surface'] == mgr for m in out.values()):
        from nightlane.backends import cmux_home
        repo = cmux_home.manager_project(q)
        if repo and repo not in out:
            h = q.get('handoff')
            out[repo] = {'surface': mgr, 'handoff': h if isinstance(h, str) and h else None}
            sid = q.get('manager_session')  # its session (kept only for this tab) moves with it into `managers`
            if isinstance(sid, str) and sid:
                out[repo]['session'] = sid
    return out


def route(q, st):
    """The manager entry ({'surface', 'handoff'}) a lane's hand-off and wake go to: the manager of the
    lane's own repo (lane_home). None when managers are registered but none for that repo: nobody is woken and the
    block stays in the lane's report. A manager outside any git repo takes what no repo's manager claims; a lane
    whose repo cannot be told goes to the only manager, if there is one.
    No manager of a known repo (none set, or one from before per-repo managers with neither file nor project) → the single
    registration, as before per-repo managers ({'surface': manager_surface or None, 'handoff': queue handoff or None})."""
    q = q or {}
    regs = managers(q)
    if not regs:
        h = q.get('handoff')
        return {'surface': q.get('manager_surface') or None, 'handoff': h if isinstance(h, str) and h else None}
    home = lane_home(st)
    if home and ap.repo_root(home) and home in regs:
        return regs[home]
    # a manager registered outside any git repo (e.g. its file is <state dir>/handoff.md) belongs to no repo: it
    # takes the lanes no repo's manager claims; a lane outside any git repo goes to the only manager there is
    loose = [m for r, m in regs.items() if not ap.repo_root(r)]
    if len(loose) == 1:
        return loose[0]
    if not (home and ap.repo_root(home)) and len(regs) == 1:
        return next(iter(regs.values()))
    return None


def is_manager(q, s):
    """Tab `s` is a registered manager (of any repo)."""
    return bool(s) and (s == (q or {}).get('manager_surface') or any(m['surface'] == s for m in managers(q).values()))


def manager_for(q, repo):
    """The manager entry ({'surface', 'handoff'}) of `repo`, or None when that repo has none."""
    return managers(q).get(repo) if repo else None


def manager_plan(repo, m, q):
    """The plan file a prompt to `repo`'s manager names: its registered file, else the queue's top-level one, but only
    a file of `repo` (_plan_of); None when neither is. A manager with no repo (a registration from
    before per-repo managers) keeps its file unchecked. 16 Dec: B's manager had none and was told to read the
    top-level file, A's plan (whichever project registered last), so it started a lane of project A."""
    for h in ((m or {}).get('handoff'), (q or {}).get('handoff')):
        if isinstance(h, str) and h and (not repo or _plan_of(h, repo)):
            return h
    return None


def _plan_of(h, repo):
    """File `h` belongs to `repo`: repo_of(h) == repo, or it is under `repo`'s folder and the nearest folder of it that
    exists is in no other git repo (a folder not made yet, a manager outside any repo). A file of a repo below a
    folder that is no repo itself (a manager registered in the folder holding the projects), or of a repo nested in
    `repo`, is that other repo's."""
    if repo_of(h) == repo:
        return True
    if not _inside(h, repo):
        return False
    d = os.path.dirname(os.path.abspath(h))
    while not os.path.isdir(d) and os.path.dirname(d) != d:
        d = os.path.dirname(d)
    return not ap.repo_root(d) or repo_of(d, folder=True) == repo


def no_plan_hint(tab):
    """How a manager with no plan file registers one: its wake, `supervisor status` and `doctor` say it."""
    return f"`nightlane supervisor manager {tab or '<tab>'} <plan file>` sets one"


def manager_of_tab(q, tab):
    """(repo, entry) of the registered manager in tab `tab`; (None, None) when it has no repo."""
    return next(((r, m) for r, m in managers(q).items() if m['surface'] == tab), (None, None))


def _register(q, repo, tab, path=None):
    """`tab` is the manager of `repo` (one tab manages one repo: a tab registered for another repo moves)."""
    if not repo:
        return
    reg = q.get('managers') if isinstance(q.get('managers'), dict) else {}
    for r in [r for r, m in reg.items() if r != repo and isinstance(m, dict) and m.get('surface') == tab]:
        reg.pop(r)
    old = reg.get(repo) if isinstance(reg.get(repo), dict) else {}
    reg[repo] = {'surface': tab, 'handoff': path or None}
    if old.get('surface') == tab and old.get('session'):  # the same tab again: still the same Claude session
        reg[repo]['session'] = old['session']
    q['managers'] = reg


def _set_manager(q, tab, here, cwd=None, path=None):
    """`path`: the hand-off file named with this registration (its repo is the manager's repo)."""
    q['managers'] = managers(q)  # a registration from before per-repo managers keeps its repo
    if q.get('manager_surface') != tab:  # the session kept was the previous tab's: recover must not resume it here
        q.pop('manager_session', None)
    q['manager_surface'] = tab
    try:  # a tab adopted by `run` has no hand-off file; its project is the repo it started the lane from
        from nightlane.backends import cmux_group
        q['manager_project'] = cmux_group.project_of(cwd or os.getcwd())
    except Exception:
        q.pop('manager_project', None)
    # The manager's repo is the one of the hand-off file named with it, else of the tab's cwd; a hand-off
    # file kept from an earlier registration counts only when it is in that repo
    repo = repo_of(path) if path else q.get('manager_project')
    if repo:  # the repo's own file: the one named now, else the one it had, else a top-level one in this repo
        had = (q['managers'].get(repo) or {}).get('handoff')
        own = next((h for h in (path, had, q.get('handoff')) if isinstance(h, str) and h and repo_of(h) == repo), None)
        _register(q, repo, tab, own)
        # The top-level `handoff` is the current manager's file: one kept from another repo's manager named this
        # manager's workspace after that repo (8 Dec)
        if own:
            q['handoff'] = own
        else:
            q.pop('handoff', None)
    if backends.target_id(here) == tab:  # a tmux/herdr manager needs no NIGHTLANE_BACKEND
        q.setdefault('tabs', {})[tab] = {'backend': here, 'socket': _here_socket(here), 'ts': int(time.time())}


def adopt_manager(lane=None, env=None, dry=False, ask=None):
    """The tab that starts a lane (`run`, `headless`) becomes the manager when there is none, or when the
    one named is gone (its backend says so; "cannot tell" keeps it). Not when this tab is a lane itself (`lane`, or
    a live/held lane file), not without a tab id (plain headless on a server). → the line to print, or None.
    When another tab is the manager of this same project, say so; `ask(question) → bool` (a terminal) asks
    once whether this tab takes over."""
    env = os.environ if env is None else env
    if env.get('NIGHTLANE_LANE'):  # a headless lane's own agent process
        return None
    from nightlane import run
    here = run.inside(env)
    tab = backends.target_id(here, env) if here else ''
    if not tab or tab == lane:
        return None
    st = ap.load(tab)
    if isinstance(st, dict) and st.get('status') in ap.LIVE + ap.HELD:
        return None
    q0 = jload(QUEUE, {})
    mgr = q0.get('manager_surface')
    if mgr == tab:
        return None
    cwd = os.getcwd()
    if (route(q0, {'repo': cwd}) or {}).get('surface') == tab:  # already the manager of this repo's lanes (16 Dec)
        # The tab named as manager is gone: this one takes its place (error alerts, `status`/`doctor` "no manager
        # tab"), its registration and every plan file left as they are; nothing to print
        if not dry and (not mgr or bk(mgr).tab_exists(mgr) is False):
            with queue_locked() as q:
                if q.get('manager_surface') == mgr:  # someone set one meanwhile: theirs wins
                    q['manager_surface'] = tab
                    q.pop('manager_session', None)  # the gone tab's session: recover must not resume it here
        return None
    if mgr and bk(mgr).tab_exists(mgr) is not False:
        return _second_manager(q0, mgr, tab, here, dry, ask)
    old = q0.get('handoff')
    keep = isinstance(old, str) and old and _inside(old, _repo_top(cwd))
    if dry:
        q = json.loads(json.dumps(q0))
        _adopt(q, tab, here, keep)
        return t('sup.would_manage', path=lane_file(q, cwd))
    with queue_locked() as q:
        if q.get('manager_surface') != mgr:  # someone set one meanwhile: theirs wins
            return None
        _adopt(q, tab, here, keep)
        shown = lane_file(q, cwd)
    return t('sup.now_manager', path=shown)


def _adopt(q, tab, here, keep):
    """`tab` becomes the manager in queue `q` (a gone manager's place). `_set_manager` sets the top-level file to this
    repo's own; with no repo told, a gone manager's file outside this folder (`keep` False) is not this lane's to write."""
    _set_manager(q, tab, here)
    if not keep and not q.get('manager_project'):
        q.pop('handoff', None)


def lane_file(q, cwd):
    """The file a finished lane started from `cwd` hands off to under queue `q` (what handoff.target answers for
    it); <state dir>/handoff.md when its manager has none. The manager line names this file."""
    return (route(q, {'repo': cwd}) or {}).get('handoff') or os.path.join(handoff._state_dir(), 'handoff.md')


def _second_manager(q0, mgr, tab, here, dry, ask):
    """Tab `mgr` is the live manager and `tab` starts a lane. Same project → name the manager; with `ask`,
    ask once (per tab and manager) whether this tab takes over, and on yes hand the name over. Another project's
    manager, or one whose project cannot be told → nothing, as before."""
    from nightlane.backends import cmux_group, cmux_home
    project = cmux_home.manager_project(q0)
    if not project or project != cmux_group.project_of(os.getcwd()):
        return None
    name = cmux_group.project_name(project)
    if dry or not ask:
        return t('sup.manager_is', name=name, tab=mgr, here=tab)
    if (q0.get('takeover_asked') or {}).get(tab) == mgr:
        return t('sup.manager_is_short', name=name, tab=mgr)
    yes = bool(ask(t('sup.take_over_q', name=name, tab=mgr)))
    with queue_locked() as q:
        q.setdefault('takeover_asked', {})[tab] = mgr
        if yes:
            if q.get('manager_surface') != mgr:  # someone changed it meanwhile: theirs wins
                return None
            _set_manager(q, tab, here)
            path = lane_file(q, os.getcwd())
    if not yes:
        return t('sup.kept_manager', tab=mgr)
    hand_over(mgr)
    return t('sup.took_over', tab=mgr, path=path)


def hand_over(old):
    """The manager moved away from tab `old`: on cmux the old workspace drops `<project> ★ talk here` and the
    new one gets it now (not on the next tick). Never raises."""
    try:
        from nightlane.backends import cmux_home
        q = jload(QUEUE, {})
        new = q.get('manager_surface')
        project = cmux_home.manager_project(q)
        if not new or not project or not cmux_home.enabled():
            return []
        b = bk(new)
        if getattr(b, 'name', None) != 'cmux':
            return []
        done = cmux_home.hand_over(b, q, old, *home_counts(project, list(lanes())))
        if done:
            slog(f"manager: {old} → {new}; workspaces: {', '.join(done)}")
        return done
    except Exception as e:  # the manager pointer matters more than the names
        slog(f'manager hand-over names skipped: {e}')
        return []


def can_ask(env=None):
    """A person at a terminal can answer y/N (stdin and stdout are a terminal; not a lane's own process)."""
    env = os.environ if env is None else env
    try:
        return sys.stdin.isatty() and sys.stdout.isatty() and not env.get('NIGHTLANE_LANE')
    except (AttributeError, ValueError):
        return False


def ask_yes(question):
    try:
        return input(question).strip().lower() in ('y', 'yes', 'e', 'evet')
    except (EOFError, KeyboardInterrupt):
        print()
        return False


def set_manager_cli(args, ask=None):
    """`nightlane supervisor manager <tab> [handoff file] [--yes]`. when another live tab is the manager, a
    terminal is asked once (y/N, --yes skips it); either way the change is said, never silent."""
    yes = any(x in ('-y', '--yes') for x in args)
    args = [x for x in args if x not in ('-y', '--yes')]
    if not args:
        print(t('sup.manager_usage'))
        return 2
    if args[0] in ('-h', '--help') or args[0].startswith('-'):  # 8 Dec: "--help" was registered as the manager tab
        print(t('sup.manager_usage'))
        return 0 if args[0] in ('-h', '--help') else 2
    new = args[0]
    q0 = jload(QUEUE, {})  # the manager this replaces is the one of the same repo, not another repo's
    repo = repo_of(os.path.abspath(args[1])) if args[1:] else repo_of(os.getcwd(), folder=True)
    own = manager_for(q0, repo)
    old = own['surface'] if own else (None if managers(q0) else q0.get('manager_surface'))
    other = bool(old) and old != new and tab_exists(old) is not False
    if other and not yes and ask and not ask(t('sup.replace_q', old=old, new=new)):
        print(t('sup.kept_manager', tab=old))
        return 1
    with queue_locked() as q:
        path = os.path.abspath(args[1]) if args[1:] else None
        q['managers'] = managers(q)  # a registration from before per-repo managers keeps its repo
        if path:
            q['handoff'] = path
        _set_manager(q, new, backends.detect(), path=path)
    if other:
        print(t('sup.replaced', old=old, new=new))
    hand_over(old if other else None)  # the new manager is marked now, not on the next tick (or never, with no supervisor)
    top_up_hooks(repo)
    return 0


def _repo_top(d):
    """The git top folder of `d`, else `d` itself."""
    try:
        r = subprocess.run(['git', '-C', d, 'rev-parse', '--show-toplevel'], capture_output=True, text=True,
                           timeout=10)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return d


def _inside(path, top):
    a, b = os.path.realpath(path), os.path.realpath(top)
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep)


def manager_missing():
    """True when a lane is live but no manager tab will take its hand-off (none set, or the backend says
    the named tab is gone; "cannot tell" counts as there). With more than one manager tab, per repo: a live lane
    whose own manager's tab (route) is gone, while other projects' managers live. A live lane of a repo with no
    manager at all is unrouted_lines' to report (it names the lane and repo)."""
    live = [st for _, st in lanes() if st.get('status') in ap.LIVE]
    if not live:
        return False
    q = jload(QUEUE, {})
    if len(manager_tabs(q)) > 1:  # 21 Dec: only `manager_surface` was checked, so A's lost tab went unreported
        return bool(missing_managers(q, live))
    mgr = q.get('manager_surface') or next(iter(manager_tabs(q)), None)  # the one registration, as before
    return not mgr or tab_exists(mgr) is False


def missing_managers(q=None, live=None):
    """With more than one manager tab: [(repo, tab)] of each repo whose manager tab is gone while a lane of it is
    live, sorted by repo. [] with one registration (manager_missing's single check covers it)."""
    q = jload(QUEUE, {}) if q is None else q
    if len(manager_tabs(q)) <= 1:
        return []
    live = [st for _, st in lanes() if st.get('status') in ap.LIVE] if live is None else live
    regs, gone = managers(q), {}
    for st in live:
        m = route(q, st)
        if m and m.get('surface') and tab_exists(m['surface']) is False:
            gone[next((r for r, e in regs.items() if e == m), lane_home(st))] = m['surface']
    return sorted(gone.items())


def missing_text(q=None):
    """(what, fix) for a missing manager: with several managers, which project lost its tab and the folder to run
    `supervisor manager` in; with one registration, today's words."""
    gone = missing_managers(q)
    if not gone:
        return t('sup.no_manager'), t('sup.no_manager_fix')
    from nightlane.backends import cmux_group
    return ('; '.join(t('sup.no_manager_of', tab=tab, project=cmux_group.project_name(r)) for r, tab in gone),
            ' ; '.join(t('sup.no_manager_of_fix', repo=r) for r, _tab in gone))


def unrouted(q=None, states=None):
    """The live lanes whose hand-off would reach nobody: managers are registered, but none for the lane's
    repo (route is None). [(lane id, goal file, repo or None)], sorted by lane id. Read-only."""
    q = jload(QUEUE, {}) if q is None else q
    if not managers(q):
        return []  # no manager at all: manager_missing says so
    states = dict(lanes()) if states is None else states
    return sorted((s, st.get('goal'), lane_home(st)) for s, st in states.items()
                  if isinstance(st, dict) and st.get('status') in ap.LIVE and route(q, st) is None)


def unrouted_lines(q=None, states=None):
    """One line per live lane of a repo with no manager (doctor and `supervisor status`)."""
    return [t('sup.unrouted', lane=s, goal=os.path.basename(g or '?'), repo=r or '?')
            for s, g, r in unrouted(q, states)]


CMDS = ('status', 'tick', 'kick', 'run', 'ensure', 'queue', 'manager', 'install-launchd', 'install-systemd',
        'install-shell', 'uninstall-shell')


def cli(argv):
    cmd = argv[0] if argv else 'status'
    if cmd not in CMDS:  # `supervisor bogus` used to print the status with rc 0
        print(f"nightlane supervisor: unknown command {cmd!r} ({'|'.join(CMDS)})", file=sys.stderr)
        return 2
    if cmd == 'run':
        return run()
    if cmd == 'ensure':
        top_up_hooks(os.environ.get('CLAUDE_PROJECT_DIR') or os.getcwd())  # the prompt hook: a session of that project
        return ensure()
    if cmd == 'tick':
        tick()
        return 0
    if cmd == 'kick':  # `supervisor kick [pane] [status]` (the herdr plugin's event hook)
        kick(argv[1] if argv[1:] else None, argv[2] if argv[2:] else None)
        return ensure()
    if cmd == 'install-launchd':
        return install_launchd(argv[1:])
    if cmd == 'install-systemd':
        return install_systemd(argv[1:])
    if cmd == 'install-shell':
        return install_shell(argv[1:])
    if cmd == 'uninstall-shell':
        return uninstall_shell(argv[1:])
    if cmd == 'queue':
        p = ap.Parser(prog='nightlane supervisor queue',
                      description='Start another goal in a tab when the lane running there finishes.')
        p.add_argument('surface', help='the lane tab (its cmux surface id) to chain after')
        p.add_argument('goal', nargs='?', help='the goal file to start next (with --drop: the one goal to remove)')
        p.add_argument('--drop', action='store_true',
                       help="remove the tab's queued chain, or only GOAL of it")
        p.add_argument('--hours', type=float, default=12, help='how long the queued lane may run (default 12)')
        p.add_argument('--max-cycles', type=int, default=30, help='at most this many cycles (default 30)')
        p.add_argument('--allow-push', action='store_true',
                       help='let the queued lane `git push` (never taken from the lane before it)')
        p.add_argument('--model', default=None, help="switch the tab's agent to this model before the start (/model)")
        p.add_argument('--permission-mode', default=None,
                       help="the permission mode the queued lane needs; if the tab's agent runs another, nothing is "
                            "typed and the manager gets the `nightlane run` line")
        p.add_argument('--max-agents', type=int, default=None, metavar='N',
                       help='subagents one cycle may start (default: what the lane before it had)')
        p.add_argument('--no-review', action='store_true', help='skip the fresh review of the whole diff at the end')
        p.add_argument('--review-model', default=None, help='the model the review runs on')
        p.add_argument('--pr', action='store_true', help='open a draft PR at the end (nightlane pushes, not the agent)')
        p.add_argument('--no-baseline', action='store_true',
                       help="don't run the goal's Verify-all once at the start to learn which tests already fail")
        a = p.parse_args(argv[1:])
        if a.drop:
            gone, left = drop_chain(a.surface, a.goal)
            if not gone:
                print(f"nothing queued for {a.surface}" + (f' matches {a.goal}' if a.goal else ''))
                return 1
            print(f"dropped {', '.join(os.path.basename(g or '?') for g in gone)} from the chain of {a.surface}")
            print(chain_line(a.surface, [{'goal': g} for g in left]) if left else f'chain {a.surface}: (none left)')
            return 0
        if not a.goal:
            p.error('a goal file is needed (or --drop)')
        goal = os.path.abspath(a.goal)
        if not os.path.exists(goal):
            print(f'goal file missing: {goal}')
            return 2
        with queue_locked() as q:
            e = {'goal': goal, 'hours': a.hours, 'max_cycles': a.max_cycles}
            e.update({k: v for k, v in (('model', a.model), ('permission_mode', a.permission_mode),
                                         ('max_agents', a.max_agents), ('review_model', a.review_model)) if v is not None})
            e.update({k: True for k in ('allow_push', 'no_review', 'pr', 'no_baseline') if getattr(a, k)})
            q['chains'].setdefault(a.surface, []).append(e)
        w = chain_words(e)
        print(f"queued {os.path.basename(goal)} after the current lane of {a.surface}" + (f" ({' '.join(w)})" if w else ''))
        return ensure()
    if cmd == 'manager':
        return set_manager_cli(argv[1:], ask=ask_yes if can_ask() else None)
    q = jload(QUEUE, {})
    mtabs = manager_tabs(q)  # every project's manager, not only the one registered last
    print(f"supervisor: {'pid ' + str(running_pid()) if running_pid() else 'NOT running'} · "
          + (f"manager tabs: {', '.join(mtabs)}" if len(mtabs) > 1
             else f"manager tab: {q.get('manager_surface') or (mtabs[0] if mtabs else '-')}"))
    for repo, m in sorted(managers(q).items()):  # each repo's manager, with its hand-off file
        plan = manager_plan(repo, m, q)
        print(f"  manager {m['surface']} · repo {repo} · handoff "
              + (plan or f"- (no plan file: {no_plan_hint(m['surface'])})"))
    if manager_missing():
        print(' — '.join(missing_text(q)))  # which project lost its manager tab, and where to fix it
    for line in nudge_lines():  # per manager: busy why, last nudge, next nudge due
        print(line)
    if load_line():
        print(load_line())
    for line in unrouted_lines(q):  # a live lane whose repo has no manager
        print(line)
    if running_pid() and old_code():
        print(old_code())
    for line in context_lines(q):  # each manager's context size and why it was not cleared
        print(line)
    for line in failing() + draft_lines() + (reach_lines() if running_pid() else []):
        print(line)
    for s, chain in (q.get('chains') or {}).items():
        print(chain_line(s, chain))
    for line in kept_lines():
        print(line)
    for line in running_lines():
        print(line)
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
