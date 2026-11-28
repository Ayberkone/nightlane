"""U12 morning report: what happened in each lane, verified numbers apart from claimed ones.

`autopilot.py report [--since 12h] [--telegram] [--lang tr|en]` prints it; the supervisor sends it once (Turkish,
one Telegram message) when every lane has finished and nothing is pending (see autopilot_supervisor.morning_report).

VERIFIED = read from git (commits since start_sha, diffstat, ticked units whose `done: <sha>` is one of those
commits) and from the transcripts (tokens, measured by the Stop hook). CLAIMED = what the lane wrote itself (ticks in
the goal file, the progress file's Result/Next). Stdlib only, read-only, never raises on one broken lane.
"""
import datetime as dt
import glob
import json
import os
import re
import time

from autopilot import core as ap
from autopilot import goalfile
from autopilot import i18n

LIVE = ('running', 'stalled', 'paused')
HELD = ('blocked', 'quarantined')
TG_MAX = 3900  # Telegram caps a message at 4096 chars

# v3 U38: the words live in i18n.STRINGS ('report.*'); WORDS stays as the {lang: {word: template}} view of them.
WORDS = {lg: {k[len('report.'):]: v for k, v in table.items() if k.startswith('report.')}
         for lg, table in i18n.STRINGS.items()}
ICON = {'done': '✅', 'owner': '❓', 'budget': '⌛', 'spendcap': '💸', 'stopped': '■', 'noprog': '⚠️', 'doneopen': '⚠️', 'doneunproven': '⚠️', 'running': '▶️',
        'stalled': '⚠️', 'paused': '⏸', 'blocked': '⛔', 'quarantined': '⛔', 'ended': '•'}


MONTHS = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')


def stamp(d, tr=False):
    """The header time: `28.11 03:20` in Turkish, `Nov 28 03:20` in English (no locale dependence, U12)."""
    return f'{d:%d.%m %H:%M}' if tr else f'{MONTHS[d.month - 1]} {d.day} {d:%H:%M}'


def _epoch(iso):
    if isinstance(iso, (int, float)):
        return float(iso)
    try:
        return dt.datetime.fromisoformat(str(iso)).timestamp()
    except (TypeError, ValueError):
        return None


def lane_files(d):
    out = []
    for f in glob.glob(os.path.join(d, '*.json')):
        try:
            with open(f) as fh:
                st = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(st, dict) and 'status' in st and 'goal' in st:
            out.append((os.path.basename(f)[:-5], st, os.path.getmtime(f)))
    return out


def verdict(st, g):
    """(key, fmt args) — the one-line outcome of the lane."""
    status, why = st.get('status'), str(st.get('finished_reason') or '')
    if status in LIVE:
        return status if status != 'running' else 'running', {'c': st.get('cycle'), 'm': st.get('max_cycles')}
    if status in HELD:
        info = st.get(status) or {}
        return status, {'why': info.get('error') or info.get('reason') or status}
    if g['open'] and not g['actionable'] and g['blocked']:
        return 'owner', {'n': len(g['owner_questions']) or g['blocked']}
    if why.startswith('model reported DONE'):
        return ('done', {'n': g['total']}) if not g['open'] else ('doneopen', {'n': g['open']})
    if why == 'stopped by command':
        return 'stopped', {}
    if why.startswith('no progress'):
        return 'noprog', {}
    if why.startswith(ap.BUDGET_PREFIX):  # v3 U32: a spend cap, said as such even when every unit is closed
        return 'spendcap', {'why': why[len(ap.BUDGET_PREFIX):].lstrip(': ') or '?', 'n': g['open']}
    if g['open']:
        return 'budget', {'why': why or '?', 'n': g['open']}
    return ('done', {'n': g['total']}) if g['total'] else ('ended', {'why': why or '?'})


def tok_sum(t):
    if not isinstance(t, dict):
        return None
    n = 0
    for side in ('main', 'side'):
        n += sum(v for k, v in (t.get(side) or {}).items()
                 if k in ('input', 'output', 'cache_create') and isinstance(v, (int, float)))
    return n


