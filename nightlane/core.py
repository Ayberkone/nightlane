#!/usr/bin/env python3
"""Nightlane — Claude drives its OWN cmux tab through bounded cycles (an open-ended in-session
loop once burned ~150M tokens in one night).

One cycle = one fresh context: the session does ONE unit of work, appends to the progress file, and ends its reply
with `NIGHTLANE: CONTINUE` or `NIGHTLANE: DONE`. On CONTINUE the Stop hook types `/clear` + the resume prompt into
the same cmux tab (cmux send/paste); after the LAST cycle (DONE / max cycles / deadline) it types `/clear` + a
summary prompt instead, so the owner ends with a summary of the whole run. This way the next cycle starts from the ~60K baseline instead of a 150K+ context.

Hard limits (state file, checked by the hooks, not by the model): deadline, max cycles, max subagents per cycle.
cmux refuses to type over a draft/dialog → if the owner is typing in the tab, nightlane stalls instead of clobbering.

CLI:   nightlane.py start <goal.md> [--until HH:MM | --for 6h|90m|1h30m] [--max-cycles N] [--max-agents N]
                                  [--max-tokens N|500k|2M] [--max-cost USD]   (spend caps)
       nightlane.py status [--all] | stop | resume        (resume = re-send the prompt after a STALLED Telegram)
       nightlane.py pause | unpause    (paused: the Stop hook schedules nothing, the supervisor never resumes the lane;
                                        a cycle that ended while paused continues on unpause)
       (resume also lifts `blocked` — billing / auth / account hold — once the owner fixed the account — and
        `quarantined` — the supervisor saw > 4 resumes/restarts in 2 h and stopped touching the lane)
Hooks: nightlane.py hook-stop | hook-prompt | hook-agent | hook-tool | hook-notify | hook-stopfail   (stdin = hook JSON)
       hook-subagent (SubagentStop): untyped forks' short lines (one is the prompt suggestion) → suggestions/<tab>.txt; a prompt showing just one is empty
       hook-notify   (Notification): permission / needs-input / elicitation → state.attention, one Telegram per episode;
                     quota_auto_resume_stale|disabled → attention limit_stale|limit_parked; _fired → logged
       hook-stopfail (StopFailure): rate_limit → state.limit {until, kind, raw} (reset parsed from the message,
                     fallback 45 min); billing / auth / account hold (and spend-limit wording) → status blocked + alert;
                     any other error (proxy, server) → state.stopfail {error, raw, ts, n, since}: the supervisor
                     resumes within minutes (backoff ≤ 10 min), alerts at 2 in a row; a tool use clears it
       hook-tool     (PostToolUse) + hook-prompt + hook-agent: the session moves again → attention / limit cleared
Cycle end (hook-stop): a Stop whose `background_tasks[]` still lists a live task defers the /clear to the next Stop
       (the marker is remembered), at most DEFER_STOPS times (2) and DEFER_CAP s (1200); a cycle whose live tasks all
       have an output file unchanged for DEFER_STALL s (600) ends at once. A forced end logs the task ids and reason,
       writes a `defer_forced` event, notifies once and SIGTERMs each live task's `pid`.
       cycles[] keeps {n, ended, marker, sha, units_done, next, progress} (last 60);
       3 consecutive cycles with no new commit, no new [x] tick and the same **Next:** → finish 'no progress in 3 cycles'
Tokens: on each cycle end the transcript's `message.usage` since cycle_started (deduped by message.id+requestId,
       main vs sidechain/subagent files) → cycles[-1].tokens {main, side, messages}; lane totals in state.tokens.
       Optional statusLine scripts/statusline-tee.py tees rate_limits (5h/7d) to <state>/ratelimits.json.
State: $NIGHTLANE_STATE_DIR/<CMUX_SURFACE_ID>.json   log: same dir, <surface>.log
Timeline: same dir, <surface>.events.jsonl — one JSON line {ts, kind, cycle, detail} per transition
       (start / cycle_end / defer_forced / resume / stall / recover / finish / pause / attention / limit)
"""
import contextlib
import copy
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time

if not __package__:  # run or loaded as a plain file → make the `nightlane` package importable
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    from nightlane import goalfile  # noqa: E402  (U9 shared goal/progress parser)
except Exception:  # pragma: no cover  a lone copy: a sibling goalfile.py, else the regex fallbacks below
    try:
        import goalfile  # noqa: E402
    except Exception:
        goalfile = None
try:
    from nightlane import config  # noqa: E402  (env > ~/.nightlane/config.toml > defaults)
except Exception:  # pragma: no cover  a lone copy: env vars and the neutral default only
    config = None
try:
    from nightlane import guard  # noqa: E402  (never-push guard)
except Exception:  # pragma: no cover  a lone copy: no push guard
    guard = None
try:
    from nightlane import worktree as worktrees  # noqa: E402  (lane branch / linked worktree)
except Exception:  # pragma: no cover  a lone copy: the branch is not recorded
    worktrees = None
try:
    from nightlane import backends  # noqa: E402  (terminal backends: cmux, later tmux/herdr/headless)
except Exception:  # pragma: no cover  a lone copy: the minimal cmux fallback (_LoneCmux)
    backends = None
try:
    from nightlane import notify as notifier  # noqa: E402  (Telegram + ntfy + webhook + desktop)
except Exception:  # pragma: no cover  a lone copy: the Telegram-only fallback in notify()
    notifier = None
try:
    from nightlane.i18n import t  # noqa: E402  (English-first strings, TR as a locale)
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
REVIEW_PREFIX = 'NIGHTLANE REVIEW'  # = review.PREFIX (the review prompt is one of nightlane's own, so it is acked)
OVERNIGHT_RE = re.compile(
    r"\b(till|until|untill|til)\s+(the\s+)?morning\b|\bovernight\b|\ball\s+night\b|\bgo\s+recursive\b"
    r"|\bwhile\s+i\s+(sleep|am\s+asleep|'?m\s+asleep)\b|\bsabaha\s+kadar\b|\bbütün\s+gece\b",
    re.I)
# system / self-started turns (task notifications, wakeups, reminders) also fire UserPromptSubmit — 27 Nov the overnight
# nudge fired on a subagent result that merely contained the word "overnight"
# '[Subagent hand-back]': a subagent the tab's own agent started reports back as a new turn (9 Dec: the 253 and 255
# lanes' review subagents reporting in paused those lanes as "the owner typed in the tab", 7 times in one day).
SYSTEM_TURN_MARKERS = ('<task-notification>', '<system-reminder>', '[SYSTEM NOTIFICATION', '[Subagent hand-back]')
# Claude Code types some turns itself, as plain text with no marker around it. 20 Dec 16:01: at the weekly reset it sent
# "Your claude.ai usage limit has reset. Continue the task …" (transcript origin `auto-continuation`) into the tabs that
# had hit the limit; owner_typed took it for the owner typing. Matched at the start only: an owner may quote it.
CLAUDE_AUTO_TURN_RE = re.compile(r'\s*Your (?:claude\.ai )?usage limit has reset\b')


def system_turn(prompt):
    """A system / self-started turn (task notification, reminder, subagent hand-back, Claude Code's own
    continuation), not anyone typing."""
    text = prompt or ''
    return any(k in text for k in SYSTEM_TURN_MARKERS) or bool(CLAUDE_AUTO_TURN_RE.match(text))


def now():
    return dt.datetime.now()


