"""The stack layout (`cmux_layout = "stack"`; the default is now "tile", see cmux_tile): lanes open inside the tab they were started from ("split, then stack"), not as new sidebar items.

The first lane started from a cmux tab splits that tab to the right; every later lane started from the same tab opens
as a new tab in that right-hand pane, so panes never shrink. Which pane belongs to which starting tab is kept in
`<state dir>/cmux_split.json`; a pane closed by hand is split again.

Lanes opened this way share the starting tab's workspace, and cmux keeps some things per workspace, so for them:
  - readiness comes from the lane's own screen, never from `workspace status` (that would read the manager's agent);
  - the sidebar pill uses its own status key (`nightlane:<tab name>`) and no progress bar (one bar per workspace);
  - closing the lane closes only its tab, never the workspace (the manager lives there).
`cmux_layout = "workspace"` (or NIGHTLANE_CMUX_LAYOUT=workspace) gives every lane its own sidebar item, as before.
That is also what happens when `run` is not started from a cmux tab, or when the split is refused.
"""
import json
import os
import shlex
import time

from nightlane import config

FILE = 'cmux_split.json'
TREE_TRIES, TREE_WAIT = 10, 0.1  # wait up to ~1 s for a new split to show in `cmux tree`


def layout():
    """'tile' (default, see cmux_tile), 'stack' (this module's "split, then stack"; the old value 'split' means
    it too) or 'workspace' (one sidebar item per lane)."""
    v = str(config.get('NIGHTLANE_CMUX_LAYOUT', 'tile')).strip().lower()
    if v in ('workspace', 'off', '0', 'no', 'false'):
        return 'workspace'
    return 'stack' if v in ('stack', 'split') else 'tile'


def enabled():
    return layout() != 'workspace'


def _state_dir():
    from nightlane import core
    return core.STATE_DIR


def load():
    try:
        with open(os.path.join(_state_dir(), FILE)) as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    d = d if isinstance(d, dict) else {}
    for k in ('panes', 'lanes'):
        if not isinstance(d.get(k), dict):
            d[k] = {}
    return d


def save(d):
    p = os.path.join(_state_dir(), FILE)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = f'{p}.{os.getpid()}.tmp'
    with open(tmp, 'w') as f:
        json.dump(d, f, indent=1, sort_keys=True)
    os.replace(tmp, p)


def lane(target):
    """The record of a lane that shares its starting tab's workspace, or None (a lane with its own workspace)."""
    if not target:
        return None
    try:
        rec = load()['lanes'].get(target)
    except Exception:
        return None
    return rec if isinstance(rec, dict) else None


def status_key(target):
    rec = lane(target)
    return rec.get('key') if rec else None


def forget(target):
    try:
        d = load()
        rec = d['lanes'].get(target)
        ids = (rec.get('ids') if isinstance(rec, dict) else None) or [target]
        for i in ids:
            d['lanes'].pop(i, None)
        save(d)
    except Exception:
        pass


def is_lane(surface):
    """True when `surface` is itself a nightlane lane (a lane starting a lane opens it in its own workspace)."""
    if lane(surface):
        return True
    from nightlane import core
    try:
        with open(os.path.join(_state_dir(), f'{surface}.json')) as f:
            st = json.load(f)
    except (OSError, ValueError):
        return False
    return isinstance(st, dict) and st.get('status') in core.LIVE + core.HELD


def _tree(b):
    from nightlane.backends import cmux_group
    return cmux_group._json(b, 'tree', '--all', '--json', '--id-format', 'both')


def _where(tree, surface):
    """(workspace ref, pane ref, {surface id, ref}) of `surface` in a `cmux tree`, or None."""
    found = []

    def walk(n, ws, pane):
        if isinstance(n, dict):
            if 'panes' in n and isinstance(n.get('ref'), str):
                ws = n['ref']
            if 'surfaces' in n and isinstance(n.get('ref') or n.get('id'), str):
                pane = n.get('ref') or n.get('id')
            for x in n.get('surfaces') or []:
                if isinstance(x, dict) and surface in (x.get('id'), x.get('ref')):
                    found.append((ws, x.get('pane_ref') or pane,
                                  {x[k] for k in ('id', 'ref') if isinstance(x.get(k), str)}))
            for v in n.values():
                walk(v, ws, pane)
        elif isinstance(n, list):
            for v in n:
                walk(v, ws, pane)
    walk(tree, None, None)
    return found[0] if found else None


def _panes(tree):
    out = set()

    def walk(n):
        if isinstance(n, dict):
            if 'surfaces' in n:
                out.update(n[k] for k in ('id', 'ref') if isinstance(n.get(k), str))
            for v in n.values():
                walk(v)
        elif isinstance(n, list):
            for v in n:
                walk(v)
    walk(tree)
    return out


def _token(out, prefix):
    return next((w for w in (out or '').split() if w.startswith(prefix)), None)


def _pane_of_earlier_lane(d, tree, start):
    """cmux 0.65 names no pane on `new-split` and its tree shows the new tab a moment late, so the pane may not be
    known yet: find it now from a lane already opened from `start` → {'pane', 'workspace'}, or None."""
    for sid, rec in sorted(d['lanes'].items()):
        if isinstance(rec, dict) and rec.get('start') == start:
            where = _where(tree, sid)
            if where and where[1]:
                return {'pane': where[1], 'workspace': rec.get('workspace') or where[0]}
    return None


def open_lane(b, start, cwd, command=None, name=None):
    """Open a lane tab next to surface `start` → the new surface, or None (then the caller opens a workspace)."""
    try:
        return _open(b, start, cwd, command, name)
    except Exception:
        return None


def _open(b, start, cwd, command, name):
    d = load()
    cmd = f'cd {shlex.quote(cwd)} && {command}' if command else f'cd {shlex.quote(cwd)}'
    tree = _tree(b)
    ent = d['panes'].get(start)
    if not (isinstance(ent, dict) and ent.get('pane')):
        ent = _pane_of_earlier_lane(d, tree, start) or ent
    surf = pane = None
    if isinstance(ent, dict) and ent.get('pane') and ent['pane'] in _panes(tree):  # stack on the lane pane
        extra = ('--workspace', ent['workspace']) if ent.get('workspace') else ()
        r = b.run('new-surface', '--pane', ent['pane'], *extra, '--command', cmd)
        if not r.returncode:
            surf, pane = _token(r.stdout, 'surface:'), ent['pane']
    if not surf:  # first lane, or the lane pane was closed by hand: split the starting tab to the right
        r = b.run('new-split', 'right', '--surface', start, '--command', cmd)
        if r.returncode:
            return None
        surf, pane = _token(r.stdout, 'surface:'), _token(r.stdout, 'pane:')
        if not surf:
            return None
    where = None
    for i in range(TREE_TRIES):  # cmux shows a new split in its tree ~0.15 s late (live check, cmux 0.65)
        where = _where(_tree(b), surf)
        if where:
            break
        time.sleep(TREE_WAIT)
    ws = _token(r.stdout, 'workspace:') or (where[0] if where else None)
    pane = pane or (where[1] if where else None)
    ids = sorted((where[2] if where else set()) | {surf})
    if pane:
        d['panes'][start] = {'pane': pane, 'workspace': ws}
    rec = {'start': start, 'pane': pane, 'workspace': ws, 'key': f'nightlane:{name or surf}', 'ids': ids}
    for i in ids:  # the lane knows itself by $CMUX_SURFACE_ID (a UUID); `run` gets the surface:N ref
        d['lanes'][i] = rec
    save(d)
    return surf
