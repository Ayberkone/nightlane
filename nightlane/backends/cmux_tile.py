"""Tile, don't stack. Every running lane of a project gets its own pane in that project's manager workspace.

Where a lane opens (`cmux_layout = "tile"`, the default):
  1. the workspace of the registered manager tab of the lane's project (the project is the main checkout of the
     lane's folder; a manager's project is the folder of its hand-off file);
  2. else the starting tab's workspace, when that tab works in the same project;
  3. else nowhere here: the caller opens the lane in its own workspace (so a lane for repo B started from repo A's
     manager never lands in A's workspace).
How: split the LARGEST lane pane of that workspace (sizes from the `layout` split tree of `cmux tree`; the manager's
pane is split only for the first lane), right when the pane is wide, down when it is tall, so the panes stay a grid.
No sizes in the tree → split the newest lane's pane. Past `cmux_max_panes` lane panes (default 6) a lane opens as a
tab in the lane pane with the fewest tabs. Panes nightlane did not open are never split or stacked into.
The lane's record lives in `cmux_split.json` like a stacked lane's, so readiness, its pill and closing (only its own
tab) work the same.
"""
import glob
import json
import os
import shlex
import time

from nightlane import config
from nightlane.backends import cmux_group, cmux_split

WIDE = 1.6  # a cmux window is wider than tall: the manager's first split goes right, the next one down
DEFAULT_MAX = 6


def max_panes():
    try:
        n = int(str(config.get('NIGHTLANE_CMUX_MAX_PANES', DEFAULT_MAX)).strip())
    except (TypeError, ValueError):
        return DEFAULT_MAX
    return n if n >= 1 else DEFAULT_MAX


def _here_cwd():
    return os.getcwd()


def _queues():
    """queue.json of this state dir first, then of every other nightlane home (`~/.nightlane*`), read only."""
    from nightlane import core
    seen, out = set(), []
    paths = [os.path.join(core.STATE_DIR, 'supervisor', 'queue.json')]
    home = os.path.expanduser('~')
    for pat in ('.nightlane*/state/supervisor/queue.json', '.nightlane*/supervisor/queue.json'):
        paths += sorted(glob.glob(os.path.join(home, pat)))
    for p in paths:
        rp = os.path.realpath(p)
        if rp in seen:
            continue
        seen.add(rp)
        try:
            with open(p) as f:
                q = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(q, dict):
            out.append(q)
    return out


def managers(start=None):
    """[(manager surface, its project)] of every registered manager whose project can be told."""
    from nightlane.backends import cmux_home
    out = []
    for q in _queues():
        for v in cmux_home.views(q):  # every repo's manager, not only the one registered last
            s, p = v['manager_surface'], cmux_home.manager_project(v)
            if p:
                out.append((s, p))
            elif s == start:
                out.append((s, cmux_group.project_of(_here_cwd())))
    return out


def _workspaces(tree):
    out = []

    def walk(n):
        if isinstance(n, dict):
            if isinstance(n.get('panes'), list) and isinstance(n.get('ref'), str):
                out.append(n)
                return
            for v in n.values():
                walk(v)
        elif isinstance(n, list):
            for v in n:
                walk(v)
    walk(tree)
    return out


def _sids(x):
    return {x[k] for k in ('id', 'ref') if isinstance(x.get(k), str)}


def _pane_ids(p):
    return _sids(p)


def _surfaces(p):
    return [x for x in p.get('surfaces') or [] if isinstance(x, dict)]


def _ws_of(tree, surface):
    for w in _workspaces(tree):
        for p in w['panes']:
            if isinstance(p, dict) and any(surface in _sids(x) for x in _surfaces(p)):
                return w, p
    return None


def anchor(tree, project, start=None):
    """(workspace node, pane node holding the anchor tab) the lane of `project` tiles into, or None (own workspace)."""
    for s, proj in managers(start):
        if proj == project:
            hit = _ws_of(tree, s)
            if hit:
                return hit
    if start and cmux_group.project_of(_here_cwd()) == project:
        return _ws_of(tree, start)
    return None