def surface():
    """This tab's lane id: the cmux surface, else the herdr / tmux pane; '' outside all."""
    lane = os.environ.get('NIGHTLANE_LANE')
    if lane:  # a headless lane's agent process (and `NIGHTLANE_LANE=<id> nightlane stop` from any shell)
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
    # a temp file of its own per writer: two hooks saving at once through one shared `<s>.json.tmp` interleaved their
    # bytes and left a lane state json.load refused (a real night 2 Dec 00:38, "Extra data")
    os.makedirs(STATE_DIR, exist_ok=True)
    path = state_path(s)
    fd, tmp = tempfile.mkstemp(dir=STATE_DIR, prefix=os.path.basename(path) + '.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(st, f, indent=1)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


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


# ---------------------------------------------------------------- cmux sidebar: status pill + progress bar + log
SIDEBAR_KEY = 'nightlane'
SIDEBAR_TIMEOUT = 3
# state → (icon, color, word); the word is always in the pill text, so the state never rests on color alone
SIDEBAR_LOOK = {
    'running': ('bolt.fill', '#34C759', 'running'),
    'stalled': ('exclamationmark.triangle.fill', '#FF9500', 'stalled'),
    'limit': ('hourglass', '#AF52DE', 'limit'),
    'attention': ('hand.raised.fill', '#FF3B30', 'needs you'),
    'checking': ('magnifyingglass', '#0A84FF', 'checking'),  # nightlane itself works on the lane; its tab sits idle
    'quarantined': ('xmark.octagon.fill', '#FF3B30', 'quarantined'),
    'paused': ('pause.fill', '#8E8E93', 'paused'),
    'blocked': ('lock.fill', '#FF3B30', 'blocked'),
}
EVENT_LEVELS = {'start': 'info', 'cycle_end': 'progress', 'resume': 'info', 'recover': 'success', 'finish': 'success',
                'stall': 'warning', 'defer_forced': 'warning', 'attention': 'warning', 'limit': 'warning', 'pause': 'info', 'quarantine': 'error'}
UNIT_RE = re.compile(r'^\s*[-*]\s*\[[ xX]\]', re.M)
CHECKING = ('checking ticks', 'final check', 'review round')  # doing labels of nightlane's own work, not the agent's


def checking_short(st):
    """What nightlane itself is checking on a running lane (`final check`, `review round 2`: set_doing), else ''.
    The agent's tab sits at an empty prompt meanwhile (17 Dec: read as idle during a 14-min tick check)."""
    d = (st or {}).get('doing')
    short = str(d.get('short') or '') if isinstance(d, dict) else ''
    return short if (st or {}).get('status') == 'running' and short.startswith(CHECKING) else ''


def sidebar_on():
    """NIGHTLANE_CMUX_SIDEBAR (default on). Under NIGHTLANE_DRY_SPAWN (tests) it is off unless set explicitly,
    so a test run inside a real cmux tab never paints the owner's sidebar."""
    v = _cfg('NIGHTLANE_CMUX_SIDEBAR')
    if v is None:
        return not os.environ.get('NIGHTLANE_DRY_SPAWN')
    return v.strip().lower() not in ('0', 'off', 'false', 'no', '')


def backend(st=None):
    """The terminal backend — the lane's own one when `st` names it; a lone copy without the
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
    if checking_short(st):
        return 'checking'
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
        me = s or surface()  # lanes sharing a workspace keep their own pill
        if line:
            b.log_line(ws, f'{name}: {line}'[:300], level, target=me)
        if state not in SIDEBAR_LOOK:  # finished (or unknown) → the lane is no longer live
            b.clear_status(ws, target=me)
            if getattr(b, 'name', None) == 'cmux':  # the tab's last title is its final count, not a stale 7/8
                from nightlane.backends import cmux_tile
                cmux_tile.final_title(b, me, *units_count(st.get('goal')))
            return True
        icon, color, word = SIDEBAR_LOOK[state]
        done, total = units_count(st.get('goal'))
        parts = [word, name]
        if state == 'checking':  # `checking · final check · name`, `checking · ticks · name`
            short = checking_short(st)
            parts.insert(1, short[len('checking '):] if short.startswith('checking ') else short)
        if total:
            parts.append(f'U {done}/{total}')
        parts.append(f"c {st.get('cycle', '?')}/{st.get('max_cycles', '?')}")
        b.set_status(ws, ' · '.join(parts), icon=icon, color=color,
                     progress=(done / total) if total else None, label=f'{done}/{total} units' if total else None,
                     target=me)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- git facts (VERIFIED numbers come from git, not the agent)
GIT_TIMEOUT = 5


GIT_FAILURES = [0]  # git calls that timed out or could not start in this process; a count read during one is not pinned (save_units)


def git_out(args, cwd, timeout=GIT_TIMEOUT):
    """stdout of `git -C cwd <args>`, or None on any failure (not a repo, no git, timeout, bad rev)."""
    if not cwd or not os.path.isdir(cwd):
        return None
    try:
        r = subprocess.run(['git', '-C', cwd, *args], capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):  # a timeout or a failed start, not git's own "no"
        GIT_FAILURES[0] += 1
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


def commit_size(repo, sha):
    """The size of one commit → {files, insertions, deletions}; None when git does not have it."""
    raw = git_out(['show', '--shortstat', '--format=', f'{sha}^{{commit}}', '--'], repo) if sha else None
    if raw is None:
        return None

    def num(word):
        m = re.search(rf'(\d+) {word}', raw)
        return int(m.group(1)) if m else 0
    return {'files': num('files? changed'), 'insertions': num(r'insertions?\(\+\)'),
            'deletions': num(r'deletions?\(-\)')}


def record_branch(st):
    """The lane's branch, and its worktree path when the repo is a linked `git worktree`."""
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


def note_base(st):
    """Remember where the goal's `Base:` branch stood when the lane started (again when the line names another
    branch). Commits on it after that point are the ones `base_news` reports."""
    base = goalfile.goal_base(st.get('goal')) if goalfile else None
    if base and st.get('repo') and (st.get('base') != base or not st.get('base_sha')):
        st['base'] = base
        st['base_sha'] = git_out(['rev-parse', '--verify', '-q', base + '^{commit}'], st['repo']) or None


def carry_lane_start(st, prev):
    """A new run that goes on with an earlier run's work keeps that run's start: `lane_since` (its start commit) and
    `lane_started` (its start time), when `prev` (the goal's newest record) ran the same goal in the same repo and
    branch, has not landed, and both its start and the head it finished on are in this run's history (a branch made
    again from the base does not hold the earlier head). The gate then counts the earlier runs'
    commits as the lane's own: a second `nightlane run` reset the start, and the gate rejected the lane's own run-1
    commit as "older than the lane" twice and blocked the unit (status-fast R5, 22 Dec). Returns the carried sha or
    None."""
    if not (isinstance(prev, dict) and st.get('repo') and st.get('start_sha') and st.get('branch')):
        return None
    if prev.get('status') in LIVE or prev.get('landed'):
        return None
    same = lambda a, b: isinstance(a, str) and isinstance(b, str) and os.path.realpath(a) == os.path.realpath(b)
    if not (same(prev.get('goal'), st.get('goal')) and same(prev.get('repo'), st['repo'])
            and prev.get('branch') == st['branch']):
        return None
    since, end = prev.get('lane_since') or prev.get('start_sha'), prev.get('head_sha')
    full = lambda x: isinstance(x, str) and re.fullmatch(r'[0-9a-f]{40}', x)
    if not full(since) or since == st['start_sha'] or (end is not None and not full(end)):
        return None
    for sha in dict.fromkeys(x for x in (since, end) if x):
        if git_out(['merge-base', '--is-ancestor', sha, st['start_sha']], st['repo']) is None:
            return None
    st['lane_since'] = since
    started = prev.get('lane_started') or prev.get('started')
    if isinstance(started, str) and started:
        st['lane_started'] = started
    return since


def gate_since(st):
    """The commit the lane's tick checks count its own work from: its first run's start (carry_lane_start), else
    this run's."""
    return st.get('lane_since') or st.get('start_sha')


def base_news(st):
    """One line when the `Base:` branch got commits since the lane started that touch files this lane changed
    (committed or not) and the lane has not merged; '' otherwise. A session redid owner decisions already committed
    to its base (e52d55a, 30 Nov): this tells the next cycle to look first."""
    base = goalfile.goal_base(st.get('goal')) if goalfile else None
    repo, start = st.get('repo'), st.get('start_sha')
    if not (base and repo and start):
        return ''
    if st.get('base') != base or not st.get('base_sha'):
        note_base(st)  # the line was added (or changed) mid-run: from here on
        return ''
    files = (git_out(['diff', '--name-only', start], repo) or '').split('\n')
    files = [f for f in files if f][:500]
    if not files:
        return ''
    out = git_out(['log', '--format=%s', base, '^' + st['base_sha'], '^HEAD', '--', *files], repo)
    subjects = [x for x in (out or '').split('\n') if x.strip()]
    if not subjects:
        return ''
    n = len(subjects)
    short = ', '.join(x if len(x) <= 60 else x[:59] + '…' for x in subjects[:3]) + (', …' if n > 3 else '')
    return (f"{base} has {n} new commit{'s' if n != 1 else ''} touching files you changed ({short}); "
            f"check them before redoing that work")


LIVE = ('running', 'stalled', 'paused')
# A lane's defaults, stated once (start, run and headless share add_limit_args; help reads these)
DEFAULT_UNTIL = '08:00'
DEFAULT_MAX_CYCLES = 25
DEFAULT_MAX_AGENTS = 3
STATUS_FLAGS = ('--all', '--old', '--json')  # `status` refuses anything else
HELD = ('blocked', 'quarantined')  # not live, but `resume` lifts them and `start` refuses over them


def lane_in_the_way(goal, workdir, me=None):
    """(id, state, what) of a live lane (LIVE + HELD) other than `me` that has this goal file or works in this
    worktree, else None. Two lanes on one goal or one checkout redo and overwrite each other's work (29→30 Nov)."""
    import glob
    real = os.path.realpath
    goal = real(goal)
    root = real(repo_root(workdir) or workdir) if workdir else None
    for f in sorted(glob.glob(os.path.join(STATE_DIR, '*.json'))):
        sid = os.path.basename(f)[:-5]
        if sid == me:
            continue
        try:
            with open(f) as fh:
                st = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(st, dict) or st.get('status') not in LIVE + HELD or not st.get('goal'):
            continue
        if real(str(st['goal'])) == goal:
            return sid, st, f"works on {os.path.basename(goal)}"
        where = st.get('repo') or st.get('cwd')
        if root and where and real(str(where)) == root:
            return sid, st, f'works in {root}'
    return agent_left_alive(goal, root, me)


def _pid_alive(pid):
    """True when `pid` runs and still leads its own process group (a headless agent starts in a new session, so a
    reused pid that leads no group is not taken for it)."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 1:
        return False
    try:
        os.kill(pid, 0)
        return os.getpgid(pid) == pid
    except PermissionError:
        return False  # another user's process: not our agent
    except OSError:
        return False


def _started_after(pid, when):
    """True when process `pid` started after the ISO time `when` (then it is a reused pid, not the ended lane's agent);
    False when it did not or that cannot be read."""
    if not when:
        return False
    try:
        r = subprocess.run(['ps', '-o', 'lstart=', '-p', str(pid)], capture_output=True, text=True, timeout=5,
                           env=dict(os.environ, LC_ALL='C'))
        began = dt.datetime.strptime(' '.join(r.stdout.split()), '%a %b %d %H:%M:%S %Y')
        return began > dt.datetime.fromisoformat(when).replace(tzinfo=None) + dt.timedelta(seconds=2)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def agent_left_alive(goal, root, me=None):
    """s33 U3: (id, state, what) of an ended lane (finished/stopped) on this goal file or worktree whose agent still
    runs, else None. Its record no longer blocks a start, but a second agent would work in the same checkout: a headless
    record's `agent_pid` still alive, or a tab `stop` left running (`agent_left`) whose tab still holds an agent.
    `me`'s own record counts too (a headless restart reuses the lane id), except a tab record of the caller's tab."""
    import glob
    real = os.path.realpath
    caller = _caller_tab()
    for f in sorted(glob.glob(os.path.join(STATE_DIR, '*.json'))):
        sid = os.path.basename(f)[:-5]
        try:
            with open(f) as fh:
                st = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(st, dict) or st.get('status') in LIVE + HELD or not st.get('goal'):
            continue
        if not (st.get('agent_pid') or st.get('agent_left')):
            continue
        where = st.get('repo') or st.get('cwd')
        if real(str(st['goal'])) != goal and not (root and where and real(str(where)) == root):
            continue
        if st.get('backend') == 'headless':
            pid = st.get('agent_pid')
            try:
                mine = os.getsid(0) == pid
            except OSError:
                mine = False
            if not mine and _pid_alive(pid) and not _started_after(pid, st.get('finished_at')):
                return sid, st, f'agent pid {pid}'
            continue
        if not st.get('agent_left') or sid in (me, caller) or not backends:
            continue
        try:
            b = backends.for_lane(st)
            state = b.agent_state(sid)
            alive = state == 'agent' or (state is None and b.tab_exists(sid) is True)
        except Exception:
            alive = False
        if alive:
            return sid, st, f'tab {sid}'
    return None


def lane_in_the_way_text(hit):
    """The one line `run`, `start` and `headless` print when another lane has the goal or the worktree."""
    sid, st, what = hit
    if st.get('status') not in LIVE + HELD:  # agent_left_alive: the record ended, its agent did not
        end = (f'kill -TERM -{st.get("agent_pid")}' if what.startswith('agent pid')
               else f'close tab {sid} (type /exit there, or close it by hand)')
        return (f"lane {sid} on this goal/worktree ended ({st.get('status')}), but its agent still runs ({what}). "
                f"Two agents there would redo each other's work; end it first: {end}")
    return (f"another lane already {what}: lane {sid} ({st.get('status')}, cycle {st.get('cycle', '?')}). "
            f"Two lanes there would redo each other's work; stop it first: NIGHTLANE_LANE={sid} nightlane stop")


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


def fresh_window(st, s, how):
    """The owner revived lane `st` (unpause after their chat, `nightlane resume`, a pasted CONTINUE marker) after its
    deadline, with units still open: it gets a fresh window (now + its original start→deadline span) instead of
    running one cycle and finishing "deadline reached" (12 Dec: three lanes revived past a deadline lost to a proxy
    outage did exactly that with 2/4, 1/9 and 4/8 units done). In place, logged; the new deadline, or None."""
    try:
        dl = dt.datetime.fromisoformat(st['deadline'])
        # the window the lane was started with: `started` never moves, so after a first revive deadline − started
        # holds the whole dead gap and every later revive would get a bigger window (review R1)
        span = dt.timedelta(seconds=int(st['window'])) if st.get('window') else \
            dl - dt.datetime.fromisoformat(st['started'])
    except (KeyError, TypeError, ValueError):
        return None
    at = now()
    if at < dl or span.total_seconds() <= 0:
        return None
    try:
        from nightlane import review
        left = review.open_units(st['goal'])
    except Exception:  # noqa: BLE001 — an unreadable goal: no fresh window, the lane ends as before
        return None
    if not left:
        return None
    new = (at + span).replace(microsecond=0)
    st['deadline'] = new.isoformat(timespec='seconds')
    st['window'] = int(span.total_seconds())  # a record from before `window`: keep this span for later revives
    # the fresh window replaces the time lost before the revive: an open StopFailure run must not add its whole
    # outage on top when clear_attention ends it (review R4), and a retry streak counts only from here on
    st['fresh_at'] = int(time.time())
    sf = st.get('stopfail')
    if isinstance(sf, dict) and sf.get('since'):
        sf['since'], sf['slept'] = st['fresh_at'], 0
    log(f"deadline moved to {new:%H:%M} (revived {how} after the deadline {dl:%H:%M} with {len(left)} units open: "
        f"a fresh {int(span.total_seconds() // 60)} min window)", s)
    return new


def budget_left(st, at=None):
    """None = may run another cycle; otherwise the reason it may not."""
    at = at or now()
    if st['cycle'] >= st['max_cycles']:
        return f"max cycles reached ({st['max_cycles']})"
    if at >= dt.datetime.fromisoformat(st['deadline']):
        return f"deadline {st['deadline'][11:16]} reached"
    return over_budget(st) or over_weekly(st, at)


# ---------------------------------------------------------------- spend caps
# A lane may carry `max_tokens` and/or `max_cost_usd`. Spend is what the lane already measures: the Stop hook's
# transcript sums (tab lanes; tokens only, transcripts carry no price) or the agent's JSON (headless: tokens + cost).
# Tokens count like the report: input + output + cache writes (cache reads are cheap re-reads, not counted). The cap
# is checked between cycles, so one cycle can run past it; the lane then stops before the next one.
BUDGET_PREFIX = 'budget cap reached'
WEEKLY_PREFIX = 'weekly cap reached'  # the 7-day usage window passed `max_weekly`
NO_SUMMARY = (BUDGET_PREFIX, WEEKLY_PREFIX)  # finish reasons that must not spend on a summary run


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


def parse_pct(v):
    """'70' | '70%' | '45.5 %' → float in (0, 100] (--max-weekly)."""
    try:
        x = float(str(v).strip().rstrip('%').strip())
    except ValueError:
        raise ValueError(f'not a percentage: {v!r} (use 70 or 70%)') from None
    if not 0 < x <= 100:
        raise ValueError('a weekly cap must be between 1 and 100 %')
    return x


def weekly_cap(a=None):
    """`--max-weekly`, else NIGHTLANE_LANE_MAX_WEEKLY (config `[lane] max_weekly`); None = off (the default)."""
    v = getattr(a, 'max_weekly', None) if a is not None else None
    if v is None:
        raw = _cfg('NIGHTLANE_LANE_MAX_WEEKLY', None)
        try:
            v = parse_pct(raw) if raw not in (None, '') else None
        except ValueError:
            v = None
    return v


def over_weekly(st, at=None):
    """None, or the finish reason when the account's 7-day window is at/over the lane's cap. The number comes
    from the statusline tee (ratelimits.json); missing or older than 30 min → unknown → never blocks."""
    cap = st.get('max_weekly')
    if not cap:
        return None
    from nightlane import statusline
    used = statusline.weekly_used(STATE_DIR, at=(at or now()).timestamp())
    if used is None or used < float(cap):
        return None
    return f"{WEEKLY_PREFIX}: {used:.0f} % of your week used (cap {float(cap):.0f} %)"


def set_caps(st, a=None):
    tok, cost = budget_caps(a)
    wk = weekly_cap(a)
    if wk:
        st['max_weekly'] = wk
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
    if st.get('max_weekly'):
        out += f", cap {float(st['max_weekly']):.0f} % of the week"
    return out


def option_hint(parser, word):
    """`, did you mean --since?` for an option `parser` does not have (abbreviations are off), else ''."""
    import difflib
    flag = word.split('=', 1)[0]
    if not flag.startswith('-'):
        return ''
    opts = [o for act in parser._actions for o in act.option_strings if o.startswith('--')]
    close = difflib.get_close_matches(flag, opts, n=1, cutoff=0.6)
    return f', did you mean {close[0]}?' if close else ''


def _parser_class():
    import argparse

    class Parser(argparse.ArgumentParser):
        """Every nightlane parser: no abbreviations (`--sinc` is not `--since`), and an unknown
        option gets a did-you-mean."""
        def __init__(self, *args, **kw):
            kw['allow_abbrev'] = False
            super().__init__(*args, **kw)

        def error(self, message):
            m = re.search(r'unrecognized arguments: (\S+)', message)
            super().error(message + (option_hint(self, m.group(1)) if m else ''))

    return Parser


Parser = _parser_class()


def add_limit_args(p):
    """The goal and the time / cycle limits of `start`, `run` and `headless`, with their defaults said once."""
    p.add_argument('goal', help='the goal file (a nightlane plan / init file with a checklist of units)')
    g = p.add_mutually_exclusive_group()
    g.add_argument('--until', default=None, metavar='HH:MM', help=f'stop at this time (default {DEFAULT_UNTIL})')
    g.add_argument('--for', dest='for_', default=None, metavar='DURATION',
                   help='stop after this long instead: 6h, 90m, 1h30m')
    p.add_argument('--max-cycles', type=int, default=DEFAULT_MAX_CYCLES, metavar='N',
                   help=f'stop after N cycles (one unit each; default {DEFAULT_MAX_CYCLES})')
    p.add_argument('--max-agents', type=int, default=DEFAULT_MAX_AGENTS, metavar='N',
                   help=f'subagents one cycle may start (default {DEFAULT_MAX_AGENTS})')


def add_budget_args(p):
    p.add_argument('--max-tokens', type=_argtype(parse_tokens), default=None, metavar='N',
                   help='stop the lane once it has used N tokens (2000000, 500k, 2M; default: [lane] max_tokens)')
    p.add_argument('--max-cost', type=_argtype(parse_cost), default=None, metavar='USD',
                   help='stop the lane once it has cost USD dollars (headless agents that report a price; '
                        'default: [lane] max_cost)')
    p.add_argument('--max-weekly', type=_argtype(parse_pct), default=None, metavar='PCT',
                   help='stop before a cycle once the 7-day usage window is at PCT %% (70 or 70%%; needs the statusline '
                        'tee; default: [lane] max_weekly, off)')


def _lessons_line(st):
    from nightlane import lessons
    return lessons.prompt_line(st['repo']) if st.get('repo') else ''  # like base_news: no repo known, no git


def nothing_to_run(st):
    """Why a lane can never take another cycle → ('landed', sha) when its branch is recorded as landed,
    ('no_worktree', path) when its worktree (or repo) dir is gone, else None. Such a lane is never resumed and its
    (archived or missing) files are not written: `nightlane answer` only records the answer in its state."""
    st = st if isinstance(st, dict) else {}
    ld = st.get('landed') if isinstance(st.get('landed'), dict) else {}
    if ld.get('into') or ld.get('sha'):
        return 'landed', str(ld.get('sha') or '')
    wt = st.get('worktree') or st.get('repo')
    if isinstance(wt, str) and wt and not os.path.isdir(wt):
        return 'no_worktree', wt
    return None


def resume_prompt(st):
    news = base_news(st)  # one line, so a lane checks its base before redoing merged work
    learn = _lessons_line(st)  # past lanes' lessons, read first
    refused = _review_refused_note(st)  # the last DONE was refused: say why, once per prompt
    return (f"{RESUME_PREFIX} cycle {st['cycle']}/{st['max_cycles']} — goal: {st['goal']} — progress: {st['progress']}. "
            + (f"{news}. " if news else '') + (f"{learn} " if learn else '') + (f"{refused} " if refused else '') +
            f"Read both files, do the NEXT ONE unit, append what you did to the progress file, then end your reply "
            f"with `NIGHTLANE: CONTINUE` (more units left) or `NIGHTLANE: DONE` (every unit ticked, or every open unit "
            f"marked BLOCKED).")


def _review_refused_note(st):
    from nightlane import review
    return ' '.join(x for x in (review.refused_note(st), review.owner_note(st)) if x)


CRASH_ENV = 'NIGHTLANE_CRASH_AT'  # `recover` sets it (epoch) on the `resume` it runs after a terminal crash
CRASH_STATUS_LINES = 20


def cycle_in_flight(st):
    """The current cycle had started and not ended (an ending deferred for background jobs counts as cut too:
    those jobs died with the terminal)."""
    started = st.get('cycle_started')
    return bool(started) and (st.get('ended_cycle_started') != started or bool(st.get('deferred_end')))


def crash_note(st, at):
    """One line for the resume prompt of a cycle a crash cut mid-way: when, what is uncommitted, and that the
    background jobs died."""
    when = time.strftime('%H:%M', time.localtime(float(at)))
    cwd = st.get('repo') or (st.get('launch') or {}).get('cwd')
    out = git_out(['status', '--short'], cwd) if cwd else None
    if out is None:
        files = 'nightlane could not read `git status` of the worktree — check it yourself'
    elif not out:
        files = 'the worktree has no uncommitted changes'
    else:
        rows = [r.strip() for r in out.splitlines() if r.strip()]
        more = len(rows) - CRASH_STATUS_LINES
        files = ('`git status --short` of the worktree: ' + '; '.join(rows[:CRASH_STATUS_LINES])
                 + (f' (+{more} more)' if more > 0 else ''))
    return (f"CRASH: the terminal crashed at about {when} and cut cycle {st.get('cycle')} mid-way — your last reply "
            f"may be lost. {files}. The background jobs (tests, Verify-all) were killed — run them again; don't tick "
            f"a unit you did not see pass.")


def summary_prompt(st):
    # After the final cycle, /clear then tell the owner what the WHOLE run did (not just the last unit).
    # The hand-off (commits, merge, what is next) is nightlane's block in the manager's handoff file, so the
    # owner gets no merge/cleanup to-dos here — only the questions that truly need them.
    from nightlane import handoff
    dest = handoff.target(st)  # the file of the manager of this lane's own repo, not the last registered one
    told = (f"Nightlane wrote the hand-off (commits, merge, what is next) for the manager to {dest}: say so in one line"
            if dest else
            f"No manager is registered for this lane's repo, so nightlane wrote no hand-off block: the commits, merge "
            f"and what is next stay in the progress file — say so in one line")
    return (f"{SUMMARY_PREFIX} — nightlane finished ({st['finished_reason']}, {st['cycle']} cycles). Goal: {st['goal']} — "
            f"progress: {st['progress']}. Read both files and tell the owner in a few plain lines what the WHOLE run "
            f"did (with commits). {told} and give the owner no merge or cleanup to-dos. Then list only the "
            f"questions that truly need the owner's decision (or say there are none). "
            f"Do NOT start new work, spawn agents, or print an NIGHTLANE marker.")


RULES = ("NIGHTLANE RULES (hooks enforce the numbers): ONE unit of work per cycle — one deliverable, then stop. "
         "At most {max_agents} subagents this cycle (the {max_agents_plus}th is blocked). No Workflow fan-outs. "
         "Before ending: append a dated entry to the progress file (what was done, commits, what is next), because "
         "the next cycle starts from a cleared context and only sees the goal + progress files. "
         "A job you started still running (build, chain, walk)? Wait for it INSIDE this cycle with one blocking shell "
         "loop (until done || process gone; sleep 30) — never end the cycle just to check it again, and kill any "
         "Monitor/watcher you started before ending. "
         "Never wait on a deploy, CI run or other slow outside job inside a cycle (no polling loop, no `sleep`, "
         "no background wait): write `pending: <what> <id>` in the progress file, end the cycle with "
         "`NIGHTLANE: CONTINUE`, and check it ONCE next cycle. "
         "End the reply with exactly one line `NIGHTLANE: CONTINUE` or `NIGHTLANE: DONE` (DONE also when blocked on an "
         "owner decision — write the question into the progress file). "
         "Ask the owner with `nightlane ask \"<question>\" --option \"<a>\" --option \"<b>\" --recommend 1` (2–4 short "
         "options, recommend one; it prints an id: put it at the start of your **Ask:** line), then carry on with your "
         "other units — don't stop the lane for it. Questions about files you may not touch, or another "
         "lane's work, are for the manager: write **Ask(manager):** (not **Ask:**). "
         "Never message another session (SendMessage to the manager or a lane tab): it waits there behind an accept "
         "dialog and is lost when declined. Write it in the progress file; the supervisor hands it to the manager. "
         "Deadline {deadline}, cycle {cycle}/{max_cycles}.")


def rules(st, s=None):
    text = RULES.format(max_agents=st['max_agents'], max_agents_plus=st['max_agents'] + 1,
                        deadline=st['deadline'][11:16], cycle=st['cycle'], max_cycles=st['max_cycles'])
    return text + baseline_rules(st, s) + asked_rules(st)


def asked_rules(st, limit=5):
    """The questions this lane already asked in an earlier cycle and that are still open ('' when none):
    'Already asked and still open: "…" (cycle 1, asked 3 times). Do not ask it again …'."""
    try:
        from nightlane import goalfile
        from nightlane.i18n import t
        p = goalfile.parse_progress(st.get('progress')) if st.get('progress') else None
        info = (p or {}).get('ask_info') or []
        if not info:
            return ''
        one = []
        for i in info[:limit]:
            q = goalfile.STILL_OPEN_RE.sub('', i['question']) or i['question']
            q = q if len(q) <= 100 else q[:99].rstrip() + '…'
            one.append(t('ask.again_one' if i['times'] > 1 else 'ask.again_first', q=q, cycle=i['first_cycle'] or '?',
                         n=i['times']))
        more = f' (+{len(info) - limit})' if len(info) > limit else ''
        return ' ' + t('ask.again', qs='; '.join(one) + more)
    except Exception:
        return ''


def baseline_rules(st, s=None):
    """How long Verify-all takes and which tests already failed before the lane started ('' when unknown)."""
    if not st.get('baseline'):
        return ''
    try:
        from nightlane import baseline
        b, _ = baseline.read(st, s or surface(), STATE_DIR)
        t = baseline.prompt_text(b)
    except Exception:
        return ''
    return f' {t}' if t else ''


def notify(text, st=None, head=None, asks=False):
    """Every configured channel. With lane `st` on cmux the message also lands on that lane's own tab, as
    `head` (default: the first line of `text`) plus, with asks=True, its open owner questions whole."""
    if 'nightlane go' not in text:  # every message says where to talk to nightlane
        text = f"{text}\n{t('go.hint')}"
    if notifier:  # every configured channel; returns at once, never raises
        try:
            lane = None
            if st:
                from nightlane.backends import cmux_notify
                lane = cmux_notify.lane_message(st, cmux_notify.body(head or text.split('\n')[0], st.get('goal'), asks))
            notifier.send(text, lane=lane)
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
    """Sum `message.usage` of assistant lines written at/after `since` (epoch). One API response is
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
    if st.get('backend') == 'headless':  # no tab to type into — the runner loop starts the next cycle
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
    # The script types through `core.py type <backend> <surface> clear|paste <text>` (the backend layer)
    # paste can time out yet land (Mac asleep 25 Nov 02:15 → tab B dead 12 h, nobody told) → never re-/clear; re-paste
    # only while the prompt hook has NOT acked this cycle, then mark stalled + Telegram, then keep re-pasting a few
    # times with a longer wait before giving up (self-heal)
    me = [sys.executable, os.path.abspath(__file__)]
    # `type` exits 3 when the backend program itself does not answer (cmux down) → typ() waits and tries again
    # while this spawn is current, so a dead backend never spends the paste attempts / stall retries (and `type`
    # has already named it in the lane log, status and the needs-you item)
    # `type` exits 4 when the tab is gone (closed after the lane finished) → the script ends quietly
    # `type` exits 5 when only a shell is left in the tab → the script ends; the supervisor says "agent gone"
    script = ('PY="$4"; HK="$5"; TOK="$7"; B="$1"; S="$2"; DW="${12}"; '
              'cur() { "$PY" "$HK" current "$TOK"; }; ack() { "$PY" "$HK" acked "$TOK"; }; '
              'typ() { while :; do NIGHTLANE_SPAWN="$TOK" "$PY" "$HK" type "$B" "$S" "$@"; r=$?; [ "$r" -eq 4 ] && exit 0; [ "$r" -eq 5 ] && exit 0; [ "$r" -eq 3 ] || return "$r"; '
              'sleep "$DW"; cur || exit 0; done; }; '
              'sleep "$8"; cur || exit 0; '
              'typ clear || { echo "[cycle] /clear refused (draft/dialog?)"; '
              '"$4" "$5" clear-refused "$7"; }; sleep "$9"; '
              'for i in 1 2 3; do cur || exit 0; typ paste "$3" || echo "[cycle] paste attempt $i refused"; '
              'sleep "$6"; ack && exit 0; done; "$4" "$5" stalled "$7"; '
              'i=0; while [ "$i" -lt "${11}" ]; do i=$((i+1)); sleep "${10}"; ack && exit 0; cur || exit 0; '
              'typ paste "$3" || echo "[cycle] stall retry $i refused"; sleep "$6"; ack && exit 0; done; '
              '"$4" "$5" gaveup "$7"')
    if os.environ.get('NIGHTLANE_DRY_SPAWN'):
        log(f'DRY spawn: {prompt}', s)
        return
    e = os.environ.get
    with open(logf, 'a') as logfh:  # the child keeps its own copy; ours is closed once it has started
        subprocess.Popen(['sh', '-c', script, '_', bk_name, s, prompt, me[0], me[1], e('NIGHTLANE_ACK_WAIT', '45'),
                          st['spawn'], e('NIGHTLANE_CLEAR_DELAY', '4'), e('NIGHTLANE_PASTE_DELAY', '6'),
                          e('NIGHTLANE_STALL_WAIT', '300'), e('NIGHTLANE_STALL_RETRIES', '3'), e('NIGHTLANE_DOWN_WAIT', '60')],
                         stdout=logfh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)


def awake_argv(secs, platform=None, which=None):
    """The command that keeps the machine from idle-sleeping for `secs`: `caffeinate` on macOS,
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
    """stalled → running: the session turned out to be alive (a lane once idled 6 h after a false stall)."""
    st['status'] = 'running'
    keep_awake(st)
    log(f"RECOVERED: {how} — back to running at cycle {st['cycle']}", s)
    event('recover', st, s, how)
    notify(t('core.recovered', goal=os.path.basename(st['goal']), cycle=st['cycle'], how=how))


def finish_head(st, s):
    """'<goal>: ready to merge' / 'needs you: …' / 'partial: N of M units'; None if it can't be made."""
    try:
        from nightlane import report
        return report.end_line(s, st, state_dir=STATE_DIR)
    except Exception:
        return None


def finish_pr(st, s):
    """One line about the draft PR of a `--pr` lane ('draft PR: <url>' / why not); None otherwise."""
    if not st.get('pr'):
        return None
    try:
        from nightlane import draftpr
        line = draftpr.open_pr(st, s, STATE_DIR, event=lambda detail: event('pr', st, s, detail))
    except Exception as e:
        line = f'draft PR: not opened ({e})'
    if st.get('pr_url'):
        save(st, s)
    return line


def finish(st, s, reason, summarize=False):
    release_awake(st)
    st['status'] = 'finished'
    st['finished_reason'] = reason
    st['finished_at'] = now().isoformat(timespec='seconds')
    st['spawn'] = None  # an in-flight /clear + resume script (maybe waiting on a dead cmux) must never type again
    save_units(st)  # the count survives the goal file's worktree
    save(st, s)
    log(f'FINISHED: {reason}', s)
    event('finish', st, s, reason)
    head = finish_head(st, s)  # the notice starts with the lane's verdict line
    pr = finish_pr(st, s)  # `--pr` lanes: nightlane pushes and opens the draft PR, then says so
    notify((head + '\n' if head else '') + (pr + '\n' if pr else '') + t('core.finished', reason=reason, goal=os.path.basename(st['goal']),
                                             cycle=st['cycle'], progress=st['progress']), st, head=head, asks=True)
    from nightlane import handoff  # the hand-off for the manager, written by nightlane (not the model)
    line = handoff.log_line(s, st)  # R2 (fix-followups): the file the block really went to (or why there is none)
    if line:
        log(line, s)
    from nightlane import lessons  # the lane's Learned: lines → the repo's .nightlane/LESSONS.md
    lp, n = lessons.promote(st.get('progress'), st.get('repo'))
    if n:
        log(f'{n} lesson(s) merged into {lp}', s)
    if summarize:
        log('final /clear + summary scheduled', s)
        spawn_next_cycle(st, s, summary_prompt(st))


def _caller_tab():
    """The tab this command runs in, ignoring NIGHTLANE_LANE (which names the lane to act on, not the caller)."""
    if backends:
        try:
            return backends.target_id(backends.resolve()) or os.environ.get('CMUX_SURFACE_ID') or ''
        except Exception:
            pass
    return os.environ.get('CMUX_SURFACE_ID') or ''


def _left(st, s):
    """Mark a stopped tab lane whose agent the stop left running: `start`/`run` refuse its goal and worktree while the
    tab still holds an agent (agent_left_alive)."""
    st['agent_left'] = True
    save(st, s)


def _keep_tab(st, s):
    """SAFETY: why `stop` must not close lane tab `s`, or ''. The finished-tab closer's checks (supervisor.close_blocker
    and close_finished), minus the hand-off/question ones that only matter after a finish: the config switch, a tab
    nightlane opened (`launcher == 'run'`; `start` typed in the owner's own tab is theirs), nobody typed in it, and no
    unsent text in its prompt (a prompt that cannot be read counts as a draft). Not "idle": the agent a stop ends is
    usually mid-turn, and ending it is the point."""
    if config and not config.close_finished_tabs():
        return 'close_finished_tabs is off'
    if st.get('launcher') != 'run':
        return 'not a tab nightlane opened'
    if st.get('human_at'):
        return 'someone typed in it'
    try:
        draft = backends.unsent(backends.for_lane(st), s)  # the prompt suggestion is no draft
    except Exception:  # noqa: BLE001 — an unreadable tab is kept, not closed
        draft = None
    if draft is not False:
        return 'text sits unsent in its prompt' if draft else 'its prompt cannot be read'
    return ''


def end_agent(st, s, was):
    """s33 (9 Dec): `stop` ended the record but the agent kept working; a restart then put two agents in one worktree.
    End lane `s`'s agent through its backend, right after finish(): a headless lane's agent process group (its runner
    would notice only at its next poll, and nobody does if the runner is dead), a tab lane's tab the way finished tabs
    are closed (and only when the closer's checks allow it: _keep_tab). Left alone: a tab the owner typed in (paused
    with `owner_took`: it is theirs now), a tab _keep_tab keeps (not opened by nightlane, the switch off, a draft),
    the tab the stop was typed in (closing it would close the caller's own screen; the finished-tab closer takes it later), and a lane that
    was not live (`was` not in LIVE: blocked/quarantined, nothing works there). Returns the line to print and log, or ''."""
    import signal
    if was not in LIVE:
        return ''
    if st.get('owner_took'):
        _left(st, s)
        return f'agent left running: the owner typed in the tab {s}, so it is theirs now (close it by hand when done)'
    if st.get('backend') == 'headless':
        pid = st.get('agent_pid')
        sid = (st.get('bg_open') or {}).get('id') if isinstance(st.get('bg_open'), dict) else None
        if st.get('via') == 'claude-bg' and sid and not pid:
            # a claude-bg lane's cycle is a background session, not a process of ours: stop it the way its runner
            # does (the runner sees the stop only at its next poll, and never if it is dead)
            from nightlane.backends import claude_bg
            try:
                ok = claude_bg.stop(sid)
            except Exception as e:
                return f'could not end the background session {sid}: {e}'
            return (f'ended the background session {sid}' if ok else
                    f'could not end the background session {sid}: end it with `{claude_bg.exe()} stop {sid}`')
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 1 or pid == os.getpid():
            return ''
        try:
            if os.getsid(0) == pid:  # the agent itself typed `nightlane stop`: its turn ends, the runner sees the stop
                return ''
            os.killpg(pid, signal.SIGTERM)  # the whole group: a tool's child process holds the agent's output open
        except ProcessLookupError:
            return ''  # already gone
        except OSError as e:
            return f'could not end the agent (pid {pid}): {e}'
        return f'ended the agent (pid {pid}, its process group)'
    if not backends or _caller_tab() == s:
        # R2: no summary runs after a stop, so without this mark the finished-tab closer (supervisor.closable) never
        # took the tab and agent_left_alive refused its goal for good. With it the closer takes the tab with its own
        # checks (idle, prompt seen empty, nightlane opened it, nobody typed in it since); until then a start is refused
        st['stopped_in_tab_at'] = time.time()
        _left(st, s)
        return ''
    why = _keep_tab(st, s)
    if why:  # the same checks the finished-tab closer makes: never close a tab that is not nightlane's to close
        _left(st, s)
        return f'agent left running in the lane tab {s}: {why} (end it there, or close the tab by hand)'
    try:
        ok = backends.for_lane(st).close_tab(s, st.get('workspace'))
    except Exception as e:
        ok, e_ = False, e
    else:
        e_ = None
    if ok:
        return f'closed the lane tab {s} (its agent ended with it)'
    _left(st, s)
    return f'could not close the lane tab {s}{f" ({e_})" if e_ else ""}: its agent may still run — close the tab by hand'


# ---------------------------------------------------------------- a tab's agent, found without the terminal app
# 21 Dec: the terminal app's socket refused for an hour while every tab kept running; the move to headless could not
# close the tab (that goes through the app) and the tab's agent worked on beside the headless one. Everything started
# in a tab inherits the tab id in its environment, so the agent is found from the process table instead.
TAB_ENV = {'cmux': ('CMUX_SURFACE_ID', 'CMUX_PANEL_ID'), 'tmux': ('TMUX_PANE',), 'herdr': ('HERDR_PANE_ID',)}
# tmux and herdr pane ids (`%3`, `w1:p1`) are unique only within one server: the server's socket, as the tab's
# environment holds it ($TMUX = "<socket>,<pid>,<session>"), must match the lane's recorded socket too
TAB_SOCKET_ENV = {'tmux': 'TMUX', 'herdr': 'HERDR_SOCKET_PATH'}
TAB_END_GRACE = 15.0  # seconds: a cmux tab closed by hand ended its idle claude about 10 s later
_RUNTIMES = ('node', 'bun', 'deno', 'python', 'python3')  # an agent started as `node …/claude …`


def killpg(pgid, sig):
    """The group kill the tab-agent ender uses (a seam: tests replace it, so no test signals a real process)."""
    os.killpg(pgid, sig)


def kill(pid, sig):
    """The one-process kill the tab-agent ender uses for an agent that does not lead its group (a seam, as killpg)."""
    os.kill(pid, sig)


_ETIME = re.compile(r'^(?:(\d+)-)?(?:(\d+):)?(\d+):(\d\d)$')  # ps etime: [[dd-]hh:]mm:ss


def _etime_secs(tok):
    """`ps -o etime` ([[dd-]hh:]mm:ss) → seconds, or None when `tok` is not one."""
    m = _ETIME.match(tok)
    if not m:
        return None
    d, h, mi, se = (int(x or 0) for x in m.groups())
    return ((d * 24 + h) * 60 + mi) * 60 + se


def _parse_ps_env(text, names):
    """Rows of `ps -E -ww -o pid=,pgid=,ppid=,etime=,command=` (macOS: the environment follows the arguments,
    space-joined) → [{pid, pgid, ppid, cmd, env, age}]; `env` keeps only the variables in `names` (a value never holds
    a space for them); `age` is seconds since the process started, left out when the row has no etime column."""
    rows = []
    for line in text.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 4 or not all(p.isdigit() for p in parts[:3]):
            continue
        cmd = parts[3]
        age = None
        first, _, rest = cmd.partition(' ')
        secs = _etime_secs(first)
        if secs is not None and rest.strip():
            age, cmd = secs, rest.lstrip()
        env = {}
        for tok in cmd.split():
            k, eq, v = tok.partition('=')
            if eq and k in names:
                env[k] = v
        row = {'pid': int(parts[0]), 'pgid': int(parts[1]), 'ppid': int(parts[2]), 'cmd': cmd, 'env': env}
        if age is not None:
            row['age'] = age
        rows.append(row)
    return rows


def _proc_linux(root='/proc', names=()):
    """The same rows from /proc (Linux): stat for the group, parent and start time, cmdline, environ (own processes
    only). `age` (seconds since the process started) is left out when the start time or the uptime cannot be read."""
    rows = []
    try:
        with open(os.path.join(root, 'uptime')) as f:
            uptime = float(f.read().split()[0])
        hz = os.sysconf('SC_CLK_TCK')
    except (OSError, ValueError, IndexError, AttributeError):
        uptime = hz = None
    for d in os.listdir(root):
        if not d.isdigit():
            continue
        try:
            with open(os.path.join(root, d, 'stat'), 'rb') as f:
                stat = f.read().decode(errors='replace')
            with open(os.path.join(root, d, 'cmdline'), 'rb') as f:
                cmd = ' '.join(a.decode(errors='replace') for a in f.read().split(b'\0') if a)
            with open(os.path.join(root, d, 'environ'), 'rb') as f:
                raw = f.read().split(b'\0')
        except OSError:
            continue  # gone meanwhile, or another user's
        fields = stat[stat.rfind(')') + 2:].split()  # after "(comm)": state ppid pgrp …
        try:
            ppid, pgid = int(fields[1]), int(fields[2])
        except (IndexError, ValueError):
            continue
        env = {}
        for kv in raw:
            k, eq, v = kv.decode(errors='replace').partition('=')
            if eq and k in names:
                env[k] = v
        row = {'pid': int(d), 'pgid': pgid, 'ppid': ppid, 'cmd': cmd, 'env': env}
        try:  # field 22 (starttime, clock ticks after boot) is index 19 after "(comm)"
            if uptime is not None and hz:
                row['age'] = max(0, int(uptime - int(fields[19]) / hz))
        except (IndexError, ValueError):
            pass
        rows.append(row)
    return rows


def proc_table():
    """[{pid, pgid, ppid, cmd, env, age}] of the user's processes, `env` holding only the tab-id variables (and
    NIGHTLANE_HEADLESS, NIGHTLANE_LANE: the lane a headless runner or agent, and every child it started, belongs to),
    `age` seconds since the process started. A seam: tests replace it. [] when it cannot be read."""
    names = {v for vs in TAB_ENV.values() for v in vs} | set(TAB_SOCKET_ENV.values()) | \
        {'NIGHTLANE_HEADLESS', 'NIGHTLANE_LANE'}
    if os.path.isdir('/proc/self'):
        try:
            return _proc_linux(names=names)
        except OSError:
            return []
    try:
        r = subprocess.run(['ps', '-E', '-x', '-ww', '-o', 'pid=,pgid=,ppid=,etime=,command='], capture_output=True,
                           text=True, timeout=10, env=dict(os.environ, LC_ALL='C'))
    except (OSError, subprocess.SubprocessError):
        return []
    return _parse_ps_env(r.stdout, names) if r.returncode == 0 else []


def plain_cmds(pids):
    """{pid: command line without the environment} for `pids` (macOS `ps -E` puts the whole environment, secrets
    included, after the arguments; a command that is shown or logged must come from here). One `ps -p` call on macOS,
    /proc/<pid>/cmdline on Linux. A pid it cannot read is left out. A seam: tests replace it."""
    pids = [p for p in pids if isinstance(p, int)]
    if not pids:
        return {}
    out = {}
    if os.path.isdir('/proc/self'):
        for p in pids:
            try:
                with open(f'/proc/{p}/cmdline', 'rb') as f:
                    out[p] = ' '.join(a.decode(errors='replace') for a in f.read().split(b'\0') if a)
            except OSError:
                continue
        return out
    try:
        r = subprocess.run(['ps', '-ww', '-o', 'pid=,command=', '-p', ','.join(map(str, pids))], capture_output=True,
                           text=True, timeout=10, env=dict(os.environ, LC_ALL='C'))
    except (OSError, subprocess.SubprocessError):
        return {}
    for line in r.stdout.splitlines():  # ps exits 1 when one pid is gone; the rest is still good
        n, _, cmd = line.strip().partition(' ')
        if n.isdigit() and int(n) in pids:
            out[int(n)] = cmd.strip()
    return out


def _same_server(env, var, want):
    """False only when the process names its tmux/herdr server (`var`) and it is not the lane's recorded socket
    `want`: a pane id of another server is another tab. No recorded socket, or none in the environment: True."""
    have = (env.get(var) or '').split(',')[0] if var == 'TMUX' else env.get(var)
    if not var or not want or not have:
        return True
    return have == want or os.path.realpath(have) == os.path.realpath(want)


def _agent_names(st):
    """Binary names of lane `st`'s agent: its launch record's `agent`, its `agent`, else claude."""
    launch = st.get('launch') if isinstance(st.get('launch'), dict) else {}
    names = {n for n in (launch.get('agent'), st.get('agent')) if isinstance(n, str) and n}
    return names or {'claude'}


def _is_agent(cmd, names):
    """True when the command line starts the agent: `claude …`, `/path/claude …`, or `node /path/claude …`."""
    toks = cmd.split()
    if not toks:
        return False
    first = os.path.basename(toks[0]).lstrip('-')
    if first in names:
        return True
    return first in _RUNTIMES and len(toks) > 1 and os.path.basename(toks[1]) in names


def tab_agents(st, s, procs=None):
    """What to signal to end lane `s`'s tab agent: its processes are those whose environment carries the tab id `s`
    under the lane's backend variable (cmux/tmux/herdr; any of them for another backend; for tmux/herdr on the lane's
    recorded server socket, as pane ids repeat across servers) and whose command is the
    lane's agent. Never this process or its own group (a supervisor or `claude -p` started from that tab), never a
    headless agent (its runner strips the tab id; NIGHTLANE_HEADLESS too), never group 0/1.
    → sorted [('group', pgid)] when the agent leads its own process group (job control: a tool's child sits in it and
    goes with it), else [('pid', pid)] for each agent process: a group led by the tab's shell or login (a tab that
    started the agent without job control) is never signalled, only the agent in it."""
    if not s:
        return []
    name = str(st.get('backend') or '')
    keys = next((v for k, v in TAB_ENV.items() if name.startswith(k)), None) or \
        tuple(v for vs in TAB_ENV.values() for v in vs)
    sock_var = next((v for k, v in TAB_SOCKET_ENV.items() if name.startswith(k)), None)
    sock = st.get('backend_socket') or None
    names = _agent_names(st)
    me, mine = os.getpid(), os.getpgrp()
    rows = proc_table() if procs is None else procs
    found = [p for p in rows if isinstance(p.get('pid'), int) and isinstance(p.get('pgid'), int)
             and p['pgid'] > 1 and p['pid'] > 1 and p['pgid'] != mine and p['pid'] != me
             and not (p.get('env') or {}).get('NIGHTLANE_HEADLESS')
             and any((p.get('env') or {}).get(k) == s for k in keys)
             and _same_server(p.get('env') or {}, sock_var, sock) and _is_agent(p.get('cmd') or '', names)]
    leaders = {p['pgid'] for p in found if p['pid'] == p['pgid']}
    out = {('group', g) for g in leaders} | {('pid', p['pid']) for p in found if p['pgid'] not in leaders}
    return sorted(out)


def end_tab_agent(st, s, sig=None):
    """End lane `s`'s tab agent without the terminal app: `sig` (SIGTERM) to each target tab_agents names (the agent's
    process group, or the agent process when it does not lead one), then up to TAB_END_GRACE seconds for them to go.
    → (word, targets): 'gone' (no agent carries the tab id; nothing signalled), 'ended', or 'alive' (still running
    after the grace, or the signal was refused)."""
    import signal
    targets = tab_agents(st, s)
    if not targets:
        return 'gone', []
    for kind, n in targets:
        try:
            (killpg if kind == 'group' else kill)(n, signal.SIGTERM if sig is None else sig)
        except ProcessLookupError:
            pass
        except OSError:
            return 'alive', targets
    until = time.monotonic() + TAB_END_GRACE
    while True:
        left = [t for t in tab_agents(st, s) if t in targets]
        if not left:
            return 'ended', targets
        if time.monotonic() >= until:
            return 'alive', left
        time.sleep(min(0.5, max(TAB_END_GRACE / 10, 0.01)))


# ---------------------------------------------------------------- cycle facts + no-progress breaker
CYCLES_CAP = 60
NO_PROGRESS_LIMIT = 3
TICK_RE = re.compile(r'^\s*[-*]\s*\[[xX]\]', re.M)
NEXT_RE = re.compile(r'\*\*Next:\*\*[ \t]*(.*(?:\n(?![ \t]*(?:[-*+] |\d+[.)] |\*\*|#|[A-Z][\w-]*(?:\([\w ]*\))?:(?:[ \t]|$)))[ \t]*\S.*)*)')  # wrapped lines too (same as goalfile.WRAPPED)
DEFER_KEYS = ('deferred_end', 'deferred_cycle_started', 'deferred_since', 'deferred_stops')
RUNNING_TASK_STATES = ('running', 'pending', 'in_progress', 'started', 'active')
# A cycle end waits for its background tasks at most this long (s). 9 Dec: a forgotten background shell held a lane's
# /clear from 16:56 on: every later end was deferred again and the lane sat at the prompt until the supervisor's
# 50-min silence rescue. Past the cap the end goes ahead; /clear stops the leftover task.
try:
    DEFER_CAP = float(_cfg('NIGHTLANE_DEFER_CAP') or 1200)
except ValueError:
    DEFER_CAP = 1200.0
# ...and at most this many deferred Stops. 10 Dec (issue #1): a hung `grep` waiting on stdin deferred cycle 11's end on
# every Stop for 3 hours; each RESUME woke the same cycle again and its context grew without limit. The Stop after the
# last deferral ends the cycle even inside DEFER_CAP.
try:
    DEFER_STOPS = max(0, int(_cfg('NIGHTLANE_DEFER_STOPS') or 2))
except ValueError:
    DEFER_STOPS = 2
# A live task whose output file has not changed for this long (s) counts as hung; a cycle end whose live tasks are all
# hung goes ahead at once (issue #1: the hung grep's output file stopped changing at 10:38, hours before anyone looked).
try:
    DEFER_STALL = float(_cfg('NIGHTLANE_DEFER_STALL') or 600)
except ValueError:
    DEFER_STALL = 600.0
OUTPUT_FILE_KEYS = ('output_file', 'outputFile', 'output_path')


def read_text(path):
    try:
        with open(path, errors='ignore') as f:
            return f.read()
    except (OSError, TypeError):
        return None


def units_done(goal):
    """Number of ticked checklist items in the goal file; None when it can't be read."""
    return units_count(goal)[0]


def lane_repo(st=None, goal=None):
    """The git repo a lane's proof is checked in — never the folder the command runs from. The lane's
    worktree while it exists, else the repo it was started from (`repo`, `launch.cwd`), else the repo it landed
    into (`landed.repo`), else the goal file's own repo. None when none of them is a git repo any more."""
    cands = []
    if isinstance(st, dict):
        launch = st.get('launch') if isinstance(st.get('launch'), dict) else {}
        landed = st.get('landed') if isinstance(st.get('landed'), dict) else {}
        cands = [st.get('worktree'), st.get('repo'), launch.get('cwd'), landed.get('repo')]
    if goal:
        cands.append(os.path.dirname(os.path.abspath(str(goal))))
    for c in cands:
        if isinstance(c, str) and c and os.path.isdir(c):
            top = repo_root(c)
            if top:
                return top
    return None


def lane_for_goal(goal):
    """The state record of the lane that runs (or ran) this goal file — its goal path, or the goal's copy in
    the lane's worktree — newest first; None when no lane record names it. Any status: a landed lane counts.
    A copy counts only at the same path inside one of the lane's own repos: a docs/GOAL.md in an unrelated repo is
    not the lane's just because the lane's goal was also docs/GOAL.md."""
    import glob
    real = os.path.realpath(str(goal))
    own = []  # the goal file's own repo root, looked up once and only when a path suffix matches

    def in_lane_repo(st, rel):
        if not own:
            d = os.path.dirname(real)
            own.append(repo_root(d) if os.path.isdir(d) else None)
        if not own[0] or os.path.realpath(os.path.join(own[0], rel)) != real:
            return False
        launch = st.get('launch') if isinstance(st.get('launch'), dict) else {}
        landed = st.get('landed') if isinstance(st.get('landed'), dict) else {}
        roots = set()
        for c in (st.get('repo'), launch.get('cwd'), landed.get('repo')):
            if isinstance(c, str) and c and os.path.isdir(c):
                top = repo_root(c)
                if top:
                    roots.add(os.path.realpath(top))
        return os.path.realpath(own[0]) in roots

    hits = []
    for f in glob.glob(os.path.join(STATE_DIR, '*.json')):
        try:
            with open(f) as fh:
                st = json.load(fh)
            mt = os.path.getmtime(f)
        except (OSError, ValueError):
            continue
        if not isinstance(st, dict) or not st.get('goal'):
            continue
        mine = os.path.realpath(str(st['goal'])) == real
        wt = st.get('worktree')
        if not mine and isinstance(wt, str) and wt:
            rel = os.path.relpath(os.path.realpath(str(st['goal'])), os.path.realpath(wt))
            mine = not rel.startswith('..') and real.endswith(os.sep + rel) and in_lane_repo(st, rel)
        if mine:
            hits.append((mt, f, st))
    return max(hits, key=lambda h: (h[0], h[1]))[2] if hits else None


def saved_units(st):
    """The (proven, claimed, total) kept on the lane's record at finish, or None."""
    saved = st.get('units') if isinstance(st, dict) else None
    if isinstance(saved, list) and len(saved) == 3 and all(isinstance(x, int) for x in saved):
        return tuple(saved)
    return None


def units_mark(goal, st, root):
    """What a unit count stands on: the lane's repo, its HEAD, the goal file's text and the landing sha. The same
    mark later means an audit would give the same answer, so the count saved at finish can be shown without one.
    None when it can't be known (no HEAD, goal unreadable)."""
    head = head_sha(root) if root else None
    try:
        with open(str(goal), 'rb') as fh:
            text = hashlib.sha1(fh.read()).hexdigest()
    except (OSError, TypeError):
        return None
    if not head:
        return None
    landed = st.get('landed') if isinstance(st, dict) and isinstance(st.get('landed'), dict) else {}
    return {'repo': root, 'head': head, 'goal': text, 'landed': landed.get('sha')}


def units_proof(goal, st=None):
    """(proven, claimed, total) for the goal file, by the same rule as `nightlane verify`: a tick is
    proven when git has its `done: <sha>`. git is asked in the lane's own repo (lane_repo), never the cwd;
    when no repo is left (a landed lane whose worktree is gone) the count saved at finish stands. A goal outside
    git proves nothing. None when the goal can't be read."""
    done, total = units_count(goal)
    if total is None:
        return None
    root = lane_repo(st, goal)
    if not root:
        return saved_units(st) or landed_units(goal, st) or (0, done, total)
    if saved_units(st) and isinstance(st.get('units_mark'), dict) and st['units_mark'] == units_mark(goal, st, root):
        return saved_units(st)  # nothing it stands on has moved since finish: the audit would say the same
    try:
        from nightlane import verify
        s = verify.audit(goal, root, st=st).get('summary')  # the lane's own answer
    except Exception:  # a lone copy without verify.py, or git trouble: nothing is proven
        s = None
    if not s:
        return 0, done, total
    return s['verified'], s['claimed'], s['units']


def landed_units(goal, st):
    """(proven, claimed, total) of a landed lane with no repo left and no count saved at finish: the ticks
    proven at landing (verify.landed_proven, as the report counts them). None for a lane that has not landed."""
    try:
        from nightlane import verify
        if not verify.landed_sha(st):
            return None
        g = goalfile.parse_goal(goal)
        names = [u['id'] or u['title'][:40] for u in g['units'] if u['done']]
        n = len(verify.landed_proven(st, names))
    except Exception:
        return None
    return n, g['done'] - n, g['total']


def save_units(st):
    """Keep the unit count on the lane's record at finish, so `status --all` can still show it after the
    goal file has gone with its worktree (landed lanes), and with it the mark it stands on (units_mark), so a
    lane whose branch and goal have not moved since needs no audit to show it. The mark is kept only for a count
    worth keeping as it is: read with no git call that timed out or could not start, and with no tick left only
    claimed. Such a failed call reads as "no" in verify, and units_proof's fallback when the audit raised
    (0, ticked, total) shows every tick as claimed, so a bad moment at finish would otherwise show a wrong count for
    good."""
    goal = st.get('goal')
    failures = GIT_FAILURES[0]
    try:
        mark = units_mark(goal, st, lane_repo(st, goal))
        p = units_proof(goal, st)
    except Exception:
        mark = p = None
    if p is not None:
        st['units'] = list(p)
        if mark and not p[1] and GIT_FAILURES[0] == failures:
            st['units_mark'] = mark
        else:
            st.pop('units_mark', None)  # audited again by the next status, as before the count was pinned


def units_label(goal, st=None):
    """`2/3 proven · 1 claimed` (no claimed part when there is none); `units ?` when the goal can't be read.
    With the lane's record: the count saved at finish when the goal is gone, else `goal file gone`."""
    p = units_proof(goal, st)
    if p is None and st is not None:
        p = saved_units(st)
        if p is None and goal and not os.path.exists(str(goal)):
            try:  # the copy `nightlane land` archived, as the report reads it
                from nightlane import report
                copy = report.landed_copy(dict(st, goal=goal), state_dir=STATE_DIR)
            except Exception:  # a lone copy without report.py
                copy = None
            p = units_proof(copy, st) if copy else None
            if p is None:
                return 'goal file gone'
    if p is None:
        return 'units ?'
    proven, claimed, total = p
    return f'{proven}/{total} proven' + (f' · {claimed} claimed' if claimed else '')


def lane_age_min(state_file):
    log_ = state_file[:-5] + '.log'
    return int((time.time() - os.path.getmtime(log_)) / 60) if os.path.exists(log_) else -1


def progress_next(progress):
    """The text of the LAST `**Next:**` line in the progress file ('' when there is none)."""
    text = read_text(progress)
    if text is None:
        return None
    if goalfile:
        return goalfile.parse_progress_text(text)['next']
    found = NEXT_RE.findall(text)
    return ' '.join(found[-1].split())[:300] if found else ''


def short_next(text, limit=160):
    """The `next:` text for status: whole when short, else cut at a word with `…`, never inside an open paren."""
    text = ' '.join(str(text).split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if ' ' in cut:
        cut = cut[:cut.rindex(' ')]
    depth, opened = 0, None
    for i, ch in enumerate(cut):
        if ch == '(':
            depth, opened = depth + 1, (i if depth == 0 else opened)
        elif ch == ')' and depth:
            depth -= 1
    if depth and opened and opened >= 20:
        cut = cut[:opened]
    return cut.rstrip(' ,;:—-(') + ' …'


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


def stalled_seconds(task, cwd=None):
    """Seconds since a background task's output file last changed, or None when the task names no existing file.
    The first of OUTPUT_FILE_KEYS that names an existing file is used; a relative path is taken from `cwd`."""
    if not isinstance(task, dict):
        return None
    for key in OUTPUT_FILE_KEYS:
        path = task.get(key)
        if not isinstance(path, str) or not path:
            continue
        path = os.path.expanduser(path)
        if not os.path.isabs(path) and cwd:
            path = os.path.join(cwd, path)
        try:
            return max(0.0, time.time() - os.path.getmtime(path))
        except OSError:
            continue
    return None


def kill_tasks(live, log_line):
    """SIGTERM each still-alive `pid` a live background task names (issue #1: a hung task the deferral caps gave up on
    would otherwise outlive the /clear). Only an int > 1 that is neither this process nor its parent is signalled; an
    entry without a pid is left to /clear. Each outcome goes to `log_line`. Returns the pids signalled."""
    import signal
    killed = []
    for task in live:
        if not isinstance(task, dict):
            continue
        pid = task.get('pid')
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 1 or pid in (os.getpid(), os.getppid()):
            continue
        tid = task.get('id') or task.get('description') or '?'
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            continue  # already gone
        except OSError:
            pass  # alive but maybe not ours: the SIGTERM below reports why it fails
        try:
            os.kill(pid, signal.SIGTERM)
            killed.append(pid)
            log_line(f"killed {tid} (pid {pid})")
        except OSError as e:
            log_line(f"could not kill {tid}: {e}")
    return killed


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


def rules_snapshot(st):
    """Remember which units are ticked before the lane's checks look (lane start, or a lane from before);
    the cycle end checks only ticks that are new since."""
    if 'ticked_before' not in st:
        from nightlane import rules as _rules
        st['ticked_before'] = sorted(_rules.ticked(st.get('goal')))


def rules_pending(st, s=None, marker=None):
    """True when the goal has ticks the checks have not seen (cheap: the goal file only), or when a
    DONE cycle of lane `s` still owes the final full Verify-all (`final_sha`)."""
    if st.get('no_rules'):
        return False
    if marker == 'DONE' and s and final_sha(st, s):
        return True
    if 'ticked_before' not in st:
        return False
    from nightlane import rules as _rules
    return bool(_rules.ticked(st.get('goal')) - set(st.get('ticked_before') or ()))


def final_sha(st, s):
    """The commit a DONE tab lane must still run the whole Verify-all at (rules.needs_final: its last
    full run is older than its last commit), or None. Cheap (git rev-parse); never raises."""
    if st.get('no_rules'):
        return None
    from nightlane import rules as _rules
    try:
        return _rules.needs_final(st.get('repo'), os.path.join(STATE_DIR, f'{s}.gate.log'))
    except Exception:
        return None


_GONE = object()


def _merge_cycles(mine, was, theirs):
    """cycles[] written by both a check and a hook meanwhile: the check only changes entries it had in place (the
    `rules` record of the cycle it checked); a Stop appends its cycle's fact (and the cap may trim the oldest). The
    result is the hook's list with the check's changed entries put back where they are; anything else keeps the
    check's list, as before."""
    if not isinstance(mine, list) or not isinstance(was, list) or not isinstance(theirs, list) or len(mine) != len(was):
        return mine
    out = list(theirs)
    for old, new in zip(was, mine):
        if new != old and old in out:
            out[out.index(old)] = new
    return out


def keep_hook_writes(st, claimed, cur):
    """What the hooks wrote to the lane state while a long check ran (minutes to hours of Verify-all) is kept: every
    key whose value on disk (`cur`) differs from `claimed` (the state as the check's own save left it) and that the
    check did not change in `st` itself is taken from disk; the check's own changes win on a clash. Before this a
    nudge's new cycle, a heartbeat or a fresh window written mid-check was saved over. `cycles` changed on both sides
    is merged by entry (_merge_cycles). Returns `st`."""
    for k in set(claimed) | set(cur or {}):
        was, theirs = claimed.get(k, _GONE), (cur or {}).get(k, _GONE)
        if k == 'cycles' and theirs != was and st.get(k, _GONE) != was:
            st[k] = _merge_cycles(st.get(k), was, theirs)
            continue
        if theirs == was or st.get(k, _GONE) != was:
            continue
        if theirs is _GONE:
            st.pop(k, None)
        else:
            st[k] = theirs
    return st


def final_marker(st, s, marker):
    """A tab lane's DONE runs the final full Verify-all first (like a headless lane's): a failure
    unticks the last ticked unit (REJECTED(nightlane)) and the cycle continues. Takes minutes — only from the
    detached `rules-end` (or inline in tests), never in the Stop hook itself. Returns the marker to end with."""
    sha = final_sha(st, s) if marker == 'DONE' else None
    if not sha:
        return marker
    from nightlane import rules as _rules
    set_final_doing(st, sha)
    save(st, s)
    claimed = copy.deepcopy(st)  # what a hook loads while the final run lasts
    sidebar(st, s)  # the pill says `checking` at once; the tab title follows at the next supervisor tick
    log(f"cycle {st['cycle']}: DONE — the whole Verify-all at {sha[:7]} first (the last full run is older)", s)
    try:
        check, actions = _rules.final_gate(st, s, STATE_DIR, head=sha)
    except Exception as e:  # evidence for the owner; a crash in it must not kill the lane
        log(f'rules: the final Verify-all crashed ({type(e).__name__}: {e})', s)
        event('rules', st, s, f'final crashed: {type(e).__name__}: {str(e)[:200]}')
        check, actions = None, []
    finally:
        st.pop('doing', None)
        keep_hook_writes(st, claimed, load(s))  # paused/stopped/nudged while it ran wins
        save(st, s)
    if check:
        event('rules', st, s, f"final {'passed' if check[0] else 'failed'} — {check[2][:300]}")
        log(f'rules: final {check[2]}', s)
    if not check or check[0]:
        return marker
    return rules_marker(st, marker, actions)


def rules_end(sid, rl):
    """The detached `rules-end` (hook_stop hands it the cycle end): the tick checks, the final run on DONE, then the
    rest of the cycle end, keeping what hooks wrote meanwhile. `rl`: its own lock (rules_end_lock), held; a Stop that
    comes while it runs leaves its end pending in `rules_end` (rules_end_detached), and this run takes it over: that
    turn (the owner's nudge) was the next cycle, its ticks are checked too, then one end schedules what follows."""
    st = load(sid)
    pend = (st or {}).pop('rules_end', None)
    if not st or not pend or pend.get('cycle') != st.get('cycle') or st.get('status') not in ('running', 'stalled', 'paused'):
        return 0
    while True:
        set_ticks_doing(st, sid)  # minutes to hours of Verify-all must not look like a stuck lane (10 Dec: 5 h blank)
        save(st, sid)  # claimed: a second rules-end for the same cycle finds nothing pending
        claimed = copy.deepcopy(st)  # what a hook loads while the checks run
        claim_started, claim_agents = st.get('cycle_started'), st.get('agents_this_cycle', 0)  # kept past the final run
        sidebar(st, sid)  # the pill says `checking` at once, while the tab sits at an empty prompt
        try:
            actions = [] if pend.get('final_only') else check_ticks(st, sid)
        finally:
            st.pop('doing', None)
        marker = rules_marker(st, pend.get('marker'), actions)
        if marker == 'DONE':
            keep_hook_writes(st, claimed, load(sid) or st)  # its mid-run saves must not undo a pause or a hook write
            if st.get('status') in ('running', 'stalled', 'paused'):
                save(st, sid)
                marker = final_marker(st, sid, marker)  # the whole Verify-all before a tab lane's DONE
                claimed = copy.deepcopy(st)  # as its last save left it
        with open(os.path.join(STATE_DIR, f'{sid}.stop.lock'), 'a') as lk:  # no Stop between this read and the end
            fcntl.flock(lk, fcntl.LOCK_EX)
            keep_hook_writes(st, claimed, load(sid) or st)  # a heartbeat, a nudge's new cycle, a fresh window meanwhile
            if st.get('status') not in ('running', 'stalled', 'paused'):
                return 0  # stopped meanwhile: its own state stays as the stop wrote it
            queued = st.pop('rules_end', None)
            # a nudge turn's end only when a nudge started a cycle since the claim: a hook that loaded the state before
            # the claim and saved it meanwhile writes this very end back (taken over, it looped the checks)
            if queued and queued.get('cycle') == st.get('cycle') and st.get('cycle_started') != claim_started:
                # the owner's nudge turn ran and ended while the checks ran; its Stop handed that end over
                log(f"cycle {st['cycle']} ended ({marker}) while the checks ran; the owner's nudge ran cycle "
                    f"{st['cycle'] + 1}, which ended ({queued.get('marker')}) meanwhile — checking its ticks now", sid)
                known = claimed.get('cycles') or []
                for c in st.get('cycles') or []:  # the fact its Stop recorded (before this bump) is that cycle's
                    if isinstance(c, dict) and c not in known and c.get('n') == st['cycle']:
                        c['n'] = st['cycle'] + 1
                st['cycle'] += 1
                pend = queued
                continue
            if queued:  # not this lane's next end: say so, or a cycle end vanishes from the log without a trace
                why = ('no nudge started a cycle while the checks ran (a stale copy of this end)'
                       if queued.get('cycle') == st.get('cycle') else f"the lane is at cycle {st.get('cycle')}")
                log(f"a queued cycle end for cycle {queued.get('cycle')} ({queued.get('marker')}) dropped: {why}", sid)
            st['heartbeat'] = int(time.time())
            sidebar(st, sid)  # the checks are over: the pill leaves `checking` now, not at the next supervisor tick
            # the owner's nudge started a new cycle meanwhile (nudge_takes_cycle) that has not ended yet: that turn is
            # the next cycle, so the end schedules nothing (21 Dec: a /clear + RESUME followed the turn the owner started)
            # (against the claim, not `claimed`: on DONE that is re-taken after the final run, nudge included)
            nudged = (st.get('cycle_started') != claim_started
                      and st.get('ended_cycle_started') != st.get('cycle_started'))
            try:
                return end_cycle(st, sid, marker, pend.get('streak') or 0, nudged=nudged,
                                 nudge_agents=max(0, st.get('agents_this_cycle', 0) - claim_agents))
            finally:
                fcntl.flock(rl, fcntl.LOCK_UN)  # before the Stop lock: a Stop after this end is its own end


def _started_ts(st):
    """Epoch of the lane's start (local ISO time; its first run's, carry_lane_start), or None: dates the commits of
    nested repos at the gate."""
    started = st.get('lane_started') or st.get('started')
    return iso_epoch(started) if started else None


def check_ticks(st, s):
    """The cycle end: nightlane checks every unit ticked since the last check (rules.check_cycle), unticks the
    failed ones with a REJECTED(nightlane) note (twice → BLOCKED(nightlane)), and writes one `rules` event per tick.
    Returns the apply() actions. The caller saves `st`. `ticked_before` afterwards holds only ticks this check saw
    (taken before it ran): a unit ticked meanwhile (a nudge turn, minutes to hours of Verify-all) stays pending for
    that turn's own end, rather than being taken as checked without a look."""
    if not rules_pending(st):
        rules_snapshot(st)
        return []
    from nightlane import baseline, rules as _rules
    seen = set(st.get('ticked_before') or ()) | _rules.ticked(st['goal'])
    b, _ = baseline.read(st, s, STATE_DIR)
    repo = st.get('repo')
    cwd_rel = os.path.relpath(st.get('cwd') or repo, repo) if repo else '.'
    try:
        results = _rules.check_cycle(st['goal'], repo, set(st.get('ticked_before') or ()), gate_since(st), b,
                                     cwd_rel, all_timeout=baseline.timeout_secs(repo, STATE_DIR),
                                     log_path=os.path.join(STATE_DIR, f'{s}.gate.log'), since_ts=_started_ts(st))
    except Exception as e:  # the checks are evidence for the owner; a crash in them must not kill the lane
        log(f'rules: the tick checks crashed ({type(e).__name__}: {e}) — ticks left as they are', s)
        event('rules', st, s, f'checks crashed: {type(e).__name__}: {str(e)[:200]}')
        st['ticked_before'] = sorted(_rules.ticked(st['goal']) & seen)
        return []
    actions = _rules.apply(st['goal'], results, now().date().isoformat())
    by_unit = {a['unit']: a for a in actions}
    for r in results:
        line = _rules.event_text(r, by_unit.get(r['unit']))
        event('rules', st, s, line)
        log(f'rules: {line}', s)
        for d in _rules.drift_events(r):  # a flag for the report, never a rejection
            event('drift', st, s, d)
    if st.get('cycles'):
        st['cycles'][-1]['rules'] = [{'unit': r['unit'], 'ok': r['ok'],
                                      'failed': (_rules.first_failure(r) or (None,))[0],
                                      'action': (by_unit.get(r['unit']) or {}).get('action')} for r in results]
    st['ticked_before'] = sorted(_rules.ticked(st['goal']) & seen)
    return actions


def rules_marker(st, marker, actions):
    """DONE after a rejected tick is not done while the goal still has work the lane can do."""
    if marker != 'DONE' or not actions:
        return marker
    from nightlane import goalfile
    g = goalfile.parse_goal(st['goal']) or {}
    return 'CONTINUE' if g.get('actionable') else marker


# ---------------------------------------------------------------- hooks
def hook_stop(payload):
    # one Stop at a time per lane: two Stop hooks in the same second both passed the "already ended" checks (each
    # loaded the state before the other saved) and ended cycle 4 twice (a real night 2 Dec 00:38)
    s = surface()
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(os.path.join(STATE_DIR, f'{s}.stop.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        return _hook_stop(payload, s)


def _hook_stop(payload, s):
    st = load(s)
    if not st or st.get('status') not in ('running', 'stalled', 'paused'):
        return 0
    if st.get('backend') == 'headless':
        return 0  # the headless runner reads the JSON result and does this bookkeeping itself
    if st.get('owner_took') and st.get('status') == 'paused':
        return 0  # the owner's conversation in the tab, not a cycle end: `unpause` runs the cycle again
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
    if not written and not payload.get('stop_hook_active') and not st.get('review_pending'):
        # A review cycle is told not to edit files — blocking it for a progress entry made the reviewer
        # answer again in prose, and that second reply (no FINDING line) was the one read
        print(json.dumps({'decision': 'block', 'reason': (
            f"Nightlane: the progress file {st['progress']} was not updated this cycle. Append the dated entry "
            "(what was done, commits, what is next), then end again with the NIGHTLANE line.")}))
        return 0
    msg_key = hashlib.sha1(text.encode()).hexdigest()
    if st.get('last_stop_key') == msg_key:
        return 0  # same reply seen twice (another Stop hook re-fired) — schedule once
    live = running_background_tasks(payload)
    if live:
        ids = ', '.join(str(t.get('id') or t.get('description') or '?') if isinstance(t, dict) else str(t)
                        for t in live)[:200]
        same = st.get('deferred_cycle_started') == st.get('cycle_started')
        since = st.get('deferred_since') if same and isinstance(st.get('deferred_since'), (int, float)) else time.time()
        if same and st.get('deferred_end') and 'deferred_since' not in st and isinstance(st.get('cycle_started'),
                                                                                         (int, float)):
            since = st['cycle_started']  # deferred by an older nightlane that kept no start time: count from the cycle
        stops = st.get('deferred_stops') if same and isinstance(st.get('deferred_stops'), int) else 0
        ages = [stalled_seconds(t_, payload.get('cwd')) for t_ in live]
        stalled = all(a is not None and a >= DEFER_STALL for a in ages)  # every live task is hung: waiting is pointless
        if not stalled and time.time() - since < DEFER_CAP and stops < DEFER_STOPS:
            # /clear would kill a running background task (shell / subagent) → wait for the next Stop,
            # which fires when its notification wakes the session
            st['deferred_end'] = marks[-1]
            st['deferred_cycle_started'] = st.get('cycle_started')
            st['deferred_since'] = since
            st['deferred_stops'] = stops + 1
            save(st, s)
            log(f"cycle {st['cycle']} ended ({marks[-1]}) with {len(live)} background task(s) running ({ids}) — "
                f"/clear deferred to the next Stop ({stops + 1}/{DEFER_STOPS})", s)
            return 0
        mins = int((time.time() - since) // 60)
        if stalled:
            reason = f"stalled {int(min(ages) // 60)} min"
        elif stops >= DEFER_STOPS:
            reason = f"{stops} deferred Stops"
        else:
            reason = f"{mins} min"
        log(f"cycle {st['cycle']}: background task(s) {ids} still running {mins} min after the cycle ended — "
            f"deferral forced to end ({reason}); /clear stops them", s)
        kill_tasks(live, lambda line: log(f"cycle {st['cycle']}: {line}", s))
        event('defer_forced', st, s, f"{reason}: {ids}")
        notify(t('core.defer_forced', goal=os.path.basename(st.get('goal') or '?'), cycle=st['cycle'], ids=ids,
                 reason=reason), st)
    for k in DEFER_KEYS:
        st.pop(k, None)
    st['last_stop_key'] = msg_key
    st['ended_cycle_started'] = st.get('cycle_started')
    st['ended_session'] = sid
    ensure_repo(st, payload.get('cwd'))
    if st.get('repo'):
        st['head_sha'] = head_sha(st['repo'])
    event('cycle_end', st, s, f"{marks[-1]} head={(st.get('head_sha') or '-')[:12]}")
    streak = record_cycle(st, marks[-1])
    from nightlane import handoff  # questions for the manager go to its hand-off file, each once
    handoff.write_asks(s, st)
    usage = transcript_usage(payload.get('transcript_path'), st.get('cycle_started') or 0)
    if usage is not None:
        st['cycles'][-1]['tokens'] = usage
        st['tokens'] = add_usage(st.get('tokens'), usage)
    if st.get('review_pending'):
        # This cycle was the fresh review (after /clear): its answer becomes R units, or the lane is done
        from nightlane import review
        st.pop('review_pending', None)
        marker = review.record(st, s, text)
        save(st, s)
        if marker == 'DONE' and final_sha(st, s):
            # A clean review ends the lane: the whole Verify-all at the last commit still comes first (16 Dec: a lane
            # whose every tick check was skipped while the baseline ran finished DONE with no full run at all)
            if not os.environ.get('NIGHTLANE_DRY_SPAWN') and not os.environ.get('NIGHTLANE_RULES_INLINE'):
                return rules_end_detached(st, s, marker, streak, final_only=True)
            marker = final_marker(st, s, marker)  # tests: inline
        return end_cycle(st, s, marker, streak)
    if rules_end_running(s):  # still checking the last cycle (the owner's nudge turn ended meanwhile): it ends this
        return rules_end_detached(st, s, marks[-1], streak)  # one too, rather than a second check and a second spawn
    if rules_pending(st, s, marks[-1]) and not os.environ.get('NIGHTLANE_DRY_SPAWN') and not os.environ.get('NIGHTLANE_RULES_INLINE'):
        # The tick checks run Verify-all (minutes) — too long for a hook; a detached `rules-end` runs them,
        # then ends the cycle the same way (the next cycle starts only after the goal file says what was rejected)
        return rules_end_detached(st, s, marks[-1], streak)
    marker = final_marker(st, s, rules_marker(st, marks[-1], check_ticks(st, s)))  # tests: inline
    return end_cycle(st, s, marker, streak)


def rules_end_lock(s):
    """The detached rules-end's own lock file: it holds the lock for its whole run (tick checks, final run, cycle end)."""
    os.makedirs(STATE_DIR, exist_ok=True)
    return open(os.path.join(STATE_DIR, f'{s}.rules-end.lock'), 'a')


def rules_end_running(s):
    """True while a detached rules-end of lane `s` runs: a cycle end arriving then is handed to it."""
    try:
        with rules_end_lock(s) as lk:
            fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        return False
    return False


def rules_end_detached(st, s, marker, streak, final_only=False):
    """Hand the rest of the cycle end to a detached `rules-end` (the tick checks and the final Verify-all take
    minutes: never in the Stop hook). `final_only`: no tick checks, only the final full run (after a clean review).
    A rules-end already running (the owner's nudge turn ended while it checked the last cycle) takes this end over:
    it reads the pending `rules_end` when its checks are done, so no second one starts (one end, one spawn)."""
    running = rules_end_running(s)
    st['rules_end'] = {'marker': marker, 'streak': streak, 'cycle': st['cycle']}
    if final_only:
        st['rules_end']['final_only'] = True
    st['heartbeat'] = int(time.time())
    save(st, s)
    if running:
        log(f"cycle {st['cycle']} ended ({marker}) — the tick check already running takes this end over", s)
        return 0
    what = 'running the whole Verify-all before it finishes' if final_only else 'checking its ticks before the next cycle'
    log(f"cycle {st['cycle']} ended ({marker}) — {what}", s)
    with open(os.path.join(STATE_DIR, f'{s}.log'), 'a') as logfh:  # closed here once the child has its copy
        subprocess.Popen([sys.executable, os.path.abspath(__file__), 'rules-end', s], stdout=logfh,
                         stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    return 0


PUSH_BLOCKED = 'blocked: needs --allow-push'
PUSH_NEED_RE = re.compile(r"--allow-push|\bpush(?:es|ing)?\b[^\n]{0,40}?\b(?:denied|blocked|refused|not allowed|needed|"
                          r"required)\b|\b(?:needs?|requires?|cannot|can't|could not|couldn't)\b[^\n]{0,20}?\bpush\b", re.I)


def last_entry(text):
    """The newest block of a progress file: from its last `##`/`###` heading on (all of it when it has none)."""
    heads = [m.start() for m in re.finditer(r'^#{2,3} ', text or '', re.M)]
    return (text or '')[heads[-1]:] if heads else (text or '')


def done_reason(st):
    """Why a lane that said DONE finishes. Units still open in a lane that may not push (no --allow-push),
    after the push guard denied a push or the newest progress entry says a push was denied or is needed, is
    'blocked: needs --allow-push' — the agent stopped because it could not publish, not because the work is done."""
    if st.get('allow_push'):
        return 'model reported DONE'
    return PUSH_BLOCKED if push_blocked(st) else 'model reported DONE'


def push_blocked(st):
    """Units still open in a lane that may not push, after the push guard denied a push or the newest progress
    entry says a push was denied or is needed: the agent stopped because it could not publish."""
    if st.get('allow_push'):
        return False
    done, total = units_count(st.get('goal'))
    if done is None or not total or done >= total:
        return False
    return bool(st.get('push_blocked') or PUSH_NEED_RE.search(last_entry(read_text(st.get('progress')))))


def end_cycle(st, s, marker, streak, nudged=False, nudge_agents=0):
    """The tab lane's cycle end after the bookkeeping (and the tick checks): pause, DONE, no progress, budget, or the
    next cycle. `nudged`: the owner's nudge started the next cycle while the checks ran (rules-end), so that turn is
    the next cycle: a finish still finishes, but nothing is scheduled (no /clear + resume, no review round), and
    `nudge_agents` (the subagents that turn started meanwhile) count against the new cycle's cap."""
    if st['status'] == 'paused':
        # owner paused the lane: remember how the cycle ended, schedule nothing; `unpause` picks it up
        st['paused_end'] = marker
        save(st, s)
        log(f"cycle {st['cycle']} ended ({marker}) while paused — nothing scheduled until unpause", s)
        return 0
    if st['status'] == 'stalled':
        recover(st, s, 'the session ended a cycle after the stall')
    from nightlane import decide  # only waiting units left → end now with "needs you: <q>"
    waiting = decide.end_of_cycle(st, s)
    if waiting:
        finish(st, s, waiting, summarize=True)
        return 0
    from nightlane import review
    if marker in ('DONE', 'CONTINUE') and review.due(st) and not budget_left(st) and not nudged:
        # (nudged: the nudge turn runs as a work cycle; its own end asks for the review again)
        # Every unit ticked → one review in a fresh context (/clear + the review prompt) before the lane is done
        try:  # the review cycle's own reply is the reviewer's: owner_push checks the agent's DONE reply instead
            st['owner_reply'] = {'text': last_reply(s)}
        except Exception:
            st.pop('owner_reply', None)
        st['cycle'] += 1
        st['agents_this_cycle'] = 0
        st['review_pending'] = len(review.state(st)['rounds']) + 1
        event('review', st, s, f"round {st['review_pending']}: every unit is ticked — a fresh review of the whole diff")
        save(st, s)
        log(f"cycle {st['cycle']} scheduled (/clear + review round {st['review_pending']})", s)
        spawn_next_cycle(st, s, review.prompt(st))
        return 0
    marker = review.hold_done(st, s, marker)  # never DONE with a unit open (Review / Final check: nightlane closes)
    if marker == 'DONE':
        review.close_stand_ins(st, s)  # the final full run already passed (final_marker, in rules-end)
        finish(st, s, done_reason(st), summarize=True)
        return 0
    why = review.refused_end(st)  # DONE refused twice in a row with nothing new ticked: stop, never as DONE
    if why:
        finish(st, s, why, summarize=True)
        return 0
    if streak >= NO_PROGRESS_LIMIT:
        # No new commit, no new tick and the same **Next:** for 3 cycles → the lane is spinning
        finish(st, s, f'no progress in {NO_PROGRESS_LIMIT} cycles', summarize=True)
        return 0
    why = budget_left(st)
    if why:
        finish(st, s, why, summarize=not why.startswith(NO_SUMMARY))  # no extra spend past a cap
        return 0
    st['cycle'] += 1
    st['agents_this_cycle'] = 0
    if nudged:  # the owner's turn is live in the tab: a /clear + RESUME now would type into it
        st['agents_this_cycle'] = nudge_agents
        save(st, s)
        log(f"cycle {st['cycle'] - 1} ended ({marker}) while the checks ran; the owner's nudge runs cycle "
            f"{st['cycle']} — nothing scheduled", s)
        return 0
    save(st, s)
    log(f"cycle {st['cycle']} scheduled (/clear + resume)", s)
    spawn_next_cycle(st, s)
    return 0


def overnight_hint():
    """What the prompt hook tells an agent asked for unattended work (neutral, any backend)."""
    import shutil
    cmd = 'nightlane' if shutil.which('nightlane') else f'python3 {os.path.abspath(__file__)}'
    return ("The user asked for UNATTENDED / overnight work. Do NOT loop inside this session: an open-ended "
            "in-session loop burns tokens without bound and nothing checks what it finished. Instead: write the "
            f"goal + a checklist of units to `{GOAL_DIR}/NIGHTLANE-<slug>.md` (`nightlane plan \"<idea>\"` writes "
            f"a template), run `{cmd} start <that file> --until {DEFAULT_UNTIL}` (defaults: {DEFAULT_MAX_CYCLES} cycles, {DEFAULT_MAX_AGENTS} subagents per "
            "cycle), do cycle 1 as ONE unit, and end with `NIGHTLANE: CONTINUE`. The Stop hook then /clears this "
            "tab and starts the next cycle itself. Parallel independent lanes: one tab PER lane "
            "(`nightlane run <goal.md>` opens one). Quality bar unchanged.")


_PASTED_RE = re.compile(r'\s*<pasted_content\b[^>]*>\s*')
_TYPED_CONTINUE_RE = re.compile(r'\s*(?:<pasted_content\b[^>]*>\s*)?NIGHTLANE:?\s*CONTINUE\b')


# Text nightlane itself types into a live lane tab besides its own prompts: an owner's inbox answer (ask.message),
# a reminder (remind.py), a supervisor event. None of these is the owner sitting in the tab.
# A bare `NIGHTLANE: CONTINUE` / `NIGHTLANE …` line is nightlane's text too (9 Dec: one landed as a prompt in a lane
# tab right after its /clear was scheduled, and paused the lane); the owner never starts a message with it.
TYPED_BY_NIGHTLANE_RE = re.compile(
    r'Owner answered \S+ \(|REMINDER you set with `nightlane remind`|SUPERVISOR EVENT —|NIGHTLANE\b')


def owner_typed(prompt):
    """The owner typed this turn into the tab by hand: not one of nightlane's prompts, not a system turn, not a peer
    session's message, not text nightlane types in (an inbox answer, a reminder)."""
    text = prompt or ''
    if not text.strip() or prompt_kind(text) or is_peer_message(text) or system_turn(text):
        return False
    m = _PASTED_RE.match(text)
    return not TYPED_BY_NIGHTLANE_RE.match(text[m.end():] if m else text.lstrip())


def pause_lane(st, s, why=''):
    """Pause a running / stalled lane: nothing types into its tab until `nightlane unpause`."""
    release_awake(st)
    st['paused_from'] = st['status']
    st['status'] = 'paused'
    st['paused_at'] = now().isoformat(timespec='seconds')
    st['spawn'] = None  # an in-flight /clear + resume script sees it is superseded and stops typing
    save(st, s)
    log(f"PAUSED at cycle {st['cycle']} (was {st['paused_from']})" + (f': {why}' if why else ''), s)
    event('pause', st, s, f'paused: {why}' if why else 'paused')


OWNER_TOOK_CTX = (
    "NIGHTLANE: the owner typed into this lane's tab, so the lane is now PAUSED here: nightlane will not /clear or "
    "type into this tab until the owner unpauses it. This turn is the owner's conversation, not a lane cycle: answer "
    "the owner, do no lane unit unless asked, and do not end with a NIGHTLANE: marker. Tell the owner in one line, "
    "at the end of your reply: 'Lane paused while we talk; run `nightlane unpause` here to let it go on (it starts "
    "with /clear, so this chat ends then) or `nightlane stop` to end it.'")


OWNER_NUDGED_CTX = (
    "NIGHTLANE: the owner typed a nudge into this lane's tab: they want the lane to carry on, so it is NOT paused. "
    "Carry on with the lane's current cycle: re-read the goal and progress files if this context lost them, do the "
    "next unit (or finish the one in hand), append to the progress file, and end your reply with its NIGHTLANE "
    "marker as usual: `NIGHTLANE: CONTINUE` or `NIGHTLANE: DONE`. If the owner's words name something to do first "
    "(for example to retry what failed while offline), do that within this cycle.")
OWNER_NUDGED_REVIEW_CTX = (
    "NIGHTLANE: the owner typed a nudge into this lane's tab: they want the lane to carry on, so it is NOT paused. "
    "This cycle is the lane's fresh review round: carry on with the review as its prompt says (do not edit files or "
    "commit), answer with its `FINDING:` lines (and `REVIEW: CLEAN` when there is no must-fix finding), and end with "
    "`NIGHTLANE: DONE`.")


def nudge_takes_cycle(st, s, was_stalled):
    """The turn answering the owner's nudge is the lane's cycle; returns the context that tells the agent so. Between
    cycles (the last one already ended, or a stalled lane whose resume prompt never acked) it starts a new cycle as a
    resume prompt would: a fresh cycle_started and a cleared ended_session, so the Stop hook counts this same
    session's ending, and no in-flight /clear + resume script types into the tab (spawn None). Mid-cycle the cycle
    goes on as it was. Either way the ack stands, so a waiting spawn script is done."""
    if was_stalled or st.get('ended_cycle_started') == st.get('cycle_started'):
        if st.get('review_pending'):
            # the nudge came before the review prompt (which spawn None stands down): as with a RESUME, this cycle is
            # a work cycle whose ending is not the review answer; end_cycle asks for the review again after it
            event('review', st, s, f"round {st.pop('review_pending')}: the owner's nudge came instead of the review "
                                   f"prompt — this cycle is a work cycle, the review runs after it")
        st['spawn'] = None
        st['ended_session'] = None
        st['cycle_started'] = time.time()
    st['ack'] = f"{s}:{st['cycle']}:{st['status']}"
    if st.get('review_pending'):
        return OWNER_NUDGED_REVIEW_CTX  # mid-review: the review prompt is in this context; its answer is the cycle's
    ctx = OWNER_NUDGED_CTX + f" Goal: {st.get('goal')} — progress: {st.get('progress')}."
    try:
        ctx += ' ' + rules(st, s)
    except Exception:
        pass  # a record without limits: the paths are enough to go on
    return ctx


def owner_nudged(prompt):
    """The owner's prompt only asks the lane to go on ("continue", "internet is back, continue"): selfcheck's nudge
    rule, one rule for both."""
    try:
        from nightlane import selfcheck
        return selfcheck.is_nudge(prompt)
    except Exception:  # noqa: BLE001 — no nudge reading: the prompt is a takeover, as before
        return False


def prompt_kind(prompt):
    """RESUME_PREFIX / SUMMARY_PREFIX / REVIEW_PREFIX when the prompt is one of nightlane's own, else None. Claude Code may wrap
    a paste as `\\n\\n<pasted_content id="…">\\nNIGHTLANE SUMMARY …`; leading whitespace and ONE such tag are skipped."""
    text = prompt or ''
    m = _PASTED_RE.match(text)
    text = text[m.end():] if m else text.lstrip()
    for prefix in (RESUME_PREFIX, SUMMARY_PREFIX, REVIEW_PREFIX):
        if text.startswith(prefix):
            return prefix
    return None


# Claude Code's prompt suggestion: when a reply ends, a fork (no agent type) writes a suggested next prompt, and
# Claude Code draws it dim in the empty input, where the `Try "…"` hint sits. A screen read is plain text, so the
# suggestion reads like the owner's unsent words: 16 Dec, manager wakes were held for hours behind one. The fork's
# SubagentStop hook carries the suggestion. Other forks stop untyped too, with nothing in the payload to tell them
# apart (agent_id is random hex): the "while you were away" recap ~3 min after a reply (one line, 200-281 chars on
# 16 Dec), memory and summary passes. The suggestion stays drawn for hours while they come and go, so every short
# untyped-fork line since the last sent prompt is kept per tab (newest last, SUGGESTIONS_KEPT at most), and a prompt
# that holds exactly one of them is an empty prompt (backends.prompt_state). Anything longer than one short line is
# no suggestion.
SUGGESTION_MAX = 300
SUGGESTIONS_KEPT = 20


def suggestion_path(s):
    return os.path.join(STATE_DIR, 'suggestions', f'{s}.txt')


@contextlib.contextmanager
def _suggestions_locked():
    """One writer at a time for every tab's kept lines: the suggestion and the memory fork can stop in one second."""
    d = os.path.join(STATE_DIR, 'suggestions')
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, '.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        yield


def suggestions(s):
    """The short untyped-fork lines of tab `s` since its last sent prompt, oldest first; one is the suggestion
    Claude Code draws in the empty prompt now. [] when none."""
    try:
        with open(suggestion_path(s)) as f:
            return [ln.strip() for ln in f.read().splitlines() if ln.strip()]
    except (OSError, ValueError):
        return []


def last_suggestion(s):
    """The newest of tab `s`'s kept lines (suggestions), or None."""
    kept = suggestions(s)
    return kept[-1] if kept else None


def forget_suggestion(s):
    try:
        with _suggestions_locked():
            os.remove(suggestion_path(s))
    except OSError:
        pass


def hook_subagent(payload):
    """SubagentStop: an untyped fork's one short line may be the suggestion now shown in this tab's prompt (or the
    away recap, which must not push the suggestion out): it joins the tab's kept lines."""
    text = payload.get('last_assistant_message')
    s = surface()
    if not s or payload.get('agent_type') or not isinstance(text, str):
        return 0  # a real subagent (it has a type), or no text
    text = text.strip()
    if not text or '\n' in text or len(text) > SUGGESTION_MAX:
        return 0
    path = suggestion_path(s)
    try:
        with _suggestions_locked():
            kept = [ln for ln in suggestions(s) if ln != text] + [text]  # a repeat moves to the end
            tmp = f'{path}.{os.getpid()}.tmp'
            with open(tmp, 'w') as f:
                f.write('\n'.join(kept[-SUGGESTIONS_KEPT:]) + '\n')
            os.replace(tmp, path)
    except OSError:
        pass
    return 0


# A session that was open before the SubagentStop hook was added may not run it, so no line is kept for its tab.
# The second check: a prompt text found word for word in the tab's own last reply is the suggestion too (17 Dec:
# "try a tournament on the test address", a phrase of the reply above it, held a manager's wakes for 5.5 h). The
# hooks every older install has (Stop, UserPromptSubmit, …) say which session and transcript a tab holds.
REPLY_TAIL = 512 * 1024  # the end of the transcript that is read for the last reply
REPLY_MIN_WORDS = 3      # fewer words are in any reply by chance ("the page"): they prove nothing


def tab_session_path(s):
    return os.path.join(STATE_DIR, 'suggestions', f'{s}.session.json')


def tab_session(s):
    """What the hooks last said about tab `s`: {session, transcript, prompted}, or {}."""
    try:
        with open(tab_session_path(s)) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def note_tab_session(s, cmd, payload):
    """A hook fired in tab `s`: keep its session id and transcript path, and whether a prompt was sent since the
    last reply ended (`prompted`: a prompt the owner stopped comes back into the prompt box as their own text, and
    no Stop follows it). Written only on a change: hooks fire on every tool call."""
    sid, tp = payload.get('session_id'), payload.get('transcript_path')
    if not (s and isinstance(sid, str) and sid and isinstance(tp, str) and tp):
        return
    old = tab_session(s)
    new = {'session': sid, 'transcript': tp,
           'prompted': True if cmd == 'hook-prompt' else False if cmd == 'hook-stop'
           else bool(old.get('prompted')) if old.get('session') == sid else True}
    if new == old:
        return
    path = tab_session_path(s)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f'{path}.{os.getpid()}.tmp'
        with open(tmp, 'w') as f:
            json.dump(new, f)
        os.replace(tmp, path)
    except OSError:
        pass


def last_reply(s):
    """The text of the reply that ended last in tab `s`'s own session, or None: no session known for the tab, a
    prompt was sent since, the transcript is gone or its last line is cut off, or its last turn is not a finished
    reply (a prompt, a tool result or a tool call comes after the text). Side chains (forks, subagents) and
    records that are no turn (system notes, snapshots) are skipped."""
    rec = tab_session(s)
    if not rec.get('transcript') or rec.get('prompted'):
        return None
    path = rec['transcript']
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (st.st_size, st.st_mtime_ns)
    seen = _REPLY_SEEN.get(path)
    if seen and seen[0] == key:  # unchanged since the last look: one stat, not a 512 KB read (R5)
        return seen[1]
    text = _reply_in(path)
    _REPLY_SEEN.pop(path, None)
    _REPLY_SEEN[path] = (key, text)
    while len(_REPLY_SEEN) > REPLY_SEEN_MAX:
        _REPLY_SEEN.pop(next(iter(_REPLY_SEEN)))
    return text


_REPLY_SEEN = {}  # transcript path → ((size, mtime_ns), its last reply): a held draft is looked at every tick
REPLY_SEEN_MAX = 64


def _reply_in(path):
    """The text of the reply that ended last in the transcript at `path` (see last_reply), or None."""
    try:
        with open(path, 'rb') as f:
            f.seek(0, os.SEEK_END)
            cut = f.tell() > REPLY_TAIL
            f.seek(-REPLY_TAIL if cut else 0, os.SEEK_END if cut else os.SEEK_SET)
            lines = f.read().decode('utf-8', 'replace').splitlines()
    except OSError:
        return None
    texts, open_call = [], False
    for i, ln in enumerate(lines[1:] if cut else lines):  # a tail starts inside a line
        if not ln.strip():
            continue
        try:
            d = json.loads(ln)
        except ValueError:
            if i >= len(lines) - (2 if cut else 1):
                return None  # the last record is still being written: something came after the reply
            continue
        if not isinstance(d, dict) or d.get('isSidechain'):
            continue
        if d.get('type') == 'user':
            texts, open_call = [], False
        elif d.get('type') == 'assistant':
            msg = d.get('message')
            content = msg.get('content') if isinstance(msg, dict) else None
            blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
            texts += [b['text'] for b in blocks if b.get('type') == 'text' and isinstance(b.get('text'), str)]
            if isinstance(content, str):
                texts.append(content)
            open_call = any(b.get('type') == 'tool_use' for b in blocks)
    return '\n'.join(texts) if texts and not open_call else None


CTX_TAIL = 2 * 1024 * 1024  # the end of the transcript searched for the last turn's usage (a tool result can be big)
_CTX_SEEN = {}  # transcript path → ((size, mtime_ns), its context): the supervisor looks every tick


def transcript_context(path):
    """The context size of the session at `path`: the last main-thread (not side-chain) assistant turn's
    input + cache-creation + cache-read tokens, or None (no file, no such turn in its last CTX_TAIL bytes)."""
    try:
        st = os.stat(path)
    except (OSError, TypeError, ValueError):
        return None
    key = (st.st_size, st.st_mtime_ns)
    seen = _CTX_SEEN.get(path)
    if seen and seen[0] == key:
        return seen[1]
    n = None
    try:
        with open(path, 'rb') as f:
            cut = st.st_size > CTX_TAIL
            f.seek(-CTX_TAIL if cut else 0, os.SEEK_END if cut else os.SEEK_SET)
            lines = f.read(CTX_TAIL).decode('utf-8', 'replace').splitlines()
    except OSError:
        return None
    for ln in reversed(lines[1:] if cut else lines):  # a tail starts inside a line
        if '"usage"' not in ln:
            continue
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(d, dict) or d.get('isSidechain') or d.get('type') != 'assistant':
            continue
        u = (d.get('message') or {}).get('usage') if isinstance(d.get('message'), dict) else None
        if not isinstance(u, dict):
            continue
        total = sum(u.get(k) or 0 for k in ('input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens')
                    if isinstance(u.get(k) or 0, int))
        if total:  # a failed reply carries all-zero usage: not the context
            n = total
            break
    _CTX_SEEN.pop(path, None)
    _CTX_SEEN[path] = (key, n)
    while len(_CTX_SEEN) > REPLY_SEEN_MAX:
        _CTX_SEEN.pop(next(iter(_CTX_SEEN)))
    return n


def in_reply(draft, reply):
    """True when `draft` (the prompt as the screen shows it) stands word for word in `reply`: the same letters in
    the same case, whole words at both ends, REPLY_MIN_WORDS words or more. Whitespace is dropped on both sides (a
    terminal wraps mid-word, a reply breaks its lines elsewhere)."""
    words = (draft or '').split()
    if len(words) < REPLY_MIN_WORDS or not reply:
        return False
    shown = ''.join(words)
    flat, gap, spaced = [], [], True
    for ch in reply:
        if ch.isspace():
            spaced = True
            continue
        flat.append(ch); gap.append(spaced)
        spaced = False
    flat = ''.join(flat)
    i = flat.find(shown)
    while i >= 0:
        j = i + len(shown)
        starts = i == 0 or gap[i] or not (flat[i - 1].isalnum() and shown[0].isalnum())
        ends = j == len(flat) or gap[j] or not (flat[j].isalnum() and shown[-1].isalnum())
        if starts and ends:
            return True
        i = flat.find(shown, i + 1)
    return False


def hook_prompt(payload):
    forget_suggestion(surface())  # a sent prompt: the suggestion it replaced is gone (and the same words typed later are real)
    prompt = payload.get('prompt') or ''
    kind = prompt_kind(prompt)
    st = load()
    if not kind and system_turn(prompt):
        return 0  # a system / self-started turn, not the owner talking
    if st and st.get('status') in ('running', 'stalled') and st.get('backend') != 'headless' and owner_typed(prompt) \
            and owner_nudged(prompt):
        # 17 Dec: the Mac woke mid-cycle and the owner typed "internet is back, continue" into a lane's tab; the branch
        # below took it as the owner taking the tab and paused the lane. A nudge only asks the lane to go on: it stays
        # running, past the deadline it gets a fresh window like a typed CONTINUE, and this turn is its cycle.
        head = ' '.join(prompt.split())[:80]
        log(f'owner nudged the lane ("{head}") — not paused', surface())
        was_stalled = st.get('status') == 'stalled'
        if was_stalled:
            recover(st, surface(), 'the owner nudged the tab')
        if fresh_window(st, surface(), 'by the owner\'s nudge'):
            awake_again(st)
        ctx = nudge_takes_cycle(st, surface(), was_stalled)
        save(st)
        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit',
                                                 'additionalContext': ctx}}))
        return 0
    if st and st.get('status') in ('running', 'stalled') and st.get('backend') != 'headless' and owner_typed(prompt):
        # 9 Dec: a lane tab sat /cleared between cycles, looking like a fresh empty tab. The owner chatted in it; the
        # chat's ending was taken as the lane's cycle 3 and 48 s later nightlane /cleared it away for the review round.
        # The owner in a lane tab owns that tab: pause, and type nothing into it again until `nightlane unpause`.
        head = ' '.join(prompt.split())[:80]  # logged, so a false "owner typed" can be traced to its prompt
        pause_lane(st, surface(), f'the owner typed in the tab ("{head}")')
        st['owner_took'] = time.time()
        st['owner_turns'] = 1  # the owner's turns since the takeover: a second one is a conversation
        save(st)
        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit',
                                                 'additionalContext': OWNER_TOOK_CTX}}))
        return 0
    if st and st.get('status') == 'paused' and st.get('owner_took') and owner_typed(prompt):
        if st.get('owner_turns', 1) <= 1 and st.get('backend') != 'headless' and owner_nudged(prompt):
            # a lane the owner's nudge paused before the 17 Dec fix, or one a takeover paused with no conversation
            # since: the nudge means `nightlane unpause`, and this turn is the cycle the takeover cut into (no /clear:
            # the agent is already answering in the tab). A lane paused by `nightlane pause` has no owner_took.
            head = ' '.join(prompt.split())[:80]
            was_stalled = st.get('paused_from') == 'stalled'
            st.pop('owner_took', None)
            st.pop('owner_turns', None)
            st.pop('paused_end', None)
            st.pop('paused_from', None)
            st['status'] = 'running'  # as `nightlane unpause`: the session answering this nudge is alive
            log(f'UNPAUSED at cycle {st["cycle"]}: the owner nudged the tab ("{head}")', surface())
            event('pause', st, surface(), 'unpaused by the owner\'s nudge')
            fresh_window(st, surface(), 'by the owner\'s nudge')
            keep_awake(st)
            ctx = nudge_takes_cycle(st, surface(), was_stalled)
            save(st)
            print(json.dumps({'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit',
                                                     'additionalContext': ctx}}))
            return 0
        st['owner_turns'] = st.get('owner_turns', 1) + 1
        save(st)
        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit',
                                                 'additionalContext': OWNER_TOOK_CTX}}))
        return 0
    if st and not kind and st.get('status') in ('running', 'stalled') and _TYPED_CONTINUE_RE.match(prompt):
        # the owner pasted the lane's own marker to revive it (06 Dec, 12 Dec): past the deadline it gets a fresh window
        if fresh_window(st, surface(), 'by a typed CONTINUE'):
            awake_again(st)
            save(st)
    if st and kind:
        if st.get('status') == 'stalled' and kind in (RESUME_PREFIX, REVIEW_PREFIX):
            # Before, the review prompt was never acked → the spawn script marked the lane stalled
            recover(st, surface(), f"the {'review' if kind == REVIEW_PREFIX else 'resume'} prompt reached the session")
        if kind == RESUME_PREFIX and st.get('review_pending'):
            # A RESUME typed instead of the review prompt (e.g. `nightlane resume` after a stall) → this
            # cycle is a work cycle; its ending is not the review answer. The review is asked for again after it.
            event('review', st, surface(), f"round {st.pop('review_pending')}: a RESUME prompt came instead of the "
                                           f"review prompt — this cycle is a work cycle, the review runs after it")
        st['ack'] = f"{surface()}:{st['cycle']}:{st['status']}"
        st['cycle_started'] = time.time()
        if kind == SUMMARY_PREFIX:
            st['summary_at'] = time.time()  # the supervisor may close this tab once the summary has settled
        save(st)
        if kind == SUMMARY_PREFIX:
            return 0
    elif st and st.get('status') == 'finished' and is_peer_message(prompt) \
            and not manager_in_finished_tab(surface(), st):
        # 8 Dec: the manager messaged a finished lane tab "keep working". That woke it outside nightlane, it was taken
        # for the owner typing (so the tab was never closed), it raced the new run the manager also started, and it
        # ended asking the owner for a yes on work the new run had already shipped. A finished run does no new work.
        ctx = (f"NIGHTLANE: this lane run is finished ({st.get('finished_reason') or 'done'}). A message from another "
               "session never restarts it: new work on this goal runs as a new nightlane run, and acting here would "
               "duplicate it. Do nothing: no tools, no reply to the sender. Answer in one line: 'This lane run is "
               "finished; new work goes to a new run.'")
        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit', 'additionalContext': ctx}}))
        return 0
    elif (st and st.get('status') == 'finished' and (st.get('summary_at') or st.get('summary_gaveup_at')
                                                      or st.get('stopped_in_tab_at')) and prompt.strip()):
        st['human_at'] = time.time()  # someone reused the finished tab → the supervisor never closes it
        save(st)
    if active(st) and kind == RESUME_PREFIX:
        ctx = rules(st)
        if st.get('answers_pending'):  # the owner's answers queued while the agent was busy
            from nightlane import ask
            ctx += ask.take_pending(st)
            save(st)
        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit', 'additionalContext': ctx}}))
        return 0
    if OVERNIGHT_RE.search(prompt) and not active(st):
        ctx = overnight_hint()
        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit', 'additionalContext': ctx}}))
    return 0


