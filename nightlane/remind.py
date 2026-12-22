"""`nightlane remind`: reminders that survive a crash or a reboot.

A manager's "check the lanes at 08:00" made with a session-only timer dies with its `claude` process (the 1 Dec
22:58 crash lost a manager's timers for the next day). A reminder here is a line in
<state>/supervisor/reminders.json; the supervisor delivers it when it is due:

    nightlane remind add <HH:MM | YYYY-MM-DD HH:MM> "<text>" [--tab <surface>]
    nightlane remind list
    nightlane remind rm <id>

HH:MM = the next time the clock shows it (today, else tomorrow). Delivery goes through the supervisor's wake path
into the manager tab of the repo the reminder was set in (or `--tab`), only when that tab is an idle agent — never into a shell, never mid-turn. Not
taken: tried again every tick; after REMIND_WAIT seconds (or with no tab to type into) it goes to the owner's notify
channels instead. Delivered or notified = removed. A reminder due while the Mac slept or cmux was down is delivered
late, with the time it was due.
"""
import contextlib
import datetime as dt
import fcntl
import os
import re
import sys
import time

if not __package__:  # pragma: no cover  run as a plain file
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from nightlane import core as ap  # noqa: E402
from nightlane import supervisor as sup  # noqa: E402
from nightlane.i18n import t  # noqa: E402

REMIND_WAIT = sup._num('NIGHTLANE_SUP_REMIND_WAIT', 900)  # s the target tab may stay busy before the owner gets it
USAGE = ('usage: nightlane remind add <HH:MM | YYYY-MM-DD HH:MM> "<text>" [--tab <surface>]\n'
         '       nightlane remind list\n'
         '       nightlane remind rm <id>\n'
         '  reminders kept in nightlane\'s state: the supervisor types each one into the manager tab (or --tab) when it\n'
         '  is due and the tab is an idle agent; they survive a terminal crash and a reboot (unlike a session timer)')
_HHMM = re.compile(r'^([01]?\d|2[0-3]):([0-5]\d)$')
_DATE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def path():
    return os.path.join(sup.SUP_DIR, 'reminders.json')


@contextlib.contextmanager
def locked():
    """Re-read → change → temp+rename under one lock: the CLI adds, the daemon delivers."""
    os.makedirs(sup.SUP_DIR, exist_ok=True)
    with open(path() + '.lock', 'w') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        data = load()
        yield data
        sup.jsave(path(), data)


def load():
    data = sup.jload(path(), {})
    if not isinstance(data, dict):
        data = {}
    data.setdefault('next', 1)
    data['items'] = [r for r in data.get('items') or [] if isinstance(r, dict) and 'id' in r and 'at' in r]
    return data


def parse_when(words, now):
    """(epoch, words used) from ['08:00'] or ['2026-12-03', '08:00'] / ['2026-12-03 08:00']; ValueError otherwise."""
    first = words[0] if words else ''
    if ' ' in first:
        words = first.split(None, 1) + list(words[1:])
        first = words[0]
    if _DATE.match(first) and len(words) > 1 and _HHMM.match(words[1]):
        when = dt.datetime.strptime(f'{first} {words[1]}', '%Y-%m-%d %H:%M')
        if when.timestamp() <= now:
            raise ValueError('past')
        return when.timestamp(), 2
    m = _HHMM.match(first)
    if not m:
        raise ValueError('bad')
    base = dt.datetime.fromtimestamp(now)
    when = base.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
    if when.timestamp() <= now:
        when += dt.timedelta(days=1)
    return when.timestamp(), 1


def _when(at, now):
    d, today = dt.datetime.fromtimestamp(at), dt.datetime.fromtimestamp(now).date()
    if d.date() == today:
        return f'{d:%H:%M}'
    if d.date() == today + dt.timedelta(days=1):
        return t('remind.tomorrow', hhmm=f'{d:%H:%M}')
    return f'{d:%Y-%m-%d %H:%M}'


def add(at, text, tab=None, now=None, repo=None):
    """A reminder with no tab keeps `repo` (the repo it was set in), so it goes to that repo's manager (target)."""
    now = time.time() if now is None else now
    with locked() as data:
        rid = int(data['next'])
        data['next'] = rid + 1
        item = {'id': rid, 'at': at, 'text': text, 'tab': tab, 'added': now}
        if repo and not tab:
            item['repo'] = repo
        data['items'].append(item)
    return rid


def target(r, q):
    """The tab reminder `r` is typed into: its own tab, else the manager of the repo it was set in, else the single
    older registration (`manager_surface`, as before per-repo managers; also for a reminder kept without a repo)."""
    return (r.get('tab') or (sup.manager_for(q, r.get('repo')) or {}).get('surface')
            or (q or {}).get('manager_surface') or None)


