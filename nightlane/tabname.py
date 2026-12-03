"""W40 U2: short, telling lane tab names.

In cmux the lane tab sits under its project's group header, so the tab only needs the goal's short name:
`NIGHTLANE-wave6-tabs.md` → "wave6-tabs". When another live lane already has that short name (the same goal file in
two worktrees), the branch is added: "wave6-tabs (wave6-tabs-b)". Other backends have no group header and keep
"nightlane <goal file name>". `--name` always wins. The cmux workspace also gets a description
"<branch> · <goal file>".
"""
import glob
import json
import os
import re

PREFIX = re.compile(r'^(?:NIGHTLANE|AUTOPILOT)[-_]', re.I)


def short_goal(goal):
    """'…/NIGHTLANE-wave6-tabs.md' → 'wave6-tabs'; a goal without the prefix keeps its name minus '.md'."""
    base = os.path.basename(str(goal))
    if base.lower().endswith('.md'):
        base = base[:-3]
    return PREFIX.sub('', base) or base


def _branch(cwd):
    from nightlane import run
    try:
        return run.current_branch(cwd) if cwd else None
    except Exception:
        return None


def _taken(short, goal, state_dir=None):
    """True when another live lane (a different goal file) already has this short name."""
    from nightlane import core
    me = os.path.realpath(str(goal))
    for f in sorted(glob.glob(os.path.join(state_dir or core.STATE_DIR, '*.json'))):
        try:
            with open(f) as fh:
                st = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(st, dict) or st.get('status') not in core.LIVE + core.HELD or not st.get('goal'):
            continue
        if os.path.realpath(str(st['goal'])) != me and short_goal(st['goal']) == short:
            return True
    return False


def tab_name(backend, goal, cwd=None, name=None, state_dir=None):
    """The lane tab's name: `name` when given; on cmux the goal's short name (plus the branch on a clash); on other
    backends 'nightlane <goal file name>' as before."""
    if name:
        return name
    if backend != 'cmux':
        return f'nightlane {os.path.splitext(os.path.basename(str(goal)))[0]}'
    short = short_goal(goal)
    if _taken(short, goal, state_dir):
        from nightlane.report import short_branch
        b = short_branch(_branch(cwd))
        if b:
            return f'{short} ({b})'
    return short


def description(goal, cwd=None):
    """'<branch> · <goal file>' for the cmux workspace; just the goal file outside a branch."""
    b = _branch(cwd)
    g = os.path.basename(str(goal))
    return f'{b} · {g}' if b else g