PEER_MARKERS = ('<cross-session-message', '[Cross-session delivery notice]', '<agent-message from=',
                'Another Claude session sent a message')


def is_peer_message(prompt):
    """The turn is another Claude session's message (or the notice about one), not the owner typing."""
    return any(k in (prompt or '') for k in PEER_MARKERS)


def manager_in_finished_tab(s, st):
    """Tab `s` is a registered manager and its lane record `st` is finished: the tab ran a lane once and is the
    manager's now, so the finished-lane guards (a peer's message is ignored, SendMessage is denied) do not apply.
    22 Dec: another project's manager tab had hosted a lane that finished; nightlane's manager asked it a question,
    the prompt hook told it "do nothing, no reply", and its own SendMessage would have been denied as a lane's.
    A lane still running, stalled or paused in a manager tab keeps the guards."""
    if not s or not st or st.get('status') != 'finished':
        return False
    try:
        from nightlane import supervisor
        return supervisor.is_manager(supervisor.jload(supervisor.QUEUE, {}), s)
    except Exception:
        return False


LANE_RECENT = 48 * 3600  # a finished lane's tab may still be open this long after it finished
_UDS_RE = re.compile(r'^uds:(?:.*/)?(\d+)\.sock$')
_SESSION_TAIL_RE = re.compile(r'-[0-9a-f]{1,6}$')


