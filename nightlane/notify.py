"""Notifiers: Telegram, ntfy, a generic webhook (Slack/Discord-compatible JSON) and desktop notifications (v3 U18).

One `[notify]` section in `~/.nightlane/config.toml` (or the matching NIGHTLANE_NOTIFY_* env vars):

    [notify]
    ntfy = "my-secret-topic"              # NIGHTLANE_NOTIFY_NTFY: a topic on ntfy.sh, or a full URL (self-hosted)
    ntfy_token = "tk_..."                 # NIGHTLANE_NOTIFY_NTFY_TOKEN: optional bearer token
    webhook = "https://hooks.slack.com/services/..."   # NIGHTLANE_NOTIFY_WEBHOOK: one URL or a list
    webhook_format = "auto"               # auto (Discord URL → {"content"}, else {"text"}) | slack | discord
    desktop = true                        # NIGHTLANE_NOTIFY_DESKTOP: osascript (macOS) / notify-send (Linux)
    telegram_env = "~/.secrets/tg.env"    # NIGHTLANE_NOTIFY_TELEGRAM_ENV (the old NIGHTLANE_TELEGRAM_ENV still works)
    timeout = 10                          # NIGHTLANE_NOTIFY_TIMEOUT: seconds per HTTP call

Every configured channel gets every message. Stdlib only (`urllib`), and never raises: a notifier that is down
or misconfigured costs one failed delivery, never a hook. `send()` returns at once — HTTP deliveries run in a
detached child process, so a slow server can't hold up the agent. `send(text, sync=True)` (used by
`nightlane notify`) delivers inline and returns one result per channel. `NIGHTLANE_NO_NOTIFY=1` turns all of it off.
"""
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

try:
    from nightlane import config
except Exception:  # pragma: no cover  a lone copy: env vars only
    config = None
try:
    from nightlane.cli import DOCS_URL
except Exception:  # pragma: no cover  a lone copy
    DOCS_URL = 'https://github.com/Ayberkone/nightlane/blob/main/'

TITLE = 'nightlane'
NTFY_SERVER = 'https://ntfy.sh'
TG_DEFAULT = '~/.claude/secrets/telegram.env'
DESKTOP_MAX = 240
DISCORD_MAX = 2000
TRUE = ('1', 'true', 'yes', 'on')


def _get(name, default=None):
    return config.get(name, default) if config else (os.environ.get(name) or default)


def _list(name):
    return [v for v in str(_get(name) or '').split() if v]


def timeout():
    try:
        return max(1.0, float(_get('NIGHTLANE_NOTIFY_TIMEOUT', 10)))
    except (TypeError, ValueError):
        return 10.0


def telegram_env():
    return os.path.expanduser(_get('NIGHTLANE_NOTIFY_TELEGRAM_ENV') or _get('NIGHTLANE_TELEGRAM_ENV', TG_DEFAULT))


def ntfy_url(topic):
    if '://' in topic:
        return topic
    return NTFY_SERVER + '/' + urllib.parse.quote(topic.strip('/'), safe='')


def webhook_format(url, fmt=None):
    fmt = (fmt or _get('NIGHTLANE_NOTIFY_WEBHOOK_FORMAT') or 'auto').strip().lower()
    if fmt in ('slack', 'discord'):
        return fmt
    host = (urllib.parse.urlparse(url).hostname or '').lower()
    return 'discord' if host.endswith(('discord.com', 'discordapp.com')) else 'slack'


def webhook_body(url, text, fmt=None):
    if webhook_format(url, fmt) == 'discord':
        return {'content': text[:DISCORD_MAX]}
    return {'text': text}


def desktop_enabled():
    return str(_get('NIGHTLANE_NOTIFY_DESKTOP') or '').strip().lower() in TRUE


