#!/usr/bin/env python3
"""Browser status page for a headless chain.

Reads a chain's run-chain.sh (lanes), steps/*.md (titles, slugs), the state dir (done file, logs, lock)
and each step's worktree (commits so far), and writes <state>/status.html with a 30 s auto-refresh.

Usage:  chain-status-page.py --all            → $NIGHTLANE_DASHBOARD_DIR/index.html, EVERY chain found as
                                                 .claude/scripts/*/run-chain.sh (state dir = its STATE= line);
                                                 nothing rewrites it on a timer (no launchd) —
        chain-status-page.py --all --while <state-dir>   each run-chain.sh starts this in the background right
                                                 after taking its lock: rewrites index.html every 30 s while
                                                 that chain's lock pid lives, then once more after it ends
        chain-status-page.py <chain-dir> <state-dir> [--loop]   (one chain; --loop until its lock is gone)

Nightlane lanes are shown on top of
--all, read from the nightlane state dir (NIGHTLANE_STATE_DIR or the legacy default: <surface>.json/.log,
supervisor/queue.json). The zero-token supervisor rewrites the page every tick while a lane is live.
"""
import html
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime

if not __package__:  # run as a plain file → make the `nightlane` package importable
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from nightlane import config  # noqa: E402
from nightlane.i18n import t  # noqa: E402  (English-first, TR as a locale)

ROOT = config.get('NIGHTLANE_CHAINS_ROOT') or ''  # legacy run-chain.sh repo; '' = nightlane lanes only
WT_REPOS = (config.get('NIGHTLANE_WORKTREE_REPOS') or '').split()  # legacy chain worktree repo names; off by default


def lanes_of(chain_dir):
    src = open(os.path.join(chain_dir, 'run-chain.sh')).read()
    return [(m.group(1), m.group(2).split()) for m in re.finditer(r'^LANE_(\w+)=\(([^)]*)\)', src, re.M)]


def step_file(chain_dir, sid):
    for f in sorted(os.listdir(os.path.join(chain_dir, 'steps'))):
        if f.startswith(sid + '-') and f.endswith('.md'):
            return f[:-3], open(os.path.join(chain_dir, 'steps', f)).read()
    return sid, ''


def lock_pid(state):
    try:
        pid = int(open(os.path.join(state, 'lock', 'pid')).read().strip())
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        return None


def git_lines(path, *args):
    try:
        out = subprocess.run(['git', '-C', path, *args], capture_output=True, text=True, timeout=10)
        return [l for l in out.stdout.splitlines() if l.strip()]
    except (OSError, subprocess.SubprocessError):
        return []


def step_state(state, name, done, running_chain):
    logs = sorted(f for f in os.listdir(os.path.join(state, 'logs')) if f.startswith(name + '-run'))
    info = {'runs': len(logs), 'result': '', 'telegram': '', 'started': None, 'log': ''}
    if logs:
        last = os.path.join(state, 'logs', logs[-1])
        info['log'] = last
        info['started'] = os.path.getctime(last)
        text = open(last, errors='replace').read()
        res = re.findall(r'^### RESULT:.*$', text, re.M)
        info['result'] = res[-1].replace('### RESULT:', '').strip() if res else ''
        tg = text.split('### TELEGRAM', 1)
        info['telegram'] = tg[1].strip()[:3300] if len(tg) > 1 else ''
    if name in done:
        info['status'] = 'done'
    elif not logs:
        info['status'] = 'waiting'
    elif not info['result']:
        info['status'] = 'running' if running_chain else 'stopped'
    elif info['result'].startswith('CONTINUE'):
        info['status'] = 'running' if running_chain else 'stopped'
    else:
        info['status'] = 'blocked'
    return info


