#!/usr/bin/env python3
"""Nightlane — Claude drives its OWN cmux tab through bounded cycles (owner 2026-11-23:
"there must be ways to make you the controller"; night 22→23 Nov an open-ended in-session loop burned ~150M).

One cycle = one fresh context: the session does ONE unit of work, appends to the progress file, and ends its reply
with `NIGHTLANE: CONTINUE` or `NIGHTLANE: DONE`. On CONTINUE the Stop hook types `/clear` + the resume prompt into
the same cmux tab (cmux send/paste); after the LAST cycle (DONE / max cycles / deadline) it types `/clear` + a
summary prompt instead, so the owner ends with a summary of the whole run. This way the next cycle starts from the ~60K baseline instead of a 150K+ context.

Hard limits (state file, checked by the hooks, not by the model): deadline, max cycles, max subagents per cycle.
cmux refuses to type over a draft/dialog → if the owner is typing in the tab, nightlane stalls instead of clobbering.

CLI:   nightlane.py start <goal.md> [--until HH:MM | --for 6h|90m|1h30m] [--max-cycles N] [--max-agents N]
                                  [--max-tokens N|500k|2M] [--max-cost USD]   (spend caps, v3 U32)
       nightlane.py status [--all] | stop | resume        (resume = re-send the prompt after a STALLED Telegram)
       nightlane.py pause | unpause    (paused: the Stop hook schedules nothing, the supervisor never resumes the lane;
                                        a cycle that ended while paused continues on unpause)
       (resume also lifts `blocked` — billing / auth / account hold — once the owner fixed the account — and
        `quarantined` — the supervisor saw > 4 resumes/restarts in 2 h and stopped touching the lane)
Hooks: nightlane.py hook-stop | hook-prompt | hook-agent | hook-tool | hook-notify | hook-stopfail   (stdin = hook JSON)
       hook-notify   (Notification): permission / needs-input / elicitation → state.attention, one Telegram per episode;
                     quota_auto_resume_stale|disabled → attention limit_stale|limit_parked; _fired → logged
       hook-stopfail (StopFailure): rate_limit → state.limit {until, kind, raw} (reset parsed from the message,
                     fallback 45 min); billing / auth / account hold (and spend-limit wording) → status blocked + alert
       hook-tool     (PostToolUse) + hook-prompt + hook-agent: the session moves again → attention / limit cleared
Cycle end (hook-stop): a Stop whose `background_tasks[]` still lists a live task defers the /clear to the next Stop
       (the marker is remembered); cycles[] keeps {n, ended, marker, sha, units_done, next, progress} (last 60);
       3 consecutive cycles with no new commit, no new [x] tick and the same **Next:** → finish 'no progress in 3 cycles'
Tokens: on each cycle end the transcript's `message.usage` since cycle_started (deduped by message.id+requestId,
       main vs sidechain/subagent files) → cycles[-1].tokens {main, side, messages}; lane totals in state.tokens.
       Optional statusLine scripts/statusline-tee.py tees rate_limits (5h/7d) to <state>/ratelimits.json.
State: $NIGHTLANE_STATE_DIR/<CMUX_SURFACE_ID>.json   log: same dir, <surface>.log
Timeline: same dir, <surface>.events.jsonl — one JSON line {ts, kind, cycle, detail} per transition
       (start / cycle_end / resume / stall / recover / finish / pause / attention / limit)
"""
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import time

if not __package__:  # v3 U4: run or loaded as a plain file → make the `nightlane` package importable
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    from nightlane import goalfile  # noqa: E402  (U9 shared goal/progress parser)
except Exception:  # pragma: no cover  a lone copy: a sibling goalfile.py, else the regex fallbacks below
    try:
        import goalfile  # noqa: E402
    except Exception:
        goalfile = None
try:
    from nightlane import config  # noqa: E402  (v3 U5 env > ~/.nightlane/config.toml > defaults)
except Exception:  # pragma: no cover  a lone copy: env vars and the neutral default only
    config = None
try:
    from nightlane import guard  # noqa: E402  (v3 U19a never-push guard)
except Exception:  # pragma: no cover  a lone copy: no push guard
    guard = None
try:
    from nightlane import worktree as worktrees  # noqa: E402  (v3 U19b lane branch / linked worktree)
except Exception:  # pragma: no cover  a lone copy: the branch is not recorded
    worktrees = None
try:
    from nightlane import backends  # noqa: E402  (v3 U6 terminal backends: cmux, later tmux/herdr/headless)
except Exception:  # pragma: no cover  a lone copy: the minimal cmux fallback (_LoneCmux)
    backends = None
try:
    from nightlane import notify as notifier  # noqa: E402  (v3 U18 Telegram + ntfy + webhook + desktop)
except Exception:  # pragma: no cover  a lone copy: the Telegram-only fallback in notify()
    notifier = None
try:
    from nightlane.i18n import t  # noqa: E402  (v3 U5b English-first strings, TR as a locale)
except Exception:  # pragma: no cover  a lone copy: a sibling i18n.py, else the bare key + its fields
    try:
        from i18n import t  # noqa: E402
    except Exception:
        def t(key, lang_=None, **kw):
            return key + ' ' + ' '.join(f'{k}={v}' for k, v in kw.items())


def _cfg(name, default=None):
    return config.get(name, default) if config else (os.environ.get(name) or default)


STATE_DIR = config.state_dir() if config else os.path.expanduser(
    os.environ.get('NIGHTLANE_STATE_DIR') or '~/.nightlane/state')
GOAL_DIR = _cfg('NIGHTLANE_GOAL_DIR', '.claude/plans/active')  # where the overnight nudge says to write goals
RESUME_PREFIX = 'NIGHTLANE RESUME'
SUMMARY_PREFIX = 'NIGHTLANE SUMMARY'
OVERNIGHT_RE = re.compile(
    r"\b(till|until|untill|til)\s+(the\s+)?morning\b|\bovernight\b|\ball\s+night\b|\bgo\s+recursive\b"
    r"|\bwhile\s+i\s+(sleep|am\s+asleep|'?m\s+asleep)\b|\bsabaha\s+kadar\b|\bbütün\s+gece\b",
    re.I)
# system / self-started turns (task notifications, wakeups, reminders) also fire UserPromptSubmit — 27 Nov the overnight
# nudge fired on a subagent result that merely contained the word "overnight"
SYSTEM_TURN_MARKERS = ('<task-notification>', '<system-reminder>', '[SYSTEM NOTIFICATION')


def now():
    return dt.datetime.now()


def surface():
    """This tab's lane id: the cmux surface, else the herdr / tmux pane (v3 U7, U7h); '' outside all."""
    lane = os.environ.get('NIGHTLANE_LANE')
    if lane:  # v3 U8: a headless lane's agent process (and `NIGHTLANE_LANE=<id> nightlane stop` from any shell)
        return lane
    if backends:
        return backends.target_id(backends.resolve()) or os.environ.get('CMUX_SURFACE_ID') or ''
    return os.environ.get('CMUX_SURFACE_ID') or ''


def state_path(s=None):
    return os.path.join(STATE_DIR, f'{s or surface()}.json')


