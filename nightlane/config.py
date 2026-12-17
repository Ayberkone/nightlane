"""Settings: environment variables first, then an optional `~/.nightlane/config.toml`, then neutral defaults.

Every knob is named by its environment variable (`NIGHTLANE_STATE_DIR`, `NIGHTLANE_SUP_SILENT`, ...). The config file
uses the same names, lower-case and without the `NIGHTLANE_` prefix. A `[section]` joins its name to the key:

    state_dir = "~/lanes/state"     # NIGHTLANE_STATE_DIR
    lang = "tr"                     # NIGHTLANE_LANG (en, the default, or tr)
    [sup]
    silent = 3000                   # NIGHTLANE_SUP_SILENT
    [notify]
    ntfy = "a-long-random-topic"    # NIGHTLANE_NOTIFY_NTFY (see nightlane/notify.py for every channel)

A set, non-empty environment variable always wins, so every existing env var keeps working. `NIGHTLANE_CONFIG`
points at another file. Python 3.11+ parses it with `tomllib`; older versions use the small parser below, which
covers what a settings file needs: tables, strings, numbers, booleans and one-line arrays.

A broken or unreadable config file never stops a hook: it is reported once on stderr and ignored.
"""
import os
import sys

PREFIX = 'NIGHTLANE_'
LANGS = ('en', 'tr')
_cache = {}  # path -> (mtime, flat dict)


def home():
    return os.path.expanduser('~/.nightlane')


def config_path():
    return os.path.expanduser(os.environ.get('NIGHTLANE_CONFIG') or os.path.join(home(), 'config.toml'))


# --- the fallback TOML subset (Python < 3.11) -------------------------------------------------------------------------

def _strip_comment(line):
    out, q, i = [], None, 0
    while i < len(line):
        c = line[i]
        if q:
            out.append(c)
            if c == '\\' and q == '"' and i + 1 < len(line):
                out.append(line[i + 1])
                i += 1
            elif c == q:
                q = None
        elif c in '"\'':
            q = c
            out.append(c)
        elif c == '#':
            break
        else:
            out.append(c)
        i += 1
    return ''.join(out).strip()


_ESC = {'n': '\n', 't': '\t', 'r': '\r', '"': '"', '\\': '\\', 'b': '\b', 'f': '\f'}


def _scalar(s):
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] == "'":
        return s[1:-1]
    if len(s) >= 2 and s[0] == s[-1] == '"':
        out, i, body = [], 0, s[1:-1]
        while i < len(body):
            if body[i] == '\\':
                if i + 1 >= len(body) or body[i + 1] not in _ESC:
                    raise ValueError(f'bad escape in {s}')
                out.append(_ESC[body[i + 1]])
                i += 2
            else:
                out.append(body[i])
                i += 1
        return ''.join(out)
    if s in ('true', 'false'):
        return s == 'true'
    t = s.replace('_', '')
    try:
        return int(t)
    except ValueError:
        pass
    try:
        return float(t)
    except ValueError:
        raise ValueError(f'unsupported value: {s}') from None


def _split_array(body):
    items, cur, q = [], [], None
    for c in body:
        if q:
            cur.append(c)
            if c == q:
                q = None
        elif c in '"\'':
            q = c
            cur.append(c)
        elif c == ',':
            items.append(''.join(cur))
            cur = []
        else:
            cur.append(c)
    items.append(''.join(cur))
    return [i for i in items if i.strip()]


def parse_toml(text):
    """The TOML subset a settings file uses. Raises ValueError on anything else."""
    data = {}
    table = data
    for n, raw in enumerate(text.splitlines(), 1):
        line = _strip_comment(raw)
        if not line:
            continue
        if line.startswith('[') and line.endswith(']') and not line.startswith('[['):
            table = data
            for part in line[1:-1].split('.'):
                part = part.strip().strip('"\'')
                if not part:
                    raise ValueError(f'line {n}: empty table name')
                table = table.setdefault(part, {})
                if not isinstance(table, dict):
                    raise ValueError(f'line {n}: {part} is not a table')
            continue
        key, eq, val = line.partition('=')
        key, val = key.strip().strip('"\''), val.strip()
        if not eq or not key or not val:
            raise ValueError(f'line {n}: expected key = value')
        if val.startswith('['):
            if not val.endswith(']'):
                raise ValueError(f'line {n}: arrays must fit on one line')
            table[key] = [_scalar(i) for i in _split_array(val[1:-1])]
        else:
            try:
                table[key] = _scalar(val)
            except ValueError as e:
                raise ValueError(f'line {n}: {e}') from None
    return data


