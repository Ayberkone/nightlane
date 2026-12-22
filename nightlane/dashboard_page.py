#!/usr/bin/env python3
"""Dashboard page: renders the dashboard model into one offline HTML page.

The page is where you manage nightlane, in this order, top to bottom:

    Needs you       every project: each question a lane asked (option buttons, the recommended one marked, a
                    free-text box, its age) and every other thing that waits for the owner (stuck, blocked, limit,
                    a tick git does not prove …) with its command. The count is in the title.
    Suggested next  every project: the manager's proposals (`nightlane suggest`), Approve / Skip
    Running         one project at a time: one row per live lane (name, units, progress bar, last activity); its
                    details and log only when opened
    Done            folded: per finished lane the hand-off summary, units, landed sha or "ready to land" (and what
                    is left: verify, merge)
    Activity        the 48 h timeline, folded away

One project at a time below the inbox (the repo a lane's work lands in; a lane worktree belongs to the project it was
made from), so lanes of different repos never mix; a question never hides behind a project tab.
Until the page can write, an answer / approve button copies the `nightlane …` command that does it.

Python renders every fragment (one source, unit-testable escaping). The page re-loads `status.js?t=<now>` every 15 s
(the model in `window.__AP`, the fragments in `window.__APV`) and swaps a project's HTML only when it changed; open
details, the chosen project and the scroll position survive.

TR/EN and light/dark/auto are client toggles kept in localStorage (try/catch). System fonts only, no external URL.
Python 3 stdlib.
"""
import hashlib
import html
import json
import os
import re
import time
from datetime import datetime, timedelta

from nightlane import decide
from nightlane import i18n

ESC = html.escape


def _pair(key):
    return i18n.t(key, 'tr'), i18n.t(key, 'en')


EVENT = {k: (ic, *_pair('dash.event.' + k), tone) for k, ic, tone in (
    ('start', 'bolt', 'run'), ('cycle_end', 'dot', 'run'), ('resume', 'play', 'run'), ('stall', 'triangle', 'warn'),
    ('recover', 'check', 'done'), ('pause', 'pause', 'idle'), ('paused', 'pause', 'idle'), ('unpaused', 'play', 'run'),
    ('attention', 'hand', 'bad'), ('limit', 'hourglass', 'lim'), ('blocked', 'lock', 'bad'),
    ('quarantine', 'octagon', 'bad'), ('finish', 'flag', 'done'), ('head_sha', 'dot', 'idle'))}
# a live lane's state → (tone, icon); the words are dash.v3.st.<state>
LIVE_STATE = {'running': ('run', 'bolt'), 'paused': ('idle', 'pause'), 'stalled': ('warn', 'triangle'),
              'limit': ('lim', 'hourglass'), 'needs-you': ('bad', 'hand'), 'blocked': ('bad', 'lock'),
              'quarantined': ('bad', 'octagon')}
PROBLEM = ('stalled', 'needs-you', 'blocked', 'quarantined')
TIMELINE_SHOWN = 60
UNITS_SHOWN = 10

ICONS = {
    'bolt': '<path d="M13 2 4 14h7l-1 8 9-12h-7z"/>',
    'hand': '<path d="M7 11V5a1.5 1.5 0 0 1 3 0v5m0-6a1.5 1.5 0 0 1 3 0v6m0-5a1.5 1.5 0 0 1 3 0v6m0-3a1.5 1.5 0 0 1 3 0v5'
            'a7 7 0 0 1-7 7h-1a7 7 0 0 1-5.6-2.8L3.2 14a1.6 1.6 0 0 1 2.5-2L7 13.5"/>',
    'lock': '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
    'octagon': '<path d="M8 3h8l5 5v8l-5 5H8l-5-5V8z"/><path d="m9 9 6 6m0-6-6 6"/>',
    'triangle': '<path d="M12 3 2 21h20z"/><path d="M12 10v5m0 3v.01"/>',
    'hourglass': '<path d="M6 3h12M6 21h12M7 3c0 5 10 5 10 9s-10 4-10 9M17 3c0 5-10 5-10 9s10 4 10 9"/>',
    'pause': '<path d="M9 5v14m6-14v14"/>',
    'check': '<path d="m4 12 5 5L20 6"/>',
    'x': '<path d="M6 6l12 12M18 6 6 18"/>',
    'question': '<circle cx="12" cy="12" r="9"/><path d="M9.5 9a2.5 2.5 0 1 1 3.5 2.3c-.6.3-1 .9-1 1.6v.6m0 3v.01"/>',
    'play': '<path d="M7 4v16l13-8z"/>',
    'flag': '<path d="M5 21V4m0 0h11l-2 4 2 4H5"/>',
    'dot': '<circle cx="12" cy="12" r="3"/>',
    'branch': '<circle cx="6" cy="5" r="2"/><circle cx="6" cy="19" r="2"/><circle cx="18" cy="7" r="2"/>'
              '<path d="M6 7v10M18 9c0 5-6 4-12 8"/>',
    'copy': '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3"/>',
    'chev': '<path d="m9 6 6 6-6 6"/>',
}


def L(tr, en):
    """Bilingual text; CSS shows one by <html data-lang>."""
    return f'<span class="tr">{ESC(str(tr))}</span><span class="en">{ESC(str(en))}</span>'


def LK(key, **kw):
    """L() for an i18n.STRINGS key, both languages filled from the same fields."""
    return L(i18n.t(key, 'tr', **kw), i18n.t(key, 'en', **kw))


def icon(name, cls='ic'):
    return f'<svg class="{cls}" aria-hidden="true"><use href="#i-{name}"/></svg>'


def _abs(ts):
    try:
        return datetime.fromtimestamp(float(ts)).strftime('%d.%m %H:%M')
    except (TypeError, ValueError, OverflowError, OSError):
        return ''


def _dur_tr(sec):
    sec = max(0, int(sec))
    if sec < 60:
        return f'{sec} sn'
    if sec < 3600:
        return f'{sec // 60} dk'
    if sec < 86400:
        return f'{sec // 3600} sa {sec % 3600 // 60} dk'
    return f'{sec // 86400} g {sec % 86400 // 3600} sa'


def rel(ts, at, fmt='ago'):
    """<time> the client keeps ticking. fmt: ago ("5 dk önce") · in ("3 sa içinde") · dur ("5 dk")."""
    if ts is None:
        return ''
    try:
        ts = float(ts)
    except (TypeError, ValueError):
        return ''
    d = _dur_tr(abs(at - ts))
    txt = {'ago': f'{d} önce', 'in': f'{d} içinde', 'dur': d}[fmt]
    return f'<time data-ts="{ts:.0f}" data-f="{fmt}" title="{ESC(_abs(ts))}">{ESC(txt)}</time>'