def _pid_cwd(pid):
    """The working folder of process `pid` (lsof), or None when it cannot be read."""
    try:
        r = subprocess.run(['lsof', '-a', '-p', str(pid), '-d', 'cwd', '-Fn'], capture_output=True, text=True,
                           timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return next((x[1:] for x in r.stdout.splitlines() if x.startswith('n/')), None)


def _lane_folders():
    """Real paths of the folders lanes work in: every lane worktree, and the repo of each live/held lane or one that
    finished within LANE_RECENT (a lane may run in a checkout, not a worktree)."""
    import glob
    real = os.path.realpath
    out = {real(p) for p in glob.glob(os.path.join(STATE_DIR, 'worktrees', '*')) if os.path.isdir(p)}
    for f in glob.glob(os.path.join(STATE_DIR, '*.json')):
        try:
            with open(f) as fh:
                st = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(st, dict) or not st.get('goal') or not st.get('repo'):
            continue
        if st.get('status') in LIVE + HELD:
            out.add(real(st['repo']))
        elif st.get('status') == 'finished':
            try:
                age = time.time() - dt.datetime.fromisoformat(str(st.get('finished_at'))).timestamp()
            except ValueError:
                continue
            if 0 <= age < LANE_RECENT:
                out.add(real(st['repo']))
    return out


def message_to_lane(to):
    """Is SendMessage's `to` a lane's session (or one that cannot be told apart from it)? A session's name is its
    folder's name plus `-<hex>` (`nightlane-move-one-agent-35`, with an optional ` [ref]`); a `uds:…/<pid>.sock`
    address is the process working in a folder. A lane's folder (worktree or repo) → True; an unreadable socket
    process → True (the old rule). Any other name (the owner's home session, another project's manager, a subagent,
    `main`) → False. 21 Dec: the owner's home session asked the manager what nightlane runs, and every reply was
    denied as a message to a lane tab."""
    to = re.sub(r'\s*\[[^\]]*\]\s*$', '', str(to or '').strip())
    if not to:
        return False
    folders = _lane_folders()
    m = _UDS_RE.match(to)
    if m:
        cwd = _pid_cwd(m.group(1))
        if not cwd:
            return True
        cwd = os.path.realpath(cwd)
        return any(cwd == f or cwd.startswith(f + os.sep) for f in folders)
    name = _SESSION_TAIL_RE.sub('', to).lower()
    return any(os.path.basename(f).lower() == name for f in folders)


def hook_message(payload):
    """Deny SendMessage from a lane tab, and from a manager tab to a lane (message_to_lane). A message waits behind an accept dialog in the other
    tab: the owner has to click it, a decline loses it, and a woken finished lane works outside nightlane (8 Dec:
    the manager messaged a finished lane, the lane messaged back, the owner got a dialog and declined it). Lanes write
    to the progress file; the manager writes to the goal file or starts a run."""
    if payload.get('tool_name') != 'SendMessage':
        return 0
    s = surface()
    if not s:
        return 0
    st = load(s)
    if st and not manager_in_finished_tab(s, st):
        reason = ("Nightlane: a lane never messages another session. It would wait behind an accept dialog there, and "
                  "a decline loses it. Write it in the progress file as **Ask(manager):** <it>; the supervisor hands "
                  "it to the manager.")
    else:
        try:
            from nightlane import supervisor
            mgr = supervisor.is_manager(supervisor.jload(supervisor.QUEUE, {}), s)
        except Exception:
            mgr = False
        if not mgr:
            return 0
        to = (payload.get('tool_input') or {}).get('to')
        if not message_to_lane(to):
            return 0  # the owner's home session, another project's manager, a subagent: not a lane
        reason = ("Nightlane: the manager never messages a lane tab. It would wait behind an accept dialog there, and "
                  "a finished lane woken by it works outside nightlane, beside any new run. To tell a running lane "
                  "something, write it under its unit in the goal file (its next cycle reads it). For new work on a "
                  "finished goal, start a new run.")
    log(f'MESSAGE BLOCKED: {str((payload.get("tool_input") or {}).get("to"))[:100]}', s)
    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                             'permissionDecisionReason': reason}}))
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
    """Deny `git push` inside a live lane unless it was started with --allow-push."""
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
    st['push_blocked'] = (st.get('push_blocked') or 0) + 1  # a DONE with units open after this is blocked
    save(st, s)
    event('push_blocked', st, s, str(cmd)[:200])
    reason = ("Nightlane never-push guard: this lane may not `git push` (publishing is the owner's call). Commit "
              "locally and note the push in the progress file as an Ask. The owner can restart the lane with "
              "`--allow-push` to permit it.")
    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                             'permissionDecisionReason': reason}}))
    return 0


