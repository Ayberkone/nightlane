#!/usr/bin/env python3
"""Dashboard page (v2 U11): renders the U10 model into one offline HTML page + in-place view fragments.

Python renders every fragment (one source, unit-testable escaping/ordering). The page ships them once inline;
afterwards it re-loads `status.js?t=<now>` every 15 s, which carries both the model (`window.__AP`) and the
fragments (`window.__APV`), and patches the DOM by stable key (attention key / lane surface). Never a full
reload: the open card, scroll position and focus survive.

Page order (owner 27 Nov, research §3/§7): sticky summary strip (tappable filters) → "needs you" inbox (or a calm
empty state) → lanes deck (hover = peek, click/Enter = open, Esc/outside = close, ←/→ = move) → day-grouped
timeline → footer (supervisor health, 5h/7d meters, today counts).

TR/EN (default TR) and light/dark/auto are client toggles kept in localStorage (try/catch). System fonts only,
no external URL. Python 3 stdlib.
"""
import hashlib
import html
import json
import time
from datetime import datetime, timedelta

from nightlane import i18n

ESC = html.escape

# v3 U38: the words live in i18n.STRINGS ('dash.*'); these tables keep their v2 shape, (icon, TR, EN, tone, …)
def _pair(key):
    return i18n.t(key, 'tr'), i18n.t(key, 'en')


# state word → (icon, TR, EN, tone, filter groups)
STATE = {k: (ic, *_pair('dash.state.' + k), tone, g) for k, ic, tone, g in (
    ('needs-you', 'hand', 'bad', 'need'), ('blocked', 'lock', 'bad', 'need'), ('quarantined', 'octagon', 'bad', 'need'),
    ('stalled', 'triangle', 'warn', 'need stalled'), ('limit', 'hourglass', 'lim', 'limit'),
    ('running', 'bolt', 'run', 'run'), ('paused', 'pause', 'idle', 'run'), ('finished', 'check', 'done', 'done'))}
KIND = {k: (ic, *_pair('dash.kind.' + k), tone) for k, ic, tone in (
    ('needs_input', 'hand', 'bad'), ('blocked', 'lock', 'bad'), ('owner_question', 'question', 'bad'),
    ('quarantined', 'octagon', 'bad'), ('stalled', 'triangle', 'warn'), ('limit', 'hourglass', 'lim'),
    ('unverified', 'eye', 'idle'))}
EVENT = {k: (ic, *_pair('dash.event.' + k), tone) for k, ic, tone in (
    ('start', 'bolt', 'run'), ('cycle_end', 'dot', 'run'), ('resume', 'play', 'run'), ('stall', 'triangle', 'warn'),
    ('recover', 'check', 'done'), ('pause', 'pause', 'idle'), ('paused', 'pause', 'idle'), ('unpaused', 'play', 'run'),
    ('attention', 'hand', 'bad'), ('limit', 'hourglass', 'lim'), ('blocked', 'lock', 'bad'),
    ('quarantine', 'octagon', 'bad'), ('finish', 'flag', 'done'), ('head_sha', 'dot', 'idle'))}
NEEDS_YOU_MAX_SEVERITY = 2   # needs_input/blocked/owner_question/quarantined/stalled; limit + unverified wait or inform
TIMELINE_SHOWN = 60

# 24×24 stroke icons, referenced as <use href="#i-…">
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
    'question': '<circle cx="12" cy="12" r="9"/><path d="M9.5 9a2.5 2.5 0 1 1 3.5 2.3c-.6.3-1 .9-1 1.6v.6m0 3v.01"/>',
    'eye': '<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
    'play': '<path d="M7 4v16l13-8z"/>',
    'flag': '<path d="M5 21V4m0 0h11l-2 4 2 4H5"/>',
    'dot': '<circle cx="12" cy="12" r="3"/>',
    'pulse': '<path d="M3 12h4l3-8 4 16 3-8h4"/>',
    'copy': '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3"/>',
}


def L(tr, en):
    """Bilingual text; CSS shows one by <html data-lang>."""
    return f'<span class="tr">{ESC(str(tr))}</span><span class="en">{ESC(str(en))}</span>'


def LK(key, **kw):
    """v3 U38: L() for an i18n.STRINGS key, both languages filled from the same fields."""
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
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v) / (1000 if v > 1e11 else 1)
    try:
        return datetime.fromisoformat(str(v)).timestamp()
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


def needs_you(model):
    return sum(1 for a in model.get('attention') or [] if a.get('severity', 9) <= NEEDS_YOU_MAX_SEVERITY)


def _h(s):
    return hashlib.sha1(s.encode()).hexdigest()[:12]


# ── fragments ─────────────────────────────────────────────────────────────────────────────────────────────────────
def summary_html(model):
    lanes = model.get('lanes') or []
    count = lambda *st: sum(1 for l in lanes if l.get('state') in st)  # noqa: E731
    today = model.get('today') or {}
    n = needs_you(model)
    chips = [('need', 'hand', n, 'bad' if n else 'calm'), ('run', 'bolt', count('running', 'paused'), 'run'),
             ('stalled', 'triangle', count('stalled'), 'warn'), ('limit', 'hourglass', count('limit'), 'lim'),
             ('done', 'check', count('finished'), 'done')]
    out = []
    for f, ic, num, tone in chips:
        if num == 0 and f in ('stalled', 'limit'):
            continue
        out.append(f'<button type="button" class="chip t-{tone}" data-filter="{f}" aria-pressed="false">'
                   f'{icon(ic)}<b>{num}</b> {LK("dash.chip." + f)}</button>')
    out.append(f'<a class="chip t-idle" href="#timeline">{icon("pulse")}<b>{int(today.get("units") or 0)}</b> '
               f'{LK("dash.units_today")} · <b>{int(today.get("commits") or 0)}</b> {LK("dash.commits")}</a>')
    return ''.join(out)


