"""In-memory backend for tests (v3 U6): records every call, serves scripted screens/readiness."""
from nightlane.backends import Backend


class FakeBackend(Backend):
    name = 'fake'
    snap_wait = 0

    def __init__(self, screens=None, ready=None, tabs=None, refuse=(), agents=None):
        self.calls = []
        self.screens = dict(screens or {})  # target → str, or a list consumed one per read
        self.ready = dict(ready or {})      # target → 'idle' | 'busy' | 'input' | None
        self.tabs = tabs                    # None = cannot tell; else a set of live targets
        self.refuse = set(refuse)           # method names that return False (cmux refuses over a draft)
        self.agents = dict(agents or {})    # target → 'agent' | 'shell' | 'gone' (W116); missing = None

    def _rec(self, method, *args):
        self.calls.append((method, *args))
        return method not in self.refuse

    def send_text(self, target, text, submit=False):
        return self._rec('send_text', target, text, submit)

    def paste(self, target, text, submit=True):
        return self._rec('paste', target, text, submit)

    def send_key(self, target, key):
        return self._rec('send_key', target, key)

    def read_screen(self, target):
        self.calls.append(('read_screen', target))
        v = self.screens.get(target)
        if isinstance(v, list):
            return v.pop(0) if v else None
        return v

    def readiness(self, target, workspace=None):
        if target in self.ready:
            self.calls.append(('readiness', target, workspace))
            return self.ready[target]
        return super().readiness(target, workspace)

    def tab_exists(self, target):
        return None if self.tabs is None else target in self.tabs

    def agent_state(self, target):
        return self.agents.get(target)

    def new_tab(self, cwd=None, command=None, name=None, description=None):
        self._rec('new_tab', cwd, command, name)
        return f'fake:{len(self.calls)}'

    def close_tab(self, target, workspace=None):
        return self._rec('close_tab', target, workspace)

    def set_status(self, workspace, text, icon=None, color=None, progress=None, label=None, target=None):
        return self._rec('set_status', workspace, text, icon, color, progress, label)

    def clear_status(self, workspace, target=None):
        return self._rec('clear_status', workspace)

    def log_line(self, workspace, text, level='info', target=None):
        return self._rec('log_line', workspace, text, level)

    def sent(self):
        """Just the typing calls, for assertions."""
        return [c for c in self.calls if c[0] in ('send_text', 'paste', 'send_key')]
