"""The manager's workspace is easy to find in the cmux sidebar.

The registered manager tab's workspace is named `<project> ★ talk here` and the manager tab itself `★ manager`
(lanes split into the same workspace, so the workspace name alone does not say which pane to type in; Claude Code
retitles its tab with each chat's topic, so the tick puts it back). The workspace is the first (the header) of
its project's group, which is titled `<project> ★` and pinned. Its description (the sidebar's second line) is live:
`2 lanes running · 1 question for you`, or `all quiet`. The supervisor puts all of that back when it drifts, on the
manager's workspace and its group only: other workspaces, groups and tabs are never renamed or moved.
A group is renamed, pinned or re-ordered only when it is surely this project's (`sure_group`).
Anything going wrong (an older cmux, a refused call, garbage output) → that fix is skipped; nothing raises.
`cmux_home = "off"` in the config (or NIGHTLANE_CMUX_HOME=off) leaves the manager's workspace alone.
"""
import os

from nightlane import config
from nightlane.backends import cmux_group, cmux_tile

STAR = '★'


def enabled():
    return str(config.get('NIGHTLANE_CMUX_HOME', 'auto')).strip().lower() not in ('off', '0', 'false', 'no')


def home_name(project):
    from nightlane.i18n import t
    return t('home.name', name=cmux_group.project_name(project), star=STAR)


def group_name(project):
    return f'{cmux_group.project_name(project)} {STAR}'


def tab_title():
    from nightlane.i18n import t
    return t('home.tab', star=STAR)


def describe(running, questions):
    """The manager workspace's second sidebar line for `running` lanes and `questions` waiting for the owner."""
    from nightlane.i18n import t
    parts = []
    if running:
        parts.append(t('home.running', n=running))
    if questions:
        parts.append(t('home.questions', n=questions))
    return ' · '.join(parts) if parts else t('home.quiet')


def manager_project(q):
    """The project (main checkout) of the queue's `manager_surface`: the repo it is registered for in `managers`;
    for a registration from before per-repo managers, the folder of its hand-off file, else the project saved when
    the tab became the manager; else None. (8 Dec: a top-level `handoff` kept from one repo's manager named another
    repo's manager workspace after the first repo, so the per-repo registration comes first.)"""
    mgr = (q or {}).get('manager_surface')
    for repo, m in ((q or {}).get('managers') or {}).items():
        if mgr and isinstance(m, dict) and m.get('surface') == mgr and isinstance(repo, str) and repo:
            return cmux_group.project_of(repo)
    h = (q or {}).get('handoff')
    if isinstance(h, str) and h:
        return cmux_group.project_of(os.path.dirname(h))
    p = (q or {}).get('manager_project')
    return p if isinstance(p, str) and p else None


def views(q):
    """One queue per registered manager, as keep_home reads it: [{'manager_surface', 'handoff', 'managers'}] for
    every repo in `managers`, then a `manager_surface` registered before per-repo managers. Every repo's manager
    keeps its name, not only the one registered last."""
    q = q or {}
    out, seen = [], set()
    for repo, m in (q.get('managers') or {}).items():
        s = m.get('surface') if isinstance(m, dict) else None
        if isinstance(s, str) and s and s not in seen:
            seen.add(s)
            out.append({'manager_surface': s, 'handoff': m.get('handoff') or None, 'managers': {repo: m}})
    s = q.get('manager_surface')
    if isinstance(s, str) and s and s not in seen:
        out.append({k: q.get(k) for k in ('manager_surface', 'handoff', 'manager_project')})
    return out


def _ok(r):
    return r is not None and not r.returncode


def keep_home(b, q, running, questions, tree=None, lanes=(), project_of=None):
    """Put the manager workspace's name, description and group (name, first place, pinned) back where they drifted
    → the list of fixes made, e.g. ['name', 'tab', 'description', 'group-first']. [] when there is no manager in cmux.
    The group is changed only when it is surely this project's (see `sure_group`); else the
    list ends with 'group-left: <why>' and the group is left as it is. `lanes`: [(surface, lane state)] (tell which
    project a workspace is); `project_of`: folder → project (default cmux_group.project_of)."""
    mgr = (q or {}).get('manager_surface')
    project = manager_project(q)
    if not mgr or not project or not enabled():
        return []
    tree = tree if tree is not None else cmux_group._json(b, 'tree', '--all', '--json', '--id-format', 'both')
    hit = cmux_tile._ws_of(tree or {}, mgr)
    if not hit:
        return []
    ws = hit[0]
    W = ws['ref']
    done = []
    name, desc = home_name(project), describe(running, questions)
    if ws.get('title') != name and _ok(b.run('workspace-action', '--action', 'rename', '--workspace', W,
                                             '--title', name)):
        done.append('name')
    hit = cmux_tile._titles(tree).get(mgr)  # (workspace ref, surface ref, title)
    if hit and hit[2] != tab_title() and _ok(b.run('rename-tab', '--workspace', W, '--surface', hit[1], '--',
                                                   tab_title())):
        done.append('tab')
    if ws.get('description') != desc and _ok(b.run('workspace-action', '--action', 'set-description',
                                                   '--workspace', W, '--description', desc)):
        done.append('description')
    if cmux_group.enabled():
        known = ws_projects(tree, W, project, lanes, project_of or cmux_group.project_of)
        done += _keep_group(b, project, W, known)
    return done