def _epoch(v):
    """Epoch seconds from seconds, milliseconds or ISO; a trailing `Z` (`resets_at`) on Python < 3.11 too."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v) / (1000 if v > 1e11 else 1)
    s = str(v)
    try:
        return datetime.fromisoformat(s[:-1] + '+00:00' if s.endswith(('Z', 'z')) else s).timestamp()
    except ValueError:
        return None


def _num(n):
    try:
        n = float(n)
    except (TypeError, ValueError):
        return '0'
    for div, suf in ((1e9, 'B'), (1e6, 'M'), (1e3, 'k')):
        if abs(n) >= div:
            return f'{n / div:.1f}'.rstrip('0').rstrip('.') + suf
    return str(int(n))


def token_total(t):
    if not isinstance(t, dict):
        return 0
    tot = 0
    for side in ('main', 'side'):
        u = t.get(side) or {}
        tot += sum(v for k, v in u.items() if k in ('input', 'output', 'cache_create') and isinstance(v, (int, float)))
    return tot


def _h(s):
    return hashlib.sha1(s.encode()).hexdigest()[:12]


def tilde(path):
    home, path = os.path.expanduser('~'), str(path or '')
    return '~' + path[len(home):] if home != '/' and (path == home or path.startswith(home + os.sep)) else path


def _rich(text):
    """Escaped text with `inline code` kept as code (goal titles and questions are written in markdown)."""
    return re.sub(r'`([^`]+)`', r'<code>\1</code>', ESC(str(text or '')))


def _unit_title(u):
    t = str(u.get('title') or '')
    if u.get('id') and t.startswith(u['id'] + ' '):
        t = t[len(u['id']) + 1:]
    return t


def copy_cmd(c, label=None):
    """A command you can read and copy in one click."""
    lab = f'<span class="cl">{label}</span>' if label else ''
    return (f'<div class="cmd">{lab}<code>{ESC(c)}</code><button type="button" class="copy" data-copy="{ESC(c)}" '
            f'aria-label="Copy">{icon("copy")}<span class="lbl">{LK("dash.copy")}</span></button></div>')


# ── who needs what ───────────────────────────────────────────────────────────────────────────────────────────────
def lanes_of(model, key):
    return [l for l in model.get('lanes') or [] if (l.get('project') or {}).get('key', '') == key]


def phase(l):
    if l.get('phase'):
        return l['phase']
    return 'now' if l.get('live') else 'done'


def attention_of(model, key=None):
    """The Needs-you items (all projects, or one project's)."""
    return [a for a in model.get('attention') or [] if isinstance(a, dict)
            and (key is None or a.get('project', '') == key)]


def needs_you(model, key=None):
    """How many cards wait in Needs you (the title and the tab badges count the same thing)."""
    return len(attention_of(model, key))


def projects(model):
    ps = list(model.get('projects') or [])
    if not ps and model.get('lanes'):
        ps = [{'key': '', 'name': '', 'path': ''}]
    return ps


def _proj_name(p):
    return ESC(p.get('name')) if p.get('name') else LK('dash.v3.other_project')


# ── running now ──────────────────────────────────────────────────────────────────────────────────────────────────
def _proven_count(l):
    u = l.get('units') or {}
    total, done = int(u.get('total') or 0), int(u.get('done') or 0)
    return max(0, done - len(l.get('claimed') or [])), total


def bar(p, t, claimed=0):
    pct = round(100 * p / t) if t else 0
    cpct = round(100 * claimed / t) if t else 0
    return (f'<span class="bar" role="meter" aria-valuenow="{pct}" aria-valuemin="0" aria-valuemax="100">'
            f'<i style="width:{pct}%"></i>' + (f'<i class="cl" style="width:{cpct}%"></i>' if cpct else '') + '</span>')


def problem_cmds(model, l):
    return [a for a in model.get('attention') or [] if a.get('lane') == l.get('surface')
            and a.get('kind') in ('needs_input', 'blocked', 'quarantined', 'stalled', 'limit')]


def spend_bits(l):
    """Tokens and dollars against the lane's caps, only when there is something to say."""
    out = []
    tok = token_total(l.get('tokens'))
    cap = l.get('max_tokens') if isinstance(l.get('max_tokens'), (int, float)) else None
    if tok or cap:
        out.append(f'<b>{_num(tok)}</b>' + (f' / {_num(cap)}' if cap else '') + f' {LK("dash.v3.tokens")}')
    cost = l.get('cost_usd') if isinstance(l.get('cost_usd'), (int, float)) else 0
    ccap = l.get('max_cost_usd') if isinstance(l.get('max_cost_usd'), (int, float)) else None
    if cost or ccap:
        out.append(f'<b>${cost:.2f}</b>' + (f' / ${ccap:.2f}' if ccap else ''))
    return out


def now_card(model, l, at):
    """One row per running lane (name, units, progress bar, last activity); what it is doing, its spend
    and its last log lines only when opened. Its fix sits in Needs you, not here."""
    state = l.get('state') if l.get('state') in LIVE_STATE else 'running'
    tone, ic = LIVE_STATE[state]
    p, t = _proven_count(l)
    meta = []
    if l.get('cycle'):
        meta.append(LK('dash.v3.cycle', c=int(l['cycle'])))
    dl = _epoch(l.get('deadline'))
    if dl:
        meta.append(LK('dash.v3.until', t=datetime.fromtimestamp(dl).strftime('%H:%M')))
    c = l.get('commits') or {}
    meta.append(f'{LK("dash.v3.last_commit")} {rel(c["last_ts"], at)}' if c.get('last_ts') else LK('dash.v3.no_commit_yet'))
    meta += spend_bits(l)
    doing = l.get('next') or l.get('next_unit')
    words = LK('dash.v3.st.' + state)
    if state == 'stalled':
        words += f' · {LK("dash.v3.stalled_for")} {rel(l.get("last_activity") or at, at, "dur")}'
    why = []
    if l.get('doing'):  # the lane's own phase (tick checks, final full run), the line `nightlane status` prints
        why.append(ESC(str(l['doing'])[:200]))
    if l.get('long_turn'):  # kept beside `doing`: a headless lane always has one, and a stuck reply must still show
        from nightlane.dashboard_data import long_turn_words
        lt = l['long_turn']  # `running tests for N min` while its tests still use CPU
        why.append(L(long_turn_words(lt, 'tr'), long_turn_words(lt, 'en')))
    if l.get('slot_wait'):  # a run queued behind other suites: waiting, not stuck (16 Dec)
        from nightlane.dashboard_data import slot_wait_words
        why.append(L(slot_wait_words(l['slot_wait'], 'tr'), slot_wait_words(l['slot_wait'], 'en')))
    if l.get('failed_reply'):  # the tab sits at its prompt after an API error: not plain running (16 Dec)
        from nightlane.dashboard_data import failed_reply_words
        fr = l['failed_reply']
        why.append(L(failed_reply_words(fr, 'tr'), failed_reply_words(fr, 'en')))
    if not why and state in ('needs-you', 'blocked', 'quarantined', 'limit') and l.get('reason'):
        why.append(ESC(str(l['reason'])[:200]))
    words += ''.join(f' · <span class="why">{w}</span>' for w in why)
    watch = copy_cmd(l['bg_watch'], LK('dash.v3.bg_watch')) if l.get('bg_watch') else ''
    log = [str(x) for x in l.get('log_tail') or []]
    prog = (f'<span class="pr">{bar(p, t, len(l.get("claimed") or []))}<span class="pn">{p}/{t}</span></span>'
            if t else '<span class="pr"></span>')
    last = l.get('last_activity')
    return (f'<details class="run t-{tone}" data-key="{ESC(l.get("surface") or "")}"><summary>'
            f'<span class="st" title="{ESC(i18n.t("dash.v3.st." + state, "en"))}">{icon(ic)}</span>'
            f'<b class="nm">{ESC(l.get("goal_name") or "?")}</b>{prog}'
            f'<span class="meta">{rel(last, at) if last else ""}</span>{icon("chev", "ic chev")}</summary>'
            f'<div class="body"><p class="stw">{words}</p>'
            + (f'<p class="doing">{LK("dash.v3.working_on", u="")}<span>{_rich(str(doing)[:300])}</span></p>' if doing else '')
            + (f'<p class="pt">{LK("dash.v3.proven", p=p, t=t)}</p>' if t else '')
            + f'<p class="meta">{" · ".join(meta)}</p>{watch}'
            + (f'<h4>{LK("dash.inbox.log")}</h4><pre class="log">{ESC(chr(10).join(log))}</pre>' if log else '')
            + '</div></details>')


# ── needs you · suggested next (every project) ───────────────────────────────────────────────────────────────────
NEED_TONE = {'needs_input': ('bad', 'hand'), 'blocked': ('bad', 'lock'), 'quarantined': ('bad', 'octagon'),
             'question': ('bad', 'question'), 'owner_question': ('bad', 'question'), 'stalled': ('warn', 'triangle'),
             'unverified': ('warn', 'x'), 'long_turn': ('warn', 'hourglass'), 'limit': ('lim', 'hourglass')}


def _who(model, goal, project):
    """The lane (and its project, when the page has more than one) a card is about."""
    tag = ''
    if len(projects(model)) > 1 and project is not None:
        name = os.path.basename(str(project).rstrip(os.sep))
        tag = f'<span class="ptag">{ESC(name) if name else LK("dash.v3.other_project")}</span>'
    return f'<span class="who"><b>{ESC(goal or "?")}</b>{tag}</span>'


def answer_form(a):
    """A question's answer form: one button per option (the recommended one marked), a free-text box, and the same
    answer as a terminal command. Everything the agent wrote is escaped text (no markup, no script)."""
    qid = str(a.get('qid') or '')
    rec = a.get('recommended')
    opts = ''.join(
        f'<button type="button" class="opt{" rec" if rec == i else ""}" data-n="{i}">'
        f'<span class="on">{i}</span><span class="ot">{_rich(o)}</span>'
        + (f'<span class="rk">{LK("dash.inbox.recommended")}</span>' if rec == i else '') + '</button>'
        for i, o in enumerate(a.get('options') or [], 1))
    ph_en, ph_tr = i18n.t('dash.inbox.your_answer', 'en'), i18n.t('dash.inbox.your_answer', 'tr')
    return (f'<form class="ans" data-q="{ESC(qid)}">'
            + (f'<div class="opts">{opts}</div>' if opts else '')
            + f'<div class="free"><textarea name="text" rows="1" data-ph-en="{ESC(ph_en)}" data-ph-tr="{ESC(ph_tr)}" '
              f'placeholder="{ESC(ph_en)}" aria-label="{ESC(ph_en)}"></textarea>'
              f'<button type="submit" class="send">{LK("dash.inbox.answer")}</button></div>'
            + f'<p class="said" hidden aria-live="polite">{LK("dash.inbox.copied")}</p>'
            + f'<p class="ro">{LK("dash.inbox.on_the_mac")}</p>'
            + copy_cmd(a.get('command') or f'nightlane answer {qid} "<text>"', LK('dash.inbox.terminal')) + '</form>')


def need_card(model, a, at):
    kind = a.get('kind') if a.get('kind') in NEED_TONE else 'stalled'
    tone, ic = NEED_TONE[kind]
    head = (f'<div class="r1"><span class="kd">{icon(ic)}{LK("dash.inbox.kind." + kind)}</span>'
            f'{_who(model, a.get("goal"), a.get("project"))}'
            f'<span class="meta">{rel(a["since"], at) if a.get("since") else ""}</span></div>')
    if a.get('stale_days'):  # an old question may have been settled another way: say how old, ask if it still is
        n = int(a['stale_days'])
        # a class of its own: `.stale` is the page's not-refreshed banner and is display:none until it turns on
        head += f'<p class="meta qage">{LK("dash.inbox.qage1" if n == 1 else "dash.inbox.qage", n=n)}</p>'
    if kind in ('question', 'owner_question') and a.get('qid'):
        body = f'<p class="q">{_rich(a.get("question") or a.get("message") or "")}</p>' + answer_form(a)
    else:
        body = f'<p class="q">{_rich(a.get("message") or "")}</p>'
        if a.get('command'):
            c = a['command']
            body += copy_cmd(c) if c.startswith(('NIGHTLANE_LANE=', 'nightlane', 'git ')) else f'<p class="how">{ESC(c)}</p>'
        if a.get('then'):
            body += copy_cmd(a['then'], LK('dash.v3.or_reject'))
    return f'<article class="need t-{tone}" data-key="{ESC(a.get("key") or "")}">{head}{body}</article>'


def suggestion_card(model, x, at):
    sid = str(x.get('id') or '')
    run = (f'<div class="cmd"><span class="cl">{LK("dash.inbox.runs")}</span><code>{ESC(x["cmd"])}</code></div>'
           if x.get('cmd') else '')
    if x.get('status') == 'approving':
        acts = f'<p class="meta">{LK("dash.inbox.approving")}</p>'
    else:
        acts = (f'<div class="acts" data-s="{ESC(sid)}">'
                f'<button type="button" class="approve" data-cmd="{ESC("nightlane suggest approve " + sid)}">'
                f'{icon("check")}{LK("dash.inbox.approve")}</button>'
                f'<button type="button" class="skip" data-cmd="{ESC("nightlane suggest skip " + sid)}">'
                f'{LK("dash.inbox.skip")}</button></div><p class="said" hidden aria-live="polite">'
                f'{LK("dash.inbox.copied")}</p><p class="ro">{LK("dash.inbox.on_the_mac")}</p>')
    stale = x.get('stale') and x.get('status') != 'approving'
    if stale:  # old: done already, out of date, or still wanted? Close it from a terminal, or approve / skip it here
        days = f'{float(x.get("stale_days") or 7):g}'
        acts = (f'<p class="how">{LK("dash.inbox.stale_hint", days=days)}</p>'
                + copy_cmd(f'nightlane suggest done {sid} <sha|reason>') + acts)
    return (f'<article class="sug{" old" if stale else ""}" data-key="{ESC(sid)}"><div class="r1">'
            f'{_who(model, x.get("project_name") or sid, None)}'
            + (f'<span class="chip">{LK("dash.inbox.stale")}</span>' if stale else '')
            + f'<span class="meta">{rel(x["since"], at) if x.get("since") else ""}</span></div>'
            f'<p class="q">{_rich(x.get("text") or "")}</p>{run}{acts}</article>')


def inbox_html(model):
    """Needs you, then Suggested next, for every project: answering never needs a project tab."""
    at = model.get('generated_ts') or time.time()
    need = attention_of(model)
    sug = [x for x in model.get('suggestions') or [] if isinstance(x, dict)]
    n1 = (''.join(need_card(model, a, at) for a in need) if need
          else f'<p class="none">{LK("dash.inbox.needs_none")}</p>')
    n2 = (''.join(suggestion_card(model, x, at) for x in sug) if sug
          else f'<p class="none">{LK("dash.inbox.suggested_none")}</p>')
    return (_section('s-needs', LK('dash.inbox.needs'), n1, len(need))
            + _section('s-sug', LK('dash.inbox.suggested'), n2, len(sug)))


# ── done: what a finished lane left ────────────────────────────────────────────────────────────────────────────────────────────────
def _git_c(l):
    root = (l.get('project') or {}).get('path')
    return f'git -C {tilde(root)} ' if root else 'git '


def units_html(l, limit=UNITS_SHOWN):
    units = l.get('run_units') or []
    if not units:
        return f'<p class="none">{LK("dash.v3.no_units")}</p>'
    rows = []
    for u in units[:limit]:
        ok = u.get('status') == 'VERIFIED'
        sz = u.get('size') or {}
        size = (f'<span class="add">+{int(sz.get("insertions") or 0)}</span> <span class="del">−{int(sz.get("deletions") or 0)}</span>'
                if sz else '')
        sha = u.get('sha') or ''
        right = (f'<code class="sha">{ESC(sha)}</code>{size}' if ok and sha else
                 f'<span class="miss">{LK("dash.v3.claimed1")}: {ESC(u.get("missing") or "")}</span>')
        show = (f'<button type="button" class="copy mini" data-copy="{ESC(_git_c(l) + "show " + sha)}" '
                f'title="{ESC(_git_c(l) + "show " + sha)}">{icon("copy")}<span class="lbl">git show</span></button>'
                if ok and sha else '')
        rows.append(f'<li class="u {"ok" if ok else "no"}"><span class="mk">{icon("check" if ok else "x")}</span>'
                    f'<span class="uid">{ESC(u.get("id") or "")}</span>'
                    f'<span class="ut" title="{ESC(_unit_title(u))}">{_rich(_unit_title(u))}</span>'
                    f'<span class="ur">{right}{show}</span></li>')
    more = ''
    if len(units) > limit:
        more = f'<p class="none">{LK("dash.v3.more_units", n=len(units) - limit, cmd="nightlane verify " + tilde(l.get("goal")))}</p>'
    return '<ul class="units">' + ''.join(rows) + '</ul>' + more


def _branch_line(l, at):
    bits = []
    if l.get('branch'):
        bits.append(f'{icon("branch")}<code>{ESC(l["branch"])}</code>')
    when = _epoch(l.get('finished_at')) or l.get('last_activity')
    word = 'dash.v3.stopped' if 'stopped' in str(l.get('reason') or '') else 'dash.v3.finished'
    if when:
        bits.append(f'{LK(word)} {rel(when, at)}')
    d = l.get('diffstat')
    if d and (d.get('insertions') or d.get('deletions')):
        bits.append(LK('dash.v3.size', i=int(d.get('insertions') or 0), d=int(d.get('deletions') or 0),
                       f=int(d.get('files') or 0)))
    return ' · '.join(bits)


def review_card(l, at):
    """What a finished lane left for the owner (shown when its Done row is opened): why, proof, units, decisions, then
    the steps (verify / reject a tick, merge or drop the branch)."""
    claimed = list(l.get('claimed') or [])
    qs = [f'{q.get("id") or ""}: {q.get("question") or ""}'.strip(': ') for q in l.get('owner_questions') or []]
    qs += [str(a) for a in l.get('asks') or []] + [str(q.get('question')) for q in l.get('questions') or []]
    main = l.get('main_branch') or 'main'
    why = []
    if claimed:
        why.append(LK('dash.v3.why.claimed1') if len(claimed) == 1 else LK('dash.v3.why.claimed', n=len(claimed)))
    if qs and l.get('merged') is not True:
        why.append(LK('dash.v3.why.question') if len(qs) == 1 else LK('dash.v3.why.questions', n=len(qs)))
    if l.get('merged') is False:
        why.append(LK('dash.v3.why.unmerged'))
    p, t = _proven_count(l)
    steps = []
    goal = tilde(l.get('goal'))
    if claimed:
        rejects = ''.join(copy_cmd(f'nightlane reject {goal} {u}', LK('dash.v3.or_reject')) for u in claimed if u)
        steps.append(f'<li><p class="sl">{LK("dash.v3.step.check")}</p>{copy_cmd("nightlane verify " + goal)}{rejects}</li>')
    # Its questions are answered in Needs you (the answer reaches the lane by itself)
    if l.get('merged') is False and l.get('branch'):
        steps.append(f'<li><p class="sl">{LK("dash.v3.step.merge")} '
                     f'<span class="muted">{LK("dash.v3.not_merged", b=main)}</span></p>'
                     f'{copy_cmd(_git_c(l) + "merge --no-ff " + l["branch"])}'
                     f'<details class="drop"><summary>{LK("dash.v3.step.drop")}</summary>'
                     + copy_cmd(f'{_git_c(l)}worktree remove {tilde(l.get("repo"))} && {_git_c(l)}branch -D {l["branch"]}')
                     + '</details></li>')
    links = ' · '.join(f'<a href="file://{ESC(l[k])}">{LK(lab)}</a>' for k, lab in
                       (('goal', 'dash.v3.files'), ('progress', 'dash.v3.progress')) if l.get(k))
    return (f'<article class="review" data-key="{ESC(l.get("surface") or "")}">'
            f'<header><h3>{ESC(l.get("goal_name") or "?")}</h3><p class="why">{" · ".join(why)}</p>'
            f'<p class="meta">{_branch_line(l, at)}</p></header>'
            + (f'<div class="prog">{bar(p, t, len(claimed))}<span>{LK("dash.v3.proven", p=p, t=t)}</span></div>' if t else '')
            + f'<h4>{LK("dash.v3.units")}</h4>{units_html(l)}'
            + decided_html(l)
            + (f'<ol class="steps">{"".join(steps)}</ol>' if steps else '')
            + (f'<p class="links">{links}</p>' if links else '') + '</article>')


def decided_html(l):
    """"Decided for you", the lane's `Decided:` lines of this run, each with its undo hint."""
    ds = l.get('decided') or []
    if not ds:
        return ''
    rows = ''.join(f'<li><span>{_rich(d.get("choice") or "")}</span>'
                   + (f' <span class="muted">— {L(i18n.t("report.undo", "tr", u=d["undo"]), i18n.t("report.undo", "en", u=d["undo"]))}</span>'
                      if d.get('undo') else '') + '</li>' for d in ds)
    return f'<h4>{LK("report.decided")}</h4><ul class="decided">{rows}</ul>'


# ── done ─────────────────────────────────────────────────────────────────────────────────────────────────────────
def handoff_summary(l):
    """The hand-off in one line: why it finished, units proven, the lane's last **Next:**."""
    p, t = _proven_count(l)
    bits = []
    if l.get('reason'):
        bits.append(ESC(str(l['reason'])[:200]))
    if t:
        bits.append(LK('dash.v3.proven', p=p, t=t))
    if l.get('va_unproven'):  # the baseline never finished and no full run passed
        bits.append(LK('dash.v3.va_notrun'))
    if l.get('next'):
        bits.append(f'{LK("dash.inbox.next")}: {_rich(str(l["next"])[:300])}')
    return f'<p class="hs">{" · ".join(bits)}</p>' if bits else ''


def done_row(l, at):
    """One finished lane, folded: name, units, landed sha or "ready to land"; opened: the hand-off summary, what it
    did unit by unit, and what is left."""
    n = len(l.get('run_units') or [])
    u = l.get('units') or {}
    # a run that ticked nothing new (all done before it, or no snapshot) says done/total, not a misleading "0 units"
    bits = [LK('dash.v3.n_units', n=n) if n or not u.get('total') else
            LK('dash.inbox.units_of', done=int(u.get('done') or 0), total=int(u['total']))]
    chip = ''
    if l.get('superseded'):
        bits.append(LK('dash.v3.rerun'))
    elif l.get('merged') is True and l.get('worktree'):
        bits.append(LK('dash.inbox.landed', sha=l['head_sha']) if l.get('head_sha')
                    else LK('dash.v3.merged_into', b=l.get('main_branch') or 'main'))
    elif l.get('merged') is False:
        chip = f'<span class="chip">{LK("dash.inbox.ready_to_land")}</span>'
    elif l.get('branch'):
        bits.append(LK('dash.v3.same_branch', b=l['branch']))
    if l.get('slot_wait'):  # `land`'s check of it queued behind other suites, as `status --all` says on its row
        from nightlane.dashboard_data import slot_wait_words
        bits.append(L(slot_wait_words(l['slot_wait'], 'tr'), slot_wait_words(l['slot_wait'], 'en')))
    when = _epoch(l.get('finished_at')) or l.get('last_activity')
    if when:
        bits.append(rel(when, at))
    left = phase(l) == 'review'
    body = (review_card(l, at) if left else
            f'{handoff_summary(l)}{units_html(l)}{decided_html(l)}')
    if left:
        body = handoff_summary(l) + body
    return (f'<details class="done" data-key="{ESC(l.get("surface") or "")}"><summary>'
            f'<span class="mk">{icon("branch" if chip else "check")}</span><b>{ESC(l.get("goal_name") or "?")}</b>{chip}'
            f'<span class="meta">{" · ".join(bits)}</span>{icon("chev", "ic chev")}</summary>'
            f'<div class="body">{body}</div></details>')


# ── activity ─────────────────────────────────────────────────────────────────────────────────────────────────────
def _day_label(ts, at):
    d, today = datetime.fromtimestamp(ts).date(), datetime.fromtimestamp(at).date()
    if d == today:
        return LK("dash.today")
    if d == today - timedelta(days=1):
        return LK("dash.yesterday")
    return ESC(d.strftime('%d.%m.%Y'))


_UNTIL = re.compile(r'until (\d\d:\d\d)')
_HEAD = re.compile(r'head=([0-9a-f]{7})')


def fold_events(ev):
    """Drop the noise a person does not read. The per-cycle "resumed" of a lane that runs cycle after cycle by
    itself (headless) is implied by the "cycle N done" line after it, and a cycle_end whose HEAD did not move says
    "no new commit" instead of repeating the sha. ev is newest first."""
    out = []
    for e in ev:
        if e.get('kind') == 'resume' and str(e.get('detail') or '').startswith('headless cycle'):
            continue
        out.append(dict(e))
    prev = {}
    for e in reversed(out):
        if e.get('kind') == 'cycle_end':
            m = _HEAD.search(str(e.get('detail') or ''))
            h = m.group(1) if m else None
            e['_moved'] = None if h is None or e['lane'] not in prev else prev[e['lane']] != h
            prev[e['lane']] = h
    return out


def event_words(e):
    """Plain words for the common events, or None to show the raw kind + detail."""
    k, d, c = e.get('kind'), str(e.get('detail') or ''), e.get('cycle')
    if k == 'start':
        m = _UNTIL.search(d)
        return LK('dash.ev.start', t=m.group(1)) if m else LK('dash.ev.start_bare')
    if k == 'cycle_end' and isinstance(c, int):
        m = _HEAD.search(d)
        if e.get('_moved') is False:
            return LK('dash.ev.cycle_nochange', c=c)
        return LK('dash.ev.cycle_commit', c=c, sha=m.group(1)) if m else LK('dash.ev.cycle', c=c)
    if k == 'limit':
        if d.startswith('cleared'):
            return LK('dash.ev.limit_over')
        m = _UNTIL.search(d)
        if m:
            return LK('dash.ev.limit', t=m.group(1))
    if k == 'finish' and d.startswith('model reported DONE'):
        return LK('dash.ev.finish_done')
    if k == 'resume' and d == 'by command':
        return LK('dash.ev.resume_cmd')
    return None


def timeline_html(model, key=None):
    at = model.get('generated_ts') or time.time()
    ev = [e for e in model.get('timeline') or [] if key is None or e.get('project', '') == key]
    if not ev:
        return f'<p class="none">{LK("dash.no_events_in_the_last")}</p>'
    out, day = [], None

    def row(e):
        ic, tr, en, tone = EVENT.get(e.get('kind'), ('dot', e.get('kind') or '?', e.get('kind') or '?', 'idle'))
        said = event_words(e)
        if said is None:
            cyc = f' <span class="cy">c{int(e["cycle"])}</span>' if isinstance(e.get('cycle'), int) else ''
            det = f'<span class="det">{ESC(e.get("detail") or "")}</span>' if e.get('detail') else ''
            said = f'{L(tr, en)}{cyc} {det}'
        return (f'<li class="t-{tone}"><span class="hm">{ESC(datetime.fromtimestamp(e["ts"]).strftime("%H:%M"))}</span>'
                f'{icon(ic)}<span class="ev"><b>{ESC(e.get("goal") or "?")}</b> {said}</span></li>')

    ev = fold_events(ev)
    for n, e in enumerate(ev[:TIMELINE_SHOWN]):
        lab = _day_label(e['ts'], at)
        if lab != day:
            if day is not None:
                out.append('</ol>')
            out.append(f'<h4 class="day">{lab}</h4><ol class="tl">')
            day = lab
        out.append(row(e))
    out.append('</ol>')
    if len(ev) > TIMELINE_SHOWN:
        out.append(f'<p class="none">{LK("dash.older_events", n=len(ev) - TIMELINE_SHOWN)}</p>')
    return ''.join(out)


# ── a project page ───────────────────────────────────────────────────────────────────────────────────────────────
def _section(cls, title, body, n=None):
    badge = f'<span class="n">{n}</span>' if n else ''
    return f'<section class="{cls}"><h2>{title}{badge}</h2>{body}</section>'


def project_html(model, p):
    """One project below the inbox: Running (one row per lane, stuck ones first), Done (folded), Activity."""
    at = model.get('generated_ts') or time.time()
    lanes = lanes_of(model, p.get('key', ''))
    now = [l for l in lanes if phase(l) == 'now']
    now.sort(key=lambda l: (l.get('state') not in PROBLEM, -(l.get('last_activity') or 0)))
    done = [l for l in lanes if phase(l) in ('review', 'done')]
    done.sort(key=lambda l: (phase(l) != 'review', -(_epoch(l.get('finished_at')) or l.get('last_activity') or 0)))
    branch = next((l.get('main_branch') for l in lanes if l.get('main_branch')), None)
    where = (f'<p class="where"><code>{ESC(tilde(p.get("path")))}</code>'
             + (f' · {LK("dash.v3.on_branch", b=branch)}' if branch else '') + '</p>') if p.get('path') else ''
    out = [f'<div class="phead"><h1 class="pname">{_proj_name(p)}</h1>{where}</div>']
    out.append(_section('s-now', LK('dash.inbox.running'),
                        ('<div class="rlist">' + ''.join(now_card(model, l, at) for l in now) + '</div>') if now
                        else f'<p class="none">{LK("dash.inbox.running_none")}</p>', len(now)))
    out.append(f'<section class="s-done"><details class="dsec" data-key="done"><summary><h2>{LK("dash.v3.done")}'
               + (f'<span class="n">{len(done)}</span>' if done else '') + f'</h2>{icon("chev", "ic chev")}</summary>'
               + (('<div class="dlist">' + ''.join(done_row(l, at) for l in done) + '</div>') if done
                  else f'<p class="none">{LK("dash.inbox.done_none")}</p>') + '</details></section>')
    out.append(f'<details class="act" data-key="activity"><summary><h2>{LK("dash.v3.activity")}</h2>'
               f'{icon("chev", "ic chev")}</summary>{timeline_html(model, p.get("key", ""))}</details>')
    return ''.join(out)


def tabs_html(model):
    ps = projects(model)
    if len(ps) < 2:
        return ''
    out = []
    for p in ps:
        n = needs_you(model, p.get('key', ''))
        live = p.get('now') or 0
        out.append(f'<button type="button" class="tab" role="tab" data-p="{ESC(_pkey(p))}" aria-selected="false">'
                   f'{_proj_name(p)}' + (f'<span class="live" title="running"></span>' if live else '')
                   + (f'<span class="n">{n}</span>' if n else '') + '</button>')
    return ''.join(out)


def _pkey(p):
    return p.get('name') or p.get('key') or 'other'


# ── footer ───────────────────────────────────────────────────────────────────────────────────────────────────────
def meter(label, w, at):
    w = w if isinstance(w, dict) else {}
    p = w.get('used_percentage')
    if p is None:
        return ''
    p = max(0.0, min(100.0, float(p)))
    tone = 'bad' if p >= 90 else 'warn' if p >= 70 else 'run'
    reset = _epoch(w.get('resets_at'))
    rs = f' · {LK("dash.resets")} {rel(reset, at, "in")}' if reset and reset > at else ''
    return (f'<span class="meter t-{tone}"><span class="ml">{label}</span><span class="track"><i style="width:{p:.0f}%"></i>'
            f'</span><span class="mv">{p:.0f}%{rs}</span></span>')


def supervisor_html(sup, at, live=True):
    """Only a word when it matters: a tab lane is live and nothing would restart it when it sticks."""
    sup = sup or {}
    if not live or sup.get('health') == 'ok':
        return ''
    if sup.get('health') == 'stale':
        return (f'<span class="sup t-warn">{icon("triangle")}{LK("dash.supervisor_is_late")} · '
                f'{LK("dash.last_beat")} {rel(sup.get("ts"), at)}</span>')
    return (f'<span class="sup t-warn">{icon("triangle")}{LK("dash.supervisor_off")} '
            f'<code>nightlane supervisor ensure</code></span>')


def closable_html(model):
    """The tabs the owner can close, each with its reason. Information only: no button, nothing closes from here."""
    rows = [r for r in model.get('can_close') or [] if isinstance(r, dict)]
    if not rows:
        return ''
    items = ''.join(f'<li><b>{ESC(str(r.get("title") or r.get("surface") or ""))}</b>'
                    f' <span class="why">{ESC(str(r.get("why") or ""))}</span></li>' for r in rows)
    return (f'<details class="closable" data-key="closable"><summary>{LK("dash.can_close_head")}'
            f'<span class="n">{len(rows)}</span></summary><ul>{items}</ul>'
            f'<p class="hint">{LK("dash.can_close_hint")} <code>nightlane tabs close</code></p></details>')


def footer_html(model):
    at = model.get('generated_ts') or time.time()
    lim = model.get('limits') or {}
    meters = meter('5h', lim.get('five_hour'), at) + meter('7d', lim.get('seven_day'), at)
    tab_live = any(l.get('live') and not str(l.get('surface') or '').startswith('headless-')
                   for l in model.get('lanes') or [])
    sup = supervisor_html(model.get('supervisor'), at, tab_live)
    parts = ([f'<span class="ml0">{LK("dash.v3.usage")}</span>{meters}'] if meters else []) + ([sup] if sup else [])
    return ('<div class="frow">' + ''.join(parts) + '</div>' if parts else '') + closable_html(model)


def views(model):
    """Everything the client needs to patch the page; also used for the first server render."""
    ps = projects(model)
    inbox = inbox_html(model)
    return {'v': 2, 'ts': model.get('generated_ts'), 'needs': needs_you(model), 'tabs': tabs_html(model),
            'inbox': [_h(inbox), inbox],
            'projects': [[_pkey(p), _h(h), h] for p in ps for h in [project_html(model, p)]],
            'empty': (f'<p class="clear">{icon("check")}<span>{LK("dash.v3.start_one")}</span></p>'
                      f'<p class="try">{LK("dash.v3.try_demo")}</p>'),  # a newcomer's first page
            'footer': footer_html(model), 'live': str(model.get('live_url') or '')}


def to_js(v):
    return 'window.__APV=' + json.dumps(v, ensure_ascii=False).replace('</', '<\\/') + ';\n'


# ── page shell ───────────────────────────────────────────────────────────────────────────────────────────────────
CSS = r"""
:root{color-scheme:light;
 --bg:#f7f7f5;--panel:#fff;--sunk:#f1f1ee;--ink:#1c1d1f;--soft:#3c3f44;--muted:#6b7078;--line:#e4e4df;--line2:#d6d6d0;
 --run:#2563eb;--done:#16803c;--bad:#c62828;--warn:#a15c00;--lim:#7c3aed;--idle:#6b7078;
 --mono:ui-monospace,"SF Mono",SFMono-Regular,Menlo,Consolas,monospace;
 --sans:-apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,sans-serif}
@media (prefers-color-scheme:dark){:root:not([data-theme=light]){color-scheme:dark;
 --bg:#111214;--panel:#191a1d;--sunk:#141517;--ink:#ececec;--soft:#c9cacc;--muted:#8d9096;--line:#26282c;--line2:#33363b;
 --run:#6ea0ff;--done:#4cc27a;--bad:#ff6b6b;--warn:#e0a640;--lim:#a78bfa;--idle:#8d9096}}
:root[data-theme=dark]{color-scheme:dark;
 --bg:#111214;--panel:#191a1d;--sunk:#141517;--ink:#ececec;--soft:#c9cacc;--muted:#8d9096;--line:#26282c;--line2:#33363b;
 --run:#6ea0ff;--done:#4cc27a;--bad:#ff6b6b;--warn:#e0a640;--lim:#a78bfa;--idle:#8d9096}
*{box-sizing:border-box}
html[data-lang=tr] .en,html[data-lang=en] .tr,html:not([data-lang]) .en{display:none}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 var(--sans);overflow-x:hidden;min-height:100dvh;
 -webkit-font-smoothing:antialiased}
a{color:var(--run);text-decoration:none}a:hover{text-decoration:underline}
code{font-family:var(--mono);font-size:.86em}
.ic{width:16px;height:16px;flex:none;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round;vertical-align:-3px}
.t-run{--c:var(--run)}.t-done{--c:var(--done)}.t-bad{--c:var(--bad)}.t-warn{--c:var(--warn)}.t-lim{--c:var(--lim)}.t-idle{--c:var(--idle)}
.wrap{max-width:880px;margin:0 auto;padding:0 20px}
/* top bar */
.top{position:sticky;top:0;z-index:10;background:color-mix(in srgb,var(--bg) 88%,transparent);backdrop-filter:blur(10px);
 -webkit-backdrop-filter:blur(10px);border-bottom:1px solid var(--line)}
.top .wrap{display:flex;align-items:center;gap:14px;min-height:54px;flex-wrap:wrap}
.brand{display:flex;align-items:center;gap:8px;font:650 15px var(--sans);letter-spacing:-.01em}
.brand i{width:10px;height:10px;border-radius:3px;background:var(--ink);display:inline-block}
.tabs{display:flex;gap:4px;flex-wrap:wrap}
.tab{display:inline-flex;align-items:center;gap:6px;min-height:32px;padding:0 12px;border-radius:8px;border:1px solid transparent;
 background:none;color:var(--muted);font:550 13.5px var(--sans);cursor:pointer}
.tab:hover{color:var(--ink);background:var(--sunk)}
.tab[aria-selected=true]{color:var(--ink);background:var(--panel);border-color:var(--line2)}
.tab .n,h2 .n{display:inline-grid;place-items:center;min-width:19px;height:19px;padding:0 5px;border-radius:999px;background:var(--bad);
 color:#fff;font:650 11.5px var(--sans)}
.tab .live{width:7px;height:7px;border-radius:50%;background:var(--run);animation:pulse 2s ease-in-out infinite}
@keyframes pulse{50%{opacity:.35}}
@media (prefers-reduced-motion:reduce){.tab .live,.now.t-run .st .ic{animation:none}}
.tools{margin-left:auto;display:flex;align-items:center;gap:6px}
.fresh{font-size:12.5px;color:var(--muted);margin-right:4px}.fresh.old{color:var(--warn);font-weight:600}
.tbtn{min-height:30px;min-width:36px;padding:0 9px;border-radius:7px;border:1px solid var(--line2);background:var(--panel);color:var(--soft);
 font:600 12px var(--sans);cursor:pointer}
.stale{display:none;margin:14px auto 0;max-width:840px;padding:10px 14px;border-radius:10px;border:1px solid color-mix(in srgb,var(--warn) 45%,var(--line));
 background:color-mix(in srgb,var(--warn) 9%,var(--panel));font-size:14px;gap:8px}.stale.on{display:flex}.stale .ic{color:var(--warn);margin-top:3px}
/* project head */
main{padding-bottom:40px}
.phead{padding:30px 0 6px}
.pname{font:680 26px/1.15 var(--sans);letter-spacing:-.02em;margin:0}
.where{margin:6px 0 0;color:var(--muted);font-size:13.5px}.where code{color:var(--soft)}
.clear{display:flex;gap:10px;align-items:center;margin:22px 0 0;padding:16px 18px;border-radius:12px;background:var(--panel);
 border:1px solid var(--line);color:var(--soft)}.clear .ic{color:var(--done);width:20px;height:20px}
.try{margin:8px 2px 0;color:var(--muted);font-size:13.5px}
.none{color:var(--muted);font-size:14px;margin:8px 0}
section{margin-top:34px}
h2{display:flex;align-items:center;gap:8px;font:650 12.5px var(--sans);text-transform:uppercase;letter-spacing:.06em;color:var(--muted);
 margin:0 0 12px}
h2 .n{background:var(--sunk);color:var(--soft);border:1px solid var(--line2)}
.s-needs h2 .n{background:var(--bad);color:#fff;border-color:transparent}
#inbox section:first-child{margin-top:26px}
h3{font:650 17px/1.3 var(--sans);margin:0;letter-spacing:-.01em;word-break:break-word}
h4{font:650 12px var(--sans);color:var(--muted);text-transform:uppercase;letter-spacing:.05em;margin:18px 0 6px}
/* cards */
.now,.review{min-width:0;background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:16px 18px;margin-bottom:12px;
 box-shadow:0 1px 2px rgba(0,0,0,.03)}
.now{border-left:3px solid var(--c)}
.now .r1{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:4px}
.now .st{color:var(--c);font:600 13.5px var(--sans);display:inline-flex;gap:6px;align-items:baseline;flex-wrap:wrap}
.now .st .why{color:var(--soft);font-weight:400}
.now.t-run .st .ic{animation:pulse 2s ease-in-out infinite}
.meta{color:var(--muted);font-size:13px}
.doing{margin:6px 0 0;color:var(--soft);font-size:14px}.doing .tr,.doing .en{color:var(--muted)}
.doing>span:last-child{margin-left:4px}
.prog{display:flex;align-items:center;gap:12px;margin-top:12px;font-size:13px;color:var(--muted)}
.bar{flex:0 0 160px;display:flex;height:6px;border-radius:999px;overflow:hidden;background:var(--sunk);border:1px solid var(--line)}
.bar i{display:block;height:100%;background:var(--done)}
.bar i.cl{background:repeating-linear-gradient(135deg,var(--warn) 0 3px,transparent 3px 6px)}
.review header .why{margin:4px 0 0;color:var(--bad);font-size:14px;font-weight:550}
.review header .meta{margin:6px 0 0;display:flex;flex-wrap:wrap;gap:0 4px;align-items:center}
.review header .meta code{color:var(--soft)}.review header .meta .ic{width:14px;height:14px;margin-right:4px;color:var(--muted)}
.add{color:var(--done);font:12.5px var(--mono)}.del{color:var(--bad);font:12.5px var(--mono)}
/* units */
.units{list-style:none;margin:0;padding:0;border-top:1px solid var(--line)}
.u{display:grid;grid-template-columns:20px 34px minmax(0,1fr) auto;gap:8px;align-items:center;padding:8px 0;border-bottom:1px solid var(--line);
 font-size:14px}
.u .mk .ic{width:15px;height:15px}.u.ok .mk{color:var(--done)}.u.no .mk{color:var(--warn)}
.u .uid{font:600 12.5px var(--mono);color:var(--muted)}
.u .ut{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--soft)}
.u .ut code{background:var(--sunk);padding:1px 4px;border-radius:4px}
.u .ur{display:flex;gap:8px;align-items:center;white-space:nowrap}
.u .sha{color:var(--muted)}
.u .miss{color:var(--warn);font-size:13px;white-space:normal}
/* steps */
.steps{list-style:none;counter-reset:s;margin:18px 0 0;padding:0;display:grid;grid-template-columns:minmax(0,1fr);gap:14px}
.steps>li{counter-increment:s;position:relative;padding-left:30px;min-width:0}
.steps>li::before{content:counter(s);position:absolute;left:0;top:1px;width:20px;height:20px;border-radius:50%;background:var(--ink);color:var(--bg);
 display:grid;place-items:center;font:700 11.5px var(--sans)}
.sl{margin:0 0 6px;font-weight:600;font-size:14.5px}.sl .muted{font-weight:400;color:var(--muted);font-size:13px;margin-left:6px}
.qs{list-style:none;margin:0 0 8px;padding:0;display:grid;gap:6px}
.qs li{display:flex;gap:8px;align-items:flex-start;padding:8px 10px;border-radius:8px;background:var(--sunk);font-size:14px;color:var(--soft)}
.qs .ic{color:var(--bad);margin-top:3px}
.qs code{background:var(--panel);padding:1px 4px;border-radius:4px}
.cmd{display:flex;gap:6px;align-items:stretch;margin-top:6px}
.cmd .cl{align-self:center;font:600 12px var(--sans);color:var(--muted);margin-right:2px}
.cmd code{flex:1;min-width:0;padding:7px 10px;border-radius:8px;background:var(--sunk);border:1px solid var(--line);
 overflow-x:auto;white-space:nowrap;font-size:12.5px;user-select:all;scrollbar-width:thin;color:var(--soft)}
.copy{display:inline-flex;align-items:center;gap:5px;min-height:32px;padding:0 10px;border-radius:8px;cursor:pointer;
 border:1px solid var(--line2);background:var(--panel);color:var(--soft);font:600 12px var(--sans)}
.copy:hover{color:var(--ink);border-color:var(--muted)}
.copy.mini{min-height:26px;padding:0 8px;font:500 12px var(--mono)}.copy.mini .ic{width:13px;height:13px}
.copy.ok{border-color:var(--done);color:var(--done)}
.drop{margin-top:6px}.drop summary{cursor:pointer;color:var(--muted);font-size:13px}
.links{margin:14px 0 0;font-size:13px;color:var(--muted)}
/* done */
.dlist{background:var(--panel);border:1px solid var(--line);border-radius:14px;overflow:hidden}
.done{border-bottom:1px solid var(--line)}.done:last-child{border-bottom:0}
.done summary,.act summary{list-style:none;cursor:pointer}
.done summary::-webkit-details-marker,.act summary::-webkit-details-marker{display:none}
.done summary{display:flex;align-items:center;gap:10px;padding:11px 16px;font-size:14.5px}
.done summary:hover{background:var(--sunk)}
.done .mk{color:var(--done)}.done .meta{margin-left:auto;text-align:right}
.chev{color:var(--muted);transition:transform .15s}details[open]>summary .chev{transform:rotate(90deg)}
.done .units{margin:0 16px 12px}
/* activity */
.act{margin-top:34px}.act summary{display:flex;align-items:center;gap:6px}.act summary h2{margin:0}
.day{margin:14px 0 4px}
.tl{list-style:none;margin:0;padding:0;border-left:1px solid var(--line2)}
.tl li{display:flex;gap:10px;align-items:flex-start;padding:4px 0 4px 12px;font-size:13.5px}
.tl .ic{color:var(--c);width:14px;height:14px;margin-top:4px}
.tl .hm{font:12px var(--mono);color:var(--muted);min-width:40px;margin-top:2px}
.tl .ev{min-width:0;color:var(--soft)}.tl .ev b{font-weight:600;color:var(--ink)}.tl .cy{font:11px var(--mono);color:var(--muted)}
.tl .det{color:var(--muted);word-break:break-word}
/* needs you · suggested next */
.need,.sug{min-width:0;background:var(--panel);border:1px solid var(--line);border-left:3px solid var(--c,var(--line2));
 border-radius:12px;padding:12px 16px;margin-bottom:10px}
.sug{--c:var(--run)}.sug.old{--c:var(--warn)}
.need .r1,.sug .r1{display:flex;align-items:baseline;gap:4px 10px;flex-wrap:wrap;font-size:13px}
.kd{color:var(--c);font-weight:600;display:inline-flex;gap:5px;align-items:baseline}.kd .ic{width:14px;height:14px;align-self:center}
.who{color:var(--soft);min-width:0;word-break:break-word}.who b{font-weight:600}
.ptag{margin-left:6px;padding:1px 7px;border-radius:999px;background:var(--sunk);border:1px solid var(--line);color:var(--muted);font-size:12px}
.need .r1 .meta,.sug .r1 .meta{margin-left:auto}
.need .qage{margin:4px 0 0;color:var(--warn)}
.q{margin:6px 0 8px;font-size:15px;color:var(--ink);word-break:break-word;white-space:pre-line}
.q code{background:var(--sunk);padding:1px 4px;border-radius:4px}
.how{margin:4px 0 0;font-size:13.5px;color:var(--soft)}
.opts{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:8px}
.opt{display:inline-flex;align-items:center;gap:7px;min-height:36px;max-width:100%;padding:4px 12px 4px 6px;border-radius:9px;
 border:1px solid var(--line2);background:var(--panel);color:var(--ink);font:500 14px var(--sans);cursor:pointer;text-align:left}
.opt:hover{border-color:var(--muted);background:var(--sunk)}
.opt .on{display:inline-grid;place-items:center;min-width:22px;height:22px;border-radius:6px;background:var(--sunk);color:var(--muted);
 font:650 12px var(--mono)}
.opt .ot{min-width:0;word-break:break-word}
.opt.rec{border-color:color-mix(in srgb,var(--done) 60%,var(--line2))}.opt.rec .on{background:var(--done);color:#fff}
.opt .rk{font-size:11.5px;font-weight:600;color:var(--done);text-transform:uppercase;letter-spacing:.04em}
.opt.ok,.acts button.ok{border-color:var(--done);color:var(--done)}
.free{display:flex;gap:6px;align-items:stretch}
.free textarea{flex:1;min-width:0;min-height:36px;resize:vertical;padding:7px 10px;border-radius:9px;border:1px solid var(--line2);
 background:var(--sunk);color:var(--ink);font:14px/1.4 var(--sans)}
.send,.acts .approve{min-height:36px;padding:0 14px;border-radius:9px;border:1px solid var(--ink);background:var(--ink);color:var(--bg);
 font:600 13px var(--sans);cursor:pointer;display:inline-flex;gap:6px;align-items:center}
.acts{display:flex;gap:8px;margin-top:8px}
.acts .skip{min-height:36px;padding:0 14px;border-radius:9px;border:1px solid var(--line2);background:var(--panel);color:var(--soft);
 font:600 13px var(--sans);cursor:pointer}
.said{margin:6px 0 0;font-size:13px;color:var(--done)}.said.wait{color:var(--muted)}.said.err{color:var(--bad)}
.opt:disabled,.send:disabled,.acts button:disabled{opacity:.55;cursor:default}
.ro{display:none}
html[data-mode=read] .ro{display:block;margin:8px 0 0;font-size:13px;color:var(--muted)}
html[data-mode=read] form.ans .opts,html[data-mode=read] form.ans .free,html[data-mode=read] .acts{display:none}
article.gone{opacity:.6;transition:opacity .3s}
.need .cmd .cl{font-weight:500}
/* running rows · done rows */
.rlist{background:var(--panel);border:1px solid var(--line);border-radius:14px;overflow:hidden}
.run{border-bottom:1px solid var(--line)}.run:last-child{border-bottom:0}
.run summary,.dsec summary{list-style:none;cursor:pointer}
.run summary::-webkit-details-marker,.dsec summary::-webkit-details-marker{display:none}
.run summary{display:flex;align-items:center;gap:10px;padding:10px 16px;font-size:14.5px}
.run summary:hover{background:var(--sunk)}
.run .st{color:var(--c);display:inline-flex}.run.t-run .st .ic{animation:pulse 2s ease-in-out infinite}
.run .nm{min-width:0;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1}
.pr{display:inline-flex;align-items:center;gap:8px}.pr .bar{flex:0 0 120px}.pn{font:12.5px var(--mono);color:var(--muted);min-width:34px}
.run .body,.done .body{padding:0 16px 14px 42px;font-size:14px}
.stw{margin:0;color:var(--c);font-weight:600;font-size:13.5px}.stw .why{color:var(--soft);font-weight:400}
.run .pt,.run .meta{margin:4px 0 0}
.log{margin:4px 0 0;padding:8px 10px;border-radius:8px;background:var(--sunk);border:1px solid var(--line);font:12px/1.45 var(--mono);
 white-space:pre-wrap;word-break:break-word;max-height:220px;overflow:auto;color:var(--soft)}
.dsec summary{display:flex;align-items:center;gap:6px}.dsec summary h2{margin:0}.dsec[open] summary{margin-bottom:12px}
.chip{padding:1px 8px;border-radius:999px;border:1px solid color-mix(in srgb,var(--warn) 50%,var(--line));color:var(--warn);
 font:600 12px var(--sans);white-space:nowrap}
.done .review{border:0;box-shadow:none;padding:0;margin:0;background:none;border-radius:0}
.done .review header h3,.done .review>.prog{display:none}  /* the row and its hand-off line already say them */
.hs{margin:0 0 8px;color:var(--soft);font-size:13.5px}
/* footer */
footer{border-top:1px solid var(--line);margin-top:20px}
.frow{display:flex;gap:18px;flex-wrap:wrap;align-items:center;padding:16px 0 30px;font-size:13px;color:var(--muted)}
.closable{font-size:13px;color:var(--muted);padding:0 0 30px}.closable summary{cursor:pointer;color:var(--soft)}
.closable .n{margin-left:6px}.closable ul{margin:8px 0;padding-left:18px}.closable li b{color:var(--ink);font-weight:600}
.closable .why,.closable .hint{color:var(--muted)}.closable .hint{margin:4px 0 0}
.ml0{font-weight:600}
.meter{display:inline-flex;align-items:center;gap:8px}.meter .track{width:90px;height:6px;border-radius:999px;background:var(--sunk);
 border:1px solid var(--line);overflow:hidden}.meter .track i{display:block;height:100%;background:var(--c)}
.sup{color:var(--c);display:inline-flex;gap:6px;align-items:baseline}
.proj[hidden]{display:none}
:focus-visible{outline:2px solid var(--run);outline-offset:2px}
.legacy{margin-top:30px}.legacy .lane{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:12px}
.legacy pre{white-space:pre-wrap;font:12px var(--mono)}
@media (max-width:640px){
 .wrap{padding:0 16px}.pname{font-size:22px}
 .u{grid-template-columns:18px 30px minmax(0,1fr)}.u .ur{grid-column:3;white-space:normal;flex-wrap:wrap}
 .u .ut{white-space:normal}
 .bar{flex-basis:96px}.prog{flex-wrap:wrap}
 .done .meta{margin-left:0;text-align:left;width:100%;order:5;padding-left:26px}.done summary{flex-wrap:wrap}.done .chev{margin-left:auto}
 .run summary{flex-wrap:wrap;row-gap:4px}.run .nm{flex:1 1 60%}.run .pr{order:5;width:100%;padding-left:26px}.pr .bar{flex-basis:140px}
 .run .body,.done .body{padding-left:16px}
 .opt{width:100%}.free{flex-direction:column}.send{justify-content:center}
 .need .cmd .cl{display:none}
 .opt,.send,.acts button{min-height:44px}
 .copy,.tbtn,.tab{min-height:44px}.copy.mini{min-height:36px}
 .cmd .lbl{display:none}}
"""

APP_JS = r"""
(function(){
var D=document,R=D.documentElement,gen=+R.dataset.gen||0;
function get(k){try{return localStorage.getItem(k)}catch(e){return null}}
function put(k,v){try{localStorage.setItem(k,v)}catch(e){}}
function lang(){return R.dataset.lang==="tr"?"tr":"en"}
function ph(){var l=lang();[].forEach.call(D.querySelectorAll("textarea[data-ph-en]"),function(t){var v=t.dataset["ph"+(l==="tr"?"Tr":"En")];t.placeholder=v;t.setAttribute("aria-label",v)})}
function setLang(l){R.dataset.lang=l;R.lang=l;put("ap.lang",l);D.getElementById("lang").textContent=l==="tr"?"EN":"TR";ph();tick()}
function setTheme(t){if(t==="auto")delete R.dataset.theme;else R.dataset.theme=t;put("ap.theme",t);
 var b=D.getElementById("theme");b.dataset.v=t;b.textContent={auto:"◐",light:"☀",dark:"☾"}[t]}
function dur(s){s=Math.max(0,Math.round(s));var en=lang()==="en";
 if(s<60)return s+(en?" s":" sn");if(s<3600)return Math.floor(s/60)+(en?" min":" dk");
 if(s<86400)return Math.floor(s/3600)+(en?"h ":" sa ")+Math.floor(s%3600/60)+(en?"m":" dk");
 return Math.floor(s/86400)+(en?"d ":" g ")+Math.floor(s%86400/3600)+(en?"h":" sa")}
function fmt(t,f,now){var d=dur(Math.abs(now-t)),en=lang()==="en";
 if(f==="dur")return d;if(f==="in")return now>t?(en?"overdue ":"süresi geçti ")+d:(en?"in "+d:d+" içinde");return en?d+" ago":d+" önce"}
function tick(){var now=Date.now()/1000;
 [].forEach.call(D.querySelectorAll("time[data-ts]"),function(el){var v=fmt(+el.dataset.ts,el.dataset.f,now);if(el.textContent!==v)el.textContent=v});
 var age=now-gen,fr=D.getElementById("fresh");fr.textContent=(lang()==="en"?"updated "+dur(age)+" ago":"güncellendi "+dur(age)+" önce");
 fr.classList.toggle("old",age>180);var st=D.getElementById("stale");st.classList.toggle("on",age>180);
 if(age>180)st.querySelector(".age").textContent=dur(age)}
function badge(n){D.title=(n?"("+n+") ":"")+"Nightlane";
 var c=n?"%23c62828":"%231c1d1f",t=n?'<text x="16" y="22" font-size="17" font-family="Menlo,monospace" font-weight="700" text-anchor="middle" fill="%23fff">'+(n>9?"9+":n)+"</text>":"";
 D.getElementById("fav").href="data:image/svg+xml,"+'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect x="2" y="2" width="28" height="28" rx="8" fill="'+c+'"/>'+t+"</svg>"}
function secs(){return[].slice.call(D.querySelectorAll(".proj"))}
function pick(p){var all=secs();if(!all.length)return;if(!all.some(function(s){return s.dataset.p===p}))p=all[0].dataset.p;
 all.forEach(function(s){s.hidden=s.dataset.p!==p});
 [].forEach.call(D.querySelectorAll(".tab"),function(b){b.setAttribute("aria-selected",b.dataset.p===p?"true":"false")});
 R.dataset.p=p;put("nl.project",p);if(location.hash!=="#p="+encodeURIComponent(p))history.replaceState(null,"","#p="+encodeURIComponent(p))}
function openKeys(el){return[].slice.call(el.querySelectorAll("details[open][data-key]")).map(function(d){return d.dataset.key})}
function apply(V){gen=V.ts||gen;var main=D.getElementById("projects"),have={};
 secs().forEach(function(s){have[s.dataset.p]=s});
 V.projects.forEach(function(it,i){var p=it[0],h=it[1],html=it[2],s=have[p];delete have[p];
  if(!s){s=D.createElement("div");s.className="proj";s.dataset.p=p;s.hidden=true}
  if(s.dataset.h!==h){var open=openKeys(s);s.innerHTML=html;s.dataset.h=h;
   open.forEach(function(k){var d=s.querySelector('details[data-key="'+k.replace(/"/g,'\\"')+'"]');if(d)d.open=true})}
  if(main.children[i]!==s)main.insertBefore(s,main.children[i]||null)});
 Object.keys(have).forEach(function(k){have[k].remove()});
 D.getElementById("empty").innerHTML=V.projects.length?"":V.empty;
 var tb=D.getElementById("tabs");if(tb.dataset.h!==String(V.tabs.length)+V.tabs){tb.innerHTML=V.tabs;tb.dataset.h=String(V.tabs.length)+V.tabs}
 var ib=D.getElementById("inbox");if(V.inbox&&ib.dataset.h!==V.inbox[0]){var keep={},fq=null,f=D.activeElement;
  [].forEach.call(ib.querySelectorAll("form.ans textarea"),function(t){var q=t.form.dataset.q;if(t.value)keep[q]=t.value;if(t===f)fq=q});
  ib.innerHTML=V.inbox[1];ib.dataset.h=V.inbox[0];
  [].forEach.call(ib.querySelectorAll("form.ans"),function(fm){var t=fm.querySelector("textarea"),q=fm.dataset.q;if(!t)return;
   if(keep[q])t.value=keep[q];if(fq===q)t.focus()});ph()}
 D.getElementById("foot").innerHTML=V.footer;pick(R.dataset.p);badge(V.needs);tick()}
function sh(x){return/^[\w:.@%+=,\/-]+$/.test(x)?x:"'"+x.replace(/'/g,"'\\''")+"'"}
function copyText(txt,ok){var fb=function(){var ta=D.createElement("textarea");ta.value=txt;D.body.appendChild(ta);ta.select();try{D.execCommand("copy");ok()}catch(x){}ta.remove()};
 if(navigator.clipboard&&navigator.clipboard.writeText)navigator.clipboard.writeText(txt).then(ok,fb);else fb()}
var MODE=R.dataset.mode||"",TM=D.querySelector('meta[name="nl-write"]'),TOK=TM?TM.content:"",NLT=__NLT__;
function T(k){return(NLT[lang()]||NLT.en)[k]}
function said(card,b,cmd){copyText(cmd,function(){if(b)b.classList.add("ok");var s=card&&card.querySelector(".said");if(s)s.hidden=false})}
function show(s,txt,c){if(!s)return;s.textContent=txt;s.className="said"+(c?" "+c:"");s.hidden=false}
function post(card,b,path,body){var s=card&&card.querySelector(".said"),bs=card?[].slice.call(card.querySelectorAll("button")):[];
 bs.forEach(function(x){x.disabled=true});show(s,T("sending"),"wait");
 var fail=function(m){bs.forEach(function(x){x.disabled=false});show(s,T("failed")+(m?" "+m.charAt(0).toUpperCase()+m.slice(1):""),"err")};
 fetch(path,{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json","X-Nightlane-Token":TOK},body:JSON.stringify(body)})
 .then(function(r){return r.json().catch(function(){return{ok:false,error:"HTTP "+r.status}})})
 .then(function(j){if(!j.ok)return fail(j.error);if(b)b.classList.add("ok");show(s,j.message||T("sent"),"");
  var t=card.querySelector("textarea");if(t)t.value="";card.classList.add("gone");setTimeout(load,400)},function(){fail("")})}
function answer(fm,b,v){if(MODE==="write"&&TOK)post(fm,b,"answer",{id:fm.dataset.q,text:v});else said(fm,b,"nightlane answer "+sh(fm.dataset.q)+" "+sh(v))}
function decide(a){var c=a.closest(".sug"),sid=a.closest(".acts").dataset.s;
 if(MODE==="write"&&TOK)post(c,a,"suggest/"+(a.classList.contains("approve")?"approve":"skip"),{id:sid});else said(c,a,a.dataset.cmd)}
var hopping=0;
function hop(u){if(hopping||!u||MODE||location.protocol!=="file:")return;var t;try{t=new URL("status.js",u)}catch(x){return}
 hopping=1;var s=D.createElement("script");s.src=t.href+"?t="+Date.now();
 s.onload=function(){location.replace(u.split("#")[0]+location.hash)};s.onerror=function(){s.remove();hopping=0};D.head.appendChild(s)}
function load(){var s=D.createElement("script");s.src="status.js?t="+Date.now();
 s.onload=function(){s.remove();if(window.__APV){apply(window.__APV);hop(window.__APV.live)}};s.onerror=function(){s.remove()};D.head.appendChild(s)}
D.addEventListener("click",function(e){var t=e.target.closest(".tab");if(t){pick(t.dataset.p);window.scrollTo(0,0);return}
 var o=e.target.closest(".opt");if(o){answer(o.closest("form.ans"),o,o.dataset.n);return}
 var a=e.target.closest(".acts button");if(a){decide(a);return}
 var b=e.target.closest(".copy");if(b){e.preventDefault();copyText(b.dataset.copy,function(){b.classList.add("ok");setTimeout(function(){b.classList.remove("ok")},1500)});return}
 if(e.target.id==="lang")setLang(lang()==="tr"?"en":"tr");
 if(e.target.id==="theme"){var o=["auto","light","dark"],v=e.target.dataset.v||"auto";setTheme(o[(o.indexOf(v)+1)%3])}});
D.addEventListener("submit",function(e){var fm=e.target.closest("form.ans");if(!fm)return;e.preventDefault();
 var v=fm.querySelector("textarea").value.trim();if(v)answer(fm,fm.querySelector(".send"),v)});
D.addEventListener("keydown",function(e){if(e.key==="Enter"&&(e.metaKey||e.ctrlKey)&&e.target.matches("form.ans textarea")){e.preventDefault();
 e.target.form.requestSubmit?e.target.form.requestSubmit():e.target.form.dispatchEvent(new Event("submit",{bubbles:true,cancelable:true}))}});
window.addEventListener("hashchange",function(){var m=/^#p=(.+)$/.exec(location.hash);if(m)pick(decodeURIComponent(m[1]))});
setLang(["en","tr"].indexOf(get("ap.lang"))>=0?get("ap.lang"):(R.dataset.def==="tr"?"tr":"en"));
setTheme(["light","dark"].indexOf(get("ap.theme"))>=0?get("ap.theme"):"auto");
var m=/^#p=(.+)$/.exec(location.hash);pick(m?decodeURIComponent(m[1]):(get("nl.project")||""));
badge(+R.dataset.needs||0);tick();setInterval(tick,1000);setInterval(load,15000);hop(R.dataset.live);
})();
"""


def _js_strings():
    """The few strings the page's JS writes itself (the POST states), both languages, safe inside <script>."""
    keys = ('sending', 'sent', 'failed')
    d = {lg: {k: i18n.t(f'dash.inbox.{k}', lg) for k in keys} for lg in ('en', 'tr')}
    return json.dumps(d, ensure_ascii=True).replace('</', '<\\/')


def sprite():
    return ('<svg width="0" height="0" style="position:absolute" aria-hidden="true">'
            + ''.join(f'<symbol id="i-{k}" viewBox="0 0 24 24">{v}</symbol>' for k, v in ICONS.items()) + '</svg>')


def page(model, legacy_html='', mode='', write_token=''):
    """The whole offline page for one model. legacy_html: run-chain.sh sections (only with NIGHTLANE_CHAINS_ROOT).
    mode: '' (the static file: buttons copy the `nightlane …` command), 'write' (served on loopback: buttons POST,
    with write_token in a <meta>), 'read' (served to the LAN: no buttons, "answer on the Mac")."""
    mode = mode if mode in ('write', 'read') else ''
    meta = (f'<meta name="nl-write" content="{ESC(write_token)}">\n' if mode == 'write' and write_token else '')
    v = views(model)
    n = v['needs']
    gen = float(model.get('generated_ts') or time.time())
    lg = model.get('lang') if model.get('lang') in ('en', 'tr') else 'en'
    projs = ''.join(f'<div class="proj" data-p="{ESC(p)}" data-h="{h}"{" hidden" if i else ""}>{body}</div>'
                    for i, (p, h, body) in enumerate(v['projects']))
    legacy = f'<section class="legacy">{legacy_html}</section>' if legacy_html else ''
    first = ESC(v['projects'][0][0]) if v['projects'] else ''
    return f'''<!doctype html>
<html lang="{lg}" data-lang="{lg}" data-def="{lg}" data-mode="{mode}" data-live="{ESC(str(model.get('live_url') or '') if not mode else '')}" data-gen="{gen:.0f}" data-needs="{n}" data-p="{first}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
{meta}<title>{f"({n}) " if n else ""}Nightlane</title>
<link id="fav" rel="icon" href="data:,">
<style>{CSS}</style></head><body>{sprite()}
<header class="top"><div class="wrap"><span class="brand"><i></i>Nightlane</span>
<nav class="tabs" id="tabs" role="tablist" aria-label="Projects">{v["tabs"]}</nav>
<span class="tools"><span class="fresh" id="fresh" aria-live="off"></span>
<button type="button" class="tbtn" id="lang" aria-label="Language / Dil">EN</button>
<button type="button" class="tbtn" id="theme" aria-label="Theme / Tema">◐</button></span></div></header>
<div class="wrap"><div class="stale" id="stale" role="status">{icon("triangle")}<span>{LK("dash.this_page_has_not_been")} <b class="age"></b>{LK("dash.the_supervisor_or_the_page")}</span></div></div>
<main class="wrap"><div id="inbox" data-h="{v["inbox"][0]}">{v["inbox"][1]}</div><div id="projects">{projs}</div><div id="empty">{"" if v["projects"] else v["empty"]}</div>{legacy}</main>
<footer><div class="wrap" id="foot">{v["footer"]}</div></footer>
<script>{APP_JS.replace("__NLT__", _js_strings())}</script>
</body></html>'''