def lane_report(s, st):
    g = goalfile.parse_goal(st.get('goal')) or goalfile.parse_goal_text('')
    p = goalfile.parse_progress(st.get('progress')) or goalfile.parse_progress_text('')
    repo, start = st.get('repo'), st.get('start_sha')
    rows = diff = None
    if repo and start and os.path.isdir(repo):
        try:
            rows, diff = ap.commits_since(repo, start), ap.diff_shortstat(repo, start)
        except Exception:
            rows = diff = None
    shas = [r['sha'] for r in rows or []]
    ticked = [u for u in g['units'] if u['done']]
    proven = [u['id'] or u['title'][:40] for u in ticked
              if u['sha'] and any(x.startswith(u['sha'].lower()) for x in shas)]
    start_units = st.get('start_units')
    n_ticked = g['done'] - start_units if isinstance(start_units, int) else None
    # claimed units of this run: the last n_ticked ticked units (goal order) that git does not prove
    run_ticked = [u['id'] or u['title'][:40] for u in ticked][-n_ticked:] if n_ticked and n_ticked > 0 else []
    key, args = verdict(st, g)
    unproven = [u for u in run_ticked if u not in proven] if rows is not None else run_ticked
    if key == 'done' and rows is not None and unproven:  # a green tick over a claim git cannot see would be a lie
        key, args = 'doneunproven', {'n': len(unproven)}
    questions = [f"{q['id'] or '?'}: {q['question']}" for q in g['owner_questions']] + list(p['asks'])
    by_sha = {r['sha']: r for r in rows or []}
    run_units = []  # v3 U36: one row per unit ticked this run, for the PR body's table
    for u in ticked:
        name = u['id'] or u['title'][:40]
        if name not in run_ticked:
            continue
        hit = next((r for x, r in by_sha.items() if u['sha'] and x.startswith(u['sha'].lower())), None)
        run_units.append({'id': u['id'], 'title': u['title'], 'sha': u['sha'],
                          'status': 'VERIFIED' if name in proven else 'CLAIMED',
                          'commit': {'sha': hit['sha'], 'subject': hit['subject']} if hit else None})
    last = p['entries'][-1] if p['entries'] else {}
    return {
        'surface': s, 'goal_name': os.path.basename(str(st.get('goal') or '?')), 'status': st.get('status'),
        'verdict': key, 'verdict_args': args, 'cycle': st.get('cycle'), 'finished_at': st.get('finished_at'),
        'verified': {'git': rows is not None, 'commits': len(rows) if rows is not None else None,
                     'diffstat': {k: v for k, v in diff.items() if k != 'raw'} if diff else None,
                     'units': proven, 'tokens': tok_sum(st.get('tokens'))},
        'spend': ap.spend(st),
        'agents': agents_of(st),
        'claimed': {'units_ticked': n_ticked, 'done': g['done'], 'total': g['total'],
                    'unproven': unproven, 'units': run_units,
                    'result': last.get('result') or ''},
        'branch': st.get('branch'), 'worktree': st.get('worktree'),
        'repo': repo, 'start_sha': start,
        'commits': [{'sha': r['sha'], 'subject': r['subject']} for r in rows] if rows is not None else None,
        'questions': questions, 'next': (g['ready'][0] if g['ready'] else None), 'next_text': p['next'],
    }


def build(state_dir=None, since=12 * 3600, at=None):
    d, at = state_dir or ap.STATE_DIR, at or time.time()
    out = []
    for s, st, mtime in lane_files(d):
        recent = max(_epoch(st.get('finished_at')) or 0, _epoch(st.get('started')) or 0, st.get('heartbeat') or 0,
                     mtime if st.get('status') in LIVE + HELD else 0)
        if st.get('status') not in LIVE + HELD and at - recent > since:
            continue
        try:
            out.append(lane_report(s, st))
        except Exception:
            continue
    order = {'blocked': 0, 'quarantined': 0, 'owner': 1, 'stalled': 1, 'doneopen': 2, 'doneunproven': 2, 'noprog': 2, 'spendcap': 3, 'budget': 3,
             'running': 4, 'paused': 4, 'stopped': 5, 'ended': 5, 'done': 6}
    out.sort(key=lambda r: (order.get(r['verdict'], 5), r['goal_name']))
    return out


def spend_text(sp):
    """'1.2M / 2.0M tokens · $1.23 / $5.00' for a lane with a cap or a price; '' otherwise (v3 U32)."""
    if not isinstance(sp, dict):
        return ''
    bits = []
    if sp.get('max_tokens'):
        bits.append(f"{ap.fmt_tokens(sp.get('tokens'))} / {ap.fmt_tokens(sp['max_tokens'])} tokens")
    if sp.get('cost_usd') or sp.get('max_cost_usd'):
        cost = f"${float(sp.get('cost_usd') or 0):.2f}"
        n = sp.get('unpriced') or 0  # v3 U39: cycles on an agent without a price (codex, gemini)
        bits.append(cost + (f" / ${float(sp['max_cost_usd']):.2f}" if sp.get('max_cost_usd') else '')
                    + (f" (+{n} unpriced cycle{'' if n == 1 else 's'})" if n else ''))
    return ' · '.join(bits)


def agents_of(st):
    """[(agent, cycles, fallback?)] in first-seen order from the cycle facts (v3 U33); [] for a lane whose cycles
    do not say (a tab lane, an old state)."""
    seen = {}
    for c in st.get('cycles') or []:
        if isinstance(c, dict) and c.get('agent'):
            n, fb = seen.get(c['agent'], (0, False))
            seen[c['agent']] = (n + 1, fb or bool(c.get('fallback')))
    return [(a, n, fb) for a, (n, fb) in seen.items()]