def where(r, q):
    """What `list` / `add` show as reminder `r`'s destination: its own tab, else "the manager tab" with one manager
    registered (as before per-repo managers). With several, the tab it will go to and whose manager that is, so the
    owner can check it: `TA (repo-a's manager)`, or `TC (the manager registered last)` for one kept without a repo."""
    if r.get('tab'):
        return r['tab']
    tab = target(r, q)
    if not tab or len(sup.manager_tabs(q)) <= 1:
        return t('remind.manager')
    repo, _m = sup.manager_of_tab(q, tab)
    if repo and repo == r.get('repo'):
        from nightlane.backends import cmux_group
        return t('remind.manager_of', tab=tab, project=cmux_group.project_name(repo))
    return t('remind.manager_last', tab=tab)


def remove(rid):
    with locked() as data:
        keep = [r for r in data['items'] if str(r['id']) != str(rid)]
        gone = len(keep) != len(data['items'])
        data['items'] = keep
    return gone


def prompt(r):
    """What the wake path types (English: agent-facing, like every supervisor event)."""
    due = dt.datetime.fromtimestamp(r['at'])
    return f"REMINDER you set with `nightlane remind` for {due:%Y-%m-%d %H:%M}: {r['text']}"


def deliver(q, at=None, wake=None, notify=None, exists=None):
    """Supervisor tick: every due reminder is typed into its tab (sup.wake_manager: only an idle agent, never a
    shell). Not taken → kept and tried again; after REMIND_WAIT s, or with no tab to type into, the owner gets it.
    Returns the ids delivered or notified."""
    at = time.time() if at is None else at
    wake = wake or sup.wake_manager
    notify = notify or (lambda text: ap.notify(t('sup.prefix', text=text)))
    exists = exists or sup.tab_exists
    if not os.path.exists(path()):
        return []
    due = [r for r in load()['items'] if r['at'] <= at]
    done, tried = [], {}
    for r in sorted(due, key=lambda r: r['at']):
        tab = target(r, q)
        first = r.get('first_try', at)
        gone = bool(tab) and exists(tab) is False  # None = cannot tell → keep trying
        if tab and not gone and wake(tab, prompt(r), q):
            sup.slog(f"reminder #{r['id']} delivered to {tab}")
            done.append(r['id'])
        elif not tab or gone or at - first >= REMIND_WAIT:
            why = 'no tab to type into' if not tab else ('tab is gone' if gone else
                                                          f'tab {tab} not idle for {int(REMIND_WAIT // 60)} min')
            sup.slog(f"reminder #{r['id']} sent to the owner instead ({why})")
            notify(t('remind.owner', when=f"{dt.datetime.fromtimestamp(r['at']):%H:%M}", text=r['text']))
            done.append(r['id'])
        elif 'first_try' not in r:
            tried[r['id']] = at
    if done or tried:
        with locked() as data:  # the CLI may have added or removed one meanwhile: change only these ids
            data['items'] = [dict(r, first_try=tried.get(r['id'], r.get('first_try'))) if r['id'] in tried else r
                             for r in data['items'] if r['id'] not in done]
    return done


def cli(argv, out=None, now=None):
    out = out or sys.stdout
    now = time.time() if now is None else now
    if not argv or argv[0] in ('-h', '--help') or any(a in ('-h', '--help') for a in argv):
        print(USAGE, file=out)
        return 0 if argv else 2
    cmd, rest = argv[0], list(argv[1:])
    if cmd == 'list' and not rest:
        items = sorted(load()['items'], key=lambda r: r['at'])
        if not items:
            print(t('remind.none'), file=out)
        q = sup.jload(sup.QUEUE, {}) if items else {}
        for r in items:
            print(f"#{r['id']}  {_when(r['at'], now)}  → {where(r, q)}  {r['text']}", file=out)
        return 0
    if cmd == 'rm' and len(rest) == 1:
        rid = rest[0].lstrip('#')
        if remove(rid):
            print(t('remind.removed', id=rid), file=out)
            return 0
        print(t('remind.no_such', id=rid), file=sys.stderr)
        return 1
    if cmd == 'add':
        tab = None
        if '--tab' in rest:
            i = rest.index('--tab')
            if i + 1 >= len(rest):
                print(USAGE, file=sys.stderr)
                return 2
            tab = rest[i + 1]
            del rest[i:i + 2]
        try:
            at, used = parse_when(rest, now)
        except ValueError as e:
            print(t('remind.past' if str(e) == 'past' else 'remind.bad_when', when=' '.join(rest[:2])), file=sys.stderr)
            return 2
        text = ' '.join(rest[used:]).strip()
        if not text:
            print(USAGE, file=sys.stderr)
            return 2
        repo = None if tab else sup.repo_of(os.getcwd(), folder=True)
        rid = add(at, text, tab, now, repo=repo)
        q, r = sup.jload(sup.QUEUE, {}), {'tab': tab, 'repo': repo}
        print(t('remind.added', id=rid, when=_when(at, now), where=where(r, q)), file=out)
        if not target(r, q):
            print(t('remind.no_manager'), file=out)
        return 0
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == '__main__':  # pragma: no cover
    sys.exit(cli(sys.argv[1:]))
