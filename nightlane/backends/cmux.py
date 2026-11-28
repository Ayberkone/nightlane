"""cmux backend (v3 U6): every cmux CLI call nightlane makes lives here. Behaviour is the v2 one, unchanged.

The binary is `$CMUX_BUNDLED_CLI_PATH` (set inside cmux tabs) or `cmux` on PATH. Note `cmux send` interprets
`\\n` escapes, so submit appends the two characters backslash + n, exactly as v2 typed `/clear\\n`.
"""
import json
import os
import subprocess

from nightlane.backends import Backend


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
            return subprocess.run([self.exe(), *args], capture_output=True, text=True, timeout=timeout or self.timeout,
                                  stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError, ValueError) as e:
            return subprocess.CompletedProcess(args, 1, '', str(e))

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
        sig = self.signals(workspace)
        if sig is not None:
            if sig.get('any_agent_needs_input'):
                return 'input'
            return 'busy' if sig.get('any_agent_running') else 'idle'
        return super().readiness(target, workspace)

    def tab_exists(self, target):
        """True / False from `cmux tree --all --json`; None when the tree cannot be read."""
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
                return target in ids
        return None

    # ---- tabs
    def new_tab(self, cwd=None, command=None, name=None):
        args = ['new-workspace']
        for flag, v in (('--name', name), ('--cwd', cwd), ('--command', command)):
            if v:
                args += [flag, v]
        r = self.run(*args)
        if r.returncode:
            return None
        return (r.stdout.strip().split() or [None])[-1]

    # ---- sidebar pill (U8 v2): status + progress bar + log, always with an explicit --workspace
    def set_status(self, workspace, text, icon=None, color=None, progress=None, label=None):
        args = ['set-status', self.status_key, text]
        if icon:
            args += ['--icon', icon]
        if color:
            args += ['--color', color]
        ok = self.ok(*args, '--priority', '50', '--workspace', workspace, timeout=self.status_timeout)
        if progress is not None:
            extra = ('--label', label) if label else ()
            self.ok('set-progress', f'{progress:.3f}', *extra, '--workspace', workspace, timeout=self.status_timeout)
        return ok

    def clear_status(self, workspace):
        a = self.ok('clear-status', self.status_key, '--workspace', workspace, timeout=self.status_timeout)
        b = self.ok('clear-progress', '--workspace', workspace, timeout=self.status_timeout)
        return a and b

    def log_line(self, workspace, text, level='info'):
        return self.ok('log', '--level', level, '--source', self.status_key, '--workspace', workspace, '--', text,
                       timeout=self.status_timeout)
