"""W15: does Claude Code already trust a folder?

Interactive Claude Code asks "Do you trust the files in this folder?" the first time it opens a folder it has never
been told to trust. In a lane tab that prompt sits there all night: nothing registers, cycle 1 never starts. A fresh
`--worktree` checkout is exactly such a folder.

Claude Code keeps its answers in `~/.claude.json` (or `$CLAUDE_CONFIG_DIR/.claude.json`) under
`projects[<abs path>].hasTrustDialogAccepted`, and a trusted parent covers the folders under it. `trusted()` only
reads that file. `mark_trusted()` writes exactly one key, and only for a `run --worktree` checkout nightlane just made
(the owner said yes to that on 2026-11-30); the user's own folders stay their call. It backs the file up to
`.claude.json.nightlane-bak` first and swaps the new file in with one rename, so a reader never sees half a file.
`claude -p` (the headless runner) skips the dialog, so only tab lanes need this.
"""
import json
import os
import shlex
import shutil
import tempfile


def config_path(env=None):
    env = os.environ if env is None else env
    d = env.get('CLAUDE_CONFIG_DIR')
    return os.path.join(d, '.claude.json') if d else os.path.join(os.path.expanduser('~'), '.claude.json')


def _projects(env=None):
    try:
        with open(config_path(env), encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    p = data.get('projects') if isinstance(data, dict) else None
    return p if isinstance(p, dict) else {}


def _chain(path):
    seen = []
    for start in {os.path.abspath(path), os.path.realpath(path)}:
        p = start
        while True:
            if p not in seen:
                seen.append(p)
            parent = os.path.dirname(p)
            if parent == p:
                break
            p = parent
    return seen


def short(path):
    """`path` with the home folder written as `~`, for one-line messages."""
    home = os.path.expanduser('~').rstrip(os.sep)
    return '~' + path[len(home):] if home and (path == home or path.startswith(home + os.sep)) else path


def trusted(path, env=None):
    """True when Claude Code trusts `path` or a folder above it; False when it has no such record (it will ask)."""
    projects = _projects(env) or {}
    for p in _chain(path):
        v = projects.get(p)
        if isinstance(v, dict) and v.get('hasTrustDialogAccepted') is True:
            return True
    return False


def hint(path):
    return (f'open it once by hand: cd {shlex.quote(path)} && claude, answer Yes to "Do you trust the files in this '
            f'folder?", then /exit. Or answer the prompt in the lane tab when it opens.')


def mark_trusted(path, env=None):
    """Record in Claude Code's settings that it trusts `path`. Returns (changed, message).

    Sets only projects[<real path>].hasTrustDialogAccepted = true; every other key comes back as it was read.
    Changes nothing when the file is missing or unreadable, or when `path` (or a folder above it) is already trusted.
    """
    cfg = config_path(env)
    try:
        with open(cfg, 'rb') as f:
            raw = f.read()
    except FileNotFoundError:
        return False, f'no Claude Code settings file at {cfg} (start claude once first); nothing changed'
    except OSError as e:
        return False, f'could not read {cfg}: {e}; nothing changed'
    try:
        data = json.loads(raw.decode('utf-8'))
    except ValueError:
        data = None
    projects = data.get('projects', {}) if isinstance(data, dict) else None
    if not isinstance(projects, dict):
        return False, f'{cfg} is not in the shape Claude Code writes; nothing changed'
    if trusted(path, env):
        return False, 'already trusted in Claude Code'
    key = os.path.realpath(path)
    entry = projects.get(key, {})
    if not isinstance(entry, dict):
        return False, f'{cfg} has an odd entry for {key}; nothing changed'
    entry['hasTrustDialogAccepted'] = True
    projects[key] = entry
    data['projects'] = projects
    folder = os.path.dirname(cfg) or '.'
    tmp = None
    try:
        shutil.copy2(cfg, cfg + '.nightlane-bak')
        mode = os.stat(cfg).st_mode & 0o7777
        fd, tmp = tempfile.mkstemp(prefix='.claude.json.', suffix='.nightlane-tmp', dir=folder)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.chmod(tmp, mode)
        os.replace(tmp, cfg)
        tmp = None
    except OSError as e:
        return False, f'could not write {cfg}: {e}; nothing changed'
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass
    return True, f'trusted {key} in Claude Code (backup: {cfg}.nightlane-bak)'