def rects(layout, w=WIDE, h=1.0):
    """{pane id or ref: (width, height)} from a cmux `layout` split tree; {} when it has none."""
    out = {}

    def walk(n, w, h):
        if not isinstance(n, dict):
            return
        if isinstance(n.get('pane'), dict):
            for k in _pane_ids(n['pane']):
                out[k] = (w, h)
            return
        kids = [c for c in n.get('children') or [] if isinstance(c, dict)]
        if len(kids) != 2:
            for c in kids:
                walk(c, w, h)
            return
        try:
            f = min(max(float(n.get('split', 0.5)), 0.0), 1.0)
        except (TypeError, ValueError):
            f = 0.5
        if n.get('direction') == 'vertical':
            walk(kids[0], w, h * f)
            walk(kids[1], w, h * (1 - f))
        else:  # horizontal: side by side
            walk(kids[0], w * f, h)
            walk(kids[1], w * (1 - f), h)
    walk(layout, w, h)
    return out


def _lane_panes(ws, d):
    lanes = d['lanes']
    return [p for p in ws['panes'] if isinstance(p, dict) and any(_sids(x) & set(lanes) for x in _surfaces(p))]


def _newest(d, panes):
    """The pane of the most recently opened lane among `panes`, or None."""
    best, at = None, -1
    for p in panes:
        for x in _surfaces(p):
            for i in _sids(x):
                rec = d['lanes'].get(i)
                n = rec.get('n', 0) if isinstance(rec, dict) else -1
                if isinstance(n, int) and n > at:
                    best, at = p, n
    return best


def pick(ws, home_pane, d, cap=None):
    """('split', pane, 'right'|'down') or ('stack', pane, None) or None (no room nightlane may use)."""
    cap = cap or max_panes()
    lp = _lane_panes(ws, d)
    if len(lp) >= cap:
        return ('stack', min(lp, key=lambda p: len(_surfaces(p))), None) if lp else None
    cands = lp or [home_pane]
    sizes = rects(ws.get('layout'))
    sized = [(sizes.get(p.get('ref')) or sizes.get(p.get('id')), i, p) for i, p in enumerate(cands)]
    if sized and all(s for s, _, _ in sized):
        (w, h), _, p = max(sized, key=lambda t: (round(t[0][0] * t[0][1], 6), t[1]))  # ties → the later pane
        return 'split', p, ('right' if w >= h else 'down')
    p = _newest(d, lp) or home_pane
    return 'split', p, ('right' if len(lp) % 2 == 0 else 'down')


def open_lane(b, start, cwd, command=None, name=None):
    """Open a lane tile for `cwd` → the new surface, or None (then the caller opens its own workspace)."""
    try:
        return _open(b, start, cwd, command, name)
    except Exception:
        return None


def _open(b, start, cwd, command, name):
    tree = cmux_split._tree(b)
    if not tree:
        return None
    hit = anchor(tree, cmux_group.project_of(cwd), start)
    if not hit:
        return None
    ws, home_pane = hit
    d = cmux_split.load()
    choice = pick(ws, home_pane, d)
    if not choice:
        return None
    how, pane, direction = choice
    cmd = f'cd {shlex.quote(cwd)} && {command}' if command else f'cd {shlex.quote(cwd)}'
    pane_ref = pane.get('ref') or pane.get('id')
    if how == 'stack':
        r = b.run('new-surface', '--pane', pane_ref, '--workspace', ws['ref'], '--command', cmd)
        new_pane = pane_ref
    else:
        surfs = _surfaces(pane)
        sel = pane.get('selected_surface_id') or pane.get('selected_surface_ref')
        s = sel if isinstance(sel, str) else next((i for x in surfs for i in (x.get('id'), x.get('ref')) if i), None)
        if not s:
            return None
        r = b.run('new-split', direction, '--workspace', ws['ref'], '--surface', s, '--command', cmd)
        new_pane = cmux_split._token(r.stdout, 'pane:')
    if r.returncode:
        return None
    surf = cmux_split._token(r.stdout, 'surface:')
    if not surf:
        return None
    where = None
    for _ in range(cmux_split.TREE_TRIES):  # cmux shows a new split in its tree ~0.15 s late (cmux 0.65)
        where = cmux_split._where(cmux_split._tree(b), surf)
        if where:
            break
        time.sleep(cmux_split.TREE_WAIT)
    d = cmux_split.load()
    d['n'] = int(d.get('n') or 0) + 1 if isinstance(d.get('n'), int) else 1
    ids = sorted((where[2] if where else set()) | {surf})
    rec = {'start': start, 'pane': new_pane or (where[1] if where else None), 'workspace': ws['ref'],
           'key': f'nightlane:{name or surf}', 'ids': ids, 'layout': 'tile', 'n': d['n'], 'cwd': cwd}
    for i in ids:
        d['lanes'][i] = rec
    cmux_split.save(d)
    t = lane_title(rec)
    if t:  # the tile says what it is from the start (Claude retitles it; the supervisor tick puts it back)
        b.run('rename-tab', '--workspace', ws['ref'], '--surface', surf, '--', t)
    return surf


