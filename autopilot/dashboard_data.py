#!/usr/bin/env python3
"""Dashboard data model (v2 U10): one JSON answering "is anything stuck? does anything need me? what got done?".

    dashboard_data.py [--state-dir DIR] [--out DIR]     prints the model, or writes DIR/status.json + DIR/status.js

`chain-status-page.py --all` calls `write(out_dir)` next to index.html. status.js is `window.__AP=<json>;` (+ a second
line `window.__APV=<fragments>;` from dashboard_page, U11) so a file:// page can load it with a <script> tag (fetch() of
file:// is blocked in browsers).

Model (additive; `schema` bumps only on breaking changes):
    schema, generated_at (ISO), generated_ts (epoch), state_dir
    supervisor  {health: ok|stale|down, age, pid, pid_alive, version, ts}   from supervisor/heartbeat.json
    limits      the statusline tee snapshot {five_hour, seven_day, context_used_percentage, model, ts, age} or None
    attention[] {key, kind, severity, lane, goal, since, age, message, command}   most urgent first, then oldest
    lanes[]     live first, then most recent; finished lanes older than 48 h are only counted (hidden_lanes)
    timeline[]  every <surface>.events.jsonl line of the last 48 h, newest first {ts, lane, goal, kind, cycle, detail}
    today       counts since local midnight

Read-only: never writes into the state dir, never raises on a broken lane (that lane is skipped). Python 3 stdlib.
"""
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime

if not __package__:  # v3 U4: run or loaded as a plain file → make the `autopilot` package importable
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from autopilot import config  # noqa: E402
from autopilot import goalfile  # noqa: E402

try:
    from autopilot import core as ap  # noqa: E402  (git helpers only)
except Exception:  # pragma: no cover
    ap = None

SCHEMA = 1
RECENT = 48 * 3600
SUP_INTERVAL = config.get_float('AUTOPILOT_SUP_INTERVAL', 60)
HB_STALE = 3 * SUP_INTERVAL    # heartbeat older than this → stale
HB_DOWN = 10 * SUP_INTERVAL    # … older than this (or missing, or pid gone) → down
RL_FRESH = 15 * 60
TIMELINE_CAP = 400
LOG_TAIL = 5
AUTOPILOT_PY = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'core.py')
LIVE = ('running', 'stalled', 'paused')

# severity: 0 = the lane cannot move without the owner, 4 = worth a look
SEVERITY = {'needs_input': 0, 'blocked': 0, 'owner_question': 1, 'quarantined': 1, 'stalled': 2, 'limit': 3,
            'unverified': 4}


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
    return re.sub(r'^AUTOPILOT-|\.md$', '', os.path.basename(str(path or '')))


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


def lane_state(st, at):
    """One word for the lane: needs-you > limit > status (mirrors autopilot.sidebar_state)."""
    status = st.get('status')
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
    if st.get('fallback') and st.get('status') in LIVE:  # v3 U33: the main agent is limited, the fallback works
        fb = st['fallback']
        return f"on fallback {fb.get('agent')} until {fb.get('until')}"
    if st.get('status') == 'quarantined':
        return (st.get('quarantined') or {}).get('reason') or 'quarantined'
    if st.get('status') == 'blocked':
        return (st.get('blocked') or {}).get('error') or 'blocked'
    return st.get('finished_reason') or ''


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
    except Exception:
        return None, None
    if rows is None:
        return None, stat
    last = rows[0]['ts'] if rows and rows[0].get('ts') else None
    return {'count': len(rows), 'last_ts': last, 'last_age': int(at - last) if last else None,
            'recent': [{'sha': r['sha'][:7], 'ts': r['ts'], 'subject': r['subject'][:200]} for r in rows[:5]],
            'rows': rows}, stat


def build_lane(d, s, st, last, at, queue):
    g = goalfile.parse_goal(st.get('goal')) or goalfile.parse_goal_text('')
    p = goalfile.parse_progress(st.get('progress')) or goalfile.parse_progress_text('')
    commits, diff = git_facts(st, at)
    chain = [goal_name(x.get('goal') if isinstance(x, dict) else x) for x in (queue.get('chains') or {}).get(s) or []]
    status = st.get('status')
    return {
        'surface': s, 'goal_name': goal_name(st.get('goal')), 'goal': st.get('goal'), 'progress': st.get('progress'),
        'status': status, 'state': lane_state(st, at), 'reason': lane_reason(st), 'live': status in LIVE,
        'units': {k: g[k] for k in ('total', 'done', 'open', 'blocked', 'actionable')},
        'unverified': g['unverified'], 'ready': g['ready'], 'next_unit': g['ready'][0] if g['ready'] else None,
        'next': p['next'], 'next_repeats': p['next_repeats'], 'asks': p['asks'],
        'owner_questions': g['owner_questions'],
        'cycle': int(st.get('cycle') or 0), 'max_cycles': int(st.get('max_cycles') or 0),
        'deadline': st.get('deadline'), 'started': st.get('started'), 'finished_at': st.get('finished_at'),
        'last_activity': last, 'heartbeat': st.get('heartbeat'),
        'commits': {k: v for k, v in commits.items() if k != 'rows'} if commits else None,
        'diffstat': {k: v for k, v in diff.items() if k != 'raw'} if diff else None,
        'tokens': st.get('tokens'), 'cost_usd': st.get('cost_usd'), 'max_tokens': st.get('max_tokens'),
        'max_cost_usd': st.get('max_cost_usd'), 'log_tail': log_tail(d, s), 'chain_queue': chain,
        'manager': s == queue.get('manager_surface'),
        '_rows': (commits or {}).get('rows') or [], '_st': st,
    }