def inbox_items(model):
    """[(key, hash, html)] in model order (most urgent first, then oldest)."""
    at = model.get('generated_ts') or time.time()
    out = []
    for a in model.get('attention') or []:
        ic, tr, en, tone = KIND.get(a.get('kind'), ('dot', a.get('kind'), a.get('kind'), 'idle'))
        quiet = a.get('severity', 9) > NEEDS_YOU_MAX_SEVERITY
        since = rel(a.get('since'), at) if a.get('since') else ''
        cmd = a.get('command') or ''
        h = (f'<li class="item t-{tone}{" quiet" if quiet else ""}" data-key="{ESC(a.get("key", ""))}" '
             f'data-lane="{ESC(a.get("lane") or "")}">'
             f'<div class="kind">{icon(ic)}<span>{L(tr, en)}</span></div>'
             f'<div class="what"><p class="who"><b>{ESC(a.get("goal") or "?")}</b>{" · " + since if since else ""}</p>'
             f'<p class="msg">{ESC(a.get("message") or "")}</p>'
             f'<div class="cmd"><code>{ESC(cmd)}</code><button type="button" class="copy" data-copy="{ESC(cmd)}">'
             f'{icon("copy")}<span class="lbl">{LK("dash.copy")}</span></button></div></div></li>')
        out.append((a.get('key') or _h(h), _h(h), h))
    return out


def inbox_empty(model):
    lanes = model.get('lanes') or []
    live = sum(1 for l in lanes if l.get('live'))
    if live:
        sub = LK('dash.live_one' if live == 1 else 'dash.live_many', n=live)
    else:
        sub = LK("dash.no_lane_is_running_right")
    return f'<li class="empty">{icon("check")}<div><p class="big">{LK("dash.nothing_needs_you")}</p><p>{sub}</p></div></li>'


def _reason(l, at):
    st = l.get('state')
    if st == 'stalled':
        return f'{LK("dash.no_activity_for")} {rel(l.get("last_activity"), at, "dur")}'
    if st in ('needs-you', 'limit', 'blocked', 'quarantined', 'finished') and l.get('reason'):
        return ESC(l['reason'])
    if l.get('last_activity'):
        return f'{LK("dash.last_activity")} {rel(l.get("last_activity"), at)}'
    return ''


def lane_card(l, at, i=0):
    state = l.get('state') if l.get('state') in STATE else 'finished'
    ic, tr, en, tone, groups = STATE[state]
    u = l.get('units') or {}
    total, done = int(u.get('total') or 0), int(u.get('done') or 0)
    pct = round(100 * done / total) if total else 0
    cyc, mx = int(l.get('cycle') or 0), int(l.get('max_cycles') or 0)
    rows = []
    nxt = l.get('next_unit')
    if l.get('next'):
        rows.append(f'<p class="next"><span class="k">{LK("dash.next")}</span> {ESC(str(l["next"])[:400])}</p>')
    elif nxt:
        rows.append(f'<p class="next"><span class="k">{LK("dash.next")}</span> {ESC(nxt)}</p>')
    rep = int(l.get('next_repeats') or 0)
    if rep >= 3:
        rows.append(f'<p class="warnline">{icon("triangle")} '
                    f'{LK("dash.same_next", n=rep)}</p>')
    qs = [f'{q.get("id") or ""}: {q.get("question") or ""}'.strip(': ') for q in l.get('owner_questions') or []]
    qs += list(l.get('asks') or [])
    if qs:
        rows.append('<ul class="asks">' + ''.join(f'<li>{icon("question")} {ESC(q)}</li>' for q in qs) + '</ul>')
    facts = []
    c = l.get('commits')
    if c:
        last = rel(c.get('last_ts'), at) if c.get('last_ts') else ''
        facts.append((LK("dash.commits_2"), f'<b>{int(c.get("count") or 0)}</b>' + (f' · {LK("dash.last")} {last}' if last else '')))
    d = l.get('diffstat')
    if d:
        facts.append((LK("dash.diff"), f'<span class="add">+{int(d.get("insertions") or 0)}</span> '
                      f'<span class="del">−{int(d.get("deletions") or 0)}</span> · {int(d.get("files") or 0)} '
                      f'{LK("dash.files")}'))
    tok = token_total(l.get('tokens'))
    cap = l.get('max_tokens') if isinstance(l.get('max_tokens'), (int, float)) else None
    if tok or cap:  # v3 U32: spend against the lane's cap
        facts.append((LK("dash.tokens"), f'<b>{_num(tok)}</b>' + (f' / {_num(cap)}' if cap else '')))
    cost = l.get('cost_usd') if isinstance(l.get('cost_usd'), (int, float)) else 0
    ccap = l.get('max_cost_usd') if isinstance(l.get('max_cost_usd'), (int, float)) else None
    if cost or ccap:
        facts.append((LK("dash.cost"), f'<b>${cost:.2f}</b>' + (f' / ${ccap:.2f}' if ccap else '')))
    if l.get('live') and _epoch(l.get('deadline')):
        facts.append((LK("dash.deadline"), rel(_epoch(l['deadline']), at, 'in')))
    if l.get('chain_queue'):
        facts.append((LK("dash.queued_next"), ESC(', '.join(l['chain_queue']))))
    if l.get('unverified'):
        facts.append((LK("dash.unproven"), ESC(', '.join(l['unverified']))))
    if facts:
        rows.append('<dl class="facts">' + ''.join(f'<dt>{k}</dt><dd>{v}</dd>' for k, v in facts) + '</dl>')
    recent = (c or {}).get('recent') or []
    if recent:
        rows.append('<ul class="commits">' + ''.join(
            f'<li><code>{ESC(r.get("sha") or "")}</code> {ESC(r.get("subject") or "")}</li>' for r in recent) + '</ul>')
    if l.get('log_tail'):
        rows.append(f'<p class="k">{LK("dash.last_log_lines")}</p><pre>{ESC(chr(10).join(l["log_tail"]))}</pre>')
    links = [f'<code>{ESC(str(l.get("surface") or "")[:8])}</code>']
    if l.get('manager'):
        links.append(LK("dash.manager_tab"))
    for k in ('goal', 'progress'):
        if l.get(k):
            links.append(f'<a href="file://{ESC(l[k])}">{LK("dash.link." + k)}</a>')
    rows.append('<p class="links">' + ' · '.join(links) + '</p>')
    reason = _reason(l, at)
    return (f'<article class="card t-{tone}{" live" if state == "running" else ""}" tabindex="0" data-key="{ESC(l.get("surface") or "")}" '
            f'data-state="{state}" data-g="{groups}" style="--i:{i}">'
            f'<div class="head"><span class="pill">{icon(ic)}{L(tr, en)}</span>'
            f'<span class="cycn" title="cycle">{cyc:02d}/{mx:02d}</span></div>'
            f'<h3 class="t">{ESC(l.get("goal_name") or "?")}</h3>'
            f'<p class="reason">{reason}</p>'
            f'<div class="gauge"><span class="big">{pct}<small>%</small></span><span class="sub">'
            + (LK('dash.units_of', d=done, t=total) if total else LK("dash.no_unit_list"))
            + (f' · {int(u.get("blocked") or 0)} {LK("dash.blocked")}' if u.get('blocked') else '')
            + f'</span></div>'
            f'<div class="bar"><i style="width:{pct}%"></i></div>'
            f'<div class="bar cyc" title="cycles"><i style="width:{(100 * cyc / mx if mx else 0):.1f}%"></i></div>'
            f'<div class="body">{"".join(rows)}</div></article>')