def worktree_commits(body):
    m = re.search(r'Slug:\s*`([^`]+)`', body)
    if not m:
        return None, []
    slug = m.group(1)
    commits = []
    for repo in WT_REPOS:
        wt = os.path.join(ROOT, 'worktrees', slug, repo)
        if os.path.isdir(wt):
            for l in git_lines(wt, 'log', '--format=%h %s', 'origin/production..HEAD')[:12]:
                commits.append(f'{repo[10:]} {l}')
    return slug, commits


def ago(ts):
    if not ts:
        return ''
    mins = int((time.time() - ts) / 60)
    return t('page.ago_min', m=mins) if mins < 120 else t('page.ago_h', h=mins // 60, m=mins % 60)


STATUSES = ('done', 'running', 'waiting', 'blocked', 'stopped')


def label(status):
    return t('page.st.' + status)


def section(chain_dir, state):
    done = set(open(os.path.join(state, 'done')).read().split()) if os.path.exists(os.path.join(state, 'done')) else set()
    pid = lock_pid(state)
    paused = os.path.exists(os.path.join(state, 'PAUSE'))
    cards, counts = [], {k: 0 for k in STATUSES}
    for lane, ids in lanes_of(chain_dir):
        rows = []
        for sid in ids:
            name, body = step_file(chain_dir, sid)
            title = re.sub(r'^##\s*', '', body.splitlines()[0]) if body else name
            st = step_state(state, name, done, pid is not None)
            counts[st['status']] += 1
            slug, commits = worktree_commits(body)
            detail = ''
            if st['result']:
                detail += f'<p class="res">{html.escape(st["result"])}</p>'
            if st['telegram']:
                detail += f'<pre class="tg">{html.escape(st["telegram"])}</pre>'
            if commits and st['status'] != 'done':
                detail += f'<p class="sub">{t("page.commits_so_far")}</p><pre class="cm">' + html.escape('\n'.join(commits)) + '</pre>'
            meta = []
            if st['started']:
                meta.append(t('page.last_run', ago=ago(st['started'])))
            if st['runs'] > 1:
                meta.append(t('page.try_n', n=st['runs']))
            if slug:
                meta.append(f'<code>{html.escape(slug)}</code>')
            if st['log']:
                meta.append(f'<a href="file://{html.escape(st["log"])}">log</a>')
            rows.append(
                f'<details class="step {st["status"]}"{" open" if st["status"] in ("running", "blocked", "stopped") else ""}>'
                f'<summary><span class="pill">{label(st["status"])}</span><span class="t">{html.escape(title)}</span></summary>'
                f'<div class="meta">{" · ".join(meta)}</div>{detail}</details>')
        cards.append(f'<section class="lane"><h2>{t("page.lane", lane=lane)}</h2>{"".join(rows)}</section>')
    total = sum(counts.values())
    chain_state = t('page.chain.paused') if paused else t('page.chain.running' if pid else 'page.chain.idle')
    last = max((os.path.getmtime(os.path.join(state, 'logs', f)) for f in os.listdir(os.path.join(state, 'logs'))), default=0) \
        if os.path.isdir(os.path.join(state, 'logs')) else 0
    top = t('page.chain_top', state=chain_state, done=counts['done'], total=total, running=counts['running'],
            stopped=counts['blocked'] + counts['stopped']) + (' · ' + t('page.last_activity', ago=ago(last)) if last else '')
    body = f'''<article class="chain{" live" if pid else ""}"><h1>{html.escape(os.path.basename(chain_dir.rstrip("/")))}</h1>
<div class="top">{top}</div>
<div class="bar"><i style="width:{100 * counts["done"] / max(total, 1):.1f}%;background:var(--done)"></i><i style="width:{100 * counts["running"] / max(total, 1):.1f}%;background:var(--run)"></i><i style="width:{100 * (counts["blocked"] + counts["stopped"]) / max(total, 1):.1f}%;background:var(--bad)"></i></div>
<div class="grid">{"".join(cards)}</div></article>'''
    return body, bool(pid), last


AP_CSS_CLASS = {'running': 'running', 'stalled': 'blocked', 'paused': 'waiting', 'blocked': 'blocked',
                'quarantined': 'blocked', 'finished': 'done'}
AP_RECENT = 48 * 3600  # finished lanes older than this are counted, not shown


def ap_state_dir():
    return config.state_dir()


def _read(path):
    try:
        with open(path, errors='replace') as f:
            return f.read()
    except OSError:
        return ''


def _ts(iso):
    try:
        return datetime.fromisoformat(iso).timestamp()
    except (TypeError, ValueError):
        return 0


def _goal_name(path):
    return re.sub(r'^NIGHTLANE-|\.md$', '', os.path.basename(path or ''))


def nightlane_lanes(state_dir=None, at=None):
    """[(surface, state dict, last-activity ts)] for every readable <surface>.json."""
    d, at = state_dir or ap_state_dir(), at or time.time()
    out = []
    try:
        names = sorted(f for f in os.listdir(d) if f.endswith('.json'))
    except OSError:
        return []
    for f in names:
        try:
            st = json.loads(_read(os.path.join(d, f)))
        except ValueError:
            continue
        if not isinstance(st, dict) or 'goal' not in st:
            continue
        seen = [os.path.getmtime(p) for p in (os.path.join(d, f), os.path.join(d, f[:-5] + '.log')) if os.path.exists(p)]
        out.append((f[:-5], st, max(seen, default=0)))
    return out


def manager_tabs(queue):
    """Every registered manager tab: each repo's (`managers`) and the single older registration (`manager_surface`),
    as supervisor.manager_tabs, read here from the queue alone so a lone copy of this page needs no supervisor."""
    tabs = {m.get('surface') for m in (queue.get('managers') or {}).values() if isinstance(m, dict)}
    return {s for s in tabs | {queue.get('manager_surface')} if s}


def nightlane_section(state_dir=None, at=None):
    """(html, live, last activity) — '' when no lane is worth showing."""
    d, at = state_dir or ap_state_dir(), at or time.time()
    try:
        queue = json.loads(_read(os.path.join(d, 'supervisor', 'queue.json')) or '{}')
    except ValueError:
        queue = {}
    chains = queue.get('chains') or {}
    mgr_tabs = manager_tabs(queue)
    lanes, hidden = [], 0
    for s, st, last in nightlane_lanes(d, at):
        status = st.get('status') if st.get('status') in AP_CSS_CLASS else 'finished'
        if status == 'finished' and at - (_ts(st.get('finished_at')) or last) > AP_RECENT:
            hidden += 1
            continue
        lanes.append((status != 'finished', last, s, st, status))
    if not lanes:
        return '', False, 0
    lanes.sort(key=lambda x: (not x[0], -x[1]))
    cards = []
    for live, last, s, st, status in lanes:
        label_, css = t('page.ap.' + status), AP_CSS_CLASS[status]
        goal_txt = _read(st.get('goal', ''))
        done_u = len(re.findall(r'^\s*- \[x\]', goal_txt, re.M | re.I))
        open_u = len(re.findall(r'^\s*- \[ \]', goal_txt, re.M))
        # progress lines look like `- **Next: K1b** — be admin routes …` (or `**Next:** …`)
        nxt = [re.sub(r'^:?\*\*:?\s*', '', m).replace('**', '', 1)
               for m in re.findall(r'^\s*-?\s*\*\*Next\b:?\s*(.+)$', _read(st.get('progress', '')), re.M)]
        tail = [l for l in _read(os.path.join(d, s + '.log')).splitlines()
                if l.strip() and not l.startswith('OK ')][-4:]  # `OK surface:…` = cmux send echo, noise
        cyc, mx = int(st.get('cycle') or 0), int(st.get('max_cycles') or 0)
        meta = [t('page.cycle', cycle=cyc, max=mx), t('page.last_activity', ago=ago(last)) if last else '']
        if live:
            meta.append(t('page.deadline', at=str(st.get('deadline', ''))[5:16].replace('T', ' ')))
        elif st.get('finished_reason'):
            meta.append(html.escape(st['finished_reason']))
        if s in mgr_tabs:
            meta.append(t('page.manager'))
        meta.append(f'<code>{html.escape(s[:8])}</code>')
        for k in ('goal', 'progress'):
            if st.get(k):
                meta.append(f'<a href="file://{html.escape(st[k])}">{t("page." + k)}</a>')
        total_u = done_u + open_u
        pct = round(100 * done_u / total_u) if total_u else 0
        cyc_pct = 100 * cyc / mx if mx else 0
        detail = (f'<div class="gauge"><div class="big">{pct}<small>%</small></div>'
                  f'<div class="sub">{t("page.units", done=done_u, total=total_u) if total_u else t("page.no_units")}</div></div>'
                  f'<div class="bar sm"><i style="width:{pct}%"></i></div>'
                  f'<div class="bar sm cyc"><i style="width:{cyc_pct:.1f}%"></i></div>')
        if nxt:
            detail += f'<p class="res">{html.escape(t("page.next", text=nxt[-1].strip()[:400]))}</p>'
        q = chains.get(s) or []
        if q:
            names = ', '.join(_goal_name(g.get('goal') if isinstance(g, dict) else g) for g in q)
            detail += f'<p class="sub">{html.escape(t("page.queued_after", names=names))}</p>'
        if tail:
            detail += f'<p class="sub">{t("page.log_tail")}</p><pre class="cm">' + html.escape('\n'.join(tail)) + '</pre>'
        cards.append((pct == 100,
            f'<article class="card step {css}" tabindex="0" style="--i:{len(cards)}">'
            f'<div class="head"><span class="pill">{label_}</span><span class="cycn">{cyc:02d}/{mx:02d}</span></div>'
            f'<h2 class="t">{html.escape(_goal_name(st.get("goal")))}</h2>'
            f'<div class="meta">{" · ".join(m for m in meta if m)}</div><div class="body">{detail}</div></article>'))
    n_live = sum(1 for x in lanes if x[0])
    n_stalled = sum(1 for x in lanes if x[4] == 'stalled')
    n_paused = sum(1 for x in lanes if x[4] == 'paused')
    n_blocked = sum(1 for x in lanes if x[4] == 'blocked')
    n_quar = sum(1 for x in lanes if x[4] == 'quarantined')
    last = max(x[1] for x in lanes)
    parts = [t('page.lanes_running', n=n_live - n_paused - n_blocked - n_quar)]
    parts += [t('page.n_' + k, n=n) for k, n in (('stalled', n_stalled), ('paused', n_paused), ('blocked', n_blocked),
                                                 ('quarantined', n_quar)) if n]
    parts.append(t('page.n_finished', n=len(lanes) - n_live))
    if hidden:
        parts.append(t('page.n_hidden', n=hidden))
    parts.append(t('page.last_activity', ago=ago(last)))
    top = ' · '.join(parts)
    body = (f'<article class="chain{" live" if n_live else ""}"><h1>Nightlane</h1><div class="top">{top}</div>'
            # Two rows — 100 % lanes sit in a bottom row, everything else on top
            + ''.join(f'<section class="{cls}">{"".join(c for full, c in cards if full == want)}</section>'
                      for want, cls in ((False, 'deck'), (True, 'deck full')) if any(f == want for f, _ in cards))
            + '</article>')
    return body, bool(n_live), last


# reload every 30 s, but never while a card is open/hovered/focused (it would snap the card back mid-read)
RELOAD_JS = ('<script>setInterval(function(){if(!document.querySelector(".card.open,.card:hover,.card:focus-within"))'
             'location.reload()},30000)</script>')
# Hover = peek (small lift, never covers a neighbour), click/Enter = open big, Esc/outside click = close,
# ←/→ = move between cards. A big card on plain hover hid the next card completely.
DECK_JS = ('<script>(function(){var cs=function(){return[].slice.call(document.querySelectorAll(".deck .card"))};'
           'function shut(x){cs().forEach(function(c){if(c!==x)c.classList.remove("open")})}'
           'document.addEventListener("click",function(e){var c=e.target.closest(".deck .card");'
           'if(e.target.closest("a"))return;shut(c);if(c)c.classList.add("open")});'
           'document.addEventListener("keydown",function(e){var c=document.activeElement,l=cs(),i=l.indexOf(c);'
           'if(e.key==="Escape"){shut(null);return}if(i<0)return;'
           'if(e.key==="Enter"||e.key===" "){if(e.target!==c)return;e.preventDefault();var o=c.classList.contains("open");shut(null);if(!o)c.classList.add("open")}'
           'else if(e.key==="ArrowRight"||e.key==="ArrowLeft"){e.preventDefault();var n=l[i+(e.key==="ArrowRight"?1:-1)];'
           'if(n){var w=c.classList.contains("open");shut(null);n.focus();if(w)n.classList.add("open")}}})})()</script>')

AP_CSS = """
body{background:radial-gradient(ellipse at 50% -10%,#12204a 0%,var(--bg) 55%) fixed;}
body:has(.deck){background:linear-gradient(180deg,rgba(56,232,255,.07),transparent 40%) fixed,#070b1a;overflow-x:hidden}
h1{font-family:Orbitron,system-ui,sans-serif;letter-spacing:.12em}
.chain:has(.deck){position:relative;width:100vw;min-height:100dvh;margin:0 0 40px calc(50% - 50vw);
 padding:12px clamp(16px,4vw,56px) 24px;isolation:isolate;display:flex;flex-direction:column}
.chain:has(.deck)::before{content:"";position:fixed;left:-50%;right:-50%;bottom:-35%;height:75%;z-index:-1;pointer-events:none;
 background:repeating-linear-gradient(90deg,rgba(56,232,255,.16) 0 1px,transparent 1px 64px),
 repeating-linear-gradient(0deg,rgba(56,232,255,.16) 0 1px,transparent 1px 64px);
 transform:perspective(420px) rotateX(68deg);transform-origin:top center;
 -webkit-mask-image:linear-gradient(transparent,#000 45%);mask-image:linear-gradient(transparent,#000 45%);animation:floor 5s linear infinite}
@keyframes floor{to{background-position:0 64px}}
.chain:has(.deck)>h1{letter-spacing:.32em;font-size:22px;color:var(--run);text-shadow:0 0 10px var(--run),0 0 30px rgba(56,232,255,.45)}
.chain:has(.deck)>.top{font-family:"JetBrains Mono",ui-monospace,monospace;font-size:13px}
.deck{display:flex;flex-wrap:wrap;row-gap:56px;padding:24px 0 16px 150px;perspective:1500px;perspective-origin:30% 40%}
.deck{position:relative;z-index:1}
/* each deck's perspective is its own stacking context — lift the whole deck holding the open card above the other row */
.deck:has(.card.open){z-index:100}
.deck.full{margin-top:auto;padding-top:20px;padding-bottom:0}
.deck.full .card{height:300px}
.card{--c:var(--run);position:relative;flex:0 0 290px;height:380px;margin:0 0 0 -150px;padding:18px 18px 14px;border-radius:18px;
 display:flex;flex-direction:column;gap:6px;overflow:hidden;cursor:pointer;outline:none;border:1px solid color-mix(in srgb,var(--c) 55%,transparent);
 background:linear-gradient(155deg,rgba(28,42,88,.94),rgba(8,12,30,.96) 60%),#0a0f22;
 box-shadow:inset 0 1px 0 rgba(255,255,255,.08),0 0 22px color-mix(in srgb,var(--c) 30%,transparent),-24px 28px 50px rgba(0,0,0,.65);
 transform-origin:left center;transform:rotateY(48deg) rotateZ(-2deg);
 transition:transform .6s cubic-bezier(.18,.9,.22,1.15),translate .5s cubic-bezier(.2,.8,.2,1),box-shadow .4s,filter .4s;
 animation:deal .9s cubic-bezier(.2,.9,.25,1) backwards;animation-delay:calc(var(--i) * 80ms)}
.card::before{content:"";position:absolute;inset:0;pointer-events:none;border-radius:inherit;
 background:linear-gradient(115deg,transparent 30%,rgba(255,255,255,.10) 45%,transparent 60%);background-size:250% 100%;background-position:120% 0;transition:background-position .9s}
.card::after{content:"";position:absolute;left:0;right:0;top:-30%;height:30%;pointer-events:none;
 background:linear-gradient(180deg,transparent,color-mix(in srgb,var(--c) 22%,transparent),transparent);opacity:0}
@keyframes deal{from{translate:-140px 40px;opacity:0;filter:blur(6px)}}
/* peek: lift only — no z-index, no scale, so the next card's strip stays hoverable */
.card:hover,.card:focus-visible{translate:0 -18px;box-shadow:0 0 0 1px var(--c),0 0 36px color-mix(in srgb,var(--c) 50%,transparent),-24px 28px 50px rgba(0,0,0,.65)}
.card.open{transform:rotateY(0) rotateZ(0) translateZ(90px) scale(1.32);translate:0 0;z-index:50;cursor:auto;
 box-shadow:0 0 0 1px var(--c),0 0 50px color-mix(in srgb,var(--c) 55%,transparent),0 40px 90px rgba(0,0,0,.75)}
.card:hover::before,.card.open::before{background-position:-120% 0}
.deck:has(.card.open) .card:not(.open){filter:brightness(.55)}
.card.running::after{opacity:1;animation:scan 3.2s linear infinite}
@keyframes scan{to{top:110%}}
.card.blocked{--c:var(--bad);animation:deal .9s cubic-bezier(.2,.9,.25,1) backwards,alarm 1.6s ease-in-out infinite;animation-delay:calc(var(--i) * 80ms),0s}
@keyframes alarm{50%{box-shadow:0 0 40px color-mix(in srgb,var(--bad) 70%,transparent),-24px 28px 50px rgba(0,0,0,.65)}}
.card.done{--c:var(--done);filter:saturate(.7) brightness(.85)}
.card.done:hover,.card.done.open{filter:none}
.card .head{display:flex;justify-content:space-between;align-items:center}
.card .pill{color:var(--c);background:color-mix(in srgb,var(--c) 14%,transparent);border:1px solid color-mix(in srgb,var(--c) 45%,transparent);
 text-transform:uppercase;letter-spacing:.08em;font-size:11px}
.card .cycn{font-family:"JetBrains Mono",ui-monospace,monospace;font-size:13px;color:var(--c);text-shadow:0 0 8px var(--c)}
.card h2.t{font-family:Orbitron,system-ui,sans-serif;font-size:17px;letter-spacing:.06em;color:#fff;margin:4px 0 0;word-break:break-word}
.card .meta{font-size:11.5px;line-height:1.5}
.card .body{flex:1;min-height:0;overflow:hidden;font-size:12.5px}
.card.open .body{overflow:auto}
.card .body,.card pre{scrollbar-width:none}.card .body::-webkit-scrollbar,.card pre::-webkit-scrollbar{display:none}
.card .gauge{display:flex;align-items:baseline;gap:10px}
.card .big{font-family:Orbitron,system-ui,sans-serif;font-size:40px;font-weight:700;line-height:1;color:var(--c);text-shadow:0 0 14px var(--c)}
.card .big small{font-size:16px;opacity:.75}
.card .bar.sm{height:5px;margin:6px 0 2px;background:rgba(255,255,255,.06)}
.card .bar.sm i{background:linear-gradient(90deg,color-mix(in srgb,var(--c) 40%,transparent),var(--c));box-shadow:0 0 10px var(--c)}
.card .bar.cyc i{background:linear-gradient(90deg,rgba(162,107,255,.4),#a26bff);box-shadow:0 0 10px #a26bff}
.card .res{font-size:12.5px;color:#eaf2ff;margin:8px 0 4px}
.card pre{font-family:"JetBrains Mono",ui-monospace,monospace;font-size:10.5px;background:rgba(0,0,0,.35);border-color:var(--line);color:#9fb3e0}
@media (max-width:700px){
 .deck{display:grid;gap:16px;padding:16px 0;perspective:none}
 .card{margin:0;height:auto;max-height:none;transform:none;animation:none;filter:none}
 .card:hover,.card:focus-visible,.card.open{transform:none;translate:none}
 .chain:has(.deck){min-height:0}
 .deck.full{margin-top:0}
 .deck:has(.card.open) .card:not(.open){filter:none}
 .card .body{overflow:visible}}
@media (prefers-reduced-motion:reduce){
 .card,.card::after,.card::before,.chain:has(.deck)::before{animation:none!important;transition:none!important}}
"""


def page(sections, refresh):
    now = datetime.now().strftime('%d.%m %H:%M:%S')
    return f'''<!doctype html><html lang="{t('page.html_lang')}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">{RELOAD_JS if refresh else ''}{DECK_JS}
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="stylesheet"
href="https://fonts.googleapis.com/css2?family=Orbitron:wght@500;700&family=JetBrains+Mono:wght@400;600&display=swap">
<title>{t('page.title')}</title><style>
:root{{color-scheme:dark;--bg:#060914;--card:#0e1428;--fg:#dce7ff;--muted:#8193bd;--line:#1d2850;
--done:#3dffa8;--done-bg:#0d2d24;--run:#38e8ff;--run-bg:#0b2a3a;--wait:#8193bd;--wait-bg:#151d38;--bad:#ff4d6d;--bad-bg:#3a1222}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 -apple-system,system-ui,sans-serif}}
main{{max-width:1200px;margin:0 auto;padding:20px 16px}}.stamp{{color:var(--muted);font-size:13px;margin-bottom:12px}}
.chain{{margin-bottom:32px}}.chain:not(.live){{opacity:.85}}h1{{font-size:20px;margin:0 0 4px}}
.top{{color:var(--muted);margin-bottom:8px}}.bar{{display:flex;height:10px;border-radius:5px;overflow:hidden;background:var(--wait-bg);margin:8px 0 16px}}
.bar i{{display:block}}.bar.sm{{height:6px;margin:4px 0 8px}}.grid{{display:grid;gap:16px;grid-template-columns:repeat(auto-fit,minmax(min(320px,100%),1fr))}}
.lane{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px}}h2{{font-size:15px;margin:0 0 8px;color:var(--muted)}}
.step{{border-top:1px solid var(--line);padding:8px 0}}summary{{cursor:pointer;display:flex;gap:8px;align-items:baseline;list-style:none}}
.pill{{font-size:12px;font-weight:600;padding:2px 8px;border-radius:10px;white-space:nowrap}}
.done .pill{{color:var(--done);background:var(--done-bg)}}.running .pill{{color:var(--run);background:var(--run-bg)}}
.waiting .pill{{color:var(--wait);background:var(--wait-bg)}}.blocked .pill,.stopped .pill{{color:var(--bad);background:var(--bad-bg)}}
.running .pill::before{{content:"● ";animation:p 1.4s infinite}}@keyframes p{{50%{{opacity:.2}}}}
.meta,.sub{{color:var(--muted);font-size:13px;margin:4px 0}}.res{{font-weight:600;margin:6px 0}}
pre{{white-space:pre-wrap;word-break:break-word;font-size:13px;background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:8px;margin:6px 0}}
a{{color:var(--run)}}code{{font-size:12px}}{AP_CSS}</style></head><body><main>
<div class="stamp">{t('page.stamp', now=now)}</div>
{"".join(sections) or "<p>" + t("page.empty") + "</p>"}</main></body></html>'''


def all_chains():
    base = os.path.join(ROOT, '.claude', 'scripts')
    found = []
    if not ROOT or not os.path.isdir(base):
        return found
    for d in sorted(os.listdir(base)):
        runner = os.path.join(base, d, 'run-chain.sh')
        if not os.path.isfile(runner):
            continue
        m = re.search(r'^STATE=(\S+)', open(runner).read(), re.M)
        if m and os.path.isdir(os.path.join(base, d, 'steps')):
            found.append((os.path.join(base, d), os.path.expanduser(m.group(1))))
    return found


def _dash():
    if not __package__:  # run as a plain file → make the `nightlane` package importable
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from nightlane import dashboard_data, dashboard_page
    return dashboard_data, dashboard_page


def render_all(model=None, mode='', write_token=''):
    """The attention-first dashboard (dashboard_page) over the U10 model; legacy run-chain.sh sections are
    appended below it only when NIGHTLANE_CHAINS_ROOT is set. Falls back to the v1 page if the new modules fail.
    mode / write_token: how the served page answers (dashboard_page.page); '' for the static file."""
    secs = []
    for chain_dir, state in all_chains():
        if not os.path.isdir(state):
            continue  # defined but never started
        secs.append(section(chain_dir, state))
    secs.sort(key=lambda x: (not x[1], -x[2]))  # running first, then most recent activity
    try:
        dd, dp = _dash()
        return dp.page(model or dd.build(ap_state_dir()), ''.join(s[0] for s in secs), mode, write_token)
    except Exception as e:  # pragma: no cover - never lose the page
        print(f'dashboard page: {e!r}', file=sys.stderr)
    ap_body, ap_live, ap_last = nightlane_section()
    secs = ([(ap_body, ap_live, ap_last)] if ap_body else []) + secs
    secs.sort(key=lambda x: (not x[1], -x[2]))
    return page([s[0] for s in secs], True)


def render(chain_dir, state):
    body, live, _ = section(chain_dir, state)
    return page([body], live)


def write(chain_dir, state):
    out = os.path.join(state, 'status.html')
    tmp = out + '.tmp'
    open(tmp, 'w').write(render(chain_dir, state))
    os.replace(tmp, out)
    return out


def write_data(out_dir, model=None):
    """status.json + status.js (window.__AP + __APV) next to index.html. Never breaks the page render."""
    try:
        _dash()[0].write(out_dir, ap_state_dir(), model=model)
    except Exception as e:  # pragma: no cover - the html page is still written
        print(f'dashboard data: {e!r}', file=sys.stderr)


def main():
    if '--all' in sys.argv:
        out_dir = config.dashboard_dir()
        os.makedirs(out_dir, exist_ok=True)
        out = os.path.join(out_dir, 'index.html')

        def write_all():
            model = None
            try:
                model = _dash()[0].build(ap_state_dir())  # one model for index.html and status.js
            except Exception as e:  # pragma: no cover
                print(f'dashboard model: {e!r}', file=sys.stderr)
            if model is not None:
                try:  # the static file hands off to the loopback server, where the buttons send
                    from nightlane import dashboard_serve
                    model['live_url'] = dashboard_serve.live_url()
                except Exception as e:  # pragma: no cover
                    print(f'dashboard live url: {e!r}', file=sys.stderr)
            open(out + '.tmp', 'w').write(render_all(model))
            os.replace(out + '.tmp', out)
            write_data(out_dir, model)

        write_all()
        if '--while' in sys.argv:
            state = os.path.expanduser(sys.argv[sys.argv.index('--while') + 1])
            while lock_pid(state):
                time.sleep(30)
                write_all()
            write_all()
        print(out)
        return
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(2)
    chain_dir, state = os.path.abspath(sys.argv[1]), os.path.expanduser(sys.argv[2])
    out = write(chain_dir, state)
    if '--loop' in sys.argv:
        while lock_pid(state):
            time.sleep(30)
            write(chain_dir, state)
        write(chain_dir, state)
    print(out)


if __name__ == '__main__':
    main()
