"""W40: lane tabs sort themselves by project in the cmux sidebar.

A new lane tab joins its project's cmux workspace group. The project is the main checkout of the lane's folder (so a
worktree `~/nightlane-wave6-x` and `~/nightlane` are one project); a folder outside git is its own project. The group:
  1. the group the starting tab ($CMUX_WORKSPACE_ID) is already in;
  2. else a group named like the project;
  3. else a new one, named like the project, with the starting tab as its header when that tab works in the same
     project, and a colour that is the same for the same project every time.
Anything going wrong (an older cmux without groups, a refused call, garbage output) → None: the tab opens loose.
`cmux_group = "off"` in the config (or NIGHTLANE_CMUX_GROUP=off) turns this off.
"""
import hashlib
import json
import os
import subprocess

from nightlane import config

# readable on both a light and a dark sidebar
PALETTE = ('#8B5CF6', '#E8833A', '#14B8A6', '#3B82F6', '#EC4899', '#84CC16', '#F59E0B', '#06B6D4')


def enabled():
    return str(config.get('NIGHTLANE_CMUX_GROUP', 'auto')).strip().lower() not in ('off', '0', 'false', 'no')


def project_of(cwd):
    """The main checkout holding `cwd` (absolute, real path); `cwd` itself when it is not in a git repo."""
    cwd = os.path.realpath(cwd)
    try:
        r = subprocess.run(['git', 'rev-parse', '--git-common-dir'], cwd=cwd, capture_output=True, text=True,
                           timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return cwd
    common = r.stdout.strip()
    if r.returncode or not common:
        return cwd
    common = os.path.realpath(os.path.join(cwd, common))
    return os.path.dirname(common) if os.path.basename(common) == '.git' else common


def color_for(project):
    return PALETTE[int(hashlib.sha1(project.encode('utf-8')).hexdigest(), 16) % len(PALETTE)]


def _json(b, *args):
    r = b.run(*args)
    if r.returncode:
        return None
    try:
        return json.loads(r.stdout)
    except ValueError:
        return None


def groups(b):
    """`workspace-group list --json` groups, or None (older cmux, refused, garbage)."""
    d = _json(b, 'workspace-group', 'list', '--json')
    g = d.get('groups') if isinstance(d, dict) else None
    return [x for x in g if isinstance(x, dict) and isinstance(x.get('ref'), str)] if isinstance(g, list) else None


def workspace_ref(b, ws_id):
    """The `workspace:N` ref of workspace `ws_id` (a UUID as in $CMUX_WORKSPACE_ID, or already a ref)."""
    if not ws_id or ws_id.startswith('workspace:'):
        return ws_id or None
    found = []

    def walk(n):
        if isinstance(n, dict):
            if ws_id in (n.get('id'), n.get('ref')) and isinstance(n.get('ref'), str) and 'panes' in n:
                found.append(n['ref'])
            for v in n.values():
                walk(v)
        elif isinstance(n, list):
            for v in n:
                walk(v)
    walk(_json(b, 'tree', '--all', '--json', '--id-format', 'both'))
    return found[0] if found else None


def group_of(gs, ws_ref):
    for g in gs:
        if ws_ref and (ws_ref == g.get('anchor_workspace_ref') or ws_ref in (g.get('member_workspace_refs') or [])):
            return g['ref']
    return None


def pick_group(b, cwd, caller_ws=None, caller_cwd=None):
    """The group ref a new lane tab in `cwd` joins (created when needed), or None → open it loose. Never raises."""
    try:
        return _pick(b, cwd, caller_ws, caller_cwd)
    except Exception:  # grouping is cosmetic: `run` never fails because of it
        return None


def _pick(b, cwd, caller_ws, caller_cwd):
    gs = groups(b)
    if gs is None:
        return None
    caller = workspace_ref(b, caller_ws) if caller_ws else None
    ref = group_of(gs, caller)  # (1)
    if ref:
        return ref
    project = project_of(cwd)
    name = project_name(project)
    for g in gs:  # (2) also once the supervisor named it `<project> ★` (W95)
        if g.get('name') in (name, f'{name} ★'):
            return g['ref']
    from_refs = [caller] if caller and caller_cwd and project_of(caller_cwd) == project else []
    return create_group(b, project, from_refs)  # (3) the starting tab, when in this project, becomes the header


def project_name(project):
    return os.path.basename(project.rstrip(os.sep)) or project


def create_group(b, project, from_refs=()):
    """Create (or, by the idempotency key, find) the group of `project` holding `from_refs` (the first one is the
    header) and give it the project's colour → its ref, or None when cmux refused."""
    name = project_name(project)
    args = ['workspace-group', 'create', '--name', name, '--cwd', project, '--idempotency-key', f'nightlane:{project}']
    if from_refs:
        args += ['--from', ','.join(from_refs)]
    r = b.run(*args)
    if r.returncode:
        return None
    ref = next((t for t in reversed(r.stdout.split()) if t.startswith('workspace_group:')), None)
    if not ref:  # an answer without the ref: find the group by name
        ref = next((g['ref'] for g in groups(b) or [] if g.get('name') == name), None)
    if ref:
        b.run('workspace-group', 'set-color', ref, '--hex', color_for(project))
    return ref