def lane_items(model):
    """[(surface, hash, row, html)]; row 'top' = everything not finished, 'full' = finished (bottom row)."""
    at = model.get('generated_ts') or time.time()
    out = []
    for i, l in enumerate(model.get('lanes') or []):
        h = lane_card(l, at, i)
        out.append((l.get('surface') or _h(h), _h(h), 'full' if l.get('state') == 'finished' else 'top', h))
    return out


def lanes_empty(model):
    hid = int(model.get('hidden_lanes') or 0)
    extra = ' ' + LK('dash.older_lanes_hidden', n=hid) if hid else ''
    return (f'<p class="empty-deck">{LK("dash.no_lanes_in_the_last")}{extra}</p>')


def _day_label(ts, at):
    d, today = datetime.fromtimestamp(ts).date(), datetime.fromtimestamp(at).date()
    if d == today:
        return LK("dash.today")
    if d == today - timedelta(days=1):
        return LK("dash.yesterday")
    return ESC(d.strftime('%d.%m.%Y'))


def timeline_html(model):
    at = model.get('generated_ts') or time.time()
    ev = model.get('timeline') or []
    if not ev:
        return (f'<p class="empty-tl">{LK("dash.no_events_in_the_last")}</p>')
    out, day = [], None

    def row(e):
        ic, tr, en, tone = EVENT.get(e.get('kind'), ('dot', e.get('kind') or '?', e.get('kind') or '?', 'idle'))
        cyc = f' <span class="cy">c{int(e["cycle"])}</span>' if isinstance(e.get('cycle'), int) else ''
        det = f'<span class="det">{ESC(e.get("detail") or "")}</span>' if e.get('detail') else ''
        return (f'<li class="t-{tone}"><span class="hm">{ESC(datetime.fromtimestamp(e["ts"]).strftime("%H:%M"))}</span>'
                f'{icon(ic)}<span class="ev"><b>{ESC(e.get("goal") or "?")}</b> {L(tr, en)}{cyc} {det}</span></li>')

    for n, e in enumerate(ev):
        lab = _day_label(e['ts'], at)
        if lab != day:
            if day is not None:
                out.append('</ol>')
            out.append(f'<h3 class="day">{lab}</h3><ol class="tl">')
            day = lab
        if n == TIMELINE_SHOWN:
            out.append(f'</ol><details class="more"><summary>{LK("dash.older_events", n=len(ev) - n)}</summary><ol class="tl">')
        out.append(row(e))
    out.append('</ol>' + ('</details>' if len(ev) > TIMELINE_SHOWN else ''))
    return ''.join(out)


def supervisor_html(sup, at):
    sup = sup or {}
    h = sup.get('health')
    beat = rel(sup.get('ts'), at) if sup.get('ts') else ''
    ver = f' · <code>{ESC(str(sup["version"]))}</code>' if sup.get('version') else ''
    if h == 'ok':
        return f'<span class="sup t-done">{icon("pulse")}{LK("dash.supervisor_running")} · {LK("dash.last_beat")} {beat}{ver}</span>'
    if h == 'stale':
        return f'<span class="sup t-warn">{icon("triangle")}{LK("dash.supervisor_is_late")} · {LK("dash.last_beat")} {beat}{ver}</span>'
    if sup.get('ts') is None:
        return f'<span class="sup t-idle">{icon("pulse")}{LK("dash.no_supervisor_heartbeat_yet")}</span>'
    return f'<span class="sup t-bad">{icon("octagon")}{LK("dash.supervisor_is_down")} · {LK("dash.last_beat")} {beat}{ver}</span>'


def meter(label, w, at):
    w = w if isinstance(w, dict) else {}
    p = w.get('used_percentage')
    if p is None:
        return ''
    p = max(0.0, min(100.0, float(p)))
    tone = 'bad' if p >= 90 else 'warn' if p >= 70 else 'run'
    reset = _epoch(w.get('resets_at'))
    rs = f' · {LK("dash.resets")} {rel(reset, at, "in")}' if reset and reset > at else ''
    return (f'<div class="meter t-{tone}"><span class="ml">{label}</span><span class="track" role="meter" aria-valuenow="{p:.0f}" '
            f'aria-valuemin="0" aria-valuemax="100"><i style="width:{p:.0f}%"></i></span><span class="mv">{p:.0f}%{rs}</span></div>')


def footer_html(model):
    at = model.get('generated_ts') or time.time()
    lim = model.get('limits') or {}
    meters = meter('5h', lim.get('five_hour'), at) + meter('7d', lim.get('seven_day'), at)
    if not meters:
        meters = f'<p class="muted">{LK("dash.no_limit_data_statusline_tee")}</p>'
    t = model.get('today') or {}
    today = ' · '.join(f'<b>{_num(t.get(k) or 0)}</b> {LK("dash.today." + k)}'
                       for k in ('cycles', 'units', 'commits', 'finished', 'stalls', 'tokens'))
    return (f'<div class="frow">{supervisor_html(model.get("supervisor"), at)}</div>'
            f'<div class="meters">{meters}</div><p class="today">{LK("dash.today")}: {today}</p>')