# ---- The progress bar. cmux has one bar per workspace, so the manager workspace's bar shows the COMBINED units
# of its tiled lanes; each tiled lane's own pill carries a text bar instead.
BAR_CELLS = 5


def text_bar(done, total, cells=BAR_CELLS):
    """`▰▰▰▱▱` for 5/8; '' when there are no units."""
    if not total or total <= 0:
        return ''
    f = min(max(int(cells * done / total + 0.5), 0), cells)
    return '▰' * f + '▱' * (cells - f)


def pill_text(text, done, total):
    """The pill with the text bar just before its `U done/total` part (or in front when there is none)."""
    bar = text_bar(done, total)
    if not bar:
        return text
    u = f'U {done}/{total}'
    return text.replace(u, f'{bar} {u}', 1) if u in text else f'{bar} {text}'


def _finished(ids):
    """True when a lane's state file says it is no longer live (it ended without clearing its pill)."""
    from nightlane import core
    for i in ids:
        try:
            with open(os.path.join(core.STATE_DIR, f'{i}.json')) as f:
                st = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(st, dict) and st.get('status'):
            return st['status'] not in core.LIVE + core.HELD
    return False


def _checking(ids):
    """True while nightlane itself checks this lane (core.checking_short of its state file)."""
    from nightlane import core
    for i in ids:
        try:
            with open(os.path.join(core.STATE_DIR, f'{i}.json')) as f:
                st = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(st, dict) and st.get('status'):
            return core.sidebar_state(st) == 'checking'
    return False


def note_units(target, units):
    """Keep this tiled lane's (done, total) — None drops it — and return the bar of its workspace:
    (fraction, label) summed over the workspace's running tiled lanes, or None when none has units."""
    d = cmux_split.load()
    rec = d['lanes'].get(target)
    if not isinstance(rec, dict):
        return None
    key, ws = rec.get('key'), rec.get('workspace')
    for r in d['lanes'].values():
        if isinstance(r, dict) and r.get('key') == key:
            if units:
                r['units'] = [int(units[0]), int(units[1])]
            else:
                r.pop('units', None)
    cmux_split.save(d)
    seen, done, total = set(), 0, 0
    for r in d['lanes'].values():
        if not (isinstance(r, dict) and r.get('layout') == 'tile' and r.get('workspace') == ws):
            continue
        u = r.get('units')
        if r.get('key') in seen or not (isinstance(u, list) and len(u) == 2 and u[1]):
            continue
        if _finished(r.get('ids') or ()):
            continue
        seen.add(r.get('key'))
        done, total = done + u[0], total + u[1]
    if not total:
        return None
    n = len(seen)
    label = f'{done}/{total} units' if n == 1 else f'{n} lanes · {done}/{total} units'
    return done / total, label


# ---- A tiled lane's tab title starts with its short name and units (`mailtester-4 · 5/8`), so every tile says
# what it is even after Claude retitles the tab after its topic. The supervisor tick puts it back (lane tabs only).
def lane_name(rec):
    """The lane's short name (the tab name `run` gave it, kept in the pill key), or None."""
    key = rec.get('key') if isinstance(rec, dict) else None
    name = key[len('nightlane:'):] if isinstance(key, str) and key.startswith('nightlane:') else None
    if not name or name in (rec.get('ids') or ()) or name.startswith('surface:'):
        return None  # no name was given: the key is the surface id
    return name


