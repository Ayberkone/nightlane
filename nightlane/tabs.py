"""`nightlane tabs` — the open lane tabs by project; `nightlane tabs tidy` groups the loose ones.

The list comes from the state dir's lane records (live or held cmux lanes whose tab is still open) plus the manager
tab (`supervisor manager <surface>`). `tidy` puts each lane tab that is in no group into its project's group, with
U1's rules: a group named like the project, else a new one (the manager tab as its header when the manager is in
no group and works on that project). It only ever moves workspaces of nightlane lanes and the manager tab.
"""
import glob
import json
import os
import subprocess
import sys

from nightlane.backends import cmux_group
from nightlane.i18n import t


def _load(p):
    try:
        with open(p) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _tree(b):
    """`cmux tree` as JSON, or None when it cannot be read."""
    tree = cmux_group._json(b, 'tree', '--all', '--json', '--id-format', 'both')
    return tree if isinstance(tree, (dict, list)) else None


# Throwaway workspaces a live check makes (lane rule) and the cmux probes (nl-probe-*)
LEFTOVER_PREFIXES = ('nightlane-test-', 'nl-probe-')


def leftovers(tree):
    """[{workspace, title}] of open workspaces whose title starts with a check prefix. Listed, never closed."""
    out = []

    def walk(n):
        if isinstance(n, dict):
            if 'panes' in n and isinstance(n.get('ref'), str) and str(n.get('title') or '').startswith(
                    LEFTOVER_PREFIXES):
                out.append({'workspace': n['ref'], 'title': n['title']})
            for v in n.values():
                walk(v)
        elif isinstance(n, list):
            for v in n:
                walk(v)
    walk(tree)
    return out


def _tree_index(b, tree=False):
    """{surface id/ref: (workspace ref, workspace title)} from `cmux tree`, or None when it cannot be read."""
    tree = _tree(b) if tree is False else tree
    if not isinstance(tree, (dict, list)):
        return None
    out = {}

    def walk(n, w):
        if isinstance(n, dict):
            if 'panes' in n and isinstance(n.get('ref'), str):
                w = (n['ref'], n.get('title') or '')
            for x in n.get('surfaces') or []:
                if isinstance(x, dict) and w:
                    out.update({x[k]: w for k in ('id', 'ref') if isinstance(x.get(k), str)})
            for v in n.values():
                walk(v, w)
        elif isinstance(n, list):
            for v in n:
                walk(v, w)
    walk(tree, None)
    return out


# The "which tab is what" table. Roles and actions are stable English keys (also the --json values).
MANAGER, LANE_RUNNING, LANE_FINISHED = 'manager', 'lane running', 'lane finished'
HELPER, SHELL, NOT_NIGHTLANE = 'helper Claude session', 'empty shell', 'not nightlane'
TALK_HERE, LEAVE_IT, CAN_CLOSE = 'talk here', 'leave it', 'can close'


def lane_states(state_dir):
    """{surface: lane state} of every cmux lane record in the state dir, any status (finished ones too)."""
    out = {}
    for f in sorted(glob.glob(os.path.join(state_dir, '*.json'))):
        name = os.path.basename(f)[:-5]
        if '.' in name:
            continue  # <surface>.baseline.json and the like
        st = _load(f)
        if isinstance(st, dict) and st.get('goal') and (st.get('backend') or 'cmux') == 'cmux':
            out[name] = st
    return out