def banner_html(model):
    """Supervisor part of the stale banner (the freshness part is client-side, it depends on 'now')."""
    sup = model.get('supervisor') or {}
    if sup.get('health') != 'down':
        return ''
    if sup.get('ts') is None:
        return ''   # v1 live dirs have no heartbeat yet: the footer says so calmly, no alarm
    return (f'{icon("octagon")}<span>{LK("dash.the_supervisor_is_down_stuck")} '
            f'<code>nightlane supervisor ensure</code></span>')


def views(model):
    """Everything the client needs to patch the page; also used for the first server render."""
    n = needs_you(model)
    return {'v': 1, 'ts': model.get('generated_ts'), 'needs': n, 'summary': summary_html(model),
            'inbox': [list(x) for x in inbox_items(model)], 'inbox_empty': inbox_empty(model),
            'lanes': [list(x) for x in lane_items(model)], 'lanes_empty': lanes_empty(model),
            'timeline': timeline_html(model), 'footer': footer_html(model), 'banner': banner_html(model)}


def to_js(v):
    return 'window.__APV=' + json.dumps(v, ensure_ascii=False).replace('</', '<\\/') + ';\n'


# ── page shell ────────────────────────────────────────────────────────────────────────────────────────────────────
CSS = r"""
:root{color-scheme:dark;
 --bg:#070b1a;--bg2:#0c1330;--ink:#dce7ff;--muted:#8a9bc4;--line:#1d2850;--panel:rgba(14,21,46,.82);
 --card-a:rgba(28,42,88,.95);--card-b:rgba(8,12,30,.97);--card-title:#fff;--shadow:rgba(0,0,0,.65);--glow:1;
 --run:#38e8ff;--done:#3dffa8;--bad:#ff4d6d;--warn:#ffb547;--lim:#b18cff;--idle:#8a9bc4;--calm:#3dffa8;
 --floor:rgba(56,232,255,.16);--mono:ui-monospace,"SF Mono",SFMono-Regular,Menlo,Consolas,monospace;
 --sans:-apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,sans-serif}
@media (prefers-color-scheme:light){:root:not([data-theme=dark]){color-scheme:light;
 --bg:#eef2fb;--bg2:#dfe7f8;--ink:#0d1533;--muted:#4b5a80;--line:#c6d0e8;--panel:rgba(255,255,255,.86);
 --card-a:#ffffff;--card-b:#eef3ff;--card-title:#0d1533;--shadow:rgba(30,45,90,.22);--glow:.35;
 --run:#0077a8;--done:#08794b;--bad:#c4102c;--warn:#9a5600;--lim:#6537c9;--idle:#55648a;--calm:#08794b;--floor:rgba(0,119,168,.12)}}
:root[data-theme=light]{color-scheme:light;
 --bg:#eef2fb;--bg2:#dfe7f8;--ink:#0d1533;--muted:#4b5a80;--line:#c6d0e8;--panel:rgba(255,255,255,.86);
 --card-a:#ffffff;--card-b:#eef3ff;--card-title:#0d1533;--shadow:rgba(30,45,90,.22);--glow:.35;
 --run:#0077a8;--done:#08794b;--bad:#c4102c;--warn:#9a5600;--lim:#6537c9;--idle:#55648a;--calm:#08794b;--floor:rgba(0,119,168,.12)}
*{box-sizing:border-box}
html[data-lang=tr] .en,html[data-lang=en] .tr,html:not([data-lang]) .en{display:none}
body{margin:0;background:radial-gradient(ellipse at 50% -10%,var(--bg2) 0%,var(--bg) 60%) fixed,var(--bg);color:var(--ink);
 font:15px/1.5 var(--sans);overflow-x:hidden;min-height:100dvh}
body::before{content:"";position:fixed;left:-50%;right:-50%;bottom:-35%;height:70%;z-index:-1;pointer-events:none;
 background:repeating-linear-gradient(90deg,var(--floor) 0 1px,transparent 1px 64px),repeating-linear-gradient(0deg,var(--floor) 0 1px,transparent 1px 64px);
 transform:perspective(420px) rotateX(68deg);transform-origin:top center;
 -webkit-mask-image:linear-gradient(transparent,#000 45%);mask-image:linear-gradient(transparent,#000 45%);animation:floor 5s linear infinite}
@keyframes floor{to{background-position:0 64px}}
a{color:var(--run)}code{font-family:var(--mono);font-size:.86em}
.ic{width:18px;height:18px;flex:none;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round;vertical-align:-3px}
.t-run{--c:var(--run)}.t-done{--c:var(--done)}.t-bad{--c:var(--bad)}.t-warn{--c:var(--warn)}.t-lim{--c:var(--lim)}.t-idle{--c:var(--idle)}.t-calm{--c:var(--calm)}
.wrap{padding:0 clamp(16px,4vw,56px)}
/* 1 · sticky strip */
.strip{position:sticky;top:0;z-index:200;background:color-mix(in srgb,var(--bg) 82%,transparent);backdrop-filter:blur(10px);
 -webkit-backdrop-filter:blur(10px);border-bottom:1px solid var(--line);padding:10px clamp(16px,4vw,56px)}
.bar1{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
h1{font:700 18px/1 var(--mono);letter-spacing:.32em;text-transform:uppercase;margin:0;color:var(--run);
 text-shadow:0 0 calc(10px*var(--glow)) var(--run),0 0 calc(30px*var(--glow)) color-mix(in srgb,var(--run) 45%,transparent)}
.fresh{font:12.5px var(--mono);color:var(--muted)}.fresh.old{color:var(--warn)}
.tools{margin-left:auto;display:flex;gap:6px}
.tbtn{min-height:40px;min-width:48px;padding:0 12px;border-radius:10px;border:1px solid var(--line);background:var(--panel);color:var(--ink);
 font:600 12px var(--mono);letter-spacing:.08em;cursor:pointer}
.chips{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}
.chip{display:inline-flex;align-items:center;gap:7px;min-height:44px;padding:0 14px;border-radius:999px;cursor:pointer;text-decoration:none;
 font:14px var(--sans);color:var(--ink);background:color-mix(in srgb,var(--c) 10%,var(--panel));border:1px solid color-mix(in srgb,var(--c) 45%,transparent)}
.chip .ic{color:var(--c)}.chip b{font:700 16px var(--mono);color:var(--c)}
.chip[aria-pressed=true]{background:color-mix(in srgb,var(--c) 26%,var(--panel));box-shadow:0 0 0 2px var(--c)}
.chip.t-bad b{animation:none}
.banner{display:none;margin-top:10px;padding:10px 14px;border-radius:10px;gap:10px;align-items:flex-start;
 border:1px solid color-mix(in srgb,var(--c) 60%,transparent);background:color-mix(in srgb,var(--c) 14%,var(--panel));color:var(--ink)}
.banner.on{display:flex}.banner .ic{color:var(--c);margin-top:2px}
h2{font:700 12px/1 var(--mono);letter-spacing:.24em;text-transform:uppercase;color:var(--muted);margin:30px 0 12px;display:flex;gap:10px;align-items:center}
h2 .n{color:var(--ink)}
/* 2 · inbox */
.inbox{list-style:none;margin:0;padding:0;display:grid;gap:10px;max-width:1100px}
.item{display:grid;grid-template-columns:210px minmax(0,1fr);gap:14px;padding:14px 16px;border-radius:14px;background:var(--panel);
 border:1px solid color-mix(in srgb,var(--c) 50%,transparent);border-left:5px solid var(--c);
 box-shadow:0 0 calc(22px*var(--glow)) color-mix(in srgb,var(--c) 22%,transparent)}
.item.quiet{box-shadow:none;border-color:var(--line);border-left-color:var(--c);padding:8px 16px;align-items:center}
.item.quiet .cmd{display:none}.item.quiet .msg{margin:0;font-size:13.5px;color:var(--muted)}.item.quiet .who{display:inline;margin-right:8px}
.item.quiet .what{display:flex;flex-wrap:wrap;align-items:baseline}
.item .kind{display:flex;gap:8px;align-items:flex-start;color:var(--c);font:700 12.5px/1.4 var(--mono);text-transform:uppercase;letter-spacing:.06em}
.item .what{min-width:0}.item p{margin:0}.item .who{color:var(--muted);font-size:13px}.item .who b{color:var(--ink)}
.item .msg{margin:3px 0 8px;font-size:15px;word-break:break-word}
.cmd{display:flex;gap:8px;align-items:stretch}
.cmd code{flex:1;min-width:0;padding:10px 12px;border-radius:8px;background:color-mix(in srgb,var(--bg) 70%,transparent);border:1px solid var(--line);
 overflow-x:auto;white-space:nowrap;font-size:12px;user-select:all;scrollbar-width:thin}
.copy{min-width:48px;min-height:44px;display:inline-flex;align-items:center;gap:6px;padding:0 12px;border-radius:8px;cursor:pointer;
 border:1px solid var(--line);background:var(--panel);color:var(--ink);font:600 12px var(--sans)}
.copy.ok{border-color:var(--done);color:var(--done)}
.empty{display:flex;gap:14px;align-items:center;padding:18px 20px;border-radius:14px;background:var(--panel);border:1px solid color-mix(in srgb,var(--calm) 35%,transparent);color:var(--muted)}
.empty .ic{width:30px;height:30px;color:var(--calm)}.empty p{margin:0}.empty .big{font-size:17px;color:var(--ink);font-weight:600}
/* 3 · deck (owner 27 Nov: hover = peek, click/Enter = open, Esc/outside = close, ←/→ = move) */
.decks{position:relative}
.deck{display:flex;flex-wrap:wrap;row-gap:56px;padding:24px 0 16px 150px;perspective:1500px;perspective-origin:30% 40%;position:relative;z-index:1;min-height:20px}
.deck:empty{display:none}
/* each deck's perspective is its own stacking context — lift the whole deck holding the open card above the other row */
.deck:has(.card.open){z-index:100}
.deck.full{padding-top:20px}
.deck.full .card{height:300px}
.card{--c:var(--run);position:relative;flex:0 0 290px;height:380px;margin:0 0 0 -150px;padding:18px 18px 14px;border-radius:18px;
 display:flex;flex-direction:column;gap:6px;overflow:hidden;cursor:pointer;outline:none;border:1px solid color-mix(in srgb,var(--c) 55%,transparent);
 background:linear-gradient(155deg,var(--card-a),var(--card-b) 60%);
 box-shadow:inset 0 1px 0 rgba(255,255,255,.08),0 0 calc(22px*var(--glow)) color-mix(in srgb,var(--c) 30%,transparent),-24px 28px 50px var(--shadow);
 transform-origin:left center;transform:rotateY(48deg) rotateZ(-2deg);
 transition:transform .6s cubic-bezier(.18,.9,.22,1.15),translate .5s cubic-bezier(.2,.8,.2,1),box-shadow .4s,filter .4s;
 animation:deal .9s cubic-bezier(.2,.9,.25,1) backwards;animation-delay:calc(var(--i) * 80ms)}
.card.t-run{--c:var(--run)}.card.t-done{--c:var(--done)}.card.t-bad{--c:var(--bad)}.card.t-warn{--c:var(--warn)}.card.t-lim{--c:var(--lim)}.card.t-idle{--c:var(--idle)}
.card::before{content:"";position:absolute;inset:0;pointer-events:none;border-radius:inherit;
 background:linear-gradient(115deg,transparent 30%,rgba(255,255,255,.10) 45%,transparent 60%);background-size:250% 100%;background-position:120% 0;transition:background-position .9s}
.card::after{content:"";position:absolute;left:0;right:0;top:-30%;height:30%;pointer-events:none;
 background:linear-gradient(180deg,transparent,color-mix(in srgb,var(--c) 22%,transparent),transparent);opacity:0}
@keyframes deal{from{translate:-140px 40px;opacity:0;filter:blur(6px)}}
.patched .card{animation:none}
/* peek: lift only — no z-index, no scale, so the next card's strip stays hoverable */
.card:hover,.card:focus-visible{translate:0 -18px;box-shadow:0 0 0 1px var(--c),0 0 calc(36px*var(--glow)) color-mix(in srgb,var(--c) 50%,transparent),-24px 28px 50px var(--shadow)}
.card:focus-visible{outline:2px solid var(--c);outline-offset:3px}
.card.open{transform:rotateY(0) rotateZ(0) translateZ(90px) scale(1.32);translate:0 0;z-index:50;cursor:auto;
 box-shadow:0 0 0 1px var(--c),0 0 calc(50px*var(--glow)) color-mix(in srgb,var(--c) 55%,transparent),0 40px 90px var(--shadow)}
.card:hover::before,.card.open::before{background-position:-120% 0}
.deck:has(.card.open) .card:not(.open){filter:brightness(.55)}
.card.live::after{opacity:1;animation:scan 3.2s linear infinite}
@keyframes scan{to{top:110%}}
.card.t-bad{animation:deal .9s cubic-bezier(.2,.9,.25,1) backwards,alarm 1.6s ease-in-out infinite;animation-delay:calc(var(--i) * 80ms),0s}
.patched .card.t-bad{animation:alarm 1.6s ease-in-out infinite}
@keyframes alarm{50%{box-shadow:0 0 calc(40px*var(--glow)) color-mix(in srgb,var(--bad) 70%,transparent),-24px 28px 50px var(--shadow)}}
.card.t-done{filter:saturate(.75) brightness(.9)}.card.t-done:hover,.card.t-done.open{filter:none}
.card .head{display:flex;justify-content:space-between;align-items:center}
.pill{display:inline-flex;gap:6px;align-items:center;color:var(--c);background:color-mix(in srgb,var(--c) 14%,transparent);
 border:1px solid color-mix(in srgb,var(--c) 45%,transparent);text-transform:uppercase;letter-spacing:.08em;font:700 11px var(--mono);padding:4px 9px;border-radius:999px}
.pill .ic{width:14px;height:14px}
.cycn{font:600 13px var(--mono);color:var(--c);text-shadow:0 0 calc(8px*var(--glow)) var(--c)}
.card h3.t{font:700 16px/1.25 var(--mono);letter-spacing:.04em;color:var(--card-title);margin:4px 0 0;word-break:break-word}
.card .reason{margin:0;font-size:12.5px;color:var(--c);min-height:1.2em;overflow:hidden;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical}
.card.open .reason{display:block}
.gauge{display:flex;align-items:baseline;gap:10px}
.gauge .big{font:700 38px/1 var(--mono);color:var(--c);text-shadow:0 0 calc(14px*var(--glow)) var(--c)}
.gauge .big small{font-size:15px;opacity:.75}.gauge .sub{font-size:12.5px;color:var(--muted)}
.bar{height:5px;border-radius:3px;overflow:hidden;background:color-mix(in srgb,var(--ink) 8%,transparent);margin:2px 0}
.bar i{display:block;height:100%;background:linear-gradient(90deg,color-mix(in srgb,var(--c) 40%,transparent),var(--c));box-shadow:0 0 calc(10px*var(--glow)) var(--c)}
.bar.cyc i{background:linear-gradient(90deg,color-mix(in srgb,var(--lim) 40%,transparent),var(--lim));box-shadow:0 0 calc(10px*var(--glow)) var(--lim)}
.card .body{flex:1;min-height:0;overflow:hidden;font-size:12.5px;scrollbar-width:none}
.card.open .body{overflow:auto}
.card .body::-webkit-scrollbar,.card pre::-webkit-scrollbar{display:none}
.card .body p{margin:6px 0}.k{color:var(--muted);font:600 10.5px var(--mono);letter-spacing:.1em;text-transform:uppercase;margin-right:4px}
.next{color:var(--ink)}.warnline{color:var(--warn)}
.asks{list-style:none;padding:0;margin:6px 0}.asks li{color:var(--bad);margin:3px 0}
.facts{display:grid;grid-template-columns:auto 1fr;gap:2px 10px;margin:8px 0}.facts dt{color:var(--muted)}.facts dd{margin:0}
.add{color:var(--done)}.del{color:var(--bad)}
.commits{list-style:none;padding:0;margin:6px 0;color:var(--muted)}.commits li{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.card pre{font:10.5px/1.45 var(--mono);white-space:pre-wrap;word-break:break-word;background:color-mix(in srgb,var(--bg) 60%,transparent);
 border:1px solid var(--line);border-radius:6px;padding:8px;margin:4px 0;color:var(--muted);scrollbar-width:none}
.links{color:var(--muted);font-size:12px}
.empty-deck,.empty-tl{color:var(--muted)}
body[data-filter=need] .card:not([data-g~=need]),body[data-filter=run] .card:not([data-g~=run]),
body[data-filter=stalled] .card:not([data-g~=stalled]),body[data-filter=limit] .card:not([data-g~=limit]),
body[data-filter=done] .card:not([data-g~=done]){display:none}
body[data-filter=need] .item.quiet{display:none}
/* 4 · timeline */
.day{font:700 13px var(--mono);color:var(--ink);margin:18px 0 6px;letter-spacing:.06em}
.tl{list-style:none;margin:0;padding:0 0 0 2px;border-left:1px solid var(--line);max-width:1100px}
.tl li{display:flex;gap:10px;align-items:flex-start;padding:5px 0 5px 12px;font-size:13.5px;position:relative}
.tl .ic{color:var(--c);width:16px;height:16px;margin-top:2px}
.tl .hm{font:12px var(--mono);color:var(--muted);min-width:42px;margin-top:2px}
.tl .ev{min-width:0}.tl .cy{font:11px var(--mono);color:var(--muted)}.tl .det{color:var(--muted);word-break:break-word}
.more summary{cursor:pointer;color:var(--run);min-height:48px;display:flex;align-items:center}
/* 5 · footer */
footer{margin:40px 0 0;padding:18px clamp(16px,4vw,56px) 28px;border-top:1px solid var(--line);background:var(--panel)}
.sup{display:block;color:var(--c);font-size:14px}.sup .ic{margin-right:6px}
.sup code{color:var(--muted)}
.meters{display:grid;gap:8px;margin:12px 0;max-width:640px}
.meter{display:grid;grid-template-columns:32px 1fr auto;gap:10px;align-items:center;font:12.5px var(--mono)}
.meter .track{height:8px;border-radius:4px;background:color-mix(in srgb,var(--ink) 10%,transparent);overflow:hidden}
.meter .track i{display:block;height:100%;background:var(--c)}.meter .mv{color:var(--muted)}
.today,.muted{color:var(--muted);font-size:13px;margin:6px 0 0}.today b{color:var(--ink);font-family:var(--mono)}
.legacy{margin-top:30px}.legacy .step{border-top:1px solid var(--line);padding:8px 0}
.legacy .lane{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px}
.legacy .grid{display:grid;gap:16px;grid-template-columns:repeat(auto-fit,minmax(min(320px,100%),1fr))}
.legacy pre{white-space:pre-wrap;font:12px var(--mono)}.legacy .bar{display:flex;height:8px}.legacy .bar i{box-shadow:none}
:focus-visible{outline:2px solid var(--run);outline-offset:2px}
@media (max-width:700px){
 .item{grid-template-columns:minmax(0,1fr);gap:6px}
 .chip{min-height:48px}.tbtn{min-height:48px}.copy{min-height:48px}
 .deck{display:grid;gap:16px;padding:16px 0;perspective:none;row-gap:16px}
 .card,.deck.full .card{margin:0;height:auto;transform:none;animation:none;filter:none}
 .card:hover,.card:focus-visible,.card.open{transform:none;translate:none}
 .deck:has(.card.open) .card:not(.open){filter:none}
 .card .body{overflow:visible}
 .card.t-bad{animation:alarm 1.6s ease-in-out infinite}
 h1{font-size:15px;letter-spacing:.24em}}
@media (prefers-reduced-motion:reduce){
 *,*::before,*::after{animation:none!important;transition:none!important}}
"""