def desktop_argv(text, platform=None):
    """The notification command for this OS, text passed as an argument (never spliced into a script)."""
    platform = platform or sys.platform
    text = text if len(text) <= DESKTOP_MAX else text[:DESKTOP_MAX - 1] + '…'
    if platform == 'darwin':
        return ['osascript', '-e', 'on run argv', '-e',
                f'display notification (item 1 of argv) with title "{TITLE}"', '-e', 'end run', text]
    return ['notify-send', '--app-name', TITLE, TITLE, text]


def redact(kind, target):
    """What doctor and `nightlane notify` print: never a token, a full topic or a webhook path."""
    if kind == 'telegram':
        return target
    u = urllib.parse.urlparse(target)
    if kind == 'ntfy':
        topic = u.path.strip('/')
        return f'{u.hostname}/{topic[:3]}…' if topic else str(u.hostname)
    if kind == 'webhook':
        return f'{u.scheme}://{u.hostname}/…'
    return target


def channels():
    """Every configured channel as {kind, target}, in delivery order."""
    out = []
    env = telegram_env()
    if os.path.exists(env):
        out.append({'kind': 'telegram', 'target': env})
    out += [{'kind': 'ntfy', 'target': ntfy_url(t)} for t in _list('NIGHTLANE_NOTIFY_NTFY')]
    out += [{'kind': 'webhook', 'target': u} for u in _list('NIGHTLANE_NOTIFY_WEBHOOK')]
    if desktop_enabled():
        out.append({'kind': 'desktop', 'target': sys.platform})
    return out


# --- delivery ---------------------------------------------------------------------------------------------------------

def _post(url, data, headers, secs):
    req = urllib.request.Request(url, data=data, headers=headers, method='POST')
    with urllib.request.urlopen(req, timeout=secs) as r:  # noqa: S310  (a URL the user configured)
        return r.status


def deliver_http(ch, text, secs=None):
    """One ntfy/webhook delivery. Returns (ok, detail); never raises."""
    secs = secs or timeout()
    try:
        if ch['kind'] == 'ntfy':
            headers = {'Title': TITLE, 'Content-Type': 'text/plain; charset=utf-8'}
            tok = _get('NIGHTLANE_NOTIFY_NTFY_TOKEN')
            if tok:
                headers['Authorization'] = f'Bearer {tok}'
            code = _post(ch['target'], text.encode('utf-8'), headers, secs)
        else:
            body = json.dumps(webhook_body(ch['target'], text)).encode('utf-8')
            code = _post(ch['target'], body, {'Content-Type': 'application/json'}, secs)
        return 200 <= code < 300, f'HTTP {code}'
    except urllib.error.HTTPError as e:
        e.close()
        return False, f'HTTP {e.code}'
    except Exception as e:  # HTTPError, URLError, timeout, a malformed URL: all just a failed delivery
        return False, f'{type(e).__name__}: {e}'[:200]


TG_SH = ('source "$1"; curl -s {fail}-o /dev/null --max-time 20 '
         '"https://api.telegram.org/bot${{TG_BOT_TOKEN}}/sendMessage" --data-urlencode disable_notification=true '
         '--data-urlencode "chat_id=${{TG_CHAT_ID}}" --data-urlencode "text=$2"')


def _telegram(env, text, sync):
    argv = ['zsh', '-c', TG_SH.format(fail='--fail ' if sync else ''), '_', env, text]
    if not sync:
        subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return True, 'sent in background'
    r = subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    return r.returncode == 0, 'ok' if r.returncode == 0 else f'curl exit {r.returncode}'


def _desktop(text, sync):
    argv = desktop_argv(text)
    if not shutil.which(argv[0]):
        return False, f'{argv[0]} not found'
    if not sync:
        subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return True, 'sent in background'
    r = subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
    return r.returncode == 0, 'ok' if r.returncode == 0 else f'{argv[0]} exit {r.returncode}'


_CHILD = ('import json, sys; sys.path.insert(0, sys.argv[1]); from nightlane import notify; '
          'd = json.load(sys.stdin); [notify.deliver_http(c, d["text"]) for c in d["channels"]]')


