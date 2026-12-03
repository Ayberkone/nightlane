"""W46: cmux notifications on a lane's own tab (`cmux notify --surface …`), kept apart from backends/cmux.py.

What cmux build 113 does (checked 30 Nov 2026, see docs/reference/backends.md):
- `cmux notify --surface S --title T [--subtitle U] --body B [--reply] [--desktop false] --json` prints
  `{"id", "surface_id", "workspace_id"}`. The banner, sidebar badge and pane ring all point at that tab.
- `cmux list-notifications --json` prints a list of `{id, title, subtitle, body, is_read, created_at,
  surface_id, workspace_id, tab_title}`.
- An inline reply (`--reply`) is never stored: cmux pastes the text into that tab and presses Return, then marks
  the notification read. Nothing nightlane can call returns the owner's words, so REPLY_READ_BACK is False.
- A real newline in `--body` cuts the body at its first line, and a tab keeps ONE notification: a new post on the
  same surface replaces the one before (so a lane's last message is the one its tab shows).
- Only processes started inside cmux may connect (they inherit `CMUX_SOCKET_CAPABILITY`); a supervisor started
  elsewhere (launchd, a plain shell) gets "Access denied - only processes started inside cmux can connect".
"""
import hashlib
import json
import os

REPLY_READ_BACK = False
DENIED = 'not started inside cmux'


def post_argv(surface, title, subtitle, body, reply=False, desktop=True):
    """The cmux arguments (no binary) for one notification on `surface`."""
    argv = ['notify', '--surface', surface, '--title', title]
    if subtitle:
        argv += ['--subtitle', subtitle]
    argv += ['--body', body]
    if reply:
        argv.append('--reply')
    if not desktop:
        argv += ['--desktop', 'false']
    return argv + ['--json']


def _load(text):
    try:
        return json.loads(text or '')
    except ValueError:
        return None


def parse_post(text):
    """`notify --json` output → the new notification id, or None."""
    data = _load(text)
    nid = data.get('id') if isinstance(data, dict) else None
    return nid if isinstance(nid, str) and nid else None


def parse_list(text, surface=None):
    """`list-notifications --json` output → its rows (dicts), only those on `surface` when given."""
    data = _load(text)
    if not isinstance(data, list):
        return []
    rows = [r for r in data if isinstance(r, dict)]
    return [r for r in rows if r.get('surface_id') == surface] if surface else rows


def why_failed(proc):
    text = f'{proc.stderr or ""}\n{proc.stdout or ""}'
    if 'only processes started inside cmux' in text:
        return DENIED
    lines = text.strip().splitlines()
    return lines[0][:120] if lines else 'no answer'


def probe(run, surface=None):
    """List cmux notifications through `run(*args, timeout=)` (CmuxBackend.run) →
    (True, rows) or (False, why cmux did not answer)."""
    r = run('list-notifications', '--json', timeout=5)
    if r.returncode:
        return False, why_failed(r)
    return True, parse_list(r.stdout, surface)


# --- W46 U2: a lane's owner messages on its own tab -------------------------------------------------------------------

OFF = ('off', 'false', 'no', '0')
SENT_FILE = 'cmux-notified.json'
SENT_KEEP = 50
POST_TIMEOUT = 5


def _get(name, default=None):
    try:
        from nightlane import config
        return config.get(name, default)
    except Exception:  # pragma: no cover  a lone copy: env only
        return os.environ.get(name) or default


def enabled():
    """`[notify] cmux = auto|off` (NIGHTLANE_NOTIFY_CMUX); auto, the default, posts when the lane is on cmux."""
    return str(_get('NIGHTLANE_NOTIFY_CMUX') or 'auto').strip().lower() not in OFF


def project(goal):
    """The folder the lane works in: `<repo>/.claude/plans/active/G.md` → `repo`."""
    goal = os.path.abspath(str(goal or ''))
    root = goal.split(os.sep + '.claude' + os.sep)[0] if (os.sep + '.claude' + os.sep) in goal else os.path.dirname(goal)
    return os.path.basename(root.rstrip(os.sep)) or '?'


