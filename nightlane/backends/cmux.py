"""cmux backend: every cmux CLI call nightlane makes lives here. Behaviour is the v2 one, unchanged.

The binary is `$CMUX_BUNDLED_CLI_PATH` (set inside cmux tabs) or `cmux` on PATH. Note `cmux send` interprets
`\\n` escapes, so submit appends the two characters backslash + n, exactly as v2 typed `/clear\\n`.
"""
import json
import os
import re
import subprocess

from nightlane.backends import Backend, classify_foreground, cmux_group, cmux_split, cmux_tile, down_reason


def _surface_ids(node, out):
    if isinstance(node, dict):
        for x in node.get('surfaces') or []:
            if isinstance(x, dict):
                out.update(x[k] for k in ('id', 'ref') if isinstance(x.get(k), str))
        for v in node.values():
            _surface_ids(v, out)
    elif isinstance(node, list):
        for v in node:
            _surface_ids(v, out)


def _surfaces(node, out):
    """Every surface dict in a `cmux tree --json` answer."""
    if isinstance(node, dict):
        out.extend(x for x in node.get('surfaces') or [] if isinstance(x, dict))
        for v in node.values():
            _surfaces(v, out)
    elif isinstance(node, list):
        for v in node:
            _surfaces(v, out)
    return out


def _units(label):
    """(done, total) from a `5/8 units` label (core.sidebar writes it), or None."""
    m = re.search(r'(\d+)/(\d+)', label or '')
    return (int(m.group(1)), int(m.group(2))) if m else None


_REF = re.compile(r'[a-z]+:\d+')  # a cmux short ref (surface:9), handed out again after a restart


def _first_line(r):
    lines = (r.stderr or r.stdout or '').strip().splitlines()
    return lines[0][:120] if lines else 'no answer'


def _workspaces(n):
    """[(workspace node, [its surfaces])] of a `cmux tree` (a workspace is the node that has `panes`)."""
    if isinstance(n, dict):
        if 'panes' in n:
            return [(n, _surfaces(n, []))]
        return [w for v in n.values() for w in _workspaces(v)]
    if isinstance(n, list):
        return [w for v in n for w in _workspaces(v)]
    return []



def _lane_ws(rec, workspace):
    """A lane heal moved to another workspace paints there (its record says where); every other lane keeps
    the workspace saved in its state at start."""
    w = rec.get('workspace') if isinstance(rec, dict) and rec.get('moved') else None
    return w if isinstance(w, str) and w else workspace