def load(s=None):
    try:
        with open(state_path(s)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def save(st, s=None):
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = state_path(s) + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(st, f, indent=1)
    os.replace(tmp, state_path(s))


def log(msg, s=None):
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(os.path.join(STATE_DIR, f'{s or surface()}.log'), 'a') as f:
        f.write(f'[{now():%F %T}] {msg}\n')


def event(kind, st=None, s=None, detail=''):
    """Append one timeline line to <surface>.events.jsonl. Never raises: the timeline is evidence, not control."""
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        line = json.dumps({'ts': round(time.time(), 3), 'kind': kind, 'cycle': (st or {}).get('cycle'),
                           'detail': str(detail)[:500]}, ensure_ascii=False)
        with open(os.path.join(STATE_DIR, f'{s or surface()}.events.jsonl'), 'a') as f:
            f.write(line + '\n')
    except Exception:
        pass
    sidebar(st, s, f'{kind}: {detail}' if detail else kind, level=EVENT_LEVELS.get(kind, 'info'))


# ---------------------------------------------------------------- cmux sidebar (U8): status pill + progress bar + log
SIDEBAR_KEY = 'nightlane'
SIDEBAR_TIMEOUT = 3
# state → (icon, color, word); the word is always in the pill text, so the state never rests on color alone
SIDEBAR_LOOK = {
    'running': ('bolt.fill', '#34C759', 'running'),
    'stalled': ('exclamationmark.triangle.fill', '#FF9500', 'stalled'),
    'limit': ('hourglass', '#AF52DE', 'limit'),
    'attention': ('hand.raised.fill', '#FF3B30', 'needs you'),
    'quarantined': ('xmark.octagon.fill', '#FF3B30', 'quarantined'),
    'paused': ('pause.fill', '#8E8E93', 'paused'),
    'blocked': ('lock.fill', '#FF3B30', 'blocked'),
}
EVENT_LEVELS = {'start': 'info', 'cycle_end': 'progress', 'resume': 'info', 'recover': 'success', 'finish': 'success',
                'stall': 'warning', 'attention': 'warning', 'limit': 'warning', 'pause': 'info', 'quarantine': 'error'}
UNIT_RE = re.compile(r'^\s*[-*]\s*\[[ xX]\]', re.M)


def sidebar_on():
    """NIGHTLANE_CMUX_SIDEBAR (default on). Under NIGHTLANE_DRY_SPAWN (tests) it is off unless set explicitly,
    so a test run inside a real cmux tab never paints the owner's sidebar."""
    v = _cfg('NIGHTLANE_CMUX_SIDEBAR')
    if v is None:
        return not os.environ.get('NIGHTLANE_DRY_SPAWN')
    return v.strip().lower() not in ('0', 'off', 'false', 'no', '')


def backend(st=None):
    """The terminal backend (v3 U6) — the lane's own one when `st` names it (v3 U7); a lone copy without the
    package gets the minimal cmux fallback below."""
    if backends:
        return backends.for_lane(st) if st else backends.get()
    return _LoneCmux()


class _LoneCmux:  # pragma: no cover  lone hook copy: just enough cmux to type the next cycle; no sidebar
    name = 'cmux'

    def _ok(self, *args):
        try:
            return subprocess.run([os.environ.get('CMUX_BUNDLED_CLI_PATH') or 'cmux', *args], capture_output=True,
                                  text=True, timeout=30, stdin=subprocess.DEVNULL).returncode == 0
        except Exception:
            return False

    def send_text(self, target, text, submit=False):
        return self._ok('send', '--surface', target, text + ('\\n' if submit else ''))

    def paste(self, target, text, submit=True):
        return self._ok('paste', '--surface', target, *(('--submit',) if submit else ()), text)

    def __getattr__(self, _):
        return lambda *a, **k: False


def units_count(goal):
    """(ticked, total) checklist items in the goal file; (None, None) when unreadable."""
    text = read_text(goal)
    if text is None:
        return None, None
    if goalfile:
        g = goalfile.parse_goal_text(text)
        return g['done'], g['total']
    return len(TICK_RE.findall(text)), len(UNIT_RE.findall(text))


def sidebar_state(st, at=None):
    """The one word the pill shows: attention and a pending limit outrank the raw status."""
    status = st.get('status')
    if status in ('running', 'stalled', 'paused') and st.get('attention'):
        return 'attention'
    if status in ('running', 'stalled'):
        until = (st.get('limit') or {}).get('until')
        try:
            if until and dt.datetime.fromisoformat(until) > (at or now()):
                return 'limit'
        except ValueError:
            pass
    return status


def sidebar_workspace(st, s):
    ws = (st or {}).get('workspace')
    if not ws and (s or surface()) == surface():
        ws = os.environ.get('CMUX_WORKSPACE_ID')  # a v1 lane learns it from its own hook env
    return ws or None


def sidebar(st, s=None, line=None, level='info'):
    """Paint (or, once finished, clear) the lane's pill + progress bar; optionally append one sidebar log line.
    Every call passes --workspace explicitly; no workspace or sidebar off → nothing. Never raises."""
    try:
        if not st or not sidebar_on():
            return False
        ws = sidebar_workspace(st, s)
        if not ws:
            return False
        state = sidebar_state(st)
        name = os.path.basename(st.get('goal') or '?')
        if name.endswith('.md'):
            name = name[:-3]
        b = backend(st)
        if line:
            b.log_line(ws, f'{name}: {line}'[:300], level)
        if state not in SIDEBAR_LOOK:  # finished (or unknown) → the lane is no longer live
            b.clear_status(ws)
            return True
        icon, color, word = SIDEBAR_LOOK[state]
        done, total = units_count(st.get('goal'))
        parts = [word, name]
        if total:
            parts.append(f'U {done}/{total}')
        parts.append(f"c {st.get('cycle', '?')}/{st.get('max_cycles', '?')}")
        b.set_status(ws, ' · '.join(parts), icon=icon, color=color,
                     progress=(done / total) if total else None, label=f'{done}/{total} units' if total else None)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- git facts (VERIFIED numbers come from git, not the agent)
GIT_TIMEOUT = 5


def git_out(args, cwd, timeout=GIT_TIMEOUT):
    """stdout of `git -C cwd <args>`, or None on any failure (not a repo, no git, timeout, bad rev)."""
    if not cwd or not os.path.isdir(cwd):
        return None
    try:
        r = subprocess.run(['git', '-C', cwd, *args], capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def repo_root(cwd):
    return git_out(['rev-parse', '--show-toplevel'], cwd) or None


def head_sha(repo):
    return git_out(['rev-parse', '--verify', '-q', 'HEAD'], repo) or None


def commits_since(repo, start):
    """[{sha, ts, subject}] newest first for start..HEAD; None when it can't be known."""
    if not start:
        return None
    out = git_out(['log', '--format=%H%x09%ct%x09%s', f'{start}..HEAD'], repo)
    if out is None:
        return None
    rows = []
    for line in out.splitlines():
        sha, t, subj = (line.split('\t', 2) + ['', ''])[:3]
        rows.append({'sha': sha, 'ts': int(t) if t.isdigit() else None, 'subject': subj})
    return rows


def diff_shortstat(repo, start):
    """`git diff --shortstat start..HEAD` → {files, insertions, deletions, raw}; None when it can't be known."""
    if not start:
        return None
    raw = git_out(['diff', '--shortstat', f'{start}..HEAD'], repo)
    if raw is None:
        return None

    def num(word):
        m = re.search(rf'(\d+) {word}', raw)
        return int(m.group(1)) if m else 0
    return {'files': num('files? changed'), 'insertions': num(r'insertions?\(\+\)'),
            'deletions': num(r'deletions?\(-\)'), 'raw': raw}


def record_branch(st):
    """v3 U19b: the lane's branch, and its worktree path when the repo is a linked `git worktree`."""
    if not (worktrees and st.get('repo')):
        return
    try:
        i = worktrees.info(st['repo'])
    except Exception:
        return
    st['branch'] = i['branch']
    if i['worktree']:
        st['worktree'] = st['repo']


def ensure_repo(st, cwd):
    """A v1 state (started before U2) learns its repo from the first hook payload; start_sha is then 'from here on'."""
    if st.get('repo') or not cwd:
        return
    root = repo_root(cwd)
    if root:
        st['repo'] = root
        st.setdefault('start_sha', None)
        st['start_sha'] = st['start_sha'] or head_sha(root)


LIVE = ('running', 'stalled', 'paused')
HELD = ('blocked', 'quarantined')  # not live, but `resume` lifts them and `start` refuses over them


def active(st):
    return bool(st) and st.get('status') == 'running'


def deadline_from(hhmm, base=None):
    base = base or now()
    h, m = (int(x) for x in hhmm.split(':'))
    d = base.replace(hour=h, minute=m, second=0, microsecond=0)
    return d if d > base else d + dt.timedelta(days=1)


def duration_secs(text):
    """'6h' / '90m' / '1h30m' → seconds; None when it does not parse (or is zero)."""
    m = re.fullmatch(r'\s*(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?\s*', text or '', re.I)
    if not m or not (m.group(1) or m.group(2)):
        return None
    secs = int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60
    return secs or None


def budget_left(st, at=None):
    """None = may run another cycle; otherwise the reason it may not."""
    at = at or now()
    if st['cycle'] >= st['max_cycles']:
        return f"max cycles reached ({st['max_cycles']})"
    if at >= dt.datetime.fromisoformat(st['deadline']):
        return f"deadline {st['deadline'][11:16]} reached"
    return over_budget(st)


# ---------------------------------------------------------------- spend caps (v3 U32)
# A lane may carry `max_tokens` and/or `max_cost_usd`. Spend is what the lane already measures: the Stop hook's
# transcript sums (tab lanes; tokens only, transcripts carry no price) or the agent's JSON (headless: tokens + cost).
# Tokens count like the report: input + output + cache writes (cache reads are cheap re-reads, not counted). The cap
# is checked between cycles, so one cycle can run past it; the lane then stops before the next one.
BUDGET_PREFIX = 'budget cap reached'


def spent_tokens(t):
    if not isinstance(t, dict):
        return 0
    return int(sum(v for side in ('main', 'side') for k, v in (t.get(side) or {}).items()
                   if k in ('input', 'output', 'cache_create') and isinstance(v, (int, float))))


def fmt_tokens(n):
    n = int(n or 0)
    return f'{n / 1e6:.1f}M' if n >= 1e6 else f'{n / 1e3:.0f}k' if n >= 1e3 else str(n)


def parse_tokens(v):
    """'2000000' | '2M' | '500k' | '1.5m' → int > 0 (argparse type; ValueError otherwise)."""
    m = re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*([kKmM]?)\s*', str(v))
    if not m:
        raise ValueError(f'not a token count: {v!r} (use 2000000, 500k or 2M)')
    n = int(float(m.group(1)) * {'': 1, 'k': 1e3, 'm': 1e6}[m.group(2).lower()])
    if n <= 0:
        raise ValueError('a token cap must be above 0')
    return n


def parse_cost(v):
    """'5' | '5.50' | '$5' → float > 0 (USD)."""
    try:
        x = float(str(v).strip().lstrip('$'))
    except ValueError:
        raise ValueError(f'not a dollar amount: {v!r} (use 5 or 2.50)') from None
    if x <= 0:
        raise ValueError('a cost cap must be above 0')
    return x


def budget_caps(a=None):
    """(max_tokens, max_cost_usd) from the flags (`a.max_tokens`, `a.max_cost`), else NIGHTLANE_LANE_MAX_TOKENS /
    NIGHTLANE_LANE_MAX_COST (config: `[lane] max_tokens`, `max_cost`). A bad config value is ignored (None)."""
    out = []
    for attr, env, parse in (('max_tokens', 'NIGHTLANE_LANE_MAX_TOKENS', parse_tokens),
                             ('max_cost', 'NIGHTLANE_LANE_MAX_COST', parse_cost)):
        v = getattr(a, attr, None) if a is not None else None
        if v is None:
            raw = _cfg(env, None)
            try:
                v = parse(raw) if raw not in (None, '') else None
            except ValueError:
                v = None
        out.append(v)
    return tuple(out)


def set_caps(st, a=None):
    tok, cost = budget_caps(a)
    if tok:
        st['max_tokens'] = tok
    if cost:
        st['max_cost_usd'] = cost


def spend(st):
    """{'tokens', 'max_tokens', 'cost_usd', 'max_cost_usd'} — what the lane spent against its caps."""
    unpriced = sum(1 for c in st.get('cycles') or [] if isinstance(c, dict) and c.get('unpriced'))
    return {'tokens': spent_tokens(st.get('tokens')), 'max_tokens': st.get('max_tokens'),
            'cost_usd': round(float(st.get('cost_usd') or 0), 4), 'max_cost_usd': st.get('max_cost_usd'),
            'unpriced': unpriced}


def over_budget(st):
    """None, or the finish reason when a spend cap is used up (`budget cap reached: 2.1M tokens of 2.0M`)."""
    sp = spend(st)
    if sp['max_tokens'] and sp['tokens'] >= sp['max_tokens']:
        return f"{BUDGET_PREFIX}: {fmt_tokens(sp['tokens'])} tokens of {fmt_tokens(sp['max_tokens'])}"
    if sp['max_cost_usd'] and sp['cost_usd'] >= float(sp['max_cost_usd']):
        return f"{BUDGET_PREFIX}: ${sp['cost_usd']:.2f} of ${float(sp['max_cost_usd']):.2f}"
    return None


def _argtype(fn):
    def conv(v):
        try:
            return fn(v)
        except ValueError as e:
            import argparse
            raise argparse.ArgumentTypeError(str(e)) from None
    conv.__name__ = fn.__name__
    return conv


def caps_text(st):
    """', cap 2.0M tokens, cap $5.00' or ''."""
    out = ''
    if st.get('max_tokens'):
        out += f", cap {fmt_tokens(st['max_tokens'])} tokens"
    if st.get('max_cost_usd'):
        out += f", cap ${float(st['max_cost_usd']):.2f}"
    return out


def add_budget_args(p):
    p.add_argument('--max-tokens', type=_argtype(parse_tokens), default=None, metavar='N',
                   help='stop the lane once it has used N tokens (2000000, 500k, 2M; default: [lane] max_tokens)')
    p.add_argument('--max-cost', type=_argtype(parse_cost), default=None, metavar='USD',
                   help='stop the lane once it has cost USD dollars (headless agents that report a price; '
                        'default: [lane] max_cost)')


def resume_prompt(st):
    return (f"{RESUME_PREFIX} cycle {st['cycle']}/{st['max_cycles']} — goal: {st['goal']} — progress: {st['progress']}. "
            f"Read both files, do the NEXT ONE unit, append what you did to the progress file, then end your reply "
            f"with `NIGHTLANE: CONTINUE` (more units left) or `NIGHTLANE: DONE` (goal met or blocked on the owner).")


def summary_prompt(st):
    # owner 25 Nov: after the final cycle, /clear then hand the owner a summary of the WHOLE run (not just the last unit)
    return (f"{SUMMARY_PREFIX} — nightlane finished ({st['finished_reason']}, {st['cycle']} cycles). Goal: {st['goal']} — "
            f"progress: {st['progress']}. Read both files and give the owner a short plain summary of the WHOLE run: "
            f"what was done (with commits/ships), what is left or blocked, and any question waiting for the owner. "
            f"Do NOT start new work, spawn agents, or print an NIGHTLANE marker.")


RULES = ("NIGHTLANE RULES (hooks enforce the numbers): ONE unit of work per cycle — one deliverable, then stop. "
         "At most {max_agents} subagents this cycle (the {max_agents_plus}th is blocked). No Workflow fan-outs. "
         "Before ending: append a dated entry to the progress file (what was done, commits, what is next), because "
         "the next cycle starts from a cleared context and only sees the goal + progress files. "
         "A job you started still running (build, chain, walk)? Wait for it INSIDE this cycle with one blocking shell "
         "loop (until done || process gone; sleep 30) — never end the cycle just to check it again, and kill any "
         "Monitor/watcher you started before ending. "
         "End the reply with exactly one line `NIGHTLANE: CONTINUE` or `NIGHTLANE: DONE` (DONE also when blocked on an "
         "owner decision — write the question into the progress file). Deadline {deadline}, cycle {cycle}/{max_cycles}.")


def rules(st):
    return RULES.format(max_agents=st['max_agents'], max_agents_plus=st['max_agents'] + 1,
                        deadline=st['deadline'][11:16], cycle=st['cycle'], max_cycles=st['max_cycles'])


def notify(text):
    if notifier:  # every configured channel; returns at once, never raises
        try:
            notifier.send(text)
            return
        except Exception:
            return
    env = os.path.expanduser(_cfg('NIGHTLANE_TELEGRAM_ENV', '~/.claude/secrets/telegram.env'))
    if not os.path.exists(env) or os.environ.get('NIGHTLANE_NO_NOTIFY'):
        return
    subprocess.Popen(['zsh', '-c', 'source "$1"; curl -s -o /dev/null --max-time 20 '
                      '"https://api.telegram.org/bot${TG_BOT_TOKEN}/sendMessage" --data-urlencode disable_notification=true '
                      '--data-urlencode "chat_id=${TG_CHAT_ID}" --data-urlencode "text=$2"', '_', env, text],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def last_assistant_text(payload):
    txt = payload.get('last_assistant_message')
    if isinstance(txt, str) and txt:
        return txt
    path = payload.get('transcript_path')
    if not path or not os.path.exists(path):
        return ''
    last = ''
    with open(path, errors='ignore') as f:
        for line in f.readlines()[-200:]:
            try:
                m = json.loads(line).get('message') or {}
            except ValueError:
                continue
            if m.get('role') == 'assistant' and isinstance(m.get('content'), list):
                t = ''.join(b.get('text', '') for b in m['content'] if b.get('type') == 'text')
                if t:
                    last = t
    return last


USAGE_KEYS = (('input', 'input_tokens'), ('output', 'output_tokens'),
              ('cache_read', 'cache_read_input_tokens'), ('cache_create', 'cache_creation_input_tokens'))


def zero_usage():
    return {k: 0 for k, _ in USAGE_KEYS}


def iso_epoch(ts):
    try:
        return dt.datetime.fromisoformat(str(ts).replace('Z', '+00:00')).timestamp()
    except (TypeError, ValueError):
        return None


def transcript_files(path):
    """The session transcript plus its subagent transcripts (`<dir>/<session>/subagents/*.jsonl`, all sidechain)."""
    files = [(path, False)]
    sub = os.path.join(os.path.splitext(path)[0], 'subagents')
    try:
        files += [(os.path.join(sub, n), True) for n in sorted(os.listdir(sub)) if n.endswith('.jsonl')]
    except OSError:
        pass
    return files


def transcript_usage(path, since=0):
    """Research §8: sum `message.usage` of assistant lines written at/after `since` (epoch). One API response is
    written as several lines (one per content block) with the same usage → dedupe by message.id + requestId (the
    last copy wins). `isSidechain` lines and subagent transcript files count as `side`. None when unreadable."""
    if not path or not os.path.exists(path):
        return None
    seen = {}
    for fpath, side_file in transcript_files(path):
        try:
            with open(fpath, errors='ignore') as f:
                for line in f:
                    if '"usage"' not in line:
                        continue
                    try:
                        d = json.loads(line)
                    except ValueError:
                        continue
                    m = d.get('message') if isinstance(d, dict) else None
                    if not isinstance(m, dict) or not isinstance(m.get('usage'), dict):
                        continue
                    t = iso_epoch(d.get('timestamp'))
                    if since and (t is None or t < since):
                        continue
                    key = (m.get('id'), d.get('requestId')) if (m.get('id') or d.get('requestId')) else (fpath, len(seen))
                    seen[key] = ('side' if side_file or d.get('isSidechain') else 'main', m['usage'])
        except OSError:
            continue
    out = {'main': zero_usage(), 'side': zero_usage(), 'messages': len(seen)}
    for bucket, u in seen.values():
        for k, src in USAGE_KEYS:
            v = u.get(src)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out[bucket][k] += int(v)
    return out


def add_usage(total, usage):
    """Lane totals: {main, side, messages} accumulated over every recorded cycle."""
    total = total if isinstance(total, dict) else {}
    res = {}
    for b in ('main', 'side'):
        res[b] = {k: (total.get(b) or {}).get(k, 0) + usage[b][k] for k, _ in USAGE_KEYS}
    res['messages'] = total.get('messages', 0) + usage['messages']
    return res


def spawn_next_cycle(st, s, prompt=None):
    prompt = prompt or resume_prompt(st)
    if st.get('backend') == 'headless':  # v3 U8: no tab to type into — the runner loop starts the next cycle
        save(st, s)
        log('headless lane: the runner starts the next cycle', s)
        return
    st['ack'] = None
    # single flight (26 Nov night stalls): a newer spawn supersedes every older one — the old script stops typing and
    # never marks the run stalled (its ack key can't match once the cycle moved on)
    st['spawn'] = f"{s}:{st['cycle']}:{st['status']}:{time.time_ns()}"
    save(st, s)
    bk_name = backend(st).name
    logf = os.path.join(STATE_DIR, f'{s}.log')
    # sleep: let the Stop hooks finish and the prompt become idle; cmux refuses over a draft → owner typing wins
    # v3 U6: the script types through `core.py type <backend> <surface> clear|paste <text>` (the backend layer)
    # paste can time out yet land (Mac asleep 25 Nov 02:15 → tab B dead 12 h, nobody told) → never re-/clear; re-paste
    # only while the prompt hook has NOT acked this cycle, then mark stalled + Telegram, then keep re-pasting a few
    # times with a longer wait before giving up (owner 26 Nov: self-heal)
    me = [sys.executable, os.path.abspath(__file__)]
    script = ('PY="$4"; HK="$5"; TOK="$7"; cur() { "$PY" "$HK" current "$TOK"; }; ack() { "$PY" "$HK" acked "$TOK"; }; '
              'sleep "$8"; cur || exit 0; '
              '"$PY" "$HK" type "$1" "$2" clear || { echo "[cycle] /clear refused (draft/dialog?)"; '
              '"$4" "$5" clear-refused "$7"; }; sleep "$9"; '
              'for i in 1 2 3; do cur || exit 0; "$PY" "$HK" type "$1" "$2" paste "$3" || echo "[cycle] paste attempt $i refused"; '
              'sleep "$6"; ack && exit 0; done; "$4" "$5" stalled "$7"; '
              'i=0; while [ "$i" -lt "${11}" ]; do i=$((i+1)); sleep "${10}"; ack && exit 0; cur || exit 0; '
              '"$PY" "$HK" type "$1" "$2" paste "$3" || echo "[cycle] stall retry $i refused"; sleep "$6"; ack && exit 0; done; '
              '"$4" "$5" gaveup "$7"')
    if os.environ.get('NIGHTLANE_DRY_SPAWN'):
        log(f'DRY spawn: {prompt}', s)
        return
    e = os.environ.get
    subprocess.Popen(['sh', '-c', script, '_', bk_name, s, prompt, me[0], me[1], e('NIGHTLANE_ACK_WAIT', '45'), st['spawn'],
                      e('NIGHTLANE_CLEAR_DELAY', '4'), e('NIGHTLANE_PASTE_DELAY', '6'), e('NIGHTLANE_STALL_WAIT', '300'),
                      e('NIGHTLANE_STALL_RETRIES', '3')],
                     stdout=open(logf, 'a'), stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)


def awake_argv(secs, platform=None, which=None):
    """The command that keeps the machine from idle-sleeping for `secs` (v3 U20): `caffeinate` on macOS,
    `systemd-inhibit … sleep <secs>` on Linux when systemd is there, else None (nothing to do)."""
    import shutil
    platform, which = platform or sys.platform, which or shutil.which
    if platform == 'darwin':
        return ['caffeinate', '-i', '-t', str(secs)]
    if platform.startswith('linux') and which('systemd-inhibit') and which('sleep'):
        return ['systemd-inhibit', '--what=idle:sleep', '--who=nightlane', '--why=an nightlane lane is running',
                '--mode=block', 'sleep', str(secs)]
    return None


def keep_awake(st):
    if os.environ.get('NIGHTLANE_DRY_SPAWN') or os.environ.get('NIGHTLANE_NO_CAFFEINATE'):
        return
    release_awake(st)
    secs = max(60, int((dt.datetime.fromisoformat(st['deadline']) - now()).total_seconds()))
    argv = awake_argv(secs)
    if not argv:
        return
    try:  # the pid key keeps its v1 name, so older state files and release_awake keep working
        st['caffeinate_pid'] = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                                start_new_session=True).pid
    except OSError:
        pass


def release_awake(st):
    pid = st.pop('caffeinate_pid', None)
    if pid:
        try:
            os.kill(pid, 15)
        except OSError:
            pass


def recover(st, s, how):
    """stalled → running: the session turned out to be alive (owner 26 Nov: lane A idled 6 h after a false stall)."""
    st['status'] = 'running'
    keep_awake(st)
    log(f"RECOVERED: {how} — back to running at cycle {st['cycle']}", s)
    event('recover', st, s, how)
    notify(t('core.recovered', goal=os.path.basename(st['goal']), cycle=st['cycle'], how=how))


def finish(st, s, reason, summarize=False):
    release_awake(st)
    st['status'] = 'finished'
    st['finished_reason'] = reason
    st['finished_at'] = now().isoformat(timespec='seconds')
    save(st, s)
    log(f'FINISHED: {reason}', s)
    event('finish', st, s, reason)
    notify(t('core.finished', reason=reason, goal=os.path.basename(st['goal']), cycle=st['cycle'], progress=st['progress']))
    if summarize:
        log('final /clear + summary scheduled', s)
        spawn_next_cycle(st, s, summary_prompt(st))


# ---------------------------------------------------------------- cycle facts + no-progress breaker (U4)
CYCLES_CAP = 60
NO_PROGRESS_LIMIT = 3
TICK_RE = re.compile(r'^\s*[-*]\s*\[[xX]\]', re.M)
NEXT_RE = re.compile(r'\*\*Next:\*\*\s*(.*)')
RUNNING_TASK_STATES = ('running', 'pending', 'in_progress', 'started', 'active')


def read_text(path):
    try:
        with open(path, errors='ignore') as f:
            return f.read()
    except (OSError, TypeError):
        return None


def units_done(goal):
    """Number of ticked checklist items in the goal file; None when it can't be read."""
    return units_count(goal)[0]


def progress_next(progress):
    """The text of the LAST `**Next:**` line in the progress file ('' when there is none)."""
    text = read_text(progress)
    if text is None:
        return None
    if goalfile:
        return goalfile.parse_progress_text(text)['next']
    found = NEXT_RE.findall(text)
    return found[-1].strip()[:300] if found else ''


def running_background_tasks(payload):
    """Stop payload `background_tasks[]` entries that are still live (a dict without a status counts as live)."""
    tasks = payload.get('background_tasks')
    if not isinstance(tasks, list):
        return []
    live = []
    for t in tasks:
        if isinstance(t, dict):
            state = str(t.get('status') or t.get('state') or 'running').lower()
            if state in RUNNING_TASK_STATES:
                live.append(t)
        elif t:
            live.append(t)
    return live


def record_cycle(st, marker):
    """Append this cycle's facts to cycles[] and update the no-progress streak. Returns the streak."""
    fact = {'n': st['cycle'], 'ended': now().isoformat(timespec='seconds'), 'marker': marker,
            'sha': st.get('head_sha'), 'units_done': units_done(st['goal']), 'next': progress_next(st['progress'])}
    cycles = st.get('cycles') or []
    if cycles:
        prev = cycles[-1]
    elif 'start_units' in st:
        prev = {'sha': st.get('start_sha'), 'units_done': st.get('start_units'), 'next': st.get('start_next')}
    else:
        prev = None  # v1 state: no baseline → the first recorded cycle counts as progress
    moved = (prev is None or fact['sha'] != prev.get('sha') or fact['next'] != prev.get('next')
             or (fact['units_done'] or 0) > (prev.get('units_done') or 0))
    st['no_progress'] = 0 if moved else st.get('no_progress', 0) + 1
    fact['progress'] = moved
    st['cycles'] = (cycles + [fact])[-CYCLES_CAP:]
    return st['no_progress']


# ---------------------------------------------------------------- hooks
def hook_stop(payload):
    s = surface()
    st = load(s)
    if not st or st.get('status') not in ('running', 'stalled', 'paused'):
        return 0
    if st.get('backend') == 'headless':
        return 0  # v3 U8: the headless runner reads the JSON result and does this bookkeeping itself
    text = last_assistant_text(payload)
    marks = re.findall(r'NIGHTLANE:\s*(CONTINUE|DONE)', text)
    if not marks and st.get('deferred_end') and st.get('deferred_cycle_started') == st.get('cycle_started'):
        # the cycle already ended while a background task ran; the reply after the task notification may lack the
        # marker → reuse the remembered one
        marks = [st['deferred_end']]
    if not marks:
        return 0  # not a cycle end (e.g. a guard blocked mid-reply) — wait for the real end
    sid = payload.get('session_id')
    if sid and sid == st.get('ended_session'):
        # this session already ended its cycle; /clear gives the next cycle a NEW session id. 26 Nov 01:57 + 03:40:
        # another Stop hook blocked the ending → the old session re-ended AFTER the queued resume prompt had fired the
        # prompt hook (cycle_started reset) → the check below missed it → two spawns → false STALLED
        return 0
    if st.get('ended_cycle_started') == st.get('cycle_started'):
        # this cycle already ended once; a re-worded second ending (a guard blocked the reply, a peer notice woke the
        # session) is NOT another cycle — 25 Nov 23:15 three endings in 4 s burned cycles 4–6 and stalled the tab
        return 0
    try:
        written = os.path.getmtime(st['progress']) > st.get('cycle_started', 0)
    except OSError:
        written = False
    if not written and not payload.get('stop_hook_active'):
        print(json.dumps({'decision': 'block', 'reason': (
            f"Nightlane: the progress file {st['progress']} was not updated this cycle. Append the dated entry "
            "(what was done, commits, what is next), then end again with the NIGHTLANE line.")}))
        return 0
    msg_key = hashlib.sha1(text.encode()).hexdigest()
    if st.get('last_stop_key') == msg_key:
        return 0  # same reply seen twice (another Stop hook re-fired) — schedule once
    live = running_background_tasks(payload)
    if live:
        # research §11: /clear would kill a running background task (shell / subagent) → wait for the next Stop,
        # which fires when its notification wakes the session
        st['deferred_end'] = marks[-1]
        st['deferred_cycle_started'] = st.get('cycle_started')
        save(st, s)
        ids = ', '.join(str(t.get('id') or t.get('description') or '?') if isinstance(t, dict) else str(t)
                        for t in live)[:200]
        log(f"cycle {st['cycle']} ended ({marks[-1]}) with {len(live)} background task(s) running ({ids}) — "
            f"/clear deferred to the next Stop", s)
        return 0
    st.pop('deferred_end', None)
    st.pop('deferred_cycle_started', None)
    st['last_stop_key'] = msg_key
    st['ended_cycle_started'] = st.get('cycle_started')
    st['ended_session'] = sid
    ensure_repo(st, payload.get('cwd'))
    if st.get('repo'):
        st['head_sha'] = head_sha(st['repo'])
    event('cycle_end', st, s, f"{marks[-1]} head={(st.get('head_sha') or '-')[:12]}")
    streak = record_cycle(st, marks[-1])
    usage = transcript_usage(payload.get('transcript_path'), st.get('cycle_started') or 0)
    if usage is not None:
        st['cycles'][-1]['tokens'] = usage
        st['tokens'] = add_usage(st.get('tokens'), usage)
    if st['status'] == 'paused':
        # owner paused the lane: remember how the cycle ended, schedule nothing; `unpause` picks it up
        st['paused_end'] = marks[-1]
        save(st, s)
        log(f"cycle {st['cycle']} ended ({marks[-1]}) while paused — nothing scheduled until unpause", s)
        return 0
    if st['status'] == 'stalled':
        recover(st, s, 'the session ended a cycle after the stall')
    if marks[-1] == 'DONE':
        finish(st, s, 'model reported DONE', summarize=True)
        return 0
    if streak >= NO_PROGRESS_LIMIT:
        # research §2: no new commit, no new tick and the same **Next:** for 3 cycles → the lane is spinning
        finish(st, s, f'no progress in {NO_PROGRESS_LIMIT} cycles', summarize=True)
        return 0
    why = budget_left(st)
    if why:
        finish(st, s, why, summarize=not why.startswith(BUDGET_PREFIX))  # U32: no extra spend past a cap
        return 0
    st['cycle'] += 1
    st['agents_this_cycle'] = 0
    save(st, s)
    log(f"cycle {st['cycle']} scheduled (/clear + resume)", s)
    spawn_next_cycle(st, s)
    return 0


def overnight_hint():
    """What the prompt hook tells an agent asked for unattended work (v3 U39: neutral, any backend)."""
    import shutil
    cmd = 'nightlane' if shutil.which('nightlane') else f'python3 {os.path.abspath(__file__)}'
    return ("The user asked for UNATTENDED / overnight work. Do NOT loop inside this session: an open-ended "
            "in-session loop burns tokens without bound and nothing checks what it finished. Instead: write the "
            f"goal + a checklist of units to `{GOAL_DIR}/NIGHTLANE-<slug>.md` (`nightlane plan \"<idea>\"` writes "
            f"a template), run `{cmd} start <that file> --until 08:00` (defaults: 25 cycles, 3 subagents per "
            "cycle), do cycle 1 as ONE unit, and end with `NIGHTLANE: CONTINUE`. The Stop hook then /clears this "
            "tab and starts the next cycle itself. Parallel independent lanes: one tab PER lane "
            "(`nightlane run <goal.md>` opens one). Quality bar unchanged.")


def hook_prompt(payload):
    prompt = payload.get('prompt') or ''
    st = load()
    if not prompt.startswith((RESUME_PREFIX, SUMMARY_PREFIX)) and any(k in prompt for k in SYSTEM_TURN_MARKERS):
        return 0  # a system / self-started turn, not the owner talking
    if st and prompt.startswith((RESUME_PREFIX, SUMMARY_PREFIX)):
        if st.get('status') == 'stalled' and prompt.startswith(RESUME_PREFIX):
            recover(st, surface(), 'the resume prompt reached the session')
        st['ack'] = f"{surface()}:{st['cycle']}:{st['status']}"
        st['cycle_started'] = time.time()
        save(st)
        if prompt.startswith(SUMMARY_PREFIX):
            return 0
    if active(st) and prompt.startswith(RESUME_PREFIX):
        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit', 'additionalContext': rules(st)}}))
        return 0
    if OVERNIGHT_RE.search(prompt) and not active(st):
        ctx = overnight_hint()
        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit', 'additionalContext': ctx}}))
    return 0


def hook_agent(payload):
    s = surface()
    st = load(s)
    if not active(st):
        return 0
    if payload.get('tool_name') not in ('Agent', 'Task', 'Workflow'):
        return 0
    if payload.get('tool_name') == 'Workflow' or st.get('agents_this_cycle', 0) >= st['max_agents']:
        reason = (f"Nightlane cap: {st['max_agents']} subagents per cycle (Workflow fan-outs off). Do the rest yourself "
                  f"or leave it as the next unit in the progress file.")
        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                                 'permissionDecisionReason': reason}}))
        return 0
    st['agents_this_cycle'] = st.get('agents_this_cycle', 0) + 1
    save(st, s)
    return 0


