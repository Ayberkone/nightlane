"""`nightlane selfcheck` — catch nightlane's own wrong guesses before the owner does.

nightlane decides from text what a turn in a tab is: the owner typing, nightlane's own prompt, a peer session, a
subagent reporting back, a system notice. Each new Claude Code turn shape could fool those guesses, and until 9 Dec
the owner was the only one who noticed (that day a lane's own review subagents reporting back paused lanes 7 times as
"the owner typed in the tab"). Claude Code's transcripts record who really sent every turn (`origin.kind`: human,
peer, task-notification, …), so the guesses can be checked against what happened:

  owner-typed   a turn nightlane would take for the owner typing, whose transcript origin says no person sent it
  false-pause   a lane log line "PAUSED … the owner typed in the tab" with no person's turn in the lane's
                transcripts around that time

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
    """Every prompt-like turn in these transcripts after `since`: {at, text, origin, file}. A turn with no recorded
    origin is skipped (no ground truth to check against)."""
    out = []
    for f in files:
        try:
            if os.path.getmtime(f) < since:
                continue
            fh = open(f, errors='replace')
        except OSError:
            continue
        with fh:
            for line in fh:
                if '"origin"' not in line:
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
                text = origin = None
                if d.get('type') == 'user' and isinstance((d.get('message') or {}).get('content'), str):
                    text, origin = d['message']['content'], _origin(d)
                elif d.get('type') == 'attachment' and (d.get('attachment') or {}).get('type') == 'queued_command':
                    a = d['attachment']
                    text, origin = a.get('prompt'), _origin(d, a)
                if isinstance(text, str) and origin:
                    out.append({'at': at, 'text': text, 'origin': origin, 'file': f})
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
    """Every finding in the last `days` for the lanes of `state_dir` (default: this process's)."""
    state_dir = state_dir or ap.STATE_DIR
    since = (at or time.time()) - days * 86400
    return (check_owner_typed(turns(lane_transcripts(state_dir), since))
            + check_pauses(state_dir, max(since, installed_at())))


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


def wake_text(items):
    lines = '; '.join(f"[{x['kind']}] {x.get('origin') or x.get('goal') or ''}: {x['text'][:120]}" for x in items[:5])
    more = f' (+{len(items) - 5} more)' if len(items) > 5 else ''
    return (f"nightlane selfcheck found {len(items)} wrong guess(es) nightlane made about its tabs, checked against "
            f"Claude Code's transcripts: {lines}{more}. Fix the class at the source (core.owner_typed and its markers), "
            "add the turn shape to the tests, and run `nightlane selfcheck` until it is clean. Details: "
            f"{findings_path()}.")


def describe(x):
    when = dt.datetime.fromtimestamp(x['at']).strftime('%d %b %H:%M')
    who = f" (sent by: {x['origin']})" if x.get('origin') else (f" ({x['goal']})" if x.get('goal') else '')
    return f"{when}  {x['kind']}{who}\n    {x['text']}\n    {x['file']}"


def cli(argv):
    days = DAYS
    if '--days' in argv:
        i = argv.index('--days')
        try:
            days = float(argv[i + 1])
        except (IndexError, ValueError):
            print('usage: nightlane selfcheck [--days N] [--json] [--all]', file=sys.stderr)
            return 2
    dirs = [ap.STATE_DIR]
    if '--all' in argv:  # every nightlane state dir under the home folder (one per project config)
        dirs = sorted(set(dirs + glob.glob(os.path.expanduser('~/.nightlane*/state'))))
    found = []
    for sd in dirs:
        found += scan(sd, days)
    record(found)
    if '--json' in argv:
        print(json.dumps(found, indent=1))
    elif not found:
        print(f'selfcheck: clean — every turn nightlane judged in the last {days:g} day(s) matches its transcript')
    else:
        print(f'selfcheck: {len(found)} wrong guess(es) in the last {days:g} day(s):')
        for x in sorted(found, key=lambda x: x['at']):
            print(describe(x))
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(cli(sys.argv[1:]))