def cmd(s, sub):
    return f'CMUX_SURFACE_ID={s} python3 {AUTOPILOT_PY} {sub}'


def attention_items(lane, at):
    st, s, g = lane['_st'], lane['surface'], lane['goal_name']
    items = []

    def add(kind, since, message, command, key=''):
        since = _epoch(since)
        items.append({'key': f'{s}:{kind}:{key}', 'kind': kind, 'severity': SEVERITY[kind], 'lane': s, 'goal': g,
                      'since': since, 'age': int(at - since) if since else None, 'message': str(message)[:300],
                      'command': command})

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
    lim = st.get('limit') or {}
    if live and lim and not (a and str(a.get('kind', '')).startswith('limit')):
        add('limit', lim.get('ts') or lane['last_activity'], f"{lim.get('kind') or 'rate'} limit until {lim.get('until')}",
            'waits by itself; ' + cmd(s, 'resume') + ' after the reset', lim.get('until'))
    # owner questions stay open after the lane finished (DONE because blocked on the owner)
    for q in lane['owner_questions']:
        add('owner_question', q.get('since'), f"{q.get('id') or ''}: {q.get('question') or ''}".strip(': '),
            f"answer in {lane['goal']} (remove the BLOCKED line), then " + cmd(s, 'resume'), q.get('id'))
    for i, ask in enumerate(lane['asks']):
        add('owner_question', lane['last_activity'], ask, f"answer in {lane['progress']}, then " + cmd(s, 'resume'),
            f'ask{i}')
    for uid in lane['unverified']:
        add('unverified', None, f'{uid} is ticked without `done: <sha>`', f'check {uid} in {lane["goal"]}', uid)
    return items


def timeline(d, lanes, at):
    names = {l['surface']: l['goal_name'] for l in lanes}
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
            out.append({'ts': ts, 'lane': s, 'goal': names[s], 'kind': e.get('kind'), 'cycle': e.get('cycle'),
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


def build(state_dir=None, at=None):
    d, at = state_dir or state_dir_default(), at or time.time()
    queue = _json(os.path.join(d, 'supervisor', 'queue.json'), {})
    queue = queue if isinstance(queue, dict) else {}
    lanes, hidden = [], 0
    for s, st, last in lane_files(d):
        live = st.get('status') in LIVE + ('blocked', 'quarantined')
        if not live and at - (_epoch(st.get('finished_at')) or last) > RECENT:
            hidden += 1
            continue
        try:
            lanes.append(build_lane(d, s, st, last, at, queue))
        except Exception:
            continue  # one broken lane must not hide the others
    lanes.sort(key=lambda l: (not (l['live'] or l['status'] in ('blocked', 'quarantined')), -l['last_activity']))
    attention = [i for l in lanes for i in attention_items(l, at)]
    attention.sort(key=lambda i: (i['severity'], i['since'] if i['since'] is not None else at))
    events = timeline(d, lanes, at)
    today = today_counts(lanes, events, at)
    for l in lanes:
        l.pop('_rows', None)
        l.pop('_st', None)
    return {'schema': SCHEMA, 'generated_at': datetime.fromtimestamp(at).isoformat(timespec='seconds'),
            'generated_ts': at, 'lang': config.lang(), 'state_dir': d, 'supervisor': supervisor_health(d, at), 'limits': rate_limits(d, at),
            'attention': attention, 'lanes': lanes, 'hidden_lanes': hidden, 'timeline': events, 'today': today}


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
    try:  # v2 U11: the page's ready-made fragments ride along (window.__APV); a render error never loses the model
        from autopilot import dashboard_page
        js += dashboard_page.to_js(dashboard_page.views(model))
    except Exception as e:  # pragma: no cover
        print(f'dashboard views: {e!r}', file=sys.stderr)
    _atomic(os.path.join(out_dir, 'status.js'), js)
    return model


def main(argv):
    import argparse
    p = argparse.ArgumentParser(prog='dashboard_data.py')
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