def hook_bash(payload):
    """v3 U19a: deny `git push` inside a live lane unless it was started with --allow-push."""
    if guard is None or payload.get('tool_name') != 'Bash':
        return 0
    s = surface()
    st = load(s)
    if not st or st.get('status') not in LIVE + HELD or st.get('allow_push'):
        return 0
    cmd = (payload.get('tool_input') or {}).get('command') if isinstance(payload.get('tool_input'), dict) else None
    if not guard.pushes(cmd):
        return 0
    log(f'PUSH BLOCKED: {str(cmd)[:200]}', s)
    event('push_blocked', st, s, str(cmd)[:200])
    reason = ("Nightlane never-push guard: this lane may not `git push` (publishing is the owner's call). Commit "
              "locally and note the push in the progress file as an Ask. The owner can restart the lane with "
              "`--allow-push` to permit it.")
    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                             'permissionDecisionReason': reason}}))
    return 0


# ---------------------------------------------------------------- attention + limits (U3)
ATTENTION_TYPES = ('permission_prompt', 'agent_needs_input')  # + every elicitation_*
BLOCKING_ERRORS = ('billing_error', 'authentication_failed', 'account_on_hold')
HARD_STOP_RE = re.compile(r'spend limit|credit balance is too low|usage credits', re.I)
LIMIT_FALLBACK_SECS = 45 * 60
ANSI_RE = re.compile(r'\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07')
LIMIT_KIND_RE = re.compile(r"You['’]ve hit your (session|weekly|opus|sonnet) limit", re.I)
RESET_RE = re.compile(r'\breset(?:s)?\s+(?:at\s+)?(?:(mon|tue|wed|thu|fri|sat|sun)[a-z]*,?\s+)?'
                      r'(\d{1,2})(?::(\d{2}))?\s*([ap]\.?m\.?)?(?![\d:])', re.I)