def lane_title(rec):
    """`mailtester-4 · 5/8` (units from the lane's last paint), `mailtester-4` before any; None without a name."""
    name = lane_name(rec)
    if not name:
        return None
    u = rec.get('units')
    if isinstance(u, list) and len(u) == 2 and u[1]:
        return f'{name} · {u[0]}/{u[1]}'
    return name


def final_title(b, target, done, total):
    """A finished tiled lane's tab is renamed once to `name · d/t done` (`name · done` without units).
    keep_titles stops at the finish, so the title used to keep the last running count (3 Dec: "7/8" on a lane that
    ended 8/8). → True when renamed. Tabs nightlane did not tile are never touched."""
    rec = cmux_split.lane(target)
    if not rec or rec.get('layout') != 'tile':
        return False
    name = lane_name(rec)
    if not name:
        return False
    want = f'{name} · {done}/{total} done' if total else f'{name} · done'
    ws = ['--workspace', rec['workspace']] if rec.get('workspace') else []
    return b.run('rename-tab', *ws, '--surface', target, '--', want).returncode == 0


def _titles(tree):
    """{surface id and ref: (workspace ref, surface ref or id, title)} from a `cmux tree`."""
    out = {}
    for w in _workspaces(tree):
        for p in w['panes']:
            if not isinstance(p, dict):
                continue
            for x in _surfaces(p):
                hit = (w['ref'], x.get('ref') or x.get('id'), x.get('title') if isinstance(x.get('title'), str) else '')
                for i in _sids(x):
                    out[i] = hit
    return out


CHECKING_MARK = ' · checking'


def keep_titles(b, tree=None):
    """Rename every running tiled lane tab whose title does not start with its `name · d/t` → [renamed surface].
    While nightlane itself checks the lane the title is `name · d/t · checking`, and goes back afterwards.
    One tree read; tabs nightlane did not open (not in cmux_split.json as a tiled lane) are never renamed."""
    lanes = cmux_split.load()['lanes']
    recs, seen = [], set()
    for r in lanes.values():
        if isinstance(r, dict) and r.get('layout') == 'tile' and r.get('key') not in seen:
            seen.add(r.get('key'))
            recs.append(r)
    if not recs:
        return []
    tree = tree if tree is not None else cmux_split._tree(b)
    if not tree:
        return []
    where = _titles(tree)
    done = []
    for r in recs:
        want = lane_title(r)
        hit = next((where[i] for i in r.get('ids') or () if i in where), None)
        if not want or not hit or _finished(r.get('ids') or ()):
            continue
        ws, surf, title = hit
        mark = want + CHECKING_MARK
        if _checking(r.get('ids') or ()):
            want = mark  # `name · d/t · checking`: the tab sits at an empty prompt while nightlane checks it
        elif title == mark or title.startswith(mark + ' '):
            title = ''  # the checks are over: the mark goes
        if title == want or title.startswith(want + ' '):
            continue
        if b.run('rename-tab', '--workspace', ws, '--surface', surf, '--', want).returncode == 0:
            done.append(surf)
    return done


# ---- Self-heal. On a supervisor tick (and `nightlane tabs tile`), lanes stacked as tabs while a pane slot is free
# are split off into their own pane (`split-off`: the surface id is kept, so the typer still reaches the lane), and a
# lane sitting in ANOTHER project's manager workspace moves to its own project's (`move-surface`), or to a workspace
# of its own when its project has no manager. Only lane surfaces from cmux_split.json are ever moved, and splitting off
# / adopting happens only in workspaces nightlane owns (`owned_workspaces`).
def layout_sig(tree):
    """What heal looks at, as one string: workspace → panes → surfaces (titles left out). Same string → nothing to do."""
    out = []
    for w in _workspaces(tree or {}):
        out.append([w['ref'], [[p.get('ref'), sorted(x.get('ref') or x.get('id') or '' for x in _surfaces(p))]
                               for p in w['panes'] if isinstance(p, dict)]])
    return json.dumps(out, sort_keys=True)


def _lane_project(rec):
    """The project (main checkout) of a lane: the folder it was opened in, else its lane state's repo/cwd."""
    from nightlane import core
    c = rec.get('cwd')
    for i in ([] if c else rec.get('ids') or ()):
        try:
            with open(os.path.join(core.STATE_DIR, f'{i}.json')) as f:
                st = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(st, dict):
            c = st.get('repo') or st.get('cwd')
            if c:
                break
    return cmux_group.project_of(c) if isinstance(c, str) and c else None