# ---------------------------------------------------------------- attention + limits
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
        if base - dt.timedelta(days=1) <= at <= base:  # the reset has just passed (a slow reply, clock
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


def _stopfail_text(payload):
    details = payload.get('error_details')
    text = ' '.join(x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)
                    for x in (payload.get('last_assistant_message'), details) if x)
    return ANSI_RE.sub('', text)


def manager_fail_path(s):
    return os.path.join(STATE_DIR, 'supervisor', f'mgrfail-{s}.json')


def manager_fail(s):
    """The open reply-failure mark of manager tab `s` ({error, raw, ts, n, since, net}), or None. A file of its own
    per tab, not the queue: the hook writes it while the supervisor holds the queue lock."""
    try:
        with open(manager_fail_path(s)) as f:
            m = json.load(f)
    except (OSError, ValueError):
        return None
    return m if isinstance(m, dict) else None


def _is_manager_tab(s):
    try:
        with open(os.path.join(STATE_DIR, 'supervisor', 'queue.json')) as f:
            q = json.load(f)
        from nightlane import supervisor
        return isinstance(q, dict) and supervisor.is_manager(q, s)
    except Exception:
        return False


def manager_stopfail(s, payload):
    """16 Dec: a reply in a registered manager tab ended on an API/network error. Mark it (n = failures in a row, as
    `stopfail` for lanes) so the supervisor resumes the manager within minutes instead of at the next idle nudge.
    Billing / sign-in / usage limits are marked too (`blocking`): the supervisor alerts them and types nothing; a
    usage limit with a readable reset also keeps `until`, when the supervisor drops the mark."""
    if not s or not _is_manager_tab(s):
        return 0
    err = str(payload.get('error') or '') or '?'
    text = _stopfail_text(payload)
    old = manager_fail(s) or {}
    nowts = int(time.time())
    n = int(old.get('n') or 0) + 1
    try:
        from nightlane import netcheck
        net = netcheck.path_from_env()
    except Exception:
        net = None
    mark = {'error': err, 'raw': text[:300], 'ts': nowts, 'n': n, 'since': old.get('since') or nowts, 'net': net,
            'blocking': err in BLOCKING_ERRORS or err == 'rate_limit'}
    if err == 'rate_limit' and not HARD_STOP_RE.search(text):  # a usage limit resets: the supervisor drops the mark
        at, _kind = parse_reset(text)                            # then, and the idle nudge takes the tab back;
        mark['until'] = int(at.timestamp()) if at else nowts + LIMIT_FALLBACK_SECS  # unreadable: the lanes' fallback
    path = manager_fail_path(s)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=os.path.basename(path) + '.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(mark, f)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return 0