_children = []  # detached senders, kept so they are reaped instead of warned about


def _spawn_http(chs, text):
    _children[:] = [c for c in _children if c.poll() is None]
    pkg_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    p = subprocess.Popen([sys.executable, '-c', _CHILD, pkg_parent], stdin=subprocess.PIPE,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    p.stdin.write(json.dumps({'text': text, 'channels': chs}).encode('utf-8'))
    p.stdin.close()
    _children.append(p)


def _cmux(lane):
    """W46: post on the lane's own cmux tab → a result row, or None when `lane` is None."""
    if not lane:
        return None
    try:
        from nightlane.backends import cmux_notify
        ok, detail = cmux_notify.post(lane, desktop=desktop_enabled())
    except Exception as e:
        ok, detail = False, f'{type(e).__name__}: {e}'[:200]
    return {'kind': 'cmux', 'target': lane.get('surface', ''), 'ok': ok, 'detail': detail}


def send(text, sync=False, lane=None):
    """Send `text` to every configured channel. Returns [{kind, target, ok, detail}] (redacted targets).
    `lane` (cmux_notify.lane_message) also posts on that lane's cmux tab; when that worked the desktop banner is
    skipped, because cmux shows its own."""
    if os.environ.get('NIGHTLANE_NO_NOTIFY'):
        return []
    results, http = [], []
    on_tab = _cmux(lane)
    if on_tab:
        results.append(on_tab)
    try:
        chs = channels()
    except Exception as e:
        return results + [{'kind': 'config', 'target': '', 'ok': False, 'detail': str(e)[:200]}]
    for ch in chs:
        ok, detail = True, ''
        try:
            if ch['kind'] == 'desktop' and on_tab and on_tab['ok']:
                detail = 'shown by cmux on the lane tab'
            elif ch['kind'] == 'telegram':
                ok, detail = _telegram(ch['target'], text, sync)
            elif ch['kind'] == 'desktop':
                ok, detail = _desktop(text, sync)
            elif sync:
                ok, detail = deliver_http(ch, text)
            else:
                http.append(ch)
                detail = 'sent in background'
        except Exception as e:
            ok, detail = False, f'{type(e).__name__}: {e}'[:200]
        results.append({'kind': ch['kind'], 'target': redact(ch['kind'], ch['target']), 'ok': ok, 'detail': detail})
    if http:
        try:
            _spawn_http(http, text)
        except Exception as e:
            for r in results:
                if r['kind'] in ('ntfy', 'webhook'):
                    r.update(ok=False, detail=f'{type(e).__name__}: {e}'[:200])
    return results


def cli(argv):
    """`nightlane notify [TEXT]`: send a test message to every configured channel, now, and say how each went."""
    if argv and argv[0] in ('-h', '--help'):
        print('usage: nightlane notify [TEXT]\n\nSend TEXT (default: a test line) to every notifier configured in '
              '[notify] / NIGHTLANE_NOTIFY_*, synchronously; exit 1 if none is configured or one fails.')
        return 0
    if os.environ.get('NIGHTLANE_NO_NOTIFY'):
        print('NIGHTLANE_NO_NOTIFY is set: nothing sent')
        return 1
    text = ' '.join(argv) or 'nightlane: test notification — if you can read this, the morning report will reach you'
    res = send(text, sync=True)
    if not res:
        print('no notifier configured. Add a [notify] section to ~/.nightlane/config.toml, e.g.\n'
              '  [notify]\n  ntfy = "a-long-random-topic"\n  desktop = true\n'
              f'see {DOCS_URL}docs/reference/configuration.md#notifications')
        return 1
    for r in res:
        print(f"{'ok  ' if r['ok'] else 'FAIL'} {r['kind']:8} {r['target']}  {r['detail']}")
    return 0 if all(r['ok'] for r in res) else 1