EPOCH_RE = re.compile(r'limit reached\|(\d{10})\b', re.I)  # oldest CLI wording: "Claude AI usage limit reached|<epoch>"
WEEKDAYS = ('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')


def parse_reset(text, base=None):
    """(reset datetime | None, kind) from a usage-limit message. Reset clock text = local time, next occurrence;
    more than 7 days out (or unreadable) = None so the caller falls back."""
    base = base or now()
    text = ANSI_RE.sub('', text or '')
    km = LIMIT_KIND_RE.search(text)
    kind = km.group(1).lower() if km else ('legacy' if re.search(r'usage limit reached', text, re.I) else 'unknown')
    em = EPOCH_RE.search(text)
    if em:
        at = dt.datetime.fromtimestamp(int(em.group(1)))
        if base - dt.timedelta(days=1) <= at <= base:  # v3 U39: the reset has just passed (a slow reply, clock
            return base.replace(microsecond=0), kind    # skew): retry now, not after the 45-minute fallback
        return (at if base < at <= base + dt.timedelta(days=7) else None), kind
    m = RESET_RE.search(text)
    if not m:
        return None, kind
    wd, h, mi, ampm = m.group(1), int(m.group(2)), int(m.group(3) or 0), (m.group(4) or '').replace('.', '').lower()
    if mi > 59 or (ampm and not 1 <= h <= 12) or (not ampm and h > 23):
        return None, kind
    if ampm:
        h = h % 12 + (12 if ampm == 'pm' else 0)
    at = base.replace(hour=h, minute=mi, second=0, microsecond=0)
    if wd:
        at += dt.timedelta(days=(WEEKDAYS.index(wd[:3].lower()) - at.weekday()) % 7)
        if at <= base:
            at += dt.timedelta(days=7)
    elif at <= base:
        at += dt.timedelta(days=1)
    return (at if at <= base + dt.timedelta(days=7) else None), kind