def agents_text(rows, w):
    """'claude ×3 · codex ×1 (fallback)' when more than one agent ran or a fallback did; '' otherwise."""
    if not rows or (len(rows) == 1 and not rows[0][2]):
        return ''
    return ' · '.join(f"{a} ×{n}" + (f" ({w['fb']})" if fb else '') for a, n, fb in rows)


def _fmt_num(n):
    return f'{n / 1e6:.1f}M' if n >= 1e6 else f'{n / 1e3:.0f}k' if n >= 1e3 else str(n)


def default_lang():
    return ap.config.lang() if ap.config else 'en'


def render(reports, lang=None, at=None):
    w = WORDS.get(lang or default_lang()) or WORDS['en']
    at = at or time.time()
    lines = [f"{w['title']} · {stamp(dt.datetime.fromtimestamp(at), w is WORDS['tr'])}"]
    if not reports:
        return '\n'.join(lines + [w['none']])
    for r in reports:
        v, c = r['verified'], r['claimed']
        lines.append('')
        lines.append(f"{ICON.get(r['verdict'], '•')} {r['goal_name']} — {w[r['verdict']].format(**r['verdict_args'])}")
        if r.get('worktree'):  # v3 U19b: the work sits on a lane branch, not in your checkout
            lines.append(f"  ⎇ {w['branch']} {r.get('branch') or '?'} · {w['wt']} {r['worktree']}")
        if v['git']:
            bits = [w['commits'].format(n=v['commits'])]
            if v['diffstat']:
                ds = v['diffstat']
                bits.append(f"{ds['files']} files +{ds['insertions']}/-{ds['deletions']}")
            bits.append(w['units_v'].format(u=', '.join(v['units'])) if v['units'] else w['units_none'])
        else:
            bits = [w['nogit']]
        if v['tokens']:
            bits.append(w['tokens'].format(t=_fmt_num(v['tokens'])))
        lines.append(f"  {w['verified']}: " + ' · '.join(bits))
        sp = spend_text(r.get('spend'))
        if sp:
            lines.append('  ' + w['spend'].format(s=sp))
        ag = agents_text(r.get('agents'), w)
        if ag:
            lines.append('  ' + w['agents'].format(a=ag))
        cl = []
        if c['units_ticked'] is not None:
            cl.append(w['ticked'].format(n=c['units_ticked'], d=c['done'], t=c['total']))
        else:
            cl.append(f"{c['done']}/{c['total']}")
        if c['unproven']:
            cl.append(w['unproven'].format(u=', '.join(c['unproven'])))
        if c['result']:
            cl.append(w['result'].format(r=c['result'][:160]))
        lines.append(f"  {w['claimed']}: " + ' · '.join(cl))
        if r['questions']:
            lines.append(f"  ❓ {w['questions']}:")
            lines += [f'   - {q[:200]}' for q in r['questions'][:5]]
        nxt = r['next_text'] or r['next']
        if nxt and r['verdict'] != 'done':
            lines.append('  → ' + w['next'].format(n=nxt[:200]))
    return '\n'.join(lines)


PR_VERDICT = {'done': 'done', 'owner': 'waiting on you', 'budget': 'budget ended', 'spendcap': 'spend cap reached',
              'stopped': 'stopped by command', 'noprog': 'stopped: no progress', 'doneopen': 'said DONE with units open',
              'doneunproven': 'all ticked, some not proven', 'running': 'still running', 'stalled': 'stalled',
              'paused': 'paused', 'blocked': 'blocked', 'quarantined': 'quarantined', 'ended': 'ended'}


def _md(text):
    """One Markdown table cell or inline text: no pipes or newlines breaking the row."""
    return str(text).replace('\\', '\\\\').replace('|', '\\|').replace('\r', ' ').replace('\n', ' ').strip()


def pick(reports, lane):
    """The reports for --lane: a surface, a goal file name (with or without .md), or a branch; all when None."""
    if not lane:
        return reports
    low = lane.lower()
    return [r for r in reports if low in (str(r['surface']).lower(), r['goal_name'].lower(),
                                          r['goal_name'].lower().rsplit('.md', 1)[0], str(r.get('branch') or '').lower())]