def ws_projects(tree, W, project, lanes=(), project_of=None):
    """{workspace ref: {projects}} for the workspaces nightlane can place: the manager's own `W` (= `project`), a
    workspace holding a registered manager (its project), a workspace holding a lane tab or recorded as a lane's
    `workspace` (the project of the lane's repo). A workspace not in the result is one nightlane cannot place."""
    project_of = project_of or cmux_group.project_of
    out = {W: {project}}
    seen = {}

    def proj(path):
        if path not in seen:
            seen[path] = project_of(path)
        return seen[path]
    try:
        mgrs = cmux_tile.managers()
    except Exception:  # placing is best effort: unknown is "not sure"
        mgrs = []
    for w in cmux_tile._workspaces(tree or {}):
        ids = cmux_tile._sids(w)
        surfs = {k for p in w['panes'] if isinstance(p, dict)
                 for x in cmux_tile._surfaces(p) for k in cmux_tile._sids(x)}
        here = set()
        for s, p in mgrs:
            if s in surfs and p:
                here.add(p)
        for s, st in lanes or ():
            if not isinstance(st, dict):
                continue
            c = st.get('repo') or st.get('cwd')
            if isinstance(c, str) and c and (s in surfs or st.get('workspace') in ids):
                here.add(proj(c))
        if here:
            out.setdefault(w['ref'], set()).update(here)
    return out


def sure_group(g, project, W, known):
    """(True, '') when group `g` is surely `project`'s: it already has the manager workspace `W` first, or every
    member is a workspace nightlane places in `project` only; else (False, why)."""
    if g.get('anchor_workspace_ref') == W:
        return True, ''
    members = [m for m in (g.get('member_workspace_refs') or []) if isinstance(m, str)]
    if g.get('anchor_workspace_ref') and g['anchor_workspace_ref'] not in members:
        members.append(g['anchor_workspace_ref'])
    other = sorted({p for m in members for p in known.get(m, ()) if p != project})
    if other:
        return False, 'it also holds ' + ', '.join(cmux_group.project_name(p) for p in other)
    unknown = [m for m in members if m != W and m not in known]
    if unknown:
        return False, f'{len(unknown)} of its workspaces nightlane cannot place'
    return True, ''


def _keep_group(b, project, W, known=None):
    known = known if known is not None else {W: {project}}
    gs = cmux_group.groups(b)
    if gs is None:
        return []  # an older cmux without groups
    want, done = group_name(project), []
    g = next((x for x in gs if x.get('anchor_workspace_ref') == W or W in (x.get('member_workspace_refs') or [])),
             None)
    if g is None:  # the manager is loose: join its project's group (lanes may have made one), else make one
        g = next((x for x in gs if x.get('name') in (want, cmux_group.project_name(project))), None)
        if g is not None:
            sure, why = sure_group(g, project, W, known)
            if not sure:
                return [f"group-left: {g.get('name')}: {why}"]
            if not _ok(b.run('workspace-group', 'add', '--group', g['ref'], '--workspace', W)):
                return []
            done.append('group-join')
            g = dict(g, anchor_workspace_ref=None)
        else:
            ref = cmux_group.create_group(b, project, [W])
            if not ref:
                return []
            done.append('group-new')
            g = {'ref': ref, 'name': cmux_group.project_name(project), 'anchor_workspace_ref': W, 'is_pinned': False}
    else:
        sure, why = sure_group(g, project, W, known)
        if not sure:
            return [f"group-left: {g.get('name')}: {why}"]
    if g.get('anchor_workspace_ref') != W and _ok(b.run('workspace-group', 'set-anchor', '--group', g['ref'],
                                                        '--workspace', W)):
        done.append('group-first')
    if g.get('name') != want and _ok(b.run('workspace-group', 'rename', g['ref'], '--name', want)):
        done.append('group-name')
    if not g.get('is_pinned') and _ok(b.run('workspace-group', 'pin', g['ref'])):
        done.append('group-pin')
    return done