def set_attention(st, s, kind, message):
    """One episode = one Telegram: a repeat of the same kind keeps the first ts and stays quiet."""
    cur = st.get('attention') or {}
    if cur.get('kind') == kind:
        return
    st['attention'] = {'kind': kind, 'message': str(message or '')[:300], 'ts': int(time.time())}
    save(st, s)
    log(f'ATTENTION {kind}: {message}', s)
    event('attention', st, s, f'{kind}: {message}')
    notify(t('core.attention', goal=os.path.basename(st['goal']), cycle=st['cycle'], kind=kind)
           + (f"\n{str(message)[:200]}" if message else ''))


def hook_notify(payload):
    s = surface()
    st = load(s)
    if not st or st.get('status') not in LIVE:
        return 0
    ntype = str(payload.get('notification_type') or '')
    msg = payload.get('message') or payload.get('title') or ''
    if ntype in ATTENTION_TYPES or ntype.startswith('elicitation'):
        set_attention(st, s, ntype, msg)
    elif ntype == 'quota_auto_resume_stale':  # the Mac slept past the reset: Claude's auto-continue waits for Enter
        set_attention(st, s, 'limit_stale', msg or 'limit reset passed while asleep — the tab needs Enter')
    elif ntype == 'quota_auto_resume_disabled':
        set_attention(st, s, 'limit_parked', msg or 'auto-continue after the usage limit is off')
    elif ntype == 'quota_auto_resume_fired':
        log(f'limit: Claude auto-continue fired ({msg})', s)
        event('limit', st, s, f'auto resume fired {msg}'.strip())
    return 0