def _loads(text):
    try:
        import tomllib
    except ImportError:
        return parse_toml(text)
    return tomllib.loads(text)


def _flatten(d, prefix=''):
    out = {}
    for k, v in d.items():
        name = f'{prefix}_{k}' if prefix else str(k)
        if isinstance(v, dict):
            out.update(_flatten(v, name))
            continue
        if isinstance(v, bool):
            v = '1' if v else '0'
        elif isinstance(v, (list, tuple)):
            v = ' '.join(str(i) for i in v)
        out[PREFIX + name.upper().replace('-', '_')] = str(v)
    return out


def load(path=None):
    """The config file as {ENV_VAR_NAME: str}. Missing or broken file → {} (a broken one is reported once)."""
    path = path or config_path()
    try:
        mtime = os.stat(path).st_mtime
    except OSError:
        return {}
    hit = _cache.get(path)
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        with open(path, encoding='utf-8') as f:
            flat = _flatten(_loads(f.read()))
    except Exception as e:  # never let a typo in the config break a hook
        print(f'nightlane: ignoring {path}: {e}', file=sys.stderr)
        flat = {}
    _cache[path] = (mtime, flat)
    return flat


def get(name, default=None):
    """Env var `name` if set and non-empty, else the config file's value, else `default`."""
    v = os.environ.get(name)
    if v:
        return v
    v = load().get(name)
    return v if v not in (None, '') else default


def get_float(name, default):
    try:
        return float(get(name, default))
    except (TypeError, ValueError):
        return float(default)


# --- neutral defaults -------------------------------------------------------------------------------------------------

def default_state_dir():
    """`~/.nightlane/state`, or `$XDG_STATE_HOME/nightlane` on Linux when XDG_STATE_HOME is set."""
    xdg = os.environ.get('XDG_STATE_HOME')
    if sys.platform.startswith('linux') and xdg and os.path.isabs(xdg):
        return os.path.join(xdg, 'nightlane')
    return os.path.join(home(), 'state')


def state_dir():
    return os.path.expanduser(get('NIGHTLANE_STATE_DIR') or default_state_dir())


def dashboard_dir():
    return os.path.expanduser(get('NIGHTLANE_DASHBOARD_DIR') or os.path.join(home(), 'dashboard'))


def lang():
    v = (get('NIGHTLANE_LANG') or 'en').strip().lower()
    return v if v in LANGS else 'en'


def close_finished_tabs():
    """The supervisor closes a finished lane's tab by itself. `close_finished_tabs = false` (or
    NIGHTLANE_CLOSE_FINISHED_TABS=off) keeps every finished tab open."""
    return str(get('NIGHTLANE_CLOSE_FINISHED_TABS') or 'on').strip().lower() not in ('off', '0', 'false', 'no', 'none')


def checks_mode():
    """`[lane] checks = full` (or NIGHTLANE_LANE_CHECKS=full) makes the gate run the whole Verify-all every
    cycle; the default `picked` runs only the tests the cycle's change touches between full runs."""
    v = str(get('NIGHTLANE_LANE_CHECKS') or 'picked').strip().lower()
    return 'full' if v in ('full', 'all', 'off', '0', 'false', 'no', 'none') else 'picked'


def suggest_stale_days(default=7):
    """An open suggestion older than this many days is shown as stale (`suggest_stale_days`, default 7)."""
    v = get_float('NIGHTLANE_SUGGEST_STALE_DAYS', default)
    return v if v > 0 else float(default)


def full_checks_every(default=5):
    """Every Nth gate check runs the whole Verify-all (`[lane] full_checks_every`, default 5; 1 = always)."""
    try:
        n = int(float(get('NIGHTLANE_LANE_FULL_CHECKS_EVERY', default)))
    except (TypeError, ValueError):
        return default
    return max(1, n)