def _running_lanes(d, tree):
    """[(rec, workspace node, pane node, surface node)] of every running lane whose tab is in the tree (unique)."""
    out, seen = [], set()
    for r in d['lanes'].values():
        if not isinstance(r, dict) or r.get('key') in seen:
            continue
        ids = r.get('ids') or ()
        hit = next((h for h in (_ws_of(tree, i) for i in ids) if h), None)
        if not hit or _finished(ids):
            continue
        seen.add(r.get('key'))
        ws, p = hit
        x = next(x for x in _surfaces(p) if _sids(x) & set(ids))
        out.append((r, ws, p, x))
    return out


def owned_workspaces(tree, d):
    """Refs and ids of the workspaces nightlane owns — self-heal moves lanes only there:
    one holding a registered manager tab (any project), or one nightlane opened for a lane (a lane moved to a
    workspace of its own, or the workspace a `nightlane run` lane state records when that lane was not tiled into
    someone's workspace). A helper chat or other owner workspace a lane was tiled into is never one."""
    from nightlane import core, tabs
    owned = set()
    for s, _proj in managers():
        hit = _ws_of(tree, s)
        if hit:
            owned |= {hit[0].get('ref'), hit[0].get('id')}
    for r in d['lanes'].values():
        if isinstance(r, dict) and r.get('layout') == 'own' and r.get('workspace'):
            owned.add(r['workspace'])
    for sid, st in tabs.lane_states(core.STATE_DIR).items():
        if st.get('launcher') != 'run' or st.get('shares_workspace') or not st.get('workspace'):
            continue
        if sid in d['lanes'] or st.get('surface') in d['lanes']:
            continue  # tiled or stacked into a workspace that was already there
        owned.add(st['workspace'])
    owned.discard(None)
    for w in _workspaces(tree):  # a workspace known by either name counts by both
        if {w.get('ref'), w.get('id')} & owned:
            owned |= {w.get('ref'), w.get('id')}
    return owned


def _ours(ws, owned):
    return bool({ws.get('ref'), ws.get('id')} & owned)


def _mark(d, rec, **kw):
    for r in d['lanes'].values():
        if isinstance(r, dict) and r.get('key') == rec.get('key'):
            r.update(kw)