def short_name(goal):
    """`NIGHTLANE-wave6-notify.md` → `wave6-notify`."""
    name = os.path.basename(str(goal or ''))
    name = name[:-3] if name.endswith('.md') else name
    return name[len('NIGHTLANE-'):] if name.startswith('NIGHTLANE-') and len(name) > len('NIGHTLANE-') else name


def one_line(text):
    """cmux keeps only the first line of `--body` (build 113): join the lines with ' · '."""
    return ' · '.join(x.strip() for x in str(text).splitlines() if x.strip())


def lane_message(st, body):
    """What to post for lane `st`, or None when it has no cmux tab (headless, tmux, herdr, no surface) or it is off."""
    if not isinstance(st, dict) or not enabled() or not body:
        return None
    if (st.get('backend') or 'cmux') != 'cmux' or not st.get('surface'):
        return None
    return {'surface': st['surface'], 'title': f"nightlane · {project(st.get('goal'))}",
            'subtitle': short_name(st.get('goal')), 'body': one_line(body)}


def _key(msg):
    raw = '\0'.join(str(msg.get(k) or '') for k in ('surface', 'title', 'subtitle', 'body'))
    return hashlib.sha1(raw.encode('utf-8')).hexdigest()[:16]


def _sent_path():
    try:
        from nightlane import config
        base = config.state_dir()
    except Exception:  # pragma: no cover
        base = os.path.expanduser('~/.nightlane/state')
    return os.path.join(base, SENT_FILE)


def _read_sent(path):
    try:
        with open(path) as f:
            data = json.load(f)
        return [k for k in data if isinstance(k, str)] if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _remember(path, key):
    keys = [k for k in _read_sent(path) if k != key] + [key]
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f'{path}.{os.getpid()}.tmp'
        with open(tmp, 'w') as f:
            json.dump(keys[-SENT_KEEP:], f)
        os.replace(tmp, path)
    except OSError:
        pass


def _runner():
    from nightlane import backends
    b = backends.get('cmux')
    return b.run if getattr(b, 'name', '') == 'cmux' else None


def post(msg, desktop=True, run=None):
    """Post `msg` (from lane_message) once. → (ok, detail); ok is True for a message already posted before.
    Never raises: cmux missing, down or refusing (a supervisor started outside cmux) → (False, why)."""
    path = _sent_path()
    key = _key(msg)
    if key in _read_sent(path):
        return True, 'already shown on the lane tab'
    try:
        run = run or _runner()
        if run is None:
            return False, 'cmux is not the backend here'
        r = run(*post_argv(msg['surface'], msg['title'], msg['subtitle'], msg['body'], desktop=desktop),
                timeout=POST_TIMEOUT)
    except Exception as e:
        return False, f'{type(e).__name__}: {e}'[:120]
    if r.returncode:
        return False, why_failed(r)
    _remember(path, key)
    return True, f"on the lane tab ({parse_post(r.stdout) or 'posted'})"


def questions(goal):
    """Every open owner question of `goal`, whole (W34: never cut), joined by ' · '; '' when there is none."""
    try:
        from nightlane import goalfile
        g = goalfile.parse_goal(goal) if goal else None
    except Exception:
        g = None
    return ' · '.join(f"{q.get('id') or '?'}: {q.get('question')}" for q in (g or {}).get('owner_questions') or [])


def body(head, goal=None, asks=False):
    """The notification text: `head`, then (asks=True) the lane's open owner questions whole."""
    qs = questions(goal) if asks else ''
    if not qs:
        return head
    try:
        from nightlane.i18n import t
        label = t('cmux.questions')
    except Exception:  # pragma: no cover
        label = 'Questions for you:'
    return f'{head} · {label} {qs}'