def claude_ttys():
    """The ttys running Claude Code (`ps`), or None when ps cannot be read."""
    try:
        r = subprocess.run(['ps', '-axo', 'tty=,comm='], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode:
        return None
    out = set()
    for ln in r.stdout.splitlines():
        tty, _, comm = ln.strip().partition(' ')
        if tty and not tty.startswith('?') and os.path.basename(comm.strip()) in ('claude', 'claude.exe'):
            out.add(tty)
    return out


def _looks_like_claude(title):
    """Claude Code's terminal title: a ✳ or a braille spinner in front, or its name."""
    t0 = (title or '').lstrip()[:1]
    return t0 == '\u2733' or '\u2800' <= t0 <= '\u28ff' or 'Claude Code' in (title or '')


def _workspaces(tree):
    """[(workspace node, [surface dicts])] in tree order."""
    out = []

    def surfaces(n, acc):
        if isinstance(n, dict):
            acc.extend(x for x in n.get('surfaces') or [] if isinstance(x, dict))
            for k, v in n.items():
                if k != 'surfaces':
                    surfaces(v, acc)
        elif isinstance(n, list):
            for v in n:
                surfaces(v, acc)
        return acc

    def walk(n):
        if isinstance(n, dict):
            if 'panes' in n and isinstance(n.get('ref'), str):
                out.append((n, surfaces(n['panes'], [])))
                return
            for v in n.values():
                walk(v)
        elif isinstance(n, list):
            for v in n:
                walk(v)
    walk(tree)
    return out


def busy(s, st, b=None):
    """True when the lane tab's agent is working or waits on a dialog (cmux readiness); unknown counts as not busy."""
    try:
        return b.readiness(s, st.get('workspace')) in ('busy', 'input')
    except Exception:  # noqa: BLE001 — a tab that cannot be read is no reason to fail the list
        return False


def stays(s, st, busy=None, mem=None):
    """SAFETY: why a finished lane tab must stay open even when the owner closes tabs, or ''.
    mem: the supervisor's mem.json (None = not checked). a result that has not landed stays until the
    supervisor wrote its hand-off for this finish — the tab may be the only place the owner sees what it did."""
    from nightlane import supervisor
    from nightlane.land import landed_text
    if st.get('human_at'):
        return 'someone typed here after it finished: close it yourself when done'
    if (mem is not None and not landed_text(st)
            and ((mem.get(s) if isinstance(mem, dict) else None) or {}).get('handoff') != st.get('finished_at')):
        return 'its hand-off is not written yet and it has not landed'
    held = supervisor.question_hold(st)  # the close rule's own answer: a settled question or a landed lane holds nothing
    if held:
        return held
    if busy and busy(s, st):
        return 'its agent is still working'
    return ''


def classify(tree, lanes, q, claude_ttys=None, busy=None, mem=None):
    """One row per open tab: title, role, action, why (+ surface, workspace refs).

    tree: `cmux tree` JSON. lanes: {surface: lane state} (lane_states). q: the supervisor queue (manager_surface).
    claude_ttys: the ttys running claude (None: unknown, then a Claude-looking title marks a helper session).
    Only the manager's workspace and lane workspaces are nightlane's; every other tab is NOT_NIGHTLANE with a blank
    title and why, so another project's tab titles never reach a report. Only a finished lane is CAN_CLOSE,
    and only when `stays` finds no reason to keep it (busy: (surface, state) → True while its agent works; None = not
    checked). a workspace `nightlane run` opened for a lane (its state's `workspace`) is nightlane's too,
    so older finished lanes there are offered; a lane started in an owner's chat does not make that workspace ours.
    mem: the supervisor's mem.json, so a finished lane with no hand-off yet (and not landed) stays.
    """
    from nightlane import core
    mgrs = manager_projects(q)  # every project's manager tab, not only the one registered last
    opened = {st.get('workspace') for st in lanes.values() if st.get('launcher') == 'run' and st.get('workspace')}
    rows = []
    for w, ss in _workspaces(tree):
        keys = [k for x in ss for k in (x.get('id'), x.get('ref')) if k]
        ours = any(k in mgrs for k in keys) or any(k in lanes for k in keys) or bool(
            {w.get('ref'), w.get('id')} & opened)
        for x in ss:
            sid = x.get('id') or x.get('ref')
            row = {'surface': sid, 'surface_ref': x.get('ref'), 'workspace': w.get('ref'),
                   'title': '', 'workspace_title': '', 'role': NOT_NIGHTLANE, 'action': '', 'why': ''}
            rows.append(row)
            if not ours:
                continue
            row['title'] = x.get('title') or w.get('title') or ''
            row['workspace_title'] = w.get('title') or ''
            st = lanes.get(x.get('id')) or lanes.get(x.get('ref'))
            mk = next((k for k in (x.get('id'), x.get('ref')) if k and k in mgrs), None)
            if mk:
                row.update(role=MANAGER, action=TALK_HERE, project=mgrs[mk],
                           why=(f'the manager of {cmux_group.project_name(mgrs[mk])}: tell it what you want'
                                if len(mgrs) > 1 and mgrs[mk] else 'the manager: tell it what you want'))
            elif st is not None:
                status = st.get('status') or '?'
                goal = os.path.basename(str(st.get('goal') or ''))
                row['lane'] = lane_name(goal)  # `tabs close <lane>`: the tab's title says more ("x · 9/9 done")
                if status in core.LIVE + core.HELD:
                    row.update(role=LANE_RUNNING, action=LEAVE_IT, why=f'lane {goal} is {status}')
                else:
                    keep = stays(x.get('id') if x.get('id') in lanes else x.get('ref'), st, busy, mem)
                    row.update(role=LANE_FINISHED, action=LEAVE_IT if keep else CAN_CLOSE,
                               why=f'lane {goal} is {status}; {keep or "nothing runs here"}')
            elif (x.get('tty') in claude_ttys) if claude_ttys is not None else _looks_like_claude(x.get('title')):
                row.update(role=HELPER, why='a Claude session nightlane did not start: yours to keep or close')
            else:
                row.update(role=SHELL, why='a shell nightlane did not start: yours to keep or close')
    return rows


def manager_projects(q):
    """{manager tab: its project or None} for every registered manager (supervisor.manager_tabs): each repo's own
    manager and the single older registration (`manager_surface`)."""
    from nightlane import supervisor
    return {tab: _manager_project(q, tab) for tab in supervisor.manager_tabs(q)}


def _manager_project(q, tab=None):
    """The project of manager tab `tab` (default: the single older registration, `manager_surface`): the repo it is
    registered for in `managers`; for the older registration its hand-off file's folder (cmux_home.manager_project),
    else this shell's folder when run in that tab."""
    from nightlane import supervisor
    from nightlane.backends import cmux_home
    repo, _m = supervisor.manager_of_tab(q, tab or q.get('manager_surface'))
    if repo:
        return cmux_group.project_of(repo)
    if tab and tab != q.get('manager_surface'):
        return None
    p = cmux_home.manager_project(q)
    if p:
        return p
    here = os.environ.get('CMUX_SURFACE_ID')
    if here and here == q.get('manager_surface'):
        return cmux_group.project_of(os.getcwd())
    return None


def collect(b, state_dir=None, tree=False):
    """(rows, cmux groups or None). A row: project, project_path, tab, goal, state, group, workspace, surface, manager."""
    from nightlane import core, tabname
    sd = state_dir or core.STATE_DIR
    gs = cmux_group.groups(b)
    idx = _tree_index(b, tree)
    names = {g['ref']: g.get('name') or g['ref'] for g in gs or []}
    rows = []

    def add(surface, project, tab, goal, state, manager=False):
        w = (idx or {}).get(surface)
        if idx is not None and not w:
            return  # the tab is closed
        ws = w[0] if w else None
        g = cmux_group.group_of(gs or [], ws) if ws else None
        rows.append({'project': cmux_group.project_name(project) if project else None, 'project_path': project,
                     'tab': tab or (w[1] if w else '') or surface, 'goal': goal, 'state': state,
                     'group': names.get(g) if g else None, 'workspace': ws, 'surface': surface, 'manager': manager})

    for f in sorted(glob.glob(os.path.join(sd, '*.json'))):
        st = _load(f)
        if not isinstance(st, dict) or st.get('status') not in core.LIVE + core.HELD or not st.get('goal'):
            continue
        if (st.get('backend') or 'cmux') != 'cmux':
            continue  # tmux / herdr / headless lanes have no cmux tab
        cwd = st.get('repo') or st.get('cwd') or os.path.dirname(os.path.abspath(str(st['goal'])))
        add(os.path.basename(f)[:-5], cmux_group.project_of(cwd), tabname.short_goal(st['goal']),
            os.path.basename(str(st['goal'])), st['status'])
    q = _load(os.path.join(sd, 'supervisor', 'queue.json')) or {}
    for mgr, project in (manager_projects(q) if isinstance(q, dict) else {}).items():  # one row per project's manager
        if not any(r['surface'] == mgr for r in rows):
            w = (idx or {}).get(mgr)
            add(mgr, project, w[1] if w else None, None, 'manager', manager=True)
    rows.sort(key=lambda r: (r['project'] or '~', not r['manager'], r['tab']))
    return rows, gs


def show(rows, gs, left=(), which=None):
    if gs is None:
        print(t('tabs.no_cmux'))
    _show_rows(rows, gs)
    if left:
        print(t('tabs.leftovers'))
        for x in left:
            print(f"  {x['title']}  ({x['workspace']})")
    if which is not None:
        show_which(which)


def show_which(which):
    """The "which tab is what" table, ending with one line that points at ONE tab."""
    print()
    print(t('tabs.which_head'))
    if which:
        cols = [(r['title'] or '-', r['role'], r['action'] or '-', r['why']) for r in which]
        head = (t('tabs.col_tab'), t('tabs.col_role'), t('tabs.col_action'), t('tabs.col_why'))
        w = [max(len(c[i]) for c in cols + [head]) for i in range(3)]
        for c in [head] + cols:
            print(f"  {c[0]:<{w[0]}}  {c[1]:<{w[1]}}  {c[2]:<{w[2]}}  {c[3]}".rstrip())
    talk = talk_here(which)
    if not talk:
        print(t('tabs.no_talk_here'))
    elif len(talk) == 1:
        print(t('tabs.talk_here', tab=talk[0]['title'] or talk[0]['surface']))
    else:  # run outside every manager's project: one line per project
        for r in talk:
            print(t('tabs.talk_here_of', tab=r['title'] or r['surface'],
                    project=cmux_group.project_name(r['project']) if r.get('project') else '?'))


def talk_here(which, cwd=None):
    """The manager rows to point at: the one of the project `cwd` (default: this shell's folder) is in, else every
    manager row (one per project). With one manager, that one."""
    mgrs = [r for r in which or [] if r['action'] == TALK_HERE]
    if len(mgrs) > 1:
        here = cmux_group.project_of(cwd or os.getcwd())
        mine = [r for r in mgrs if r.get('project') and os.path.realpath(r['project']) == here]
        if mine:
            return mine[:1]
    return mgrs


def _show_rows(rows, gs):
    if not rows:
        print(t('tabs.none'))
        return
    w = max(len(r['tab']) for r in rows)
    g = max(len(r['goal'] or t('tabs.manager_goal')) for r in rows)
    last = object()
    for r in rows:
        if r['project_path'] != last:
            last = r['project_path']
            print(f"{r['project'] or t('tabs.unknown_project')}" + (f"  ({r['project_path']})" if last else ''))
        grp = t('tabs.group', name=r['group']) if r['group'] else t('tabs.not_grouped')
        print(f"  {r['tab']:<{w}}  {(r['goal'] or t('tabs.manager_goal')):<{g}}  {r['state']:<11} {grp}")
    if gs is not None and any(not r['group'] and r['workspace'] and not r['manager'] for r in rows):
        print(t('tabs.tidy_hint'))


def tidy(b, rows, gs, dry_run=False):
    """Group every loose lane tab; one printed line per moved tab. → number of changes."""
    by_name = {g.get('name'): g['ref'] for g in gs if g.get('name')}
    mgr = next((r for r in rows if r['manager'] and r['workspace'] and not r['group'] and r['project_path']), None)
    n = 0
    seen = {r['workspace'] for r in rows if r['manager']}  # a lane split beside the manager is its workspace
    for r in rows:
        if r['manager'] or r['group'] or not r['workspace'] or r['workspace'] in seen:
            continue
        seen.add(r['workspace'])  # two lanes stacked in one workspace: move it once
        name = r['project']
        ref = by_name.get(name)
        if ref:
            ok = dry_run or b.ok('workspace-group', 'add', '--group', ref, '--workspace', r['workspace'])
            lines = [t('tabs.moved', tab=r['tab'], group=name)]
        else:
            head = mgr if mgr and mgr['project_path'] == r['project_path'] else None
            refs = ([head['workspace']] if head else []) + [r['workspace']]
            ref = '(new)' if dry_run else cmux_group.create_group(b, r['project_path'], refs)
            ok = bool(ref)
            lines = ([t('tabs.moved_head', tab=head['tab'], group=name)] if head else []) + [
                t('tabs.moved_new', tab=r['tab'], group=name)]
            if ok:
                by_name[name] = ref
                if head:
                    mgr = None
        if not ok:
            print(t('tabs.failed', tab=r['tab'], group=name))
            continue
        for ln in lines:
            print(ln)
            n += 1
    if not n:
        print(t('tabs.nothing'))
    elif dry_run:
        print(t('tabs.dry_run'))
    return n


def lane_name(goal):
    """`manager-stopfail` for NIGHTLANE-manager-stopfail.md (the name `nightlane status` and the tab title show)."""
    base = os.path.basename(str(goal or ''))
    base = base[:-3] if base.endswith('.md') else base
    return base[len('NIGHTLANE-'):] if base.startswith('NIGHTLANE-') else base


def _names(r):
    """What the owner may call a row: its surface id or ref, its title, and for a lane tab its lane name and goal
    file (16 Dec: `tabs close manager-stopfail` was refused three times while the row's title read
    "manager-stopfail · 9/9 done")."""
    out = {r['surface'], r['surface_ref'], r['title']}
    if r.get('lane'):
        out |= {r['lane'], f"NIGHTLANE-{r['lane']}.md"}
    return out - {None, ''}


def _pick(which, names):
    """The can-close rows the owner named (a list number, title, lane name, surface id or ref) → (rows, refused
    names). A name that matches no can-close row is refused, even when it names a real tab (the manager, a running
    lane, a shell, a helper session or another project's tab); so is a name two can-close rows share."""
    can = [r for r in which if r['action'] == CAN_CLOSE]
    picked, refused = [], []
    for n in names:
        hit = [can[int(n) - 1]] if n.isdigit() and 0 < int(n) <= len(can) else [r for r in can if n in _names(r)]
        if len(hit) != 1:
            refused.append(n)
        elif hit[0] not in picked:
            picked.append(hit[0])
    return picked, refused


def _refusal(which, name):
    """Why a named tab is not closed; another project's tab is never described."""
    same = [x for x in which if x['action'] == CAN_CLOSE and name in _names(x)]
    if len(same) > 1:
        return t('tabs.close_ambiguous', name=name, n=len(same))
    r = next((x for x in which if name in _names(x)), None)
    if r is None:
        return t('tabs.close_unknown', name=name)
    if r['role'] == NOT_NIGHTLANE:
        return t('tabs.close_not_ours', name=name)
    return t('tabs.close_refused', name=name, role=r['role'], action=r['action'] or '-')


def close(b, which, names=(), ask=None, dry_run=False, yes=False):
    """Close only can-close rows, only when the owner says so. No names: list them and ask once (y/N).
    Names: close exactly those rows; any name that is not a can-close row refuses the whole call. → exit code.
    dry_run: print what would be closed; never asks, never closes. yes: no y/N.
    The last tab of a workspace takes the workspace with it; a tab that still shares one closes alone."""
    if names:
        rows, refused = _pick(which, list(names))
        if refused:
            for n in refused:
                print(_refusal(which, n))
            print(t('tabs.close_none_closed'))
            return 1
    else:
        rows = [r for r in which if r['action'] == CAN_CLOSE]
        if not rows:
            print(t('tabs.close_nothing'))
            return 0
        print(t('tabs.close_list'))
        w = max(len(r['title'] or r['surface']) for r in rows)
        for i, r in enumerate(rows, 1):
            print(f"  {i}. {(r['title'] or r['surface']):<{w}}  {r['why']}")
        if dry_run:
            print(t('tabs.dry_run'))
            return 0
        if not yes and ask is None and not sys.stdin.isatty():  # s5: a script has no one to answer y/N; never wait
            print(t('tabs.close_no_tty'))
            return 0
        try:
            ans = 'y' if yes else (ask or input)(t('tabs.close_ask', n=len(rows)))
        except EOFError:
            ans = ''
        if ans.strip().lower() not in ('y', 'yes', 'e', 'evet'):
            print(t('tabs.close_none_closed'))
            return 0
    if dry_run:
        for r in rows:
            print(t('tabs.would_close', tab=r['title'] or r['surface']))
        print(t('tabs.dry_run'))
        return 0
    per_ws = {}
    for r in which:
        per_ws[r['workspace']] = per_ws.get(r['workspace'], 0) + 1
    bad = 0
    for r in rows:
        name = r['title'] or r['surface']
        if per_ws.get(r['workspace']) == 1:  # its last tab: the workspace goes with it
            ok = b.close_tab(r['surface'], r['workspace'])
        else:  # it shares its workspace: close only the tab, never the workspace
            ok = b.ok('close-surface', '--surface', r['surface'], '--force')
        if ok:
            per_ws[r['workspace']] -= 1
        print(t('tabs.closed', tab=name) if ok else t('tabs.close_failed', tab=name))
        bad += not ok
    return 1 if bad else 0


def tile(b, dry_run=False):
    """`nightlane tabs tile` — the supervisor tick's self-heal, once, now; one line per move. → exit code.
    dry_run: one "would move" line per move; nothing is moved, renamed or recorded."""
    from nightlane.backends import cmux_split, cmux_tile
    if cmux_split.layout() != 'tile':
        print(t('tabs.tile_off', layout=cmux_split.layout()))
        return 0
    tree = cmux_split._tree(b)
    if not tree:
        print(t('tabs.no_cmux_tile'))
        return 1
    moves = cmux_tile.heal(b, tree, retry=True, dry_run=dry_run)
    for mv in moves:
        key = f"tabs.tile_would_{mv['kind']}" if dry_run else (
            f"tabs.tile_{mv['kind']}" if mv['ok'] else 'tabs.tile_failed')
        print(t(key, tab=mv['name']))
    if not moves:
        print(t('tabs.tile_nothing'))
    if dry_run:
        if moves:
            print(t('tabs.dry_run'))
        return 0
    cmux_tile.keep_titles(b)  # every lane now alone in its pane says `name · d/t` at once
    return 1 if any(not mv['ok'] for mv in moves) else 0


def parser():
    """The `nightlane tabs` argument parser (docs/guides/tabs.md's commands are checked against it)."""
    from nightlane import core
    p = core.Parser(prog='nightlane tabs', description='Which tab is what: the open lane tabs by project, then every '
                                'tab with its role and one action (cmux).')
    p.add_argument('action', nargs='?', choices=('tidy', 'close', 'tile'),
                   help="tidy: put loose lane tabs into their project's group; close: close the \"can close\" tabs "
                        "(asks once y/N), or only the ones named; tile: give every stacked lane its own pane and move "
                        "lanes that sit in another project's workspace (lane tabs only)")
    p.add_argument('names', nargs='*', help='close: the tabs to close (list number, title or surface)')
    p.add_argument('--json', action='store_true', help='the list as JSON')
    p.add_argument('--dry-run', action='store_true', help='tidy, tile, close: print what would change, change nothing')
    p.add_argument('--yes', '-y', action='store_true', help='close: close the "can close" tabs without the y/N')
    return p


def cli(argv, state_dir=None):
    p = parser()
    a = p.parse_args(argv)
    from nightlane.backends.cmux import CmuxBackend
    b = CmuxBackend()
    if a.action == 'tile':
        if a.names:
            p.error('tab names go with `close` only')
        return tile(b, a.dry_run)
    tree = _tree(b)
    rows, gs = collect(b, state_dir, tree)
    left = leftovers(tree)
    which = None
    if isinstance(tree, (dict, list)):
        from nightlane import core
        sd = state_dir or core.STATE_DIR
        q = _load(os.path.join(sd, 'supervisor', 'queue.json'))
        mem = _load(os.path.join(sd, 'supervisor', 'mem.json'))
        which = classify(tree, lane_states(sd), q if isinstance(q, dict) else {}, claude_ttys(),
                         busy=lambda s, st: busy(s, st, b), mem=mem if isinstance(mem, dict) else {})
        by = {r['surface']: r for r in which}
        by.update({r['surface_ref']: r for r in which if r['surface_ref']})
        for r in rows:  # the old rows gain role/action/why next to their keys
            c = by.get(r['surface']) or {}
            r.update(role=c.get('role', ''), action=c.get('action', ''), why=c.get('why', ''))
    if a.names and a.action != 'close':
        p.error('tab names go with `close` only')
    if a.action == 'close':
        if which is None:
            print(t('tabs.no_cmux_close'))
            return 1
        return close(b, which, a.names, dry_run=a.dry_run, yes=a.yes)
    if a.action == 'tidy':
        if gs is None:
            print(t('tabs.no_cmux_tidy'))
            return 1
        tidy(b, rows, gs, a.dry_run)
        return 0
    if a.json:
        talk = next((r['surface'] for r in talk_here(which)), None)
        print(json.dumps({'cmux': gs is not None, 'tabs': rows, 'leftovers': left, 'which': which,
                          'talk_here': talk}, indent=1))
        return 0
    show(rows, gs, left, which)
    return 0