# `nightlane go [project]` brings the manager tab of this (or the named) project to the front, from any shell.

def _window_of(tree, ws_ref):
    for w in (tree or {}).get('windows') or []:
        if isinstance(w, dict) and any(isinstance(x, dict) and x.get('ref') == ws_ref
                                       for x in w.get('workspaces') or []):
            return w.get('ref') if isinstance(w.get('ref'), str) else None
    return None


def find_project(arg, mgrs):
    """The project `arg` names: a registered manager's project by folder name or path; else the repo holding the
    path `arg`; None when nothing matches."""
    for _, p in mgrs:
        if arg in (cmux_group.project_name(p), p):
            return p
    path = os.path.abspath(os.path.expanduser(arg))
    return cmux_group.project_of(path) if os.path.isdir(path) else None


def go(argv, b=None, cwd=None):
    """`nightlane go [project]`: focus the manager tab of the project → exit code (1: no manager, cmux not reachable
    or the tab is gone)."""
    from nightlane.i18n import t
    if argv and argv[0] in ('-h', '--help'):
        print(t('go.usage'))
        return 0
    mgrs = [(s, p) for s, p in cmux_tile.managers() if p]
    arg = argv[0] if argv else None
    project = find_project(arg, mgrs) if arg else cmux_group.project_of(cwd or os.getcwd())
    name = cmux_group.project_name(project) if project else arg
    hits = list(dict.fromkeys(s for s, p in mgrs if p == project))
    if not hits:
        print(t('go.none', name=name))
        print(t('tabs.no_talk_here'))
        others = sorted({cmux_group.project_name(p) for _, p in mgrs if p != project})
        if others:
            print(t('go.others', names=', '.join(others)))
        return 1
    if b is None:
        from nightlane.backends.cmux import CmuxBackend
        b = CmuxBackend()
    try:
        tree = cmux_group._json(b, 'tree', '--all', '--json', '--id-format', 'both')
    except Exception:
        tree = None
    if not isinstance(tree, dict):
        print(t('go.no_cmux', tab=hits[0]))
        return 1
    for s in hits:
        hit = cmux_tile._ws_of(tree, s)
        if not hit:
            continue
        W = hit[0]['ref']
        win = _window_of(tree, W)
        wargs = ['--window', win] if win else []
        steps = ([['focus-window', '--window', win]] if win else []) + [
            ['select-workspace', '--workspace', W] + wargs,
            ['focus-panel', '--panel', s, '--workspace', W] + wargs]
        if all(_ok(b.run(*x)) for x in steps):
            print(t('go.done', name=hit[0].get('title') or name, tab=s))
            return 0
        print(t('go.refused', tab=s))
        return 1
    print(t('go.gone', name=name, tab=hits[0]))
    return 1


# One manager per project. When another tab takes over, the old manager's workspace gives up the name.

def hand_over(b, q, old, running, questions):
    """Tab `old` is no longer the manager (q's manager_surface is the new one): its workspace, when it still carries
    `<project> ★ talk here` and is not also the new manager's, gets its own name and description back (cmux's
    clear-name / clear-description), and the old tab drops `★ manager`; then the new manager's workspace is named and placed at once (keep_home).
    → the list of changes made."""
    project = manager_project(q)
    if not project or not enabled():
        return []
    tree = cmux_group._json(b, 'tree', '--all', '--json', '--id-format', 'both')
    o, n = cmux_tile._ws_of(tree or {}, old), cmux_tile._ws_of(tree or {}, q.get('manager_surface'))
    done = []
    if o and (not n or o[0]['ref'] != n[0]['ref']) and o[0].get('title') == home_name(project):
        W = o[0]['ref']
        if _ok(b.run('workspace-action', '--action', 'clear-name', '--workspace', W)):
            done.append('old-name')
        if o[0].get('description') and _ok(b.run('workspace-action', '--action', 'clear-description',
                                                  '--workspace', W)):
            done.append('old-description')
    hit = cmux_tile._titles(tree or {}).get(old) if old else None
    if hit and old != q.get('manager_surface') and hit[2] == tab_title() and _ok(
            b.run('tab-action', '--action', 'clear-name', '--workspace', hit[0], '--tab', hit[1])):
        done.append('old-tab')
    return done + keep_home(b, q, running, questions, tree=tree)