def clear_manager_fail(s, why):
    """Real work in a manager tab (a tool use) ends its run of failed replies."""
    m = manager_fail(s)
    if m is None:
        return
    try:
        os.unlink(manager_fail_path(s))
    except OSError:
        return
    try:
        from nightlane import supervisor
        supervisor.slog(f"manager {s}: reply failures over: {why} (after {m.get('n') or '?'} in a row)")
    except Exception:
        pass


def hook_stopfail(payload):
    s = surface()
    st = load(s)
    if not st or st.get('status') not in LIVE:
        return manager_stopfail(s, payload)  # no live lane here: a manager tab is resumed too
    err = str(payload.get('error') or '')
    text = _stopfail_text(payload)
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
    # any other failure (a proxy that refused the tunnel, a server error) ended the reply and left the tab idle: it
    # is marked, so the supervisor resumes the lane within minutes, not after its 50-min silence check (12 Dec: a lane
    # lost 3 h to three proxy failures, each one sitting until the silence check). `n` counts the failures in a row:
    # real work (a tool use) clears the mark.
    old = st.get('stopfail') if isinstance(st.get('stopfail'), dict) else {}
    nowts = int(time.time())
    n = int(old.get('n') or 0) + 1
    # `mono`: the supervisor's wait before the next try counts awake time only (the monotonic clock stops while the Mac
    # sleeps; 16 Dec: a reply that died as the lid closed was not resumed for 2 h)
    st['stopfail'] = {'error': err or '?', 'raw': text[:300], 'ts': nowts, 'n': n, 'since': old.get('since') or nowts,
                     'cycle_started': st.get('cycle_started'), 'slept': old.get('slept') or 0,
                     'mono': round(mono_now(), 1)}
    save(st, s)
    log(f'StopFailure {err or "?"} (failure {n} in a row; the supervisor resumes the lane in minutes): {text[:200]}', s)
    event('stall', st, s, f'reply failed ({err or "?"}, {n} in a row): {text[:120]}')
    return 0


DEAD_MIN = 60  # a dead turn shorter than this does not move the deadline


def shift_deadline(st, secs):
    """Move `st`'s deadline later by `secs` (in place): time the lane could not work (the Mac asleep, a reply dead on
    an API error) must not use up its window. The new deadline (datetime), or None when there is none to move."""
    if not st.get('deadline') or secs <= 0:
        return None
    new = dt.datetime.fromisoformat(st['deadline']) + dt.timedelta(seconds=int(secs))
    st['deadline'] = new.isoformat(timespec='seconds')
    awake_again(st)
    return new


def awake_again(st):
    """The deadline of a working lane moved: its caffeinate was set for the old one and would let the Mac idle-sleep
    through the time the lane just got back (review R5). A paused lane gets it again at unpause."""
    if st.get('status') in ('running', 'stalled'):
        keep_awake(st)


def clear_attention(s, why, work=False):
    """The session moved again (a prompt or a tool use) → the attention / limit episode is over. Real work (`work`:
    a tool or subagent ran, not just a prompt typed) also ends a run of failed replies (`stopfail`)."""
    try:
        st = load(s)
        sf = work and st and st.get('stopfail')
        if not st or not (st.get('attention') or st.get('limit') or sf):
            return
        if sf:
            st.pop('stopfail', None)
            log(f"reply failures over: {why} (after {sf.get('n') if isinstance(sf, dict) else '?'} in a row)", s)
            # the reply sat dead from the first failure until now: that time goes back on the deadline (12 Dec: lanes
            # dead 1-9 h on a proxy outage were revived past their deadline and finished with units open)
            lost = (time.time() - (sf.get('since') or time.time()) - (sf.get('slept') or 0)) if isinstance(sf, dict) else 0
            new = shift_deadline(st, lost) if lost >= DEAD_MIN and st.get('status') in LIVE else None
            if new:
                save(st, s)
                log(f"deadline moved to {new:%H:%M} ({int(lost // 60)} min lost to {sf.get('error') or '?'})", s)
        was = {k: st.pop(k) for k in ('attention', 'limit') if st.get(k)}
        save(st, s)
        if not was:
            return
        for k, v in was.items():  # after the pop, so the sidebar paints the cleared state
            event(k, st, s, f"cleared ({why}; was {v.get('kind')})")
        log(f'attention/limit cleared: {why}', s)
    except Exception:
        pass