def heal(b, tree=None, cap=None, retry=False, dry_run=False):
    """Fix lanes that are not where the tile layout puts them → [{'name', 'surface', 'kind': 'pane'|'project'|'own', 'ok'}].
    A move cmux refused is not tried again on later ticks (`retry=True`, from `nightlane tabs tile`, tries again).
    dry_run: the same list (every move ok), but nothing is moved and no record is changed.
    After the moves, a running lane left alone in a pane next to others counts as tiled: its record becomes
    layout 'tile', so it gets its `name · d/t` title and joins its workspace's combined bar."""
    if cmux_split.layout() != 'tile':
        return []
    d = cmux_split.load()
    if not any(isinstance(r, dict) for r in d['lanes'].values()):
        return []
    tree = tree if tree is not None else cmux_split._tree(b)
    if not tree:
        return []
    cap = cap or max_panes()
    moves = []

    def done(rec, x, kind, ok):
        sref = x.get('ref') or x.get('id')
        moves.append({'name': lane_name(rec) or sref, 'surface': sref, 'kind': kind, 'ok': ok})
        if not ok:
            _mark(d, rec, heal_failed=True)

    def go(*argv):
        """Run one cmux move → ok; a dry run only says it would."""
        return dry_run or b.run(*argv).returncode == 0

    # 1. a lane in another project's manager workspace goes to its own project's
    mws = {}
    for s, proj in managers():
        hit = _ws_of(tree, s)
        if hit:
            mws.setdefault(hit[0]['ref'], set()).add(proj)
    for rec, ws, p, x in _running_lanes(d, tree):
        here = mws.get(ws['ref'])
        proj = _lane_project(rec)
        if not here or not proj or proj in here or (rec.get('heal_failed') and not retry):
            continue
        sref = x.get('ref') or x.get('id')
        target = next((h for s, pr in managers() if pr == proj for h in [_ws_of(tree, s)] if h), None)
        if target:
            tws, tpane = target
            choice = pick(tws, tpane, d, cap)
            if not choice:
                continue
            how, tp, direction = choice
            ok = go('move-surface', '--surface', sref, '--workspace', tws['ref'],
                    '--pane', tp.get('ref') or tp.get('id'), '--focus', 'false')
            if ok and how == 'split':
                ok = go('split-off', '--surface', sref, direction, '--workspace', tws['ref'], '--focus', 'false')
            if ok:
                _mark(d, rec, workspace=tws['ref'], layout='tile', moved=True)
            done(rec, x, 'project', ok)
        elif dry_run:
            done(rec, x, 'own', True)
        else:
            r = b.run('move-tab-to-new-workspace', '--surface', sref, '--workspace', ws['ref'],
                      '--title', lane_name(rec) or sref, '--focus', 'false')
            if r.returncode == 0:
                _mark(d, rec, workspace=cmux_split._token(r.stdout, 'workspace:'), layout='own', moved=True)
            done(rec, x, 'own', r.returncode == 0)
    if moves and not dry_run:
        cmux_split.save(d)
        tree = cmux_split._tree(b) or {}
    # 2. lanes stacked as tabs while a pane slot is free are split off into their own pane
    gone = {m['surface'] for m in moves}  # a dry run's tree still shows them where they were
    lanes = [ln for ln in _running_lanes(d, tree) if (ln[3].get('ref') or ln[3].get('id')) not in gone]
    ids = set()  # every lane tab nightlane opened, finished ones too: a pane of lane tabs is not "mixed"
    for rec in d['lanes'].values():
        if isinstance(rec, dict):
            ids |= set(rec.get('ids') or ())
    owned = owned_workspaces(tree, d)
    for ws in _workspaces(tree):
        if not _ours(ws, owned):  # never re-tile a helper chat or other owner workspace
            continue
        panes = [p for p in ws['panes'] if isinstance(p, dict)]
        mine = [(rec, p, x) for rec, w, p, x in lanes if w is ws and rec.get('layout') != 'own']
        if not mine:
            continue
        pure = [p for p in panes if _surfaces(p) and all(_sids(x) & ids for x in _surfaces(p))]
        mixed = [(rec, p, x) for rec, p, x in mine if p not in pure]
        extra = []
        for p in pure:  # a pane of lanes keeps its first lane; the others are stacked
            extra += [(rec, q, x) for rec, q, x in mine if q is p][1:]
        sizes = rects(ws.get('layout'))
        free = cap - len(pure)
        for rec, p, x in (mixed + extra)[:max(free, 0)]:
            if rec.get('heal_failed') and not retry:
                continue
            key = p.get('ref') or p.get('id')
            w, h = sizes.get(key) or (WIDE, 1.0)
            direction = 'right' if w >= h else 'down'
            sizes[key] = (w / 2, h) if direction == 'right' else (w, h / 2)
            ok = go('split-off', '--surface', x.get('ref') or x.get('id'), direction, '--workspace', ws['ref'],
                    '--focus', 'false')
            if ok and not dry_run:
                _mark(d, rec, layout='tile', workspace=ws['ref'])
            done(rec, x, 'pane', ok)
    if dry_run:
        return moves
    # 3. A lane that ends up alone in a pane (the one left in an old stack pane) is a tile too
    if moves:
        tree = cmux_split._tree(b) or {}
    adopted = _adopt_lone(d, tree)
    if moves or adopted:
        cmux_split.save(d)
    return moves


def _adopt_lone(d, tree):
    """Mark every running stacked-mode lane (no layout) that is alone in its pane of a split workspace as a tile.
    → the number of records changed (the caller saves)."""
    n = 0
    owned = owned_workspaces(tree, d)
    for rec, ws, p, x in _running_lanes(d, tree):
        if rec.get('layout') in ('tile', 'own') or not _ours(ws, owned):
            continue
        panes = [q for q in ws['panes'] if isinstance(q, dict)]
        if len(panes) > 1 and len(_surfaces(p)) == 1:
            _mark(d, rec, layout='tile', workspace=ws['ref'])
            n += 1
    return n