def render_pr_body(reports, at=None):
    """The morning report as a GitHub PR description (v3 U36): per lane a headline, the lane's branch, a
    VERIFIED/CLAIMED table of the units ticked in this run, what needs you, and the commits. English only (a PR is
    read by the whole team); GitHub-flavoured Markdown, no HTML beyond <details>."""
    at = at or time.time()
    if not reports:
        return ('## autopilot report\n\nNo lanes ran in this window.\n\n'
                '<sub>Generated by `autopilot report --pr-body`.</sub>\n')
    out = []
    for r in reports:
        v, c = r['verified'], r['claimed']
        units = c.get('units') or []
        n_ok = sum(u['status'] == 'VERIFIED' for u in units)
        head = f"## autopilot: {_md(r['goal_name'])} — {PR_VERDICT.get(r['verdict'], r['verdict'])}"
        out += [head, '']
        facts = []
        if r.get('branch'):
            facts.append(f"Branch `{_md(r['branch'])}`")
        if v['git']:
            facts.append(f"{v['commits']} commit(s)")
            if v['diffstat']:
                ds = v['diffstat']
                facts.append(f"{ds['files']} files +{ds['insertions']}/-{ds['deletions']}")
        else:
            facts.append('no git facts (the lane recorded no start commit)')
        facts.append(f"units {c['done']}/{c['total']} ticked")
        if v['tokens']:
            facts.append(f"{_fmt_num(v['tokens'])} tokens")
        sp = spend_text(r.get('spend'))
        if sp:
            facts.append(sp)
        ag = agents_text(r.get('agents'), WORDS['en'])
        if ag:
            facts.append('agents ' + ag)
        out += [' · '.join(facts), '']
        if units:
            mark = ':white_check_mark:' if n_ok == len(units) else ':warning:'
            out += [f'{mark} **{n_ok}/{len(units)} unit(s) ticked in this run are proven by git.**', '',
                    '| | Unit | Status | Commit |', '|---|---|---|---|']
            for u in units:
                icon = ':white_check_mark:' if u['status'] == 'VERIFIED' else ':x:'
                title = re.sub(r'\s*[—–-]\s*$', '', goalfile.DONE_RE.sub('', u['title'])).strip() or u['title']
                if u['id'] and title.startswith(u['id']):
                    title = title[len(u['id']):].strip()
                name = _md(f"{u['id']} {title}" if u['id'] else title)[:90]
                if u['commit']:
                    commit = f"`{u['commit']['sha'][:7]}` {_md(u['commit']['subject'][:60])}"
                elif u['sha']:
                    commit = f"`{_md(u['sha'])}` (not a commit of this lane)"
                else:
                    commit = 'no `done: <sha>`'
                out.append(f"| {icon} | {name} | {u['status']} | {commit} |")
            out.append('')
        else:
            out += ['_No unit was ticked in this run._', '']
        needs = []
        if r['verdict'] in ('blocked', 'quarantined'):
            needs.append(f"The lane is {r['verdict']}: {_md(r['verdict_args'].get('why', ''))}")
        needs += [f"Question: {_md(q[:200])}" for q in r['questions'][:5]]
        unproven = [u for u in units if u['status'] == 'CLAIMED']
        if unproven:
            needs.append('Check the claimed unit(s) before merging: '
                         + ', '.join(_md(u['id'] or u['title'][:40]) for u in unproven))
        if r['verdict'] in ('stalled', 'noprog', 'doneopen'):
            needs.append(f"The lane {PR_VERDICT[r['verdict']]}; see the progress file.")
        out += ['### Needs you', '']
        out += [f'- {n}' for n in needs] if needs else ['Nothing. Review the diff as usual.']
        out.append('')
        nxt = r['next_text'] or r['next']
        if nxt and r['verdict'] != 'done':
            out += [f"**Next:** {_md(nxt[:200])}", '']
        if c['result']:
            out += [f"**Last result (claimed by the lane):** {_md(c['result'][:300])}", '']
        commits = r.get('commits') or []
        if commits:
            out += [f'<details><summary>{len(commits)} commit(s)</summary>', '']
            out += [f"- `{x['sha'][:7]}` {_md(x['subject'][:100])}" for x in commits[:50]]
            if len(commits) > 50:
                out.append(f'- … and {len(commits) - 50} more')
            out += ['', '</details>', '']
    out.append(f"<sub>Generated by `autopilot report --pr-body` · {stamp(dt.datetime.fromtimestamp(at))}. "
               'VERIFIED: the unit\'s `done: <sha>` is a commit of this lane. CLAIMED: ticked in the goal file, '
               'but git does not show it.</sub>')
    return '\n'.join(out) + '\n'


def clip(text, limit=TG_MAX, lang=None):
    if len(text) <= limit:
        return text
    w = WORDS.get(lang or default_lang()) or WORDS['en']
    keep, used = [], 0
    rows = text.split('\n')
    for i, line in enumerate(rows):
        if used + len(line) + 1 > limit - 40:
            keep.append(w['hidden'].format(n=len(rows) - i))
            break
        keep.append(line)
        used += len(line) + 1
    return '\n'.join(keep)


def send(text, lang=None):
    ap.notify(clip(text, lang=lang))