class CmuxBackend(Backend):
    name = 'cmux'
    timeout = 30
    status_key = 'nightlane'
    status_timeout = 3  # sidebar paint is cosmetic: never let it hold a hook up

    def exe(self):
        return os.environ.get('CMUX_BUNDLED_CLI_PATH') or 'cmux'

    def run(self, *args, timeout=None):
        """One cmux call → CompletedProcess; a missing binary / timeout → returncode 1, never raises."""
        try:
            r = subprocess.run([self.exe(), *args], capture_output=True, text=True, timeout=timeout or self.timeout,
                                  stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError, ValueError) as e:
            self.down = down_reason(None, missing=True) if isinstance(e, FileNotFoundError) else None
            return subprocess.CompletedProcess(args, 1, '', str(e))
        self.down = down_reason(r)  # a dead backend is named, never taken for a draft or a dialog
        return r

    def ping(self):
        r = self.run('ping', timeout=5)
        return None if r.returncode == 0 else (self.down or _first_line(r))

    def ok(self, *args, timeout=None):
        return self.run(*args, timeout=timeout).returncode == 0

    # ---- typing
    def send_text(self, target, text, submit=False):
        return self.ok('send', '--surface', target, text + ('\\n' if submit else ''))

    def paste(self, target, text, submit=True):
        return self.ok('paste', '--surface', target, *(('--submit',) if submit else ()), text)

    def send_key(self, target, key):
        return self.ok('send-key', '--surface', target, key)

    # ---- reading
    def read_screen(self, target):
        r = self.run('read-screen', '--surface', target)
        return None if r.returncode else r.stdout

    def signals(self, workspace):
        """`cmux workspace status --json` signals, or None (no workspace, old cmux, garbage) → screen fallback."""
        if not workspace:
            return None
        r = self.run('workspace', 'status', '--workspace', workspace, '--json')
        if r.returncode:
            return None
        try:
            sig = json.loads(r.stdout).get('signals')
        except (ValueError, AttributeError):
            return None
        return sig if isinstance(sig, dict) and 'any_agent_running' in sig else None

    def readiness(self, target, workspace=None):
        if cmux_split.lane(target):  # the workspace's signals are the manager's too → this lane's screen
            return super().readiness(target, workspace)
        sig = self.signals(workspace)
        if sig is not None:
            if sig.get('any_agent_needs_input'):
                return 'input'
            if sig.get('any_agent_running'):
                return 'busy'
            # the signal misses some dialogs (a cross-session message to accept): the tab's own screen decides
            return 'input' if self.dialog_open(target) else 'idle'
        return super().readiness(target, workspace)

    def tab_exists(self, target):
        """True / False from `cmux tree --all --json`; None when the tree cannot be read (or only the plain
        tree answers and `target` is a UUID it never lists)."""
        for extra in (('--id-format', 'both'), ()):  # surface UUIDs (CMUX_SURFACE_ID) only appear with --id-format both
            r = self.run('tree', '--all', '--json', *extra)
            if r.returncode:
                continue
            try:
                ids = set()
                _surface_ids(json.loads(r.stdout), ids)
            except ValueError:
                continue
            if ids:
                if target in ids:
                    return True
                if extra or ':' in target or any(':' not in i for i in ids):  # refs only → cannot rule out a UUID
                    return False
        return None

    def agent_state(self, target):
        """The tab's tty from `cmux tree --all --json --id-format both`, then the foreground process group on
        it (`ps -t`): an agent → 'agent', only a shell → 'shell'; not in the tree → 'gone'; else None."""
        r = self.run('tree', '--all', '--json', '--id-format', 'both')
        if r.returncode:
            return None
        try:
            found = _surfaces(json.loads(r.stdout), [])
        except ValueError:
            return None
        if not found:
            return None  # an empty tree proves nothing (cmux still starting)
        mine = next((x for x in found if target in (x.get('id'), x.get('ref'))), None)
        if mine is None:
            return 'gone'
        tty = mine.get('tty')
        if not isinstance(tty, str) or not tty:
            return None
        return classify_foreground(self.ps(tty))

    def ps(self, tty):
        """`ps -t <tty>` rows (pid, pgid, tpgid, args) → its text, or None. Read-only."""
        try:
            r = subprocess.run(['ps', '-t', tty, '-o', 'pid=,pgid=,tpgid=,args='], capture_output=True, text=True,
                               timeout=10, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
        return r.stdout if r.returncode == 0 and r.stdout.strip() else None

    # ---- tabs
    def new_tab(self, cwd=None, command=None, name=None, description=None):
        start = os.environ.get('CMUX_SURFACE_ID')
        mode = cmux_split.layout()
        if cwd and mode == 'tile':  # a pane in the project's manager workspace (a lane's own tab never anchors)
            s = cmux_tile.open_lane(self, start if start and not cmux_split.is_lane(start) else None, cwd, command,
                                    name)
            if s:
                return s
        elif cwd and start and mode == 'stack' and not cmux_split.is_lane(start):
            s = cmux_split.open_lane(self, start, cwd, command, name)  # split, then stack
            if s:
                return s
        args = ['new-workspace']
        for flag, v in (('--name', name), ('--cwd', cwd), ('--command', command)):
            if v:
                args += [flag, v]
        group = None
        if cwd and cmux_group.enabled():  # the tab joins its project's group; any trouble → a loose tab
            group = cmux_group.pick_group(self, cwd, os.environ.get('CMUX_WORKSPACE_ID'), os.getcwd())
        # An older cmux refuses --description or --group → retry without it, last a plain loose tab
        tries = []
        for extra in ((('--group', group) if group else ()) + (('--description', description) if description else ()),
                      ('--group', group) if group else (), ()):
            if extra not in tries:
                tries.append(extra)
        for extra in tries:
            r = self.run(*args, *extra)
            if not r.returncode:
                return (r.stdout.strip().split() or [None])[-1]
        return None

    def close_tab(self, target, workspace=None):
        """The surface; cmux refuses the last surface of a workspace ("Cannot close the last surface") → the
        workspace, which then holds only this tab. A split lane (it shared the starting tab's workspace) falls back
        to its workspace only when `cmux tree` shows that workspace holding nothing but the lane's own surface: a
        heal may have moved it into a workspace of its own, and its saved workspace is the manager's (15 Dec: one
        such tab was refused every minute for a day). cmux's refusal is kept in `close_error` (None once closed)."""
        self.close_error = None
        rec = cmux_split.lane(target)
        r = self.run('close-surface', '--surface', target, '--force')
        if r.returncode == 0:
            if rec:
                cmux_split.forget(target)
            return True
        self.close_error = self.down or _first_line(r)
        if rec:
            ws = self.lone_workspace(target, rec)
            if not ws:
                return False
        else:
            ws = workspace or self.workspace_of(target)  # older lanes never recorded theirs
            if not ws:
                return False
            if self.shared(ws, target):
                self.close_error = f'{self.close_error} (its workspace holds another tab)'
                return False
        r = self.run('workspace', 'close', '--workspace', ws, '--force')
        if r.returncode:
            self.close_error = self.down or _first_line(r)
            return False
        if rec:
            cmux_split.forget(target)
        self.close_error = None
        return True

    def _tree(self):
        """`cmux tree` of every window as a dict; None when it cannot be read."""
        r = self.run('tree', '--all', '--json', '--id-format', 'both')
        if r.returncode:
            return None
        try:
            tree = json.loads(r.stdout)
        except ValueError:
            return None
        return tree if isinstance(tree, (dict, list)) else None

    def shared(self, ws, target):
        """SAFETY: True when `cmux tree` shows workspace `ws` holding any surface but `target` (someone split another
        pane into the lane's own workspace, and close-surface failed on something else than "last surface"): that
        workspace is never closed. A tree that cannot be read proves nothing: cmux refuses close-surface for a
        workspace's last surface, so the lane's own workspace still closes as before."""
        tree = self._tree()
        for w, ss in _workspaces(tree) if tree is not None else ():
            if ws in (w.get('id'), w.get('ref')):
                return any(target not in (x.get('id'), x.get('ref')) for x in ss)
        return False

    def lone_workspace(self, target, rec):
        """SAFETY: the workspace holding split lane surface `target` when that surface is the only one left in it and
        is the lane's own by the UUID in `rec['ids']`, never the tab the lane started from; else None (also when the
        tree cannot be read or does not show the lane exactly once). A `surface:N` ref proves nothing: cmux hands refs
        out again after a restart, so an old ref in `ids` can name the manager or another tab (review R1)."""
        uuids = {i for i in (rec.get('ids') or [target]) if isinstance(i, str) and not _REF.fullmatch(i)}
        start = rec.get('start')
        tree = self._tree()
        if tree is None or not uuids:
            return None
        holding = [(ws, ss) for ws, ss in _workspaces(tree)
                   if any(target in (x.get('id'), x.get('ref')) for x in ss)]
        if len(holding) != 1 or len(holding[0][1]) != 1:
            return None
        ws, (x,) = holding[0]
        if x.get('id') not in uuids or (start and start in (x.get('id'), x.get('ref'))):
            return None
        wid = ws.get('id') or ws.get('ref')
        return wid if isinstance(wid, str) and wid else None

    def workspace_of(self, target):
        """The id of the workspace holding surface `target`, from `cmux tree`; None when it cannot be told."""
        tree = self._tree()
        if tree is None:
            return None
        found = []

        def walk(n, ws):
            if isinstance(n, dict):
                ws = n.get('id') if 'panes' in n else ws
                if any(isinstance(x, dict) and target in (x.get('id'), x.get('ref')) for x in n.get('surfaces') or []):
                    found.append(ws)
                for v in n.values():
                    walk(v, ws)
            elif isinstance(n, list):
                for v in n:
                    walk(v, ws)
        walk(tree, None)
        return found[0] if found and isinstance(found[0], str) else None

    # ---- sidebar pill (U8 v2): status + progress bar + log, always with an explicit --workspace
    def set_status(self, workspace, text, icon=None, color=None, progress=None, label=None, target=None):
        rec = cmux_split.lane(target)
        workspace = _lane_ws(rec, workspace)
        key = rec.get('key') if rec else None  # lanes sharing a workspace each get their own pill
        tiled = bool(rec) and rec.get('layout') == 'tile'
        units = _units(label) if progress is not None else None
        if tiled and units:  # a tiled lane's pill carries a text bar
            text = cmux_tile.pill_text(text, *units)
        args = ['set-status', key or self.status_key, text]
        if icon:
            args += ['--icon', icon]
        if color:
            args += ['--color', color]
        ok = self.ok(*args, '--priority', '50', '--workspace', workspace, timeout=self.status_timeout)
        if progress is not None and not key:  # one bar per workspace: a shared lane has the units in its pill
            extra = ('--label', label) if label else ()
            self.ok('set-progress', f'{progress:.3f}', *extra, '--workspace', workspace, timeout=self.status_timeout)
        elif tiled:  # the manager workspace's bar = the combined units of its tiled lanes
            self._workspace_bar(workspace, target, units)
        return ok

    def _workspace_bar(self, workspace, target, units):
        try:
            bar = cmux_tile.note_units(target, units)
        except Exception:
            return False
        if not bar:
            return self.ok('clear-progress', '--workspace', workspace, timeout=self.status_timeout)
        return self.ok('set-progress', f'{bar[0]:.3f}', '--label', bar[1], '--workspace', workspace,
                       timeout=self.status_timeout)

    def clear_status(self, workspace, target=None):
        rec = cmux_split.lane(target)
        workspace = _lane_ws(rec, workspace)
        key = rec.get('key') if rec else None
        if key:  # only this lane's pill; the manager's pill stays (and the bar, unless it is a tiled lane's sum)
            ok = self.ok('clear-status', key, '--workspace', workspace, timeout=self.status_timeout)
            if rec.get('layout') == 'tile':
                self._workspace_bar(workspace, target, None)
            return ok
        a = self.ok('clear-status', self.status_key, '--workspace', workspace, timeout=self.status_timeout)
        b = self.ok('clear-progress', '--workspace', workspace, timeout=self.status_timeout)
        return a and b

    def log_line(self, workspace, text, level='info', target=None):
        workspace = _lane_ws(cmux_split.lane(target), workspace)
        return self.ok('log', '--level', level, '--source', cmux_split.status_key(target) or self.status_key, '--workspace', workspace, '--', text,
                       timeout=self.status_timeout)
