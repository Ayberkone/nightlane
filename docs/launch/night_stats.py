#!/usr/bin/env python3
"""Aggregate numbers for the "N nights of unattended agents" blog draft (U43).

    python3 docs/launch/night_stats.py --state-dir DIR [--json]

It copies DIR to a temp dir first and reads only the copy, so a live state dir is never
touched (not even an atime-only lock file). It prints counts only: no goal names, paths,
repo names, session ids or log text, so the output can go into a public post as is.
Without --state-dir it uses $AUTOPILOT_STATE_DIR, then ~/.autopilot/state.

Stdlib only, Python 3.9+.
"""
import argparse
import collections
import datetime as dt
import glob
import json
import os
import re
import shutil
import sys
import tempfile

LANE_RE = re.compile(r'^[0-9A-Za-z][0-9A-Za-z_.:-]*$')
LOG_LINE = re.compile(r'^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] (.*)$')
FINISH_KINDS = (  # (category, substring of finished_reason) — only the category is printed
    ('done', 'reported done'), ('done', 'every unit'), ('stopped by command', 'stopped by command'),
    ('deadline', 'deadline'), ('cycle budget', 'cycle'), ('token budget', 'token'),
    ('no-progress breaker', 'progress'), ('quarantined', 'quarantin'), ('blocked on owner', 'block'),
)