def hook_stopfail(payload):
    s = surface()
    st = load(s)
    if not st or st.get('status') not in LIVE:
        return 0
    err = str(payload.get('error') or '')
    details = payload.get('error_details')
    text = ' '.join(x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)
                    for x in (payload.get('last_assistant_message'), details) if x)
    text = ANSI_RE.sub('', text)
    if err in BLOCKING_ERRORS or (err == 'rate_limit' and HARD_STOP_RE.search(text)):
        release_awake(st)
        st['blocked_from'] = st['status']
        st['status'] = 'blocked'
        st['blocked'] = {'error': err, 'raw': text[:300], 'ts': int(time.time())}
        st['spawn'] = None  # an in-flight /clear + resume script must stop typing
        save(st, s)
        log(f'BLOCKED: {err} — {text[:200]}', s)
        event('attention', st, s, f'blocked: {err} {text[:200]}'.strip())
        notify(t('core.blocked', goal=os.path.basename(st['goal']), cycle=st['cycle'], err=err) + f"\n{text[:200]}")
        return 0
    if err == 'rate_limit':
        at, kind = parse_reset(text)
        parsed = at is not None
        at = at or (now() + dt.timedelta(seconds=LIMIT_FALLBACK_SECS)).replace(microsecond=0)
        until = at.isoformat(timespec='seconds')
        old = st.get('limit') or {}
        same = old.get('until') == until and old.get('kind') == kind
        st['limit'] = {'until': until, 'kind': kind, 'raw': text[:300], 'parsed': parsed,
                       'since': old.get('since') if same else now().isoformat(timespec='seconds')}
        save(st, s)
        if same:
            return 0  # same episode (key = kind + reset): one alert
        log(f"LIMIT {kind} until {until}{'' if parsed else ' (reset not parsed — fallback)'}: {text[:200]}", s)
        event('limit', st, s, f"{kind} until {until[11:16]}{'' if parsed else ' (fallback)'}")
        notify(t('core.limit', goal=os.path.basename(st['goal']), cycle=st['cycle'], kind=kind, at=until[11:16])
               + ('' if parsed else t('core.limit_guess')))
        return 0
    log(f'StopFailure {err or "?"} (logged only): {text[:200]}', s)
    return 0


