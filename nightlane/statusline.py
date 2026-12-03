#!/usr/bin/env python3
"""Optional Claude Code statusLine command (research §8): the statusline stdin JSON is the only official source of
the 5h / 7d usage-limit numbers. This prints a short status line AND tees the numbers to
`<state>/ratelimits.json` (atomic write) so the nightlane dashboard can show the 5h and 7d meters.

settings.json:  "statusLine": {"type": "command", "command": "python3 ~/nightlane/scripts/statusline-tee.py"}

Never fails: bad stdin or an unwritable state dir still prints a line and exits 0.
"""
import json
import os
import sys
import tempfile
import time

if not __package__:  # run as a plain file (the statusLine command) → make the `nightlane` package importable
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    from nightlane import config  # noqa: E402
    STATE_DIR = config.state_dir()
except Exception:  # pragma: no cover  never fail a status line
    STATE_DIR = os.path.expanduser(os.environ.get('NIGHTLANE_STATE_DIR') or '~/.nightlane/state')
FILE = 'ratelimits.json'
FRESH_SECS = 15 * 60
WEEKLY_FRESH_SECS = 30 * 60  # W104: an older 7d number never blocks a lane


def num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def window(rl, name):
    w = rl.get(name) if isinstance(rl, dict) else None
    if not isinstance(w, dict):
        return None
    return {'used_percentage': num(w.get('used_percentage')), 'resets_at': w.get('resets_at')}


def snapshot(data):
    rl = data.get('rate_limits')
    cw = data.get('context_window') if isinstance(data.get('context_window'), dict) else {}
    cost = data.get('cost') if isinstance(data.get('cost'), dict) else {}
    model = data.get('model')
    return {'ts': int(time.time()), 'session_id': data.get('session_id'),
            'model': model.get('display_name') or model.get('id') if isinstance(model, dict) else model,
            'five_hour': window(rl, 'five_hour'), 'seven_day': window(rl, 'seven_day'),
            'context_used_percentage': num(cw.get('used_percentage')),
            'cost_usd': num(cost.get('total_cost_usd'))}


def write_atomic(path, obj):
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix='.ratelimits.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(obj, f)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def line(snap):
    parts = [str(snap['model'])] if snap.get('model') else []
    if snap.get('context_used_percentage') is not None:
        parts.append(f"ctx {snap['context_used_percentage']:.0f}%")
    for label, key in (('5h', 'five_hour'), ('7d', 'seven_day')):
        w = snap.get(key) or {}
        if w.get('used_percentage') is not None:
            parts.append(f"{label} {w['used_percentage']:.0f}%")
    return ' · '.join(parts) or 'claude'


def load_ratelimits(state_dir=None, max_age=FRESH_SECS, at=None):
    """For the dashboard: the last snapshot when it is fresh (younger than max_age s), else None."""
    try:
        with open(os.path.join(state_dir or STATE_DIR, FILE)) as f:
            snap = json.load(f)
        if not isinstance(snap, dict) or (at or time.time()) - float(snap.get('ts', 0)) > max_age:
            return None
        return snap
    except (OSError, ValueError, TypeError):
        return None


def weekly_used(state_dir=None, at=None):
    """W104: `seven_day.used_percentage` from a snapshot younger than 30 min, else None (unknown → never block)."""
    snap = load_ratelimits(state_dir, max_age=WEEKLY_FRESH_SECS, at=at)
    w = snap.get('seven_day') if snap else None
    return num(w.get('used_percentage')) if isinstance(w, dict) else None


def main():
    try:
        data = json.loads(sys.stdin.read() or '{}')
    except ValueError:
        data = {}
    snap = snapshot(data if isinstance(data, dict) else {})
    if snap['five_hour'] or snap['seven_day'] or snap['context_used_percentage'] is not None:
        try:
            write_atomic(os.path.join(STATE_DIR, FILE), snap)
        except OSError:
            pass
    print(line(snap))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception:  # a statusline must never break the UI
        print('claude')
        sys.exit(0)
