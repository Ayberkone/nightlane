"""What a lane's own Claude Code transcript says about its current reply, for the moments its screen does not.

11 Dec: a lane's reply sat 8 h in Claude Code's API retry loop (the proxy refused every request, one try every
~45 s). That screen shows no working footer, so the supervisor read the tab as idle and "resumed" it five times:
each /clear + resume prompt only queued behind the stuck reply, ran in a pile when the reply finally died, and
the manager was told "draft or dialog?" instead of "the API is unreachable". The transcript had it all along: a
streak of main-thread `api-request` records with no answer between them, and `queue-operation` enqueues.

`read(st)` → {'queued': n typed inputs still waiting in the agent's queue (0 once the transcript went quiet), 'retrying_since': epoch of the first
unanswered request of a retry streak (None when there is none or it went quiet), 'retries': its length}, or None
when the transcript cannot be found or read (then callers fall back to the screen, as before).
"""
import glob
import json
import os
import time

TAIL_BYTES = 512 * 1024  # 300 retries are ~150 KB of records; the tail is enough
RETRY_MIN = 3            # one request per answer is normal; 3 in a row with no answer is the retry loop
RETRY_FRESH = 600        # the newest try at most this old: an older streak is a dead process, not a retry loop


def _epoch(ts):
    import datetime as dt
    try:
        return dt.datetime.fromisoformat(str(ts).replace('Z', '+00:00')).timestamp()
    except (TypeError, ValueError):
        return None


def path(st):
    """The lane's current session transcript: `transcript_path` from its last hook when it is still that
    session's file, else `<claude config>/projects/*/<agent_session>.jsonl`; None when neither exists."""
    sid = st.get('agent_session') if isinstance(st, dict) else None
    p = st.get('transcript_path') if isinstance(st, dict) else None
    if isinstance(p, str) and os.path.isfile(p) and (not sid or os.path.basename(p) == f'{sid}.jsonl'):
        return p
    if not isinstance(sid, str) or not sid or '/' in sid:
        return None
    base = os.environ.get('CLAUDE_CONFIG_DIR') or os.path.expanduser('~/.claude')
    found = glob.glob(os.path.join(glob.escape(base), 'projects', '*', glob.escape(sid) + '.jsonl'))
    return max(found, key=os.path.getmtime) if found else None


def records(p, limit=TAIL_BYTES):
    """The parsed records in the last `limit` bytes of `p` (a cut first line is dropped); None when unreadable."""
    try:
        with open(p, 'rb') as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - limit))
            data = f.read()
    except OSError:
        return None
    lines = data.split(b'\n')
    if size > limit:
        lines = lines[1:]
    out = []
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict):
            out.append(d)
    return out


def summarize(recs, now=None):
    now = time.time() if now is None else now
    queue, streak, last = [], [], None
    for d in recs:
        typ = d.get('type')
        t = _epoch(d.get('timestamp')) if d.get('timestamp') else None
        if t is not None:
            last = t if last is None else max(last, t)
        if typ == 'queue-operation':
            op, content = d.get('operation'), d.get('content')
            if op == 'enqueue':
                queue.append(content)
            elif op == 'dequeue':
                if queue:
                    queue.pop(0)
            elif op in ('remove', 'popAll'):  # one record per item; items queued before this file are not listed
                if content in queue:
                    queue.remove(content)
            elif op == 'clear':
                queue.clear()
        elif typ == 'api-request':
            if d.get('querySource', 'repl_main_thread') == 'repl_main_thread' and not d.get('isSidechain'):
                streak.append(_epoch(d.get('timestamp')))
        elif typ in ('assistant', 'user'):
            if not d.get('isSidechain'):
                streak = []
    times = [t for t in streak if t is not None]
    retrying = len(streak) >= RETRY_MIN and times and now - max(times) <= RETRY_FRESH
    # input waits in the queue only while a reply runs, and a running reply writes; a queue on a transcript gone
    # quiet is a miscount (its dequeue went to another file), and must never hold a lane back for good
    fresh = last is not None and now - last <= RETRY_FRESH
    return {'queued': len(queue) if fresh else 0, 'retrying_since': min(times) if retrying else None,
            'retries': len(streak) if retrying else 0}


def read(st, now=None):
    p = path(st)
    recs = records(p) if p else None
    return None if recs is None else summarize(recs, now)