def clear_attention(s, why):
    """The session moved again (a prompt or a tool use) → the attention / limit episode is over."""
    try:
        st = load(s)
        if not st or not (st.get('attention') or st.get('limit')):
            return
        was = {k: st.pop(k) for k in ('attention', 'limit') if st.get(k)}
        save(st, s)
        for k, v in was.items():  # after the pop, so the sidebar paints the cleared state
            event(k, st, s, f"cleared ({why}; was {v.get('kind')})")
        log(f'attention/limit cleared: {why}', s)
    except Exception:
        pass


def heartbeat(s, payload):
    """Every hook on a live lane stamps `heartbeat` (epoch) — liveness for the supervisor and the dashboard."""
    try:
        st = load(s)
        if not st or st.get('status') not in ('running', 'stalled', 'paused'):
            return
        st['heartbeat'] = int(time.time())
        ensure_repo(st, payload.get('cwd'))
        save(st, s)
    except Exception:
        pass


# ---------------------------------------------------------------- CLI
HOOKS = {'hook-stop': hook_stop, 'hook-prompt': hook_prompt, 'hook-agent': hook_agent, 'hook-bash': hook_bash,
         'hook-tool': lambda p: 0,
         'hook-notify': hook_notify, 'hook-stopfail': hook_stopfail}


def type_cmd(argv):
    """`type <backend> <surface> clear|paste [text]` — the spawn script's one way into the tab. 0 = typed."""
    if len(argv) < 3:
        return 2
    name, target, what = argv[0], argv[1], argv[2]
    st = load(target)  # v3 U7: the lane's recorded backend + socket win (a spawn may run outside the tab's env)
    if backends:
        b = backends.for_lane(st) if isinstance(st, dict) and st.get('backend') else backends.get(name)
    else:
        b = backend()
    if what == 'clear':
        return 0 if b.send_text(target, '/clear', submit=True) else 1
    if what == 'paste' and len(argv) > 3:
        return 0 if b.paste(target, argv[3]) else 1
    return 2