# hover peek / click open / Esc / ←→ — kept from the owner-tuned 27 Nov deck, now on any `.deck`
DECK_JS = r"""
(function(){var cs=function(){return[].slice.call(document.querySelectorAll(".deck .card")).filter(function(c){return c.offsetParent!==null})};
function shut(x){cs().forEach(function(c){if(c!==x)c.classList.remove("open")})}
document.addEventListener("click",function(e){if(e.target.closest("a,button,code,summary"))return;var c=e.target.closest(".deck .card");
shut(c);if(c)c.classList.add("open")});
document.addEventListener("keydown",function(e){var c=document.activeElement,l=cs(),i=l.indexOf(c);
if(e.key==="Escape"){shut(null);return}if(i<0)return;
if(e.key==="Enter"||e.key===" "){if(e.target!==c)return;e.preventDefault();var o=c.classList.contains("open");shut(null);if(!o)c.classList.add("open")}
else if(e.key==="ArrowRight"||e.key==="ArrowLeft"){e.preventDefault();var n=l[i+(e.key==="ArrowRight"?1:-1)];
if(n){var w=c.classList.contains("open");shut(null);n.focus();if(w)n.classList.add("open")}}})})();
"""

APP_JS = r"""
(function(){
var D=document,R=D.documentElement,B=D.body,gen=+R.dataset.gen||0,sup=R.dataset.sup||"";
function get(k){try{return localStorage.getItem(k)}catch(e){return null}}
function put(k,v){try{localStorage.setItem(k,v)}catch(e){}}
function lang(){return R.dataset.lang==="tr"?"tr":"en"}
function setLang(l){R.dataset.lang=l;R.lang=l;put("ap.lang",l);D.getElementById("lang").textContent=l==="tr"?"EN":"TR";tick()}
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
 fr.classList.toggle("old",age>180);
 var st=D.getElementById("stale"),sb=D.getElementById("sup-banner"),old=age>180;
 st.classList.toggle("on",old);if(old)st.querySelector(".age").textContent=dur(age);
 sb.classList.toggle("on",!!sb.innerHTML.trim())}
function badge(n){D.title=(n?"("+n+") ":"")+"Nightlane";
 var c=n?"%23ff4d6d":"%2338e8ff",t=n?'<text x="16" y="22" font-size="17" font-family="Menlo,monospace" font-weight="700" text-anchor="middle" fill="%23fff">'+(n>9?"9+":n)+"</text>":"";
 var l=D.getElementById("fav");l.href="data:image/svg+xml,"+'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect x="2" y="2" width="28" height="28" rx="8" fill="'+c+'"/>'+t+"</svg>"}
function frag(h){var t=D.createElement("template");t.innerHTML=h.trim();return t.content.firstChild}
function patch(box,items,empty){var have={};[].forEach.call(box.children,function(el){if(el.dataset.key)have[el.dataset.key]=el});
 if(!items.length){if(box.dataset.empty!=="1"){box.innerHTML=empty;box.dataset.empty="1"}return}
 if(box.dataset.empty==="1"){box.innerHTML="";box.dataset.empty="";have={}}
 items.forEach(function(it,i){var key=it[0],h=it[1],html=it[it.length-1],el=have[key];delete have[key];
  if(!el){el=frag(html);el.dataset.h=h}
  else if(el.dataset.h!==h){var n=frag(html),f=D.activeElement===el;n.dataset.h=h;if(el.classList.contains("open"))n.classList.add("open");
   el.replaceWith(n);el=n;if(f)el.focus({preventScroll:true})}
  if(box.children[i]!==el)box.insertBefore(el,box.children[i]||null)});
 Object.keys(have).forEach(function(k){have[k].remove()})}
function same(el,h){if(el.dataset.h===h)return true;el.dataset.h=h;return false}
function hsh(s){var x=0;for(var i=0;i<s.length;i++)x=(x*31+s.charCodeAt(i))|0;return""+x}
function apply(V){B.classList.add("patched");gen=V.ts||gen;
 var s=D.getElementById("chips"),f=B.dataset.filter||"";if(!same(s,hsh(V.summary))){s.innerHTML=V.summary;mark(f)}
 patch(D.getElementById("inbox"),V.inbox,V.inbox_empty);
 D.getElementById("need-n").textContent=V.needs||"";
 patch(D.getElementById("deck-top"),V.lanes.filter(function(x){return x[2]==="top"}),"");
 patch(D.getElementById("deck-full"),V.lanes.filter(function(x){return x[2]==="full"}),"");
 D.getElementById("deck-empty").innerHTML=V.lanes.length?"":V.lanes_empty;
 var t=D.getElementById("timeline-body");if(!same(t,hsh(V.timeline))){var op=t.querySelector("details.more[open]");t.innerHTML=V.timeline;if(op){var m=t.querySelector("details.more");if(m)m.open=true}}
 var ft=D.getElementById("foot");if(!same(ft,hsh(V.footer)))ft.innerHTML=V.footer;
 D.getElementById("sup-banner").innerHTML=V.banner;badge(V.needs);tick()}
function load(){var s=D.createElement("script");s.src="status.js?t="+Date.now();
 s.onload=function(){s.remove();if(window.__APV)apply(window.__APV)};s.onerror=function(){s.remove()};D.head.appendChild(s)}
function mark(f){[].forEach.call(D.querySelectorAll(".chip[data-filter]"),function(c){c.setAttribute("aria-pressed",c.dataset.filter===f?"true":"false")})}
D.addEventListener("click",function(e){var c=e.target.closest(".chip[data-filter]");
 if(c){var f=B.dataset.filter===c.dataset.filter?"":c.dataset.filter;if(f)B.dataset.filter=f;else delete B.dataset.filter;mark(f);
  if(f&&f!=="need")D.getElementById("lanes").scrollIntoView({behavior:matchMedia("(prefers-reduced-motion:reduce)").matches?"auto":"smooth"});return}
 var b=e.target.closest(".copy");if(b){var txt=b.dataset.copy,ok=function(){b.classList.add("ok");setTimeout(function(){b.classList.remove("ok")},1500)};
  var fb=function(){var r=D.createRange(),code=b.parentNode.querySelector("code");r.selectNodeContents(code);var sel=getSelection();sel.removeAllRanges();sel.addRange(r);
   try{D.execCommand("copy");ok()}catch(x){}};
  if(navigator.clipboard&&navigator.clipboard.writeText)navigator.clipboard.writeText(txt).then(ok,fb);else fb()}
 if(e.target.id==="lang")setLang(lang()==="tr"?"en":"tr");
 if(e.target.id==="theme"){var o=["auto","light","dark"],v=e.target.dataset.v||"auto";setTheme(o[(o.indexOf(v)+1)%3])}});
setLang(["en","tr"].indexOf(get("ap.lang"))>=0?get("ap.lang"):(R.dataset.def==="tr"?"tr":"en"));setTheme(["light","dark"].indexOf(get("ap.theme"))>=0?get("ap.theme"):"auto");
badge(+R.dataset.needs||0);tick();setInterval(tick,1000);setInterval(load,15000);
})();
"""