def heartbeat(s, payload):
    """Every hook on a live lane stamps `heartbeat` (epoch) — liveness for the supervisor and the dashboard — and
    the agent's session id (`recover` relaunches exactly that session; a /clear gives a new id, newest wins)."""
    try:
        st = load(s)
        if not st or st.get('status') not in ('running', 'stalled', 'paused'):
            return
        st['heartbeat'] = int(time.time())
        sid = payload.get('session_id')
        if sid and isinstance(sid, str):
            st['agent_session'] = sid
        tp = payload.get('transcript_path')
        if tp and isinstance(tp, str):
            st['transcript_path'] = tp  # turnlog: what the reply is doing when the screen cannot tell
        from nightlane import netcheck  # the hook runs in the agent's environment: its proxy and API host
        st['net'] = netcheck.path_from_env()  # (never credentials), probed by the supervisor while it retries
        ensure_repo(st, payload.get('cwd'))
        save(st, s)
    except Exception:
        pass


# The env keys a lane's tab gets from nightlane (`run` tab_command, worktree.dep_export) — recover sets them again
LAUNCH_ENV_KEYS = ('NIGHTLANE_BACKEND', 'CLAUDE_CODE_RETRY_WATCHDOG', 'NIGHTLANE_RUN', 'NIGHTLANE_PERMISSION_MODE',
                   'VIRTUAL_ENV', 'CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION')


def launch_record(cwd=None, env=None):
    """What `recover` needs to start this lane's agent again in its tab: {cwd, env, permission_mode, agent}.
    Only the keys nightlane itself sets (never the whole env); PATH is rebuilt from VIRTUAL_ENV."""
    env = os.environ if env is None else env
    agent_cmd = env.get('NIGHTLANE_AGENT_CMD') or _cfg('NIGHTLANE_AGENT_CMD') or 'claude'
    try:
        agent = os.path.basename(shlex.split(agent_cmd)[0])
    except (ValueError, IndexError):
        agent = 'claude'
    return {'cwd': cwd or os.getcwd(), 'env': {k: env[k] for k in LAUNCH_ENV_KEYS if env.get(k)},
            'permission_mode': env.get('NIGHTLANE_PERMISSION_MODE') or None, 'agent': agent}


def manager_session(s, payload):
    """A hook in a registered manager tab stores its session id in the supervisor queue (written only on a
    change, under the queue lock), so `recover` can relaunch that manager with `claude --resume <id>`: a per-repo
    manager's in its own `managers[repo]['session']`, the older single registration's (`manager_surface`) in the
    top-level `manager_session` as before. 21 Dec: only the tab registered last had its session kept."""
    sid = payload.get('session_id')
    if not sid or not isinstance(sid, str):
        return
    try:
        with open(os.path.join(STATE_DIR, 'supervisor', 'queue.json')) as f:
            q = json.load(f)
    except (OSError, ValueError):
        return

    def stale(q):
        regs = q.get('managers') if isinstance(q.get('managers'), dict) else {}
        own = [m for m in regs.values() if isinstance(m, dict) and m.get('surface') == s and m.get('session') != sid]
        return own, q.get('manager_surface') == s and q.get('manager_session') != sid

    if not isinstance(q, dict) or not any(stale(q)):
        return
    try:
        from nightlane import supervisor
        with supervisor.queue_locked() as q:
            own, top = stale(q)
            for m in own:
                m['session'] = sid
            if top:
                q['manager_session'] = sid
    except Exception:
        pass


# ---------------------------------------------------------------- CLI
HOOKS = {'hook-stop': hook_stop, 'hook-prompt': hook_prompt, 'hook-agent': hook_agent, 'hook-bash': hook_bash,
         'hook-message': hook_message, 'hook-subagent': hook_subagent,
         'hook-tool': lambda p: 0,
         'hook-notify': hook_notify, 'hook-stopfail': hook_stopfail}
GUARD_HOOKS = ('hook-bash', 'hook-message')  # they deny a `git push` / a SendMessage: they hold for every session


def unattended_session(env=None):
    """The Claude Code session that fired this hook has no person at it: `claude -p` or the Agent SDK. Claude Code
    gives its hooks and tools CLAUDE_CODE_SESSION_ATTENDED=1 in an interactive session and 0 otherwise; without it
    (an older Claude Code), CLAUDE_CODE_ENTRYPOINT=sdk-… still names a print / SDK session."""
    env = os.environ if env is None else env
    att = (env.get('CLAUDE_CODE_SESSION_ATTENDED') or '').strip()
    if att in ('0', '1'):
        return att == '0'
    return (env.get('CLAUDE_CODE_ENTRYPOINT') or '').startswith('sdk-')


def nested_session(env=None):
    """This hook comes from a session with no person at it that runs inside a tab: a lane's script or test ran
    `claude -p` in the tab's tool shell, which hands the tab's id down. It is not the tab's own agent. A headless or
    claude-bg lane's agent has no person at it by design; nightlane starts it with NIGHTLANE_HEADLESS=1, and it is
    the lane."""
    env = os.environ if env is None else env
    return env.get('NIGHTLANE_HEADLESS') != '1' and unattended_session(env)


def stamp_heartbeat(s):
    """Only a live lane's `heartbeat` time (see heartbeat): the lane is working, but the session that fired the hook
    is one nested in its tab, so its id and transcript are not the agent's."""
    try:
        st = load(s)
        if st and st.get('status') in ('running', 'stalled', 'paused'):
            st['heartbeat'] = int(time.time())
            save(st, s)
    except Exception:
        pass


def type_cmd(argv):
    """`type <backend> <surface> clear|paste [text]` — the spawn script's one way into the tab. 0 = typed,
    1 = refused, 3 = the backend does not answer, 4 = the tab is gone, 5 = only a shell is left in the tab
    (the agent died, e.g. a terminal crash — a prompt typed there would run as a shell command)."""
    if len(argv) < 3:
        return 2
    name, target, what = argv[0], argv[1], argv[2]
    if what not in ('clear', 'paste') or (what == 'paste' and len(argv) < 4):
        return 2
    st = load(target)  # the lane's recorded backend + socket win (a spawn may run outside the tab's env)
    why = type_refused(st, os.environ.get('NIGHTLANE_SPAWN'))
    if why:  # nothing types into a stopped lane's tab, not even an old spawn script or a hand-run `type`
        print(f'not typing into {target}: {why}', file=sys.stderr)
        return 1
    if backends:
        b = backends.for_lane(st) if isinstance(st, dict) and st.get('backend') else backends.get(name)
    else:
        b = backend()
    if _agent_state(b, target) == 'shell':  # never type a prompt into a bare shell
        log(f'not typing into {target}: only a shell runs in that tab (the agent is gone) — '
            '`nightlane recover` restarts it', target)
        return 5
    lane = st if isinstance(st, dict) and st.get('goal') else None
    if what == 'clear':
        ok = b.send_text(target, '/clear', submit=True)
    else:
        token = os.environ.get('NIGHTLANE_SPAWN') or (lane or {}).get('spawn') or '-'
        own = _own_draft(b, target, lane, argv[3], token) if lane and backends else None
        if own and lane.get('lost_enter') == token:  # one Enter per spawn: never a loop of Enters
            log(f"not typing into {target}: the lost Enter of nightlane's own prompt did not take — the prompt "
                'still holds it; refused as a draft', target)
            return 1
        # Every write after the Enter/paste goes through _patch_lane (a fresh read): the keystroke submits the prompt,
        # the UserPromptSubmit hook acks it in the lane state, and saving our copy from before it would wipe that ack
        # → the spawn script saw no ack, pasted the prompt a second time or marked the lane stalled (review R1/R2).
        if own:
            ok = b.send_key(target, 'enter')
            if ok:
                lane = _patch_lane(target, lost_enter=token) or lane
                log(f"{target}: sent the lost Enter of nightlane's own prompt (it sat unsent in the prompt)", target)
                event('lost-enter', lane, target, 'sent the lost Enter of our own pasted prompt')
        else:
            ok = b.paste(target, argv[3])
            if ok and lane:  # what we pasted: a later attempt can tell our unsent text from the owner's
                lane = _patch_lane(target, pasted={'text': argv[3], 'at': time.time(), 'spawn': token}) or lane
    down = None if ok else getattr(b, 'down', None)
    if down:  # 3 = the backend itself is not answering → the spawn script waits, no stall retry is spent
        msg = backend_down_text(b.name, down)
        if lane:
            set_attention(lane, target, 'backend', msg)
        else:
            print(msg, file=sys.stderr)
        return 3
    if ok and lane and (lane.get('attention') or {}).get('kind') == 'backend':
        lane = _patch_lane(target, attention=None) or lane
        log(f'{b.name} answers again — the lane goes on', target)
        event('attention', lane, target, f'cleared ({b.name} answers again)')
    if not ok and b.tab_exists(target) is False:  # the tab was closed → the typer is done, not refused
        log(f'not typing into {target}: its tab is gone', target)
        return 4
    return 0 if ok else 1


def _patch_lane(target, **changes):
    """Re-read lane `target`'s state, apply `changes` (None removes the key), save it, return it (None = no lane
    any more). For writes after a keystroke into the tab: the hooks it fires write the same file meanwhile."""
    st = load(target)
    if not isinstance(st, dict) or not st.get('goal'):
        return None
    for k, v in changes.items():
        if v is None:
            st.pop(k, None)
        else:
            st[k] = v
    save(st, target)
    return st


LOST_ENTER_MARKER_AGE = 15 * 60  # a `[Pasted text #N]` marker is ours only this soon after our own paste


def _own_draft(b, target, lane, text, token=None):
    """True when the draft in the tab's prompt is nightlane's own pasted text whose Enter got lost (14 Dec: the
    paste landed, the Enter did not, every retry was refused as 'draft in prompt' until the typer gave up): the
    text, or its start wrapped over lines, or a `[Pasted text #N]` marker right after our paste with our line
    count. Anything else — the owner's typing, a dialog, an unreadable screen — is not ours (False).

    A marker hides its text, so it is never proof by itself (review R3): it counts only when THIS spawn (`token`)
    made the last paste and the prompt hook has not acked it yet. Once acked, our paste went through, and a marker
    seen later is a paste of the owner's."""
    try:
        screen = b.read_screen(target)
    except Exception:  # noqa: BLE001 — cannot tell = the owner's (today's behaviour)
        return False
    if not isinstance(screen, str) or backends.screen_dialog(screen):
        return False
    draft = backends.screen_draft_text(screen)
    if not draft:
        return False
    pasted = lane.get('pasted') if isinstance(lane.get('pasted'), dict) else {}
    texts = [t for t in (text, pasted.get('text')) if isinstance(t, str) and t]
    if any(backends.draft_is_start_of(draft, t) for t in texts):
        return True
    m = backends.PASTED_MARKER_RE.match(draft)
    if not m or not pasted.get('text') or not isinstance(pasted.get('at'), (int, float)):
        return False
    if not token or pasted.get('spawn') != token:  # an older spawn's paste (or one from before R3): not proof
        return False
    if lane.get('ack') and lane.get('ack') == token.rsplit(':', 1)[0]:  # our paste was submitted and acked
        return False
    if time.time() - pasted['at'] > LOST_ENTER_MARKER_AGE:
        return False
    return abs(int(m.group(1) or 0) - pasted['text'].count('\n')) <= 1


def _agent_state(b, target):
    """b.agent_state(target), None when the backend has no such method or it fails."""
    try:
        return b.agent_state(target)
    except Exception:
        return None


def type_refused(st, token=None):
    """Why `type` must not type into this lane's tab (None = go ahead). A finished/stopped or quarantined lane
    takes no prompts; only its own final summary spawn may (the spawn token made after finish, passed by the
    spawn script as $NIGHTLANE_SPAWN). No lane in the tab = nothing to protect."""
    if not isinstance(st, dict) or not st.get('goal'):
        return None
    if st.get('status') == 'finished':
        if token and token == st.get('spawn') and token.split(':')[2:3] == ['finished']:
            return None
        return (f"that lane has finished ({st.get('finished_reason') or 'stopped'}) and takes no more prompts "
                '— nothing typed')
    if st.get('status') == 'quarantined':
        return (f"that lane is quarantined ({(st.get('quarantined') or {}).get('reason') or 'too many restarts'}) "
                '— nothing typed; `nightlane resume` in its tab lifts that')
    return None


def backend_down_text(name, why):
    """The one sentence for a terminal program that does not answer (lane log, status, needs-you)."""
    return (f'{name} is not answering ({why}) — the lane waits; restart {name} or move the lane to '
            '--backend headless')