def cli(argv):
    cmd = argv[0] if argv else 'status'
    s = surface()
    if cmd == 'type':
        return type_cmd(argv[1:])
    if cmd in ('current', 'acked', 'stalled', 'gaveup', 'clear-refused'):
        # called by the spawn script; arg = spawn token "<surface>:<cycle>:<status>:<nonce>"
        # (a 3-part key = a script started by the pre-26-Nov code: no token to compare, behave as before)
        tok = argv[1]
        sid = tok.split(':')[0]
        key = tok if tok.count(':') == 2 else tok.rsplit(':', 1)[0]
        st = load(sid)
        current = bool(st) and (tok == key or st.get('spawn') == tok)
        if cmd == 'current':
            return 0 if current else 1
        if cmd == 'acked':  # a superseded spawn counts as done: a newer one owns the tab now
            return 0 if not current or st.get('ack') == key else 1
        if not current:
            return 0
        if cmd == 'clear-refused':  # the next cycle runs in the SAME session → its ending must still count
            st['ended_session'] = None
            save(st, sid)
            return 0
        if cmd == 'gaveup':
            log('STALLED — GAVE UP after the stall retries; `nightlane.py resume` in the tab continues', sid)
            event('stall', st, sid, 'gave up after the stall retries')
            notify(t('core.gaveup', goal=os.path.basename(st['goal']), cycle=st['cycle']))
            return 0
        if st.get('status') == 'running':
            release_awake(st)
            st['status'] = 'stalled'
            save(st, sid)
        event('stall', st, sid, 'the resume prompt never reached the session')
        log('STALLED: the resume prompt never reached the session (tab asleep / draft / dialog) — retrying with a longer wait', sid)
        notify(t('core.stalled', goal=os.path.basename(st['goal']), cycle=st['cycle']))
        return 0
    if cmd == 'status' and argv[1:2] == ['--all']:
        import glob
        for f in sorted(glob.glob(os.path.join(STATE_DIR, '*.json')), key=os.path.getmtime):
            try:  # one malformed / half-written / foreign json must not hide the other lanes
                with open(f) as fh:
                    st = json.load(fh)
                if not isinstance(st, dict) or 'status' not in st or 'goal' not in st:
                    continue  # not a lane file (supervisor data, partial write)
                age = int((time.time() - os.path.getmtime(f[:-5] + '.log')) / 60) if os.path.exists(f[:-5] + '.log') else -1
                print(f"{st['status']:9} {st.get('cycle', '?'):>3}/{st.get('max_cycles', '?'):<3} last {age:>4} min ago  "
                      f"{os.path.basename(str(st['goal']))}  {st.get('finished_reason') or ''}")
            except (OSError, ValueError, TypeError) as e:
                print(f"{'broken':9} {os.path.basename(f)}: {type(e).__name__}")
        return 0
    if cmd == 'report':  # U12 morning report, read-only, works outside cmux too
        import argparse
        from nightlane import report
        p = argparse.ArgumentParser(prog='nightlane report')
        p.add_argument('--since', default='12h', help='a duration: 12h, 90m (default 12h)')
        p.add_argument('--notify', '--telegram', dest='telegram', action='store_true',
                       help='also send it as one message to every configured notifier')
        p.add_argument('--lang', choices=('en', 'tr'), default=config.lang() if config else 'en')
        p.add_argument('--json', action='store_true')
        p.add_argument('--pr-body', action='store_true',
                       help='GitHub PR description Markdown (for gh pr create --body-file)')
        p.add_argument('--lane', help='only this lane: its surface, goal file name or branch')
        p.add_argument('--out', help='write the output to this file instead of stdout')
        a = p.parse_args(argv[1:])
        if a.json and a.pr_body:
            print('--json and --pr-body are exclusive', file=sys.stderr)
            return 2
        secs = duration_secs(a.since)
        if not secs:
            print(f'--since wants a duration like 12h or 90m (got {a.since!r})')
            return 2
        reps = report.pick(report.build(STATE_DIR, since=secs), a.lane)
        if a.lane and not reps:
            print(f'no lane matches --lane {a.lane!r} in the last {a.since}', file=sys.stderr)
            return 1
        text = report.render(reps, a.lang)
        body = json.dumps(reps, indent=1) if a.json else report.render_pr_body(reps) if a.pr_body else text
        if a.out:
            try:
                with open(a.out, 'w') as fh:
                    fh.write(body if body.endswith('\n') else body + '\n')
            except OSError as e:
                print(f'cannot write {a.out}: {e}', file=sys.stderr)
                return 2
        else:
            print(body, end='' if body.endswith('\n') else '\n')
        if a.telegram:
            report.send(text, a.lang)
        return 0
    if cmd in HOOKS:
        try:
            payload = json.load(sys.stdin)
        except ValueError:
            payload = {}
        if not s:
            return 0  # not inside cmux → nightlane can't type into the tab; stay out of the way
        if not isinstance(payload, dict):
            payload = {}
        if cmd in ('hook-prompt', 'hook-agent', 'hook-bash', 'hook-tool'):
            clear_attention(s, f"{cmd[5:]} {payload.get('tool_name') or ''}".strip())
        rc = HOOKS[cmd](payload)
        heartbeat(s, payload)
        return rc
    if not s:
        print('nightlane needs a terminal tab it can type into: run it inside cmux ($CMUX_SURFACE_ID), herdr ($HERDR_PANE_ID) or tmux ($TMUX_PANE)')
        return 2
    if cmd == 'start':
        import argparse
        p = argparse.ArgumentParser(prog='nightlane start')
        p.add_argument('goal')
        g = p.add_mutually_exclusive_group()
        g.add_argument('--until', default=None, help='HH:MM (default 08:00)')
        g.add_argument('--for', dest='for_', default=None, help='a duration: 6h, 90m, 1h30m')
        p.add_argument('--max-cycles', type=int, default=25)
        p.add_argument('--max-agents', type=int, default=3)
        p.add_argument('--backend', choices=backends.names() if backends else ('cmux',), default=None,
                       help='the terminal hosting this tab (default: auto-detect, cmux, then herdr, then tmux)')
        p.add_argument('--allow-push', action='store_true', help='let the lane `git push` (the guard blocks it)')
        add_budget_args(p)
        a = p.parse_args(argv[1:])
        if a.backend and backends and backends.target_id(a.backend) != s:
            # the hooks find this lane by the auto-detected tab id: a forced backend must agree with it
            print(f'--backend {a.backend}: this tab is not a {a.backend} tab for nightlane '
                  f'(lane id {s!r}); set NIGHTLANE_BACKEND={a.backend} so the hooks agree, then start again')
            return 2
        if a.for_ is not None:
            secs = duration_secs(a.for_)
            if not secs:
                print(f'--for wants a duration like 6h, 90m or 1h30m (got {a.for_!r})')
                return 2
            deadline = (now() + dt.timedelta(seconds=secs)).replace(microsecond=0)
        else:
            deadline = deadline_from(a.until or '08:00')
        goal = os.path.abspath(a.goal)
        if not os.path.exists(goal):
            print(f'goal file missing: {goal}')
            return 2
        old = load(s)
        if old and old.get('status') in LIVE + HELD:
            print(f"already running: {old['goal']} (cycle {old['cycle']}) — `nightlane.py stop` first")
            return 1
        progress = re.sub(r'\.md$', '', goal) + '-PROGRESS.md'
        if not os.path.exists(progress):
            with open(progress, 'w') as f:
                f.write(f'# Nightlane progress — {os.path.basename(goal)}\n\n')
        st = {'status': 'running', 'goal': goal, 'progress': progress, 'cycle': 1, 'max_cycles': a.max_cycles,
              'max_agents': a.max_agents, 'agents_this_cycle': 0, 'started': now().isoformat(timespec='seconds'),
              'deadline': deadline.isoformat(timespec='seconds'), 'surface': s,
              'cycle_started': time.time()}
        bk_name = backends.resolve(a.backend) if backends else 'cmux'
        st['backend'] = bk_name  # v3 U7: the supervisor reaches this lane through the backend it started on
        if bk_name == 'tmux':
            from nightlane.backends.tmux import socket_from_env
            st['backend_socket'] = socket_from_env()  # the supervisor runs outside tmux: it needs the server path
            st['workspace'] = s  # the pill lives on the pane itself
        elif bk_name == 'herdr':
            from nightlane.backends.herdr import socket_from_env as herdr_socket
            st['backend_socket'] = herdr_socket()  # v3 U7h: None = the default socket, resolved per call
            st['workspace'] = s
        else:
            st['workspace'] = os.environ.get('CMUX_WORKSPACE_ID') or None  # the supervisor's readiness probe (U6)
        if a.allow_push:
            st['allow_push'] = True
        set_caps(st, a)  # v3 U32: tab lanes measure tokens (transcripts carry no price)
        if os.environ.get('NIGHTLANE_RUN') == '1':  # v3 U19a: launched by `nightlane run`, which knows the flags
            st['launcher'] = 'run'
            st['permission_mode'] = os.environ.get('NIGHTLANE_PERMISSION_MODE') or None
        st['repo'] = repo_root(os.getcwd())
        st['start_sha'] = head_sha(st['repo']) if st['repo'] else None
        record_branch(st)
        st['start_units'] = units_done(goal)
        st['start_next'] = progress_next(progress)
        st['heartbeat'] = int(time.time())
        keep_awake(st)
        save(st, s)
        log(f'START goal={goal} for={a.for_ or "-"} until={st["deadline"]} cycles={a.max_cycles} agents={a.max_agents}', s)
        event('start', st, s, f"{os.path.basename(goal)} until {st['deadline'][11:16]} repo={st['repo'] or '-'} "
                              f"sha={(st['start_sha'] or '-')[:12]}")
        if st.get('max_cost_usd'):
            print('note: --max-cost is not enforced in a tab lane (Claude Code transcripts carry no price); '
                  'use --max-tokens, or a headless lane')
        print(f'nightlane running in this tab until {st["deadline"][11:16]}, ≤{a.max_cycles} cycles, '
              f'≤{a.max_agents} subagents/cycle{caps_text(st)}. Progress: {progress}\n{rules(st)}')
        return 0
    if cmd == 'resume':  # stalled run → back to running, re-send the resume prompt
        st = load(s)
        if not st or st['status'] not in ('stalled', 'running') + HELD:
            print('nothing to resume in this tab')
            return 1
        if st['status'] == 'blocked':
            log(f"UNBLOCKED by command (was {(st.get('blocked') or {}).get('error')})", s)
            st.pop('blocked', None)
            st.pop('blocked_from', None)
        if st['status'] == 'quarantined':
            log(f"UNQUARANTINED by command (was {(st.get('quarantined') or {}).get('reason')})", s)
            st.pop('quarantined', None)
        st['status'] = 'running'
        keep_awake(st)
        save(st, s)
        log(f"RESUME by command at cycle {st['cycle']}", s)
        event('resume', st, s, 'by command')
        spawn_next_cycle(st, s)
        print(f"resuming cycle {st['cycle']}" + (' — headless: run the same `nightlane headless <goal>` command if '
                                                  'its runner is gone' if st.get('backend') == 'headless' else ''))
        return 0
    if cmd == 'pause':
        st = load(s)
        if not st or st.get('status') not in ('running', 'stalled'):
            print('nothing to pause in this tab' if not st or st.get('status') != 'paused' else 'already paused')
            return 1
        release_awake(st)
        st['paused_from'] = st['status']
        st['status'] = 'paused'
        st['paused_at'] = now().isoformat(timespec='seconds')
        st['spawn'] = None  # an in-flight /clear + resume script sees it is superseded and stops typing
        save(st, s)
        log(f"PAUSED at cycle {st['cycle']} (was {st['paused_from']})", s)
        event('pause', st, s, 'paused')
        print(f"nightlane paused at cycle {st['cycle']} — `nightlane.py unpause` continues")
        return 0
    if cmd == 'unpause':
        st = load(s)
        if not st or st.get('status') != 'paused':
            print('nightlane is not paused in this tab')
            return 1
        end = st.pop('paused_end', None)
        st.pop('paused_from', None)
        st['status'] = 'running'
        log(f"UNPAUSED at cycle {st['cycle']}" + (f' (cycle ended {end} while paused)' if end else ''), s)
        event('pause', st, s, 'unpaused')
        if end == 'DONE':
            finish(st, s, 'model reported DONE', summarize=True)
        elif end == 'CONTINUE':
            why = budget_left(st)
            if why:
                finish(st, s, why, summarize=not why.startswith(BUDGET_PREFIX))
            else:
                keep_awake(st)
                st['cycle'] += 1
                st['agents_this_cycle'] = 0
                save(st, s)
                log(f"cycle {st['cycle']} scheduled (/clear + resume) after unpause", s)
                spawn_next_cycle(st, s)
        else:
            keep_awake(st)
            save(st, s)
        print(f"nightlane {st['status']} at cycle {st['cycle']}")
        return 0
    if cmd == 'stop':
        st = load(s)
        if st and st.get('status') in LIVE + HELD:
            finish(st, s, 'stopped by command')
        print('nightlane stopped' if st else 'nightlane not running in this tab' + elsewhere_hint('stop'))
        return 0
    st = load(s)
    print(json.dumps(st, indent=1) if st else 'nightlane not running in this tab' + elsewhere_hint('status'))
    return 0


def elsewhere_hint(cmd):
    """v3 U44: the live/held lanes outside this tab (a headless runner, another pane), each with the line that
    reaches it. '' when there are none. Read-only: one broken or foreign json is skipped."""
    import glob
    rows = []
    for f in sorted(glob.glob(os.path.join(STATE_DIR, '*.json'))):
        try:
            with open(f) as fh:
                st = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(st, dict) and st.get('status') in LIVE + HELD and 'goal' in st:
            sid = os.path.basename(f)[:-5]
            rows.append(f"  {st['status']:9} {os.path.basename(str(st['goal']))}: NIGHTLANE_LANE={sid} nightlane {cmd}")
    if not rows:
        return ''
    return '\nlanes elsewhere (`nightlane status --all` lists every lane):\n' + '\n'.join(rows)


if __name__ == '__main__':
    try:
        sys.exit(cli(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as e:  # a hook must never break the session
        print(f'nightlane hook error: {e}', file=sys.stderr)
        sys.exit(0)