def sprite():
    return ('<svg width="0" height="0" style="position:absolute" aria-hidden="true">'
            + ''.join(f'<symbol id="i-{k}" viewBox="0 0 24 24">{v}</symbol>' for k, v in ICONS.items()) + '</svg>')


def _initial_list(items, empty, row=None):
    if row is not None:
        items = [x for x in items if x[2] == row]
    if not items:
        return empty, ' data-empty="1"' if empty else ''
    return ''.join(x[-1].replace(' data-key=', f' data-h="{x[1]}" data-key=', 1) for x in items), ''


def page(model, legacy_html=''):
    """The whole offline page for one model. legacy_html: run-chain.sh sections (only with NIGHTLANE_CHAINS_ROOT)."""
    v = views(model)
    inbox, inbox_e = _initial_list(v['inbox'], v['inbox_empty'])
    top, _ = _initial_list(v['lanes'], '', 'top')
    full, _ = _initial_list(v['lanes'], '', 'full')
    n = v['needs']
    gen = float(model.get('generated_ts') or time.time())
    lg = model.get('lang') if model.get('lang') in ('en', 'tr') else 'en'  # v3 U5: English unless the config says tr
    legacy = f'<section class="legacy wrap"><h2>{LK("dash.legacy_chains")}</h2>{legacy_html}</section>' if legacy_html else ''
    return f'''<!doctype html>
<html lang="{lg}" data-lang="{lg}" data-def="{lg}" data-gen="{gen:.0f}" data-needs="{n}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{f"({n}) " if n else ""}Nightlane</title>
<link id="fav" rel="icon" href="data:,">
<style>{CSS}</style></head><body>{sprite()}
<header class="strip"><div class="bar1"><h1>Nightlane</h1><span class="fresh" id="fresh" aria-live="off"></span>
<span class="tools"><button type="button" class="tbtn" id="lang" aria-label="Language / Dil">EN</button>
<button type="button" class="tbtn" id="theme" aria-label="Theme / Tema">◐</button></span></div>
<nav class="chips" id="chips" aria-label="summary">{v["summary"]}</nav>
<div class="banner t-warn" id="stale" role="status">{icon("triangle")}<span>{LK("dash.this_page_has_not_been")} <b class="age"></b>{LK("dash.the_supervisor_or_the_page")}</span></div>
<div class="banner t-bad{" on" if v["banner"] else ""}" id="sup-banner" role="alert">{v["banner"]}</div></header>
<main>
<section class="wrap" id="needs" aria-labelledby="h-need"><h2 id="h-need">{LK("dash.needs_you")} <span class="n" id="need-n">{n or ""}</span></h2>
<ul class="inbox" id="inbox"{inbox_e}>{inbox}</ul></section>
<section class="wrap" id="lanes" aria-labelledby="h-lanes"><h2 id="h-lanes">{LK("dash.lanes")}</h2>
<div class="decks"><div class="deck" id="deck-top">{top}</div><div class="deck full" id="deck-full">{full}</div></div>
<div id="deck-empty">{"" if v["lanes"] else v["lanes_empty"]}</div></section>
<section class="wrap" id="timeline" aria-labelledby="h-tl"><h2 id="h-tl">{LK("dash.timeline_48_h")}</h2>
<div id="timeline-body">{v["timeline"]}</div></section>
{legacy}
</main>
<footer id="foot">{v["footer"]}</footer>
<script>{DECK_JS}</script><script>{APP_JS}</script>
</body></html>'''