def _load(p):
    try:
        with open(p, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _lines(p):
    try:
        with open(p, encoding='utf-8', errors='replace') as f:
            return f.read().splitlines()
    except OSError:
        return []


def _ts(s):
    try:
        return dt.datetime.fromisoformat(str(s)[:19])
    except ValueError:
        return None


def _finish_kind(reason):
    r = str(reason or '').lower()
    for cat, sub in FINISH_KINDS:
        if sub in r:
            return cat
    return 'other'


def _nights(start, end):
    """Calendar nights (named by the evening's date) in which [start, end] covers 00:00–06:00."""
    out, t = set(), start.replace(minute=0, second=0, microsecond=0)
    while t <= end:
        if t.hour < 6 and t + dt.timedelta(hours=1) > start:
            out.add((t - dt.timedelta(hours=12)).date())
        t += dt.timedelta(hours=1)
    return out


def lane_stats(d):
    """Numbers from one state dir (already a private copy). Pure: reads files, returns a dict."""
    c = collections.Counter()
    finish = collections.Counter()
    nights, starts, ends = set(), [], []
    tokens = collections.Counter()
    for p in sorted(glob.glob(os.path.join(d, '*.json'))):
        s = os.path.basename(p)[:-5]
        st = _load(p)
        if not LANE_RE.match(s) or not isinstance(st, dict) or 'status' not in st or 'cycle' not in st:
            continue  # ratelimits.json and friends
        c['lanes'] += 1
        c['cycles'] += int(st.get('cycle') or 0)
        if st.get('status') == 'finished':
            finish[_finish_kind(st.get('finished_reason'))] += 1
        else:
            c['lanes_not_finished'] += 1
        a = _ts(st.get('started'))
        b = _ts(st.get('finished_at')) or (dt.datetime.fromtimestamp(st['heartbeat']) if st.get('heartbeat') else None)
        if a and b and b >= a:
            starts.append(a)
            ends.append(b)
            c['lane_minutes'] += int((b - a).total_seconds() // 60)
            nights |= _nights(a, b)
        # claimed vs verified: a cycle's unit count went up; verified only if git HEAD moved that cycle
        prev = st.get('start_units') or 0
        for cy in st.get('cycles') or []:
            n = int(cy.get('units_done') or 0)
            gained = max(0, n - prev)
            prev = max(prev, n)
            c['cycles_recorded'] += 1
            c['cycles_with_commit'] += 1 if cy.get('progress') else 0
            c['ticks_claimed'] += gained
            c['ticks_verified'] += gained if cy.get('progress') else 0
            for k, v in ((cy.get('tokens') or {}).get('main') or {}).items():
                tokens[k] += int(v or 0)
        ev_kinds = collections.Counter()
        for line in _lines(os.path.join(d, s + '.events.jsonl')):
            try:
                ev_kinds[json.loads(line).get('kind')] += 1
            except (ValueError, AttributeError):
                pass
        lg = collections.Counter()
        stalled_at = []
        for i, line in enumerate(_lines(os.path.join(d, s + '.log'))):
            m = LOG_LINE.match(line)
            msg = m.group(2) if m else line
            if msg.startswith('STALLED') and 'GAVE UP' in msg:
                lg['stall_gave_up'] += 1  # the end of a stall already counted, not a new one
            elif msg.startswith('STALLED'):
                lg['stall'] += 1
                stalled_at.append(i)
            elif msg.startswith('LIMIT') or msg.startswith('limit:'):
                lg['limit'] += 1
            elif msg.startswith('QUARANTINED'):
                lg['quarantine'] += 1
            elif msg.startswith('RESUME'):
                lg['resume'] += 1
            elif msg.startswith('BLOCKED'):
                lg['blocked'] += 1
            elif msg.startswith('Error:'):
                lg['backend_error'] += 1
            elif re.match(r'cycle \d+ scheduled', msg) or msg.startswith('FINISHED: model reported DONE'):
                lg['moved_on'] = i  # last line where the lane went on by itself
        # a stall counts as recovered when the lane later went on by itself
        c['stalls_recovered'] += sum(1 for i in stalled_at if lg.get('moved_on', -1) > i)
        # older lanes have only a .log, newer ones also a timeline: take the larger count per lane
        for key, ev in (('stall', 'stall'), ('limit', 'limit'), ('quarantine', 'quarantine')):
            c[key + 's'] += max(lg[key], ev_kinds[ev])
        c['resumes_by_command'] += lg['resume']
        c['blocked_on_owner'] += lg['blocked']
        c['backend_errors'] += lg['backend_error']
        c['watchdog_restarts'] += ev_kinds['restart']
        c['stalls_gave_up'] += lg['stall_gave_up']
    for line in _lines(os.path.join(d, 'supervisor', 'log')):
        m = LOG_LINE.match(line)
        msg = m.group(2) if m else line
        if msg.startswith('manager woken'):
            c['supervisor_handoffs'] += 1
        elif msg.startswith('START '):
            c['supervisor_chained_starts'] += 1
        elif msg.startswith('RESUME '):
            c['supervisor_resumes'] += 1
        elif msg.startswith('LIMIT '):
            c['supervisor_limit_holds'] += 1
        elif msg.startswith('QUARANTINE '):
            c['supervisor_quarantines'] += 1
        elif re.match(r'slept \d+', msg):
            c['sleeps_detected'] += 1
    out = dict(sorted(c.items()))
    out['finished'] = dict(sorted(finish.items()))
    out['nights'] = len(nights)
    out['days_spanned'] = ((max(ends).date() - min(starts).date()).days + 1) if starts else 0
    out['lane_hours'] = round(out.pop('lane_minutes', 0) / 60, 1)
    out['output_tokens'] = tokens['output']
    out['cache_read_tokens'] = tokens['cache_read']
    for k, _ in LABELS:  # an empty dir still prints every row
        out.setdefault(k, 0)
    return out


def collect(state_dir):
    """Copy state_dir to a temp dir, read the copy, delete it. The source is only read by copytree."""
    if not os.path.isdir(state_dir):
        raise SystemExit(f'night_stats: no state dir at {state_dir}')
    with tempfile.TemporaryDirectory(prefix='night-stats-') as tmp:
        copy = os.path.join(tmp, 'state')
        shutil.copytree(state_dir, copy, symlinks=True,
                        ignore=shutil.ignore_patterns('*.lock', 'pid', '*.sock'))
        return lane_stats(copy)


LABELS = [
    ('nights', 'Nights with a lane running between 00:00 and 06:00'),
    ('days_spanned', 'Calendar days from first start to last finish'),
    ('lanes', 'Lanes (one goal file each)'),
    ('lane_hours', 'Lane-hours of unattended run'),
    ('cycles', 'Cycles (one /clear + resume each)'),
    ('cycles_recorded', 'Cycles with a per-cycle record (newer lanes)'),
    ('cycles_with_commit', '…of which git HEAD moved'),
    ('ticks_claimed', 'Unit ticks the agent claimed (recorded cycles)'),
    ('ticks_verified', '…of which landed in a cycle with a new commit'),
    ('limits', 'Usage limits hit and waited out'),
    ('stalls', 'Stalls (resume prompt never reached the session)'),
    ('stalls_recovered', '…recovered without the owner'),
    ('quarantines', 'Quarantines'),
    ('blocked_on_owner', 'Lanes that stopped to ask the owner'),
    ('resumes_by_command', 'Resumes by command (owner or supervisor)'),
    ('backend_errors', 'Terminal-backend errors survived'),
    ('supervisor_chained_starts', 'Lanes the supervisor started from a queue'),
    ('supervisor_handoffs', 'Supervisor hand-offs to a manager lane'),
    ('sleeps_detected', 'Machine sleeps detected'),
    ('output_tokens', 'Output tokens (recorded cycles)'),
]


def markdown(stats):
    rows = ['| What | Count |', '|---|---:|']
    rows += [f'| {label} | {stats.get(k, 0):,} |' for k, label in LABELS]
    fin = stats.get('finished') or {}
    rows.append('| How lanes ended | ' + (', '.join(f'{k} {v}' for k, v in fin.items()) or '-') + ' |')
    return '\n'.join(rows)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--state-dir', default=os.environ.get('AUTOPILOT_STATE_DIR')
                    or os.path.join(os.path.expanduser('~'), '.autopilot', 'state'))
    ap.add_argument('--json', action='store_true', help='print the numbers as JSON')
    a = ap.parse_args(argv)
    stats = collect(os.path.expanduser(a.state_dir))
    print(json.dumps(stats, indent=1, sort_keys=True) if a.json else markdown(stats))
    return 0


if __name__ == '__main__':
    sys.exit(main())