def start_parser():
    """`nightlane start`'s arguments (a test parses the first prompt's command with it)."""
    import argparse
    p = Parser(prog='nightlane start')
    add_limit_args(p)
    p.add_argument('--backend', choices=backends.names() if backends else ('cmux',), default=None,
                   help='the terminal hosting this tab (default: auto-detect, cmux, then herdr, then tmux)')
    p.add_argument('--allow-push', action='store_true', help='let the lane `git push` (the guard blocks it)')
    p.add_argument('--pr', action='store_true', help='open a draft PR at the end (nightlane pushes, not the agent)')
    p.add_argument('--no-baseline', action='store_true',
                   help="don't run the goal's Verify-all once at the start to learn which tests already fail")
    add_budget_args(p)
    from nightlane import review
    review.add_args(p)
    return p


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
        # A finished/stopped lane takes no more prompts — only its own final summary spawn (made after finish)
        if current and st.get('status') == 'finished' and tok.split(':')[2:3] != ['finished']:
            current = False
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
        # A finished lane's only spawn is its final summary — name it (the 1 Dec humanize log said "resume"),
        # record a give-up so the supervisor may still close the tab, and send no stall alert: the lane is done and
        # its finish notice already went out
        summary = st.get('status') == 'finished'
        if cmd == 'gaveup':
            if summary:
                st['summary_gaveup_at'] = time.time()
                save(st, sid)
                log('SUMMARY GAVE UP: the summary prompt never reached the session after the retries; '
                    'the lane is finished, the tab may be closed', sid)
                event('stall', st, sid, 'the summary prompt gave up after the stall retries')
                return 0
            log('STALLED — GAVE UP after the stall retries; `nightlane.py resume` in the tab continues', sid)
            event('stall', st, sid, 'gave up after the stall retries')
            notify(t('core.gaveup', goal=os.path.basename(st['goal']), cycle=st['cycle']), st)
            return 0
        if st.get('status') == 'running':
            release_awake(st)
            st['status'] = 'stalled'
            save(st, sid)
        what = 'summary' if summary else 'resume'
        event('stall', st, sid, f'the {what} prompt never reached the session')
        log(f'STALLED: the {what} prompt never reached the session (tab asleep / draft / dialog) — retrying with a longer wait', sid)
        if not summary:
            notify(t('core.stalled', goal=os.path.basename(st['goal']), cycle=st['cycle']), st)
        return 0
    if cmd == 'rules-end':  # hook_stop's detached tick checks, then the rest of the cycle end
        sid = argv[1] if len(argv) > 1 else s
        with rules_end_lock(sid) as rl:
            try:
                fcntl.flock(rl, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return 0  # one already runs: it takes the pending end over when its checks are done
            return rules_end(sid, rl)
    if cmd == 'status':  # unknown flags are refused; outside a tab there is no "this tab"
        bad = [x for x in argv[1:] if x not in STATUS_FLAGS]
        if bad:
            import difflib
            close = difflib.get_close_matches(bad[0], STATUS_FLAGS, n=1, cutoff=0.5)
            print(f"nightlane status: unknown option {bad[0]!r}" + (f', did you mean {close[0]}?' if close else '')
                  + ' (nightlane status --help)', file=sys.stderr)
            return 2
        if not s and '--json' in argv[1:] and '--all' not in argv[1:]:
            print('nightlane status --json shows one lane: run it in that lane\'s terminal tab, or '
                  'NIGHTLANE_LANE=<lane> nightlane status --json (lanes: nightlane status)', file=sys.stderr)
            return 2
        if not s:
            argv = ['status', '--all'] + [x for x in argv[1:] if x == '--old']
    if cmd == 'status' and '--all' in argv[1:]:
        import glob
        live, done, broken = [], [], []
        slot_waiters = _slot_waiters()  # read the slot folder once for every row
        def build_row(f, st, day, waits):  # the expensive part (units_label audits git): only for rows that print
            cyc = f"cycle {st.get('cycle', '?')}/{st.get('max_cycles', '?')}"
            from nightlane.land import landed_text  # "landed into <base> at <sha>"
            from nightlane.decide import current_reason, LANDED_WITH  # a settled "needs you" is not said again
            why, ld = current_reason(st), landed_text(st)
            if ld and why.startswith(LANDED_WITH):  # one phrase: "landed into main at <sha> with U3 open"
                why, ld = ld + ' ' + why[len('landed '):], ''
            tail = ' · '.join(x for x in (doing_text(st, short=True), why, ld, bg_watch(st)) if x)
            tail = ' · '.join(x for x in (waits,
                                          long_turn_text(os.path.basename(f)[:-5], st),
                                          failed_reply_text(os.path.basename(f)[:-5], st), tail) if x)
            row = (f"{st['status']:9} {units_label(st['goal'], st):24} {cyc:12} last {lane_age_min(f):>4} min ago  "
                   f"{os.path.basename(str(st['goal']))}  {tail}".rstrip())
            if day and day not in row:
                row += f' · waits until {day}'
            return row

        for n, f in enumerate(glob.glob(os.path.join(STATE_DIR, '*.json'))):
            try:  # one malformed / half-written / foreign json must not hide the other lanes
                with open(f) as fh:
                    st = json.load(fh)
                if not isinstance(st, dict) or 'status' not in st or 'goal' not in st:
                    continue  # not a lane file (supervisor data, partial write)
                seen = os.path.getmtime(f[:-5] + '.log') if os.path.exists(f[:-5] + '.log') else os.path.getmtime(f)
                waits = slot_wait_text(os.path.basename(f)[:-5], st, slot_waiters)
                from nightlane.decide import parked_until  # parked on a date still ahead: listed until that date
                day = parked_until(st)
                # a finished lane parked on a date ahead, or whose land check waits for a test slot now, is never
                # folded into the "+N older" line however old it is (R7: its wait showed only with --old)
                (live if st['status'] in LIVE + HELD else done).append((seen, (f, st, day, waits), bool(day or waits), n))
            except (OSError, ValueError, TypeError) as e:
                broken.append((n, f"{'broken':9} {os.path.basename(f)}: {type(e).__name__}"))
        # Live and held lanes first (oldest first), then the newest finished ones; history folds into one line
        live.sort(key=lambda x: x[0])
        done.sort(key=lambda x: -x[0])

        def built(d):  # the row of a record that prints; one whose row can't be built is listed as broken
            try:
                return build_row(*d[1])
            except (OSError, ValueError, TypeError) as e:
                broken.append((d[3], f"{'broken':9} {os.path.basename(d[1][0])}: {type(e).__name__}"))
        live_rows = [r for r in map(built, live) if r is not None]
        keep_rows, old = [], 0
        for d in done:  # only rows that built count toward the STATUS_FINISHED_SHOWN kept (a broken one never did)
            if '--old' in argv or d[2] or (len(keep_rows) < STATUS_FINISHED_SHOWN
                                           and time.time() - d[0] <= STATUS_RECENT):
                r = built(d)
                if r is not None:
                    keep_rows.append(r)
            else:
                old += 1
        broken = [b for _, b in sorted(broken)]  # in glob order, a file that won't parse and a row that won't build
        try:  # a tab `run` opened whose lane never wrote its file (shown with the live lanes: it needs a look)
            from nightlane import run as _run
            nostart = _run.failed_start_rows()
        except Exception:
            nostart = []
        rows = live_rows + nostart + keep_rows + broken
        print('\n'.join(rows) if rows else 'no lanes in the last 48 h — start one: nightlane "<task>"')
        if live_rows:  # the live rows printed (a live record listed as broken never brought it)
            down = supervisor_down()
            if down:
                print(down)
        for line in kept_tab_lines():  # R3: the finished tabs the close rule keeps open, and why
            print(line)
        if old:
            print(f"(+{old} older finished lane{'' if old == 1 else 's'}: nightlane status --all --old)")
        return 0
    if cmd == 'report':  # U12 morning report, read-only, works outside cmux too
        import argparse
        from nightlane import report
        p = Parser(prog='nightlane report')
        p.add_argument('--since', default='12h', help='a duration: 12h, 90m (default 12h)')
        p.add_argument('--notify', '--telegram', dest='telegram', action='store_true',
                       help='also send it as one message to every configured notifier')
        p.add_argument('--lang', choices=('en', 'tr'), default=config.lang() if config else 'en',
                       help='the language of the report (default: [lang] in the config, else en)')
        p.add_argument('--json', action='store_true', help='the raw report data as JSON')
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
        reps = report.build(STATE_DIR, since=secs, lane=a.lane)  # builds only the lanes --lane picks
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
        if nested_session():
            # 19 Dec 18:17: a lane's own script ran `claude -p` in the lane tab's tool shell. That session's hooks carry
            # the tab's id (CMUX_SURFACE_ID is handed down), so its first prompt read as the owner typing and paused
            # the lane. It is work the tab's agent runs, not the tab: the push and message guards still hold for it,
            # and it stamps the lane's heartbeat (the lane is working). It never pauses or nudges the lane, ends a
            # cycle, blocks the lane on its own API errors, or becomes the tab's, the lane's or the manager's session.
            if cmd in GUARD_HOOKS:
                return HOOKS[cmd](payload)
            stamp_heartbeat(s)
            return 0
        if cmd in ('hook-prompt', 'hook-agent', 'hook-bash', 'hook-tool'):
            clear_attention(s, f"{cmd[5:]} {payload.get('tool_name') or ''}".strip(), work=cmd != 'hook-prompt')
            if cmd != 'hook-prompt':
                clear_manager_fail(s, f"{cmd[5:]} {payload.get('tool_name') or ''}".strip())
        if cmd != 'hook-subagent':
            note_tab_session(s, cmd, payload)  # before the hook's own work: an error there must not lose a sent prompt
        rc = HOOKS[cmd](payload)
        if cmd != 'hook-subagent':  # a fork's end after the reply: not the session moving (its id may be the fork's)
            heartbeat(s, payload)
            manager_session(s, payload)
        return rc
    if not s:
        print('nightlane needs a terminal tab it can type into: run it inside cmux ($CMUX_SURFACE_ID), herdr ($HERDR_PANE_ID) or tmux ($TMUX_PANE)')
        return 2
    if cmd == 'start':
        a = start_parser().parse_args(argv[1:])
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
            deadline = deadline_from(a.until or DEFAULT_UNTIL)
        goal = os.path.abspath(a.goal)
        if not os.path.exists(goal):
            print(f'goal file missing: {goal}')
            return 2
        old = load(s)
        if old and old.get('status') in LIVE + HELD:
            print(f"already running: {old['goal']} (cycle {old['cycle']}) — `nightlane.py stop` first")
            return 1
        hit = lane_in_the_way(goal, os.getcwd(), me=s)
        if hit:
            print(lane_in_the_way_text(hit))
            return 2
        progress = re.sub(r'\.md$', '', goal) + '-PROGRESS.md'
        if not os.path.exists(progress):
            with open(progress, 'w') as f:
                f.write(f'# Nightlane progress — {os.path.basename(goal)}\n\n')
        st = {'status': 'running', 'goal': goal, 'progress': progress, 'cycle': 1, 'max_cycles': a.max_cycles,
              'max_agents': a.max_agents, 'agents_this_cycle': 0, 'started': now().isoformat(timespec='seconds'),
              'deadline': deadline.isoformat(timespec='seconds'), 'surface': s,
              'cycle_started': time.time()}
        st['window'] = int((deadline - now()).total_seconds())  # a revive past the deadline gets this span again
        bk_name = backends.resolve(a.backend) if backends else 'cmux'
        st['backend'] = bk_name  # the supervisor reaches this lane through the backend it started on
        if bk_name == 'tmux':
            from nightlane.backends.tmux import socket_from_env
            st['backend_socket'] = socket_from_env()  # the supervisor runs outside tmux: it needs the server path
            st['workspace'] = s  # the pill lives on the pane itself
        elif bk_name == 'herdr':
            from nightlane.backends.herdr import socket_from_env as herdr_socket
            st['backend_socket'] = herdr_socket()  # None = the default socket, resolved per call
            st['workspace'] = s
        else:
            st['workspace'] = os.environ.get('CMUX_WORKSPACE_ID') or None  # the supervisor's readiness probe
            from nightlane.backends import cmux_split
            if cmux_split.lane(s):  # opened beside the manager, in its workspace
                st['shares_workspace'] = True
        if a.allow_push:
            st['allow_push'] = True
        if getattr(a, 'pr', False):
            st['pr'] = True
        set_caps(st, a)  # tab lanes measure tokens (transcripts carry no price)
        from nightlane import review
        review.remember_args(st, a)  # --no-review / --review-model ([lane] review_agent is headless only)
        if os.environ.get('NIGHTLANE_RUN') == '1':  # launched by `nightlane run`, which knows the flags
            st['launcher'] = 'run'
            st['permission_mode'] = os.environ.get('NIGHTLANE_PERMISSION_MODE') or None
        from nightlane import launcher
        launcher.record(st)  # the tab that ran `nightlane run` hears how this lane ends
        st['launch'] = launch_record()  # what `recover` needs to start the agent again after a crash
        st['repo'] = repo_root(os.getcwd())
        st['start_sha'] = head_sha(st['repo']) if st['repo'] else None
        record_branch(st)
        carried = carry_lane_start(st, lane_for_goal(goal))  # before save(): the newest record is the earlier run
        note_base(st)
        st['start_units'] = units_done(goal)
        st['start_next'] = progress_next(progress)
        st['heartbeat'] = int(time.time())
        rules_snapshot(st)  # ticks already there at the start are not this lane's to check
        from nightlane import baseline  # what already failed before this lane, run in the background
        base_line = baseline.begin(st, s, STATE_DIR, no_flag=a.no_baseline)
        keep_awake(st)
        save(st, s)
        log(f'START goal={goal} for={a.for_ or "-"} until={st["deadline"]} cycles={a.max_cycles} agents={a.max_agents}', s)
        event('start', st, s, f"{os.path.basename(goal)} until {st['deadline'][11:16]} repo={st['repo'] or '-'} "
                              f"sha={(st['start_sha'] or '-')[:12]}")
        if carried:
            log(f'the lane started at {carried[:12]} in an earlier run on this branch: its commits since are its own', s)
        from nightlane import init  # a project wired by an older nightlane gets the hooks added since
        for root in dict.fromkeys(r for r in (os.getcwd(), st['repo']) if r):
            found = init.top_up(root)
            if found:
                log(init.top_up_line(found), s)
                from nightlane import supervisor
                supervisor.slog(init.top_up_line(found))  # where the other paths say it (ensure, run, manager)
        if st.get('max_cost_usd'):
            print('note: --max-cost is not enforced in a tab lane (Claude Code transcripts carry no price); '
                  'use --max-tokens, or a headless lane')
        print(f'nightlane running in this tab until {st["deadline"][11:16]}, ≤{a.max_cycles} cycles, '
              f'≤{a.max_agents} subagents/cycle{caps_text(st)}. Progress: {progress}\n{rules(st)}')
        if base_line:
            print(base_line)
        news = base_news(st)
        if news:
            print(news)
        ensure_supervisor()
        print(t('go.hint'))  # the start's last line says where to talk to nightlane
        return 0
    if cmd == 'resume':  # stalled run → back to running, re-send the resume prompt
        st = load(s)
        if not st or st['status'] not in ('stalled', 'running') + HELD:
            print('nothing to resume in this tab')
            return 1
        gone = nothing_to_run(st)
        if gone:  # every revive path (answer, supervisor wake, crash recovery) comes through here
            log(f'RESUME refused: {gone[0]} {gone[1]}', s)
            print(f'nothing to resume: the lane already landed at {gone[1][:7] or "?"} — start a new lane for more work'
                  if gone[0] == 'landed' else
                  f'nothing to resume: its worktree {gone[1]} is gone — start a new lane for more work')
            return 1
        if st['status'] == 'blocked':
            log(f"UNBLOCKED by command (was {(st.get('blocked') or {}).get('error')})", s)
            st.pop('blocked', None)
            st.pop('blocked_from', None)
        if st['status'] == 'quarantined':
            log(f"UNQUARANTINED by command (was {(st.get('quarantined') or {}).get('reason')})", s)
            st.pop('quarantined', None)
        st['status'] = 'running'
        fresh_window(st, s, 'by command')
        keep_awake(st)
        save(st, s)
        log(f"RESUME by command at cycle {st['cycle']}", s)
        event('resume', st, s, 'by command')
        prompt = None
        crash = os.environ.get(CRASH_ENV)
        if crash and cycle_in_flight(st):
            try:
                prompt = resume_prompt(st) + ' ' + crash_note(st, float(crash))
                log(f"RESUME after a terminal crash: cycle {st['cycle']} was cut mid-way — the prompt says so", s)
            except ValueError:
                prompt = None
        spawn_next_cycle(st, s, prompt)
        print(f"resuming cycle {st['cycle']}" + (' — headless: run the same `nightlane headless <goal>` command if '
                                                  'its runner is gone' if st.get('backend') == 'headless' else ''))
        return 0
    if cmd == 'pause':
        st = load(s)
        if not st or st.get('status') not in ('running', 'stalled'):
            print(('nothing to pause: no lane runs in this tab' + elsewhere_hint('pause')) if not st else
                  'already paused — nightlane unpause continues' if st.get('status') == 'paused' else
                  f"nothing to pause: the lane in this tab is {st.get('status')}")
            return 1
        pause_lane(st, s)
        print(f"nightlane paused at cycle {st['cycle']} — nightlane unpause continues, nightlane stop ends it")
        return 0
    if cmd == 'unpause':
        st = load(s)
        if not st or st.get('status') != 'paused':
            print(('nothing to unpause: no lane runs in this tab' + elsewhere_hint('unpause')) if not st else
                  f"nothing to unpause: the lane in this tab is {st.get('status')}, not paused")
            return 1
        end = st.pop('paused_end', None)
        took = st.pop('owner_took', None)
        st.pop('owner_turns', None)
        st.pop('paused_from', None)
        st['status'] = 'running'
        log(f"UNPAUSED at cycle {st['cycle']}" + (f' (cycle ended {end} while paused)' if end else ''), s)
        event('pause', st, s, 'unpaused')
        if end != 'DONE':
            fresh_window(st, s, 'by unpause')
        if end == 'DONE':
            finish(st, s, done_reason(st), summarize=True)
        elif end == 'CONTINUE':
            why = budget_left(st)
            if why:
                finish(st, s, why, summarize=not why.startswith(NO_SUMMARY))
            else:
                keep_awake(st)
                st['cycle'] += 1
                st['agents_this_cycle'] = 0
                save(st, s)
                log(f"cycle {st['cycle']} scheduled (/clear + resume) after unpause", s)
                spawn_next_cycle(st, s)
        elif took:  # the owner talked in the tab: the cycle they cut into runs again from a fresh /clear
            keep_awake(st)
            st['agents_this_cycle'] = 0
            save(st, s)
            log(f"cycle {st['cycle']} scheduled (/clear + resume) after the owner's chat in the tab", s)
            spawn_next_cycle(st, s)
        else:
            keep_awake(st)
            save(st, s)
        print(f"nightlane unpaused: {st['status']} at cycle {st['cycle']}"
              + (' — nightlane status shows it' if st['status'] in LIVE else ' — nightlane report shows what it did'))
        return 0
    if cmd == 'stop':
        st = load(s)
        if st and st.get('status') in LIVE + HELD:
            was = st.get('status')
            finish(st, s, 'stopped by command')
            print(f"nightlane stopped at cycle {st.get('cycle', '?')} — nightlane report shows what it did")
            said = end_agent(st, s, was)
            if said:
                log(said, s)
                print(said)
        elif st:
            print(f"nothing to stop: the lane in this tab already ended ({st.get('status')}) — nightlane report "
                  'shows what it did')
        else:
            print('nothing to stop: no lane runs in this tab' + elsewhere_hint('stop'))
        return 0
    st = load(s)
    if not st:
        print('nothing running: no lane runs in this tab' + elsewhere_hint('status'))
    elif cmd == 'status' and '--json' in argv[1:]:
        print(json.dumps(st, indent=1))
    else:  # units first, cycles as a detail; --json for the raw state
        goal = str(st.get('goal', '?'))
        print(status_line(st))
        waiting = slot_wait_text(s, st)
        if waiting:  # a run of the lane queued behind other suites: not stuck (16 Dec)
            print(waiting)
        stuck = long_turn_text(s, st)
        if stuck:
            print(stuck)
        failed = failed_reply_text(s, st)
        if failed:  # the tab sits at its prompt after an API error: when nightlane tries again
            print(failed)
        doing = doing_text(st)
        if doing:  # the check phase (Verify-all) or a wait looked like a stuck lane
            print(f'doing: {doing}')
        if bg_watch(st):  # the cycle is a background session; this is how to watch it
            print(t('lane.bg_watch', sid=st['bg_session'], cmd=bg_watch(st)))
        print(f'goal: {_short_goal(goal)}')
        att = st.get('attention') if st.get('status') in LIVE else None
        if isinstance(att, dict) and att.get('message'):  # what the lane waits for, in its own words
            print(f"needs you: {att['message']}")
        pf = units_proof(goal, st)
        if pf and pf[1]:  # a claimed tick comes before the agent's own "next" (which is a claim too)
            print(f'check first: nightlane verify {_short_goal(goal)}')
        nxt = progress_next(st['progress']) if st.get('progress') else None
        if nxt and not (pf and pf[1] and pf[1] + pf[0] >= pf[2]):  # all ticked, some unproven: "nothing left" misleads
            print(f'next: {short_next(nxt)}')
        if st.get('status') in LIVE + HELD:
            down = supervisor_down()
            if down:  # a live lane with no supervisor never gets its stall resumes
                print(down)
        for line in kept_tab_lines(only=s):  # R3: this finished tab stays open, and why
            print(line)
        print('raw state: nightlane status --json')
    return 0


def ensure_supervisor():
    """`start` brings the supervisor up once the lane's state is saved. oneshot's own ensure() runs before the
    tab has run `nightlane start`, sees no live lane and returns, so a lane could run with no supervisor at all.
    ensure() keeps a lane's copy never replaces the installed supervisor, nor starts its own code."""
    try:
        from nightlane import supervisor
        supervisor.ensure()
    except Exception as e:  # the lane runs either way; `nightlane status` and doctor report a missing supervisor
        print(f'note: could not start the supervisor: {e}', file=sys.stderr)


KEPT_SHOWN = 5  # R3: `status` lists this many "tab … stays open" lines, the rest fold into "+N more"


def kept_tab_lines(only=None):
    """R3: the "tab <s> (<goal>) stays open: <why>" lines `supervisor status` prints (supervisor.kept_lines), so
    `nightlane status` says it too: at most KEPT_SHOWN, then "+N more". `only` = just this tab's line."""
    try:
        from nightlane import supervisor
        lines = supervisor.kept_lines()
    except Exception:
        return []
    if only:
        lines = [x for x in lines if x.startswith(f'tab {only} (')]
    if len(lines) <= KEPT_SHOWN:
        return lines
    return lines[:KEPT_SHOWN] + [f'+{len(lines) - KEPT_SHOWN} more: nightlane supervisor status']


def supervisor_down():
    try:
        from nightlane import supervisor
        return supervisor.down_line()
    except Exception:
        return None


STATUS_NEXT = {'running': 'nightlane pause holds it, nightlane stop ends it',
               'paused': 'nightlane unpause continues, nightlane stop ends it'}


def status_line(st):
    """like stop/pause, the first line says the lane's state and the command that moves it on."""
    status = st.get('status', '?')
    live = status in LIVE + HELD
    word = status if live else 'ended'
    from nightlane.decide import current_reason  # a settled "needs you" is not said again
    reason = '' if live else current_reason(st)
    why = f' ({reason})' if reason else ''
    nxt = (STATUS_NEXT.get(status, 'nightlane resume continues, nightlane stop ends it') if live
           else 'nightlane report shows what it did')
    return (f"nightlane {word} at cycle {st.get('cycle', '?')}/{st.get('max_cycles', '?')}{why} · "
            f"{units_label(str(st.get('goal', '?')), st)}{va_unproven_text(st)} — {nxt}")


def va_unproven_text(st):
    """` · Verify-all not run yet` while the lane's baseline never finished and no full run has passed
    (rules.verify_all_unproven), else ''."""
    from nightlane import rules as _rules
    return ' · Verify-all not run yet' if _rules.verify_all_unproven(st, st.get('surface') or '', STATE_DIR) else ''


def long_turn_text(s, st):
    """`stuck in one reply · 45 min` (or `running tests for 45 min`) while the supervisor marks this lane's current reply as a long
    turn (dashboard_data.long_turn); '' otherwise."""
    from nightlane import dashboard_data
    lt = dashboard_data.long_turn(STATE_DIR, s, st, time.time())
    return dashboard_data.long_turn_words(lt) if lt else ''  # or `running tests for N min`


def _slot_waiters():
    """The live waiters in the machine-wide test slot folder (slots.waiters), [] when it can't be read."""
    from nightlane import slots
    try:
        return slots.waiters(slots.slot_dir())
    except (OSError, ValueError, TypeError):
        return []


def slot_wait_text(s, st, ws=None):
    """`waiting for a test slot, 2 ahead (2 of 2 running) · 12 min` while a run of this lane (its `verify --suite`,
    baseline, tick gate or land check) waits for a machine-wide test slot (dashboard_data.slot_wait); '' otherwise.
    Before, the lane read as plain running and an outside watcher called it a stall (16 Dec)."""
    from nightlane import dashboard_data
    sw = dashboard_data.slot_wait(s, st, time.time(), ws)
    return dashboard_data.slot_wait_words(sw) if sw else ''


def failed_reply_text(s, st):
    """`reply failed (server_error, 2 in a row) · resumes ~17:31` while the lane's current reply ended on an API error
    (dashboard_data.failed_reply); '' otherwise. Without it the lane read as plain "running" for hours (16 Dec)."""
    from nightlane import dashboard_data
    fr = dashboard_data.failed_reply(STATE_DIR, s, st, time.time())
    return dashboard_data.failed_reply_words(fr) if fr else ''


def bg_watch(st):
    """`claude attach <id>` for a live claude-bg lane's current background session, else ''."""
    sid = st.get('bg_session')
    if st.get('via') != 'claude-bg' or not sid or st.get('status') not in LIVE + HELD:
        return ''
    from nightlane.backends import claude_bg
    return f'{os.path.basename(claude_bg.exe())} attach {sid}'


def set_final_doing(st, sha):
    """The final full run of a DONE lane (tab or headless): `final check: the whole test suite at 1acc205`."""
    set_doing(st, f'final check: the whole test suite at {sha[:7]}', 'final check')


def final_wait_note(st, s, sha):
    """rules.final_gate's wait for a baseline still running: the doing row says so, with when the wait ends
    (`final check: waiting for the baseline retry (until 14:20), then the whole test suite at 1acc205`), and goes
    back to set_final_doing once the run starts. Only the row is saved at once (the wait can last hours), onto the
    record as it is now, so a pause or stop that came meanwhile is kept."""
    def note(b, until):
        if b is None:
            set_final_doing(st, sha)
        else:
            what = 'the baseline retry' if b.get('first_try') else 'the baseline'
            end = dt.datetime.fromtimestamp(until).strftime('%H:%M') if until else '?'
            set_doing(st, f'final check: waiting for {what} (until {end}), then the whole test suite at {sha[:7]}',
                      'final check')
        cur = load(s)
        if cur:
            cur['doing'] = st['doing']
            save(cur, s)
    return note


def check_label(st, s):
    """`picked tests` | `all tests` — what the tick check's Verify-all will run (read before it runs)."""
    from nightlane import rules as _rules
    try:
        b = st.get('baseline') if isinstance(st.get('baseline'), dict) else None
        kind = _rules.next_check_kind(st['goal'], os.path.join(STATE_DIR, f'{s}.gate.log'), b)
    except Exception:  # a label never stops the checks
        kind = 'full'
    return _rules.doing_label(kind)


def set_ticks_doing(st, s):
    """The tick checks of a cycle (tab or headless): `checking cycle 3 (picked tests|all tests)`. Returns the label.
    On 10 Dec a tab lane's DONE cycle spent hours in these checks with no doing at all (only headless set one)."""
    label = check_label(st, s)
    set_doing(st, f"checking cycle {st['cycle']} ({label})", 'checking ticks')
    return label


def set_doing(st, what, short):
    """What a lane is doing right now (agent cycle, tick checks, the final full run, review, a wait), with since.
    Rows read like `checking cycle 3 (picked tests)` / `final check: the whole test suite at 1acc205`. The caller saves.
    `status` and `status --all` print it while the lane is live."""
    st['doing'] = {'what': what, 'short': short, 'since': now().isoformat(timespec='seconds'),
                   'mono': round(mono_now(), 1)}


# Python 3.9's time.monotonic() on macOS counts from 0 in each process; 3.10+ reads mach_absolute_time, the
# CLOCK_UPTIME_RAW clock every process shares. Linux's CLOCK_MONOTONIC is shared on every version.
_SHARED_MONO = time.CLOCK_UPTIME_RAW if (sys.platform == 'darwin' and sys.version_info < (3, 10)
                                        and hasattr(time, 'CLOCK_UPTIME_RAW')) else None


def mono_now():
    """The monotonic clock for a stamp another process reads (the supervisor, a hook, `status`): awake seconds since
    boot, the same in every process; it stops while a Mac sleeps (time.time does not). time.monotonic() everywhere
    but macOS on Python 3.9, where it starts at 0 in each process and a saved stamp would read as a reboot or a sleep
    (the macOS 3.9 CI job, Dec 2026)."""
    return time.clock_gettime(_SHARED_MONO) if _SHARED_MONO is not None else time.monotonic()


SLEPT_NOTE_SECS = 120  # wall clock past the monotonic one by more than this: the machine slept


def slept_secs(wall_secs, mono_start):
    """How long the machine slept during a run that began `wall_secs` ago at monotonic `mono_start`: 0 when under
    SLEPT_NOTE_SECS or unknown. mono_now() stops while a Mac sleeps (time.time does not), and it counts from boot
    for every process, so `status` can read it against what the run recorded. A restart since (monotonic went back)
    gives 0."""
    if not isinstance(mono_start, (int, float)) or isinstance(mono_start, bool):
        return 0
    mono = mono_now() - mono_start
    if mono < 0:
        return 0
    slept = wall_secs - mono
    return int(slept) if slept > SLEPT_NOTE_SECS else 0


def dur_text(secs):
    """`42 min` / `5 h 48 min`."""
    m = max(0, int(secs // 60))
    return f'{m} min' if m < 60 else f'{m // 60} h {m % 60} min'


def doing_text(st, short=False):
    """`checking cycle 1 (picked tests) since 01:06 (6 min)` (short: `checking ticks since 01:06`); '' when
    the lane is not running or says nothing (a paused or finished lane never shows a stale phase)."""
    d = st.get('doing')
    if st.get('status') not in ('running', 'stalled') or not isinstance(d, dict) or not d.get('what'):
        return ''
    try:
        t0 = dt.datetime.fromisoformat(str(d.get('since')))
    except ValueError:
        return d['short' if short and d.get('short') else 'what']
    if short:
        return f"{d.get('short') or d['what']} since {t0:%H:%M}"
    wall = (now() - t0).total_seconds()
    slept = slept_secs(wall, d.get('mono'))
    note = f', the machine slept {dur_text(slept)} of it' if slept else ''
    return f"{d['what']} since {t0:%H:%M} ({dur_text(wall)}{note})"


def _short_goal(goal):
    """The goal path as the owner types it (relative, else `~/…`), like verify/accept/reject print it."""
    from nightlane import verify
    return verify.short_arg(goal) if os.path.isabs(goal) else goal
STATUS_RECENT = 48 * 3600
STATUS_FINISHED_SHOWN = 5  # `status --all` lists this many finished lanes, the rest fold


def elsewhere_hint(cmd):
    """The live/held lanes outside this tab (a headless runner, another pane), each with the line that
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
