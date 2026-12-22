"""U12 morning report: what happened in each lane, verified numbers apart from claimed ones.

`nightlane.py report [--since 12h] [--telegram] [--lang tr|en]` prints it; the supervisor sends it once (Turkish,
one Telegram message) when every lane has finished and nothing is pending (see nightlane_supervisor.morning_report).

VERIFIED = read from git (commits since start_sha, diffstat, ticked units whose `done: <sha>` is one of those
commits) and from the transcripts (tokens, measured by the Stop hook). CLAIMED = what the lane wrote itself (ticks in
the goal file, the progress file's Result/Next). Stdlib only, read-only, never raises on one broken lane.
"""
import datetime as dt
import glob
import json
import os
import re
import shutil
import textwrap
import time

from nightlane import core as ap
from nightlane import decide
from nightlane import goalfile
from nightlane import i18n
from nightlane import review
from nightlane import verify

LIVE = ('running', 'stalled', 'paused')
HELD = ('blocked', 'quarantined')
TG_MAX = 3900  # Telegram caps a message at 4096 chars

# The words live in i18n.STRINGS ('report.*'); WORDS stays as the {lang: {word: template}} view of them.
WORDS = {lg: {k[len('report.'):]: v for k, v in table.items() if k.startswith('report.')}
         for lg, table in i18n.STRINGS.items()}
ICON = {'goalmissing': '⚠️', 'rulesblocked': '⛔', 'done': '✅', 'owner': '❓', 'budget': '⌛', 'spendcap': '💸', 'weeklycap': '📅', 'stopped': '■', 'noprog': '⚠️', 'doneopen': '⚠️', 'openwork': '↺', 'landedopen': '⤵', 'landedgone': '⤵', 'parked': '⏳', 'doneunproven': '⚠️', 'running': '▶️',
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


def lane_key(st):
    """A lane is one (worktree, goal file, branch); every state file with the same three is a run of it."""
    where = str(st.get('worktree') or st.get('cwd') or st.get('repo') or '')
    goal = str(st.get('goal') or '')
    return (os.path.realpath(where) if where else '', os.path.realpath(goal) if goal else '',
            short_branch(st.get('branch')))


def fold_runs(files):
    """[(surface, state, mtime)] → [(surface, state, mtime, previous run ids)], one per lane. The newest run
    (by start) is the row; a running/held run is never hidden behind an ended one. Older runs fold into it."""
    groups = {}
    for f in files:
        groups.setdefault(lane_key(f[1]), []).append(f)
    out = []
    for runs in groups.values():
        runs.sort(key=lambda f: (f[1].get('status') in LIVE + HELD,
                                 _epoch(f[1].get('started')) or _epoch(f[1].get('finished_at')) or f[2], f[0]),
                  reverse=True)
        out.append(runs[0] + ([f[0] for f in runs[1:]],))
    return out


def verdict(st, g):
    """(key, fmt args) — the one-line outcome of the lane."""
    status, why = st.get('status'), decide.current_reason(st)  # a settled "needs you" is not said again
    if status in LIVE:
        return status if status != 'running' else 'running', {'c': st.get('cycle'), 'm': st.get('max_cycles')}
    if status in HELD:
        info = st.get(status) or {}
        return status, {'why': info.get('error') or info.get('reason') or status}
    if decide.landed(st) and g['open']:  # s63: what a landed lane left open is history, not a question
        head, more = decide.shown_ids(decide.open_ids(g), ' (+{n})')
        return 'landedopen', {'u': head, 'more': more}
    if g['open'] and not g['actionable'] and g['blocked']:
        if not g['owner_questions'] and g.get('rules_blocked'):  # rejected twice by nightlane's checks: not a question
            return 'rulesblocked', {'n': len(g['rules_blocked'])}
        if not (g['owner_questions'] or g.get('manager_questions')) and g.get('waits'):  # BLOCKED(wait) only
            w = g['waits']
            return 'parked', {'w': f"{w[0]['id']}: {w[0]['until']}", 'more': f' (+{len(w) - 1})' if len(w) > 1 else ''}
        return 'owner', {'n': len(g['owner_questions']) or g['blocked']}
    if why == 'blocked: needs --allow-push' and g['open']:  # said DONE, but stopped for want of a push
        return 'blocked', {'why': 'needs --allow-push'}
    if why.startswith('model reported DONE'):
        if not g['open']:
            return 'done', {'n': g['total']}
        if all(u['rejected'] for u in g['units'] if not u['done']):  # polish U1: the owner rejected it; just run it
            return 'openwork', {'n': g['open']}
        return 'doneopen', {'n': g['open']}
    if why == 'stopped by command':
        return 'stopped', {}
    if why.startswith('no progress'):
        return 'noprog', {}
    if why.startswith(ap.BUDGET_PREFIX):  # a spend cap, said as such even when every unit is closed
        return 'spendcap', {'why': why[len(ap.BUDGET_PREFIX):].lstrip(': ') or '?', 'n': g['open']}
    if why.startswith(ap.WEEKLY_PREFIX):  # the 7-day window passed the lane's cap
        m = re.search(r'(\d+) % of your week used \(cap (\d+) %\)', why)
        return 'weeklycap', {'used': m.group(1) if m else '?', 'cap': m.group(2) if m else '?', 'n': g['open']}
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


def proof(st, g, rows):
    """Which units of this run git proves (one answer for the report, the dashboard and status).

    rows = commits since the lane's start (None when git can't be read). A unit is proven when its `done: <sha>`
    is one of those commits. Units ticked this run are the last (done - start_units) ticked ones in goal order;
    the ones git does not prove are `unproven` (only claimed)."""
    shas = [r['sha'] for r in rows or []]
    ticked = [u for u in g['units'] if u['done']]
    # A tick with no `done: <sha>` is proven by exactly one commit of this run whose subject starts with its id
    matched = {}
    for u in ticked:
        if not u['sha'] and u['id']:
            hits = verify.subject_match(u['id'], rows)
            if len(hits) == 1:
                matched[u['id']] = hits[0]
    proven = [u['id'] or u['title'][:40] for u in ticked
              if (u['sha'] and any(x.startswith(u['sha'].lower()) for x in shas)) or u['id'] in matched]
    # a `done: <sha>` of a repo nested in the lane's folder (frontend/ in ~/app) is proven when that
    # repo has it and it was committed after the lane started (no shared history with the root to go by)
    nested = {}
    repo = st.get('repo')
    if rows is not None and repo and os.path.isdir(repo) and verify.sub_repos(repo):
        t0 = ap.iso_epoch(st['started']) if st.get('started') else None
        t0 = t0 or verify.commit_ts(repo, st.get('start_sha'))
        for u in ticked:
            name = u['id'] or u['title'][:40]
            if not u['sha'] or name in proven or not t0:
                continue
            ci = verify.find_commit(repo, u['sha'])
            if ci and ci['sub'] and ci['ts'] is not None and ci['ts'] >= t0:
                nested[name] = ci
                proven.append(name)
    start_units = st.get('start_units')
    n_ticked = g['done'] - start_units if isinstance(start_units, int) else None
    run_ticked = [u['id'] or u['title'][:40] for u in ticked][-n_ticked:] if n_ticked and n_ticked > 0 else []
    unproven = [u for u in run_ticked if u not in proven] if rows is not None else run_ticked
    sha_of = {u['id'] or u['title'][:40]: u['sha'] for u in ticked}
    return {'ticked': ticked, 'proven': proven, 'n_ticked': n_ticked, 'run_ticked': run_ticked,
            'unproven': unproven, 'unproven_sha': {u: sha_of.get(u) for u in unproven}, 'git': rows is not None,
            'matched': matched, 'nested': nested}


def repo_proven(st, claimed, cache=None):
    """The ticks of `claimed` that `nightlane verify` proves in the lane's own repo (core.lane_repo — the
    worktree, else the repo it started from or landed into — never the folder the command runs from).

    The run-only check (proof) reads just this run's commits in the lane's own folder. It misses work that is
    plainly in git: a lane landed by rebase or cherry-pick (new shas on the base), a worktree removed after
    landing, a second short run on the same goal, a sub-repo commit the root progress commit cites. One answer
    for the board, the morning report and the hand-off: what verify proves is not flagged. Cached per goal file
    version (cache['verify'], kept in the state dir between builds)."""
    goal = st.get('goal') if isinstance(st, dict) else None
    if not (claimed and goal and os.path.isfile(goal)):
        return set()
    cache = {} if cache is None else cache
    root = ap.lane_repo(st, goal)
    if not root:  # no repo is left (worktree removed after landing): the proof stands as it was at landing
        g = goalfile.parse_goal(goal) or goalfile.parse_goal_text('')
        return verify.landed_proven(st, [u['id'] or u['title'][:40] for u in g['units'] if u['done']]) & set(claimed)
    try:
        # 'w145|': answers kept by the older, looser rule (a sha on another branch was proven) are not reused
        key = 'w145|' + os.path.realpath(goal) + '|' + str(os.path.getmtime(goal))
    except OSError:
        return set()
    head = ap.head_sha(root) or ''
    known = cache.setdefault('verify', {})
    hit = known.get(key)
    # a proven tick stays proven; ticks still unproven are checked again once the repo has new commits
    if not (isinstance(hit, dict) and (hit.get('head') == head or set(claimed) <= set(hit.get('proven') or ()))):
        try:
            res = verify.audit(goal, root, st=st)  # the lane's own answer, as status and verify give it
        except Exception:
            res = {}
        g = goalfile.parse_goal(goal) or goalfile.parse_goal_text('')
        names = [u['id'] or u['title'][:40] for u in g['units'] if u['done']]
        rows = res.get('units') or []
        known.pop(key, None)  # re-insert: the newest entries are the ones kept
        known[key] = {'head': head, 'proven': [n for n, r in zip(names, rows) if r.get('status') == 'VERIFIED']
                      if len(rows) == len(names) else []}
        cache['verify_dirty'] = True
    return set(known[key]['proven']) & set(claimed)


def claims_settled(st):
    """True for a landed lane whose landing commit git has (in core.lane_repo). A squash or rebase landing leaves
    the lane's own shas behind, a hand-recorded landing has no `proven` list, a tick added after the finish is in
    none: such ticks stay CLAIMED on every screen (the proof as it stood at landing), but the work went in at that
    commit, so they are history (s63), never an "unverified" card, a "check" step or a "needs you"."""
    sha = verify.landed_sha(st)
    if not (sha and decide.landed(st)):
        return False
    root = ap.lane_repo(st, st.get('goal'))
    return bool(root) and verify.commit_ts(root, sha) is not None


def full_last(path):
    """The last progress entry's Result and the last **Next:** uncut (goalfile keeps 300 chars of each)."""
    text = goalfile.read_text(path) if path else None
    if not text:
        return None, None
    heads = goalfile.entry_heads(text)
    r = goalfile.RESULT_RE.search(text[heads[-1].end():]) if heads else None
    nx = goalfile.NEXT_RE.findall(text)
    return (goalfile.joined(r.group(1)) if r else None), (' '.join(nx[-1].split()) if nx else None)


def tests_of(s, st, state_dir=None):
    """(word key, args) for the lane's tests against its start baseline, or None without a baseline."""
    from nightlane import baseline
    if not st.get('baseline'):
        return None
    b, _ = baseline.read(dict(st), s, state_dir or ap.STATE_DIR)  # a copy: the report never writes lane state
    return baseline.tests_status(b, baseline.last_verify(st.get('progress')))


def run_unit_rows(st, pf, rows, proven, in_repo):
    """One row per unit ticked this run, for the PR body's table and the board (the board passes
    the proof it already has, so a lane is proven once per build).

    pf = proof(st, g, rows); proven = pf['proven'] plus the ticks of `in_repo` (repo_proven of pf['unproven'])."""
    repo = st.get('repo')
    ticked, run_ticked = pf['ticked'], pf['run_ticked']
    by_sha = {r['sha']: r for r in rows or []}
    run_units = []
    for u in ticked:
        name = u['id'] or u['title'][:40]
        if name not in run_ticked:
            continue
        msha = pf['matched'].get(u['id'])
        hit = (by_sha.get(msha) if msha else
               next((r for x, r in by_sha.items() if u['sha'] and x.startswith(u['sha'].lower())), None))
        sub = pf['nested'].get(name)
        if sub and not hit:
            hit = {'sha': sub['sha'], 'subject': sub['subject']}
        size = ap.commit_size(sub['repo'] if sub else repo, hit['sha']) if hit else None
        run_units.append({'id': u['id'], 'title': u['title'], 'sha': u['sha'],
                          'status': 'VERIFIED' if name in proven else 'CLAIMED',
                          'commit': {'sha': hit['sha'], 'subject': hit['subject']} if hit else None,
                          'size': size, 'repo': sub['sub'] if sub else None,
                          'show': (f"git -C {sub['sub']} show {hit['sha'][:7]}" if sub else f"git show {hit['sha'][:7]}")
                          if hit else None,
                          'missing': None if hit or name in in_repo else missing_text(u['sha'], rows is not None)})
    return run_units


def own_commits(st, rows):
    """(rows, from): the lane's own commits among `rows` (start..HEAD), and the commit its own diff starts at.
    A lane that merged its base mid-run has the other lanes' commits in start..HEAD (82 listed for one lane,
    17 Dec): own = not reachable from the base branch's tip as it is now, and no merge commit. (rows, None), the
    range as it was, when the base is unknown or gone, or HEAD is already in the base (merged, or run on it).
    `from` is None too when the base was not merged since the start: the diff then starts at start_sha, not at
    the fork point, which for a lane started a second time on its branch lies before the first run's commits."""
    repo = st.get('repo')
    base = st.get('base') or goalfile.goal_base(st.get('goal'))
    if rows is None or not base:
        return rows, None
    tip = ap.git_out(['rev-parse', '--verify', '-q', f'{base}^{{commit}}'], repo)
    head = ap.head_sha(repo)
    if not tip or not head or ap.git_out(['merge-base', '--is-ancestor', head, tip], repo) is not None:
        return rows, None
    mine = ap.git_out(['rev-list', '--no-merges', f'{tip}..{head}'], repo)
    if mine is None:
        return rows, None
    mine = set(mine.split())
    own_from = ap.git_out(['merge-base', tip, head], repo) or None
    start = st.get('start_sha')
    if own_from and start and ap.git_out(['merge-base', '--is-ancestor', own_from, start], repo) is not None:
        own_from = None  # no merge of the base since the start (a second run on the branch): the diff starts at start
    return [r for r in rows if r['sha'] in mine], own_from


def lane_report(s, st, state_dir=None):
    st = with_landed_copies(st, state_dir)  # a landed lane whose goal left with its worktree
    g = goalfile.parse_goal(st.get('goal')) or goalfile.parse_goal_text('')
    p = goalfile.parse_progress(st.get('progress')) or goalfile.parse_progress_text('')
    repo, start = st.get('repo'), st.get('start_sha')
    rows = diff = own = own_from = None
    if repo and start and os.path.isdir(repo):
        try:
            rows = ap.commits_since(repo, start)
            own, own_from = own_commits(st, rows)  # without what a merge of the base brought in
            diff = ap.diff_shortstat(repo, own_from or start)
        except Exception:
            rows = diff = own = own_from = None
    pf = proof(st, g, rows)
    ticked, proven, n_ticked, run_ticked, unproven = pf['ticked'], pf['proven'], pf['n_ticked'], pf['run_ticked'], pf['unproven']
    in_repo = repo_proven(st, unproven)  # a tick git proves in the lane's own repo is not "claimed"
    if in_repo:
        proven = proven + [u for u in unproven if u in in_repo]
        unproven = [u for u in unproven if u not in in_repo]
    key, args = verdict(st, g)
    settled = bool(unproven) and claims_settled(st)  # landed: what git can't prove is history, not a to-do
    if key == 'done' and rows is not None and unproven and not settled:  # a green tick over a claim git can't see
        key, args = 'doneunproven', {'n': len(unproven)}
    goal_missing = goal_gone(st.get('goal'))
    if goal_missing:  # with no goal file there are no units to count; "all 0 units closed" would be a lie
        # landed, goal and its copy gone with the worktree: status says landed and nothing waits on the owner (s63)
        key, args = ('landedgone' if decide.landed(st) else 'goalmissing'), {'p': verify.short_path(str(st.get('goal')))}
    questions = [f"{q['id'] or '?'}: {q['question']}" for q in g['owner_questions']] + [
        a for a in p['asks'] if not decide.settled_ask(st, a, p, g)]  # one settled another way is not asked again
    questions, manager_qs = goalfile.split_for_manager(questions, g, p, st.get('goal'))
    questions = [goalfile.ask_label(p, q, 'en') for q in questions]  # "(asked 4 times)"; render translates
    # s63: since d2e6992 an answer to a landed lane (or one whose worktree is gone) only records it; nothing waits
    if decide.questions_history(st):
        questions = []
    manager_qs = [goalfile.ask_label(p, q, 'en') for q in manager_qs]
    run_units = run_unit_rows(st, pf, rows, proven, in_repo)
    last = p['entries'][-1] if p['entries'] else {}
    full_result, full_next = full_last(st.get('progress'))
    out = {
        'surface': s, 'goal_name': os.path.basename(str(st.get('goal') or '?')), 'goal': st.get('goal'),
        'goal_missing': goal_missing, 'goal_copy': st.get('goal_copy'),
        'status': st.get('status'),
        'verdict': key, 'verdict_args': args, 'cycle': st.get('cycle'), 'finished_at': st.get('finished_at'),
        'verified': {'git': rows is not None or bool(in_repo), 'commits': len(own) if own is not None else None,
                     'diffstat': {k: v for k, v in diff.items() if k != 'raw'} if diff else None,
                     'units': proven, 'tokens': tok_sum(st.get('tokens'))},
        'spend': ap.spend(st),
        'agents': agents_of(st),
        'claimed': {'units_ticked': n_ticked, 'done': g['done'], 'total': g['total'],
                    'unproven': unproven, 'units': run_units, 'settled': settled,
                    'result': full_result or last.get('result') or ''},
        'branch': st.get('branch'), 'worktree': st.get('worktree'), 'landed': st.get('landed'),
        'repo': repo, 'start_sha': start, 'own_from': own_from,
        'commits': [{'sha': r['sha'], 'subject': r['subject']} for r in own] if own is not None else None,
        'questions': questions, 'next': (g['ready'][0] if g['ready'] else None), 'next_text': full_next or p['next'],
        'tests': tests_of(s, st, state_dir),
        'manager_questions': manager_qs,
        'decided': decide.decided(st.get('progress'), st.get('started')),
        'open_findings': review.open_lines(st),
    }
    if st.get('status') in LIVE:  # the supervisor marked the current reply as too long
        from nightlane import dashboard_data
        lt = dashboard_data.long_turn(state_dir or ap.STATE_DIR, s, st, time.time())
        out['stuck_min'] = lt['min'] if lt and lt.get('alert', True) else None
        out['busy'] = lt if lt and not lt.get('alert', True) else None  # tests still running
    one_result(out, s, st, state_dir, rows is not None)
    return out


# ---------------------------------------------------------------- One result per lane
UNIT_HEAD_RE = re.compile(r'^\s*((?:U|R)\d+(?:[a-z]\d*)*)\b[:\s]')
FILES_SHOWN = 10
DOC_LAG_SHOWN = 3  # 'docs?' hint lines before '+N more'


def run_events(state_dir, s, started):
    """This run's lines of <surface>.events.jsonl (ts at or after the lane's start); [] when there are none."""
    path = os.path.join(state_dir or ap.STATE_DIR, f'{s}.events.jsonl')
    since = _epoch(started) or 0
    out = []
    try:
        with open(path, errors='replace') as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if isinstance(e, dict) and (e.get('ts') or 0) >= since:
                    out.append(e)
    except OSError:
        return []
    return out


def changed_files(repo, start):
    """The file names start..HEAD changed; None when git can't tell."""
    if not (repo and start and os.path.isdir(repo)):
        return None
    raw = ap.git_out(['diff', '--name-only', f'{start}..HEAD'], repo)
    return None if raw is None else [x for x in raw.splitlines() if x.strip()]


def goal_verify_all(goal):
    text = goalfile.read_text(goal) if goal and os.path.isfile(str(goal)) else None
    m = goalfile.VERIFY_ALL_RE.search(text or '')
    return m.group(1).strip() if m else None


def outcome(r):
    """(key, args) of the verdict line: ready to merge / needs you: <why> / partial: N of M units / still running."""
    c = r['claimed']
    if r.get('status') in LIVE:
        if r.get('stuck_min') is not None:
            return 'r_needs_stuck', {'min': r['stuck_min']}
        return 'r_running', {}
    if r['questions']:
        q = r['questions'][0] + (f" (+{len(r['questions']) - 1})" if len(r['questions']) > 1 else '')
        return 'r_needs_q', {'q': q}
    if r.get('goal_missing'):  # a landed lane's goal left with its worktree: history, not a to-do
        return ('r_landed', {}) if decide.landed(r) else ('r_needs_goal', {})
    if r['verdict'] in HELD:
        return 'r_needs_held', {'v': r['verdict'], 'why': r['verdict_args'].get('why', '')}
    if c['unproven'] and not c.get('settled'):
        return 'r_needs_check', {'u': ', '.join(c['unproven'])}
    # a review finding left open: never "ready to merge"; once landed it is history, listed under its ⚠ block (s63)
    if r.get('open_findings') and not decide.landed(r):
        f = r['open_findings']
        return 'r_needs_review', {'n': len(f), 'f': f[0]}
    if r.get('tests') and r['tests'][0] == 'tests_new':
        return 'r_needs_tests', {'ids': r['tests'][1].get('ids', '')}
    if c['total'] and c['done'] >= c['total']:
        return 'r_ready', {}
    return 'r_partial', {'n': c['done'], 'm': c['total']}


def land_cmd(r):
    return 'nightlane land ' + (short_branch(r['branch']) if r.get('worktree') and r.get('branch') else _goal_arg(r))


def throw_cmd(r):
    """The exact command that drops the lane's work: its worktree and branch, else a reset to its start commit."""
    if r.get('worktree') and r.get('branch'):
        return f"git worktree remove --force {r['worktree']} && git branch -D {r['branch']}"
    if r.get('start_sha'):
        return f"git -C {r.get('repo') or '.'} reset --hard {str(r['start_sha'])[:7]}"
    return None


def verify_all_tests(rules):
    """The tests line from nightlane's own Verify-all checks, counted per unit (a retried unit is
    one unit), and a unit whose last check passed is not reported as failing. None when no check ran Verify-all."""
    last, ever = {}, set()
    for i, d in enumerate(rules):
        m = re.search(r'\bverify-all (ok|failed)\b', d)
        if not m:
            continue
        head = UNIT_HEAD_RE.match(d)
        key = head[1] if head else f'#{i}'
        last[key] = m[1]
        if m[1] == 'failed':
            ever.add(key)
    if not last:
        return None
    n, still = len(last), sum(1 for v in last.values() if v == 'failed')
    if still:
        return 'tests_rules_failed', {'f': still, 'n': n}
    if ever:
        return 'tests_rules_recovered', {'f': len(ever), 'n': n}
    return 'tests_rules', {'n': n}


# A tests line that only says "fine": with no finished baseline and no full pass, nothing nightlane ran backs it
# (the 16-17 Dec skips read `verify-all ok`); a line that names failures stays.
UNPROVEN_OVER = ('tests_notrun', 'tests_ok', 'tests_clean', 'tests_rules')


def _va_unproven(st, s, state_dir):
    from nightlane import rules  # lazily, as _doc_lag
    return rules.verify_all_unproven(st, s, state_dir or ap.STATE_DIR)


def one_result(out, s, st, state_dir, git_ok):
    """Adds the U4 fields to a lane report: outcome, changed files, rules checks per unit, review, how to try it."""
    ev = run_events(state_dir, s, st.get('started'))
    rules = [str(e.get('detail') or '') for e in ev if e.get('kind') == 'rules']
    drifts = [str(e.get('detail') or '') for e in ev if e.get('kind') == 'drift']
    ids = {u['id'] for u in out['claimed']['units'] if u['id']}
    for u in out['claimed']['units']:
        u['rules'] = [d for d in rules + drifts if u['id'] and (UNIT_HEAD_RE.match(d) or [None, None])[1] == u['id']]
    out['rules_other'] = [d for d in rules if not (UNIT_HEAD_RE.match(d) and UNIT_HEAD_RE.match(d)[1] in ids)]
    if out.get('tests') and out['tests'][0] == 'tests_notrun':  # nightlane's own per-unit Verify-all counts
        out['tests'] = verify_all_tests(rules) or out['tests']
    if (not out.get('tests') or out['tests'][0] in UNPROVEN_OVER) and _va_unproven(st, s, state_dir):
        out['tests'] = ('tests_unproven', {})  # the baseline never finished and no full run passed: nothing is known
    reviews = [str(e.get('detail') or '') for e in ev if e.get('kind') == 'review']
    out['review'] = reviews[-1] if reviews else None
    out['files'] = changed_files(out['repo'], out.get('own_from') or out['start_sha']) if git_ok else None
    out['doc_lag'] = _doc_lag(out['repo'], out['files'])
    out['verify_all'] = goal_verify_all(out['goal'])
    out['try_dir'] = out.get('worktree') or out['repo']
    out['outcome'], out['outcome_args'] = outcome(out)
    out['land'] = land_cmd(out)
    out['throw'] = throw_cmd(out)
    first = next((u['id'] for u in out['claimed']['units'] if u['id']), None)
    out['redo'] = f"nightlane reject {_goal_arg(out)} {first} --note '<why>'" if first else None


def outcome_text(r, lang=None):
    w = WORDS.get(lang or default_lang()) or WORDS['en']
    text = w[r['outcome']].format(**r['outcome_args'])
    if r['outcome'] == 'r_running' and r.get('busy'):  # `still running · running tests for N min`
        from nightlane import dashboard_data
        text += ' · ' + dashboard_data.long_turn_words(r['busy'], 'tr' if w is WORDS.get('tr') else 'en')
    return i18n.singular(text) if w is WORDS['en'] else text


OUTCOME_ICON = {'r_ready': '✅', 'r_partial': '◐', 'r_running': '▶️', 'r_landed': '⤵'}


def end_line(s, st, lang=None, state_dir=None):
    """The lane-end notification's first line: '<goal>: ready to merge'."""
    r = lane_report(s, st, state_dir)
    return f"{OUTCOME_ICON.get(r['outcome'], '❓')} {r['goal_name']}: {outcome_text(r, lang)}"


def files_text(files, limit=FILES_SHOWN):
    shown = ', '.join(files[:limit])
    return shown + (f' … +{len(files) - limit}' if len(files) > limit else '')


def _doc_lag(repo, files):
    from nightlane import rules  # lazily: rules imports worktree/baseline, which a report rarely needs
    return rules.doc_lag(repo, files) if files else []


def doc_lag_text(c, docs, w):
    return w['r_doc_lag'].format(c=c, docs=', '.join(docs[:2]) + (f' (+{len(docs) - 2})' if len(docs) > 2 else ''))


def doc_lag_lines(r, w, width):
    """'docs? app/x.py changed; docs/x.md names it and did not' — a hint, never a verdict."""
    lag = r.get('doc_lag') or []
    out = []
    for c, docs in lag[:DOC_LAG_SHOWN]:
        out += wrap(doc_lag_text(c, docs, w), width, first='  ', rest='    ')
    if len(lag) > DOC_LAG_SHOWN:
        out += wrap(w['r_doc_lag_more'].format(n=len(lag) - DOC_LAG_SHOWN), width, first='  ', rest='    ')
    return out


def result_tail(r, w, lang, width):
    """Docs hint and review, then how to try it and the land / throw-away lines, for a lane that has ended."""
    out = doc_lag_lines(r, w, width)
    if r.get('review'):
        out += wrap(w['r_review'].format(d=r['review']), width, first='  ', rest='    ')
    if r.get('status') in LIVE or (isinstance(r.get('landed'), dict) and r['landed'].get('into')):
        return out
    if r.get('try_dir'):
        out.append('  ' + w['r_try'])
        out.append(f"    cd {r['try_dir']}")
        if r.get('verify_all'):
            out.append(f"    {r['verify_all']}")
    if r.get('outcome') == 'r_ready':  # never offer to land a blocked / partial lane
        out.append('  ' + w['r_land'].format(cmd=r['land']))
    if r.get('throw'):
        out.append('  ' + w['r_throw'].format(cmd=r['throw']))
    if r.get('redo') and r['outcome'] != 'r_ready':
        out.append('  ' + w['r_redo'].format(cmd=r['redo']))
    return out


def goal_gone(goal):
    """The lane names a goal file that is no longer there (moved or deleted after it ran)."""
    return bool(goal) and not os.path.isfile(str(goal))


def landed_copy(st, key='goal', state_dir=None):
    """The copy `nightlane land` archived of a landed lane's goal (or progress) file that is gone from its
    repo: `<state>/landed/<repo name>/<file name>` (or the `land_archive` folder), for the repo it landed into, else
    the repo it ran in. None when the file is still there, the lane never landed, or no copy is found."""
    path = st.get(key) if isinstance(st, dict) else None
    landed = st.get('landed') if isinstance(st, dict) and isinstance(st.get('landed'), dict) else {}
    if not path or os.path.isfile(str(path)) or not landed.get('into'):
        return None
    name = os.path.basename(str(path))
    launch = st.get('launch') if isinstance(st.get('launch'), dict) else {}
    repos = [r for r in (landed.get('repo'), st.get('repo'), launch.get('cwd')) if isinstance(r, str) and r]
    dirs = [os.path.join(state_dir or ap.STATE_DIR, 'landed', os.path.basename(os.path.normpath(r))) for r in repos]
    try:
        from nightlane import land
        if land.config.get('NIGHTLANE_LAND_ARCHIVE'):
            dirs += [land.archive_dir(r) for r in repos]
    except Exception:
        pass
    for d in dirs:
        f = os.path.join(d, name)
        if os.path.isfile(f):
            return f
    return None


def with_landed_copies(st, state_dir=None):
    """The lane's record with a gone goal/progress path read from its landed copy (the record on disk is not
    changed); `goal_copy` names the copy used. The record itself when there is nothing to swap."""
    swap = {k: landed_copy(st, k, state_dir) for k in ('goal', 'progress')}
    swap = {k: v for k, v in swap.items() if v}
    if 'goal' not in swap:
        return st
    return dict(st, goal_copy=swap['goal'], **swap)


def log_cmd(r):
    """The command that lists all of a lane's commits: `git log <branch>`, else from its start commit."""
    if r.get('branch'):
        return 'git log ' + r['branch']
    return f"git log {str(r.get('start_sha') or '')[:7]}..HEAD" if r.get('start_sha') else 'git log'


def commit_rows(r, w):
    """The lane's commits, at most ROWS_MAX, then '… and N more (git log <branch>)'."""
    commits = r.get('commits') or []
    out = [f"  · {x['sha'][:7]} {verify.clip(x['subject'], 80)}" for x in commits[:ROWS_MAX]]
    if len(commits) > ROWS_MAX:
        out.append('  ' + w['more'].format(n=len(commits) - ROWS_MAX, cmd=log_cmd(r)))
    return out


def missing_text(sha, git=True):
    """What a CLAIMED unit lacks, in plain words."""
    if not sha:
        return 'the tick names no commit'
    return f'{sha} is not a commit of this run' if git else f'git could not be read to check {sha}'


def size_text(sz, w):
    """'+12/-3, 2 files'; '' when unknown."""
    if not sz:
        return ''
    files = w['file' if sz['files'] == 1 else 'files'].format(n=sz['files'])
    return w['size'].format(i=sz['insertions'], d=sz['deletions'], f=files)


ROWS_MAX = 10


DRIFT_RE = re.compile(r'^\s*(?:U|R)\d+(?:[a-z]\d*)*\s+drift:\s*(.*)$')


def rules_line(d, w):
    """One per-unit `rules` event as a report line; a drift event reads `drift: …`."""
    m = DRIFT_RE.match(d)
    return w['r_drift'].format(d=verify.clip(m.group(1), 160)) if m else w['r_rules'].format(d=verify.clip(d, 160))


def unit_rows(r, w):
    """One line per unit ticked this run, at most ROWS_MAX, then '… and N more (nightlane verify <goal>)'."""
    units, cmd, out = r['claimed'].get('units') or [], verify_cmd(r), []
    ld = verify.landed_sha(r)
    for u in units[:ROWS_MAX]:
        name = u['id'] or u['title'][:40]
        if u['status'] == 'VERIFIED' and not u['commit']:
            # Proven by `nightlane verify` in the lane's repo, or at landing: never a ✗ row under a ✓ count
            bits = [f"  ✓ {name} VERIFIED" + (f" {u['sha'][:7]}" if u['sha'] else ''),
                    w['atlanding'].format(s=ld[:7]) if ld else '']
        elif u['status'] == 'VERIFIED' and u['commit']:
            bits = [f"  ✓ {name} VERIFIED {u['commit']['sha'][:7]} {verify.clip(u['commit']['subject'], 60)}"]
            sz = size_text(u.get('size'), w)
            if sz:
                bits.append(sz)
            bits.append(u['show'])
        else:
            why = (w['notours'].format(sha=u['sha']) if u['sha'] and r['verified']['git']
                   else w['nosha'] if not u['sha'] else u.get('missing') or '')
            bits = [f'  ✗ {name} CLAIMED', why, cmd]
        out.append(' · '.join(b for b in bits if b))
        out += ['      ' + rules_line(d, w) for d in u.get('rules') or []]
    if len(units) > ROWS_MAX:
        out.append('  ' + w['more'].format(n=len(units) - ROWS_MAX, cmd=cmd))
    return out


def build(state_dir=None, since=12 * 3600, at=None, lane=None):
    """The report rows of the window's lanes. `lane` (report --lane) = only the lanes `pick` keeps: they alone are
    built (lane_report audits git), on their cheap fields; their headings still tell apart every lane of the window."""
    d, at = state_dir or ap.STATE_DIR, at or time.time()
    out, shown = [], []
    for s, st, mtime in lane_files(d):
        landed = st.get('landed') if isinstance(st.get('landed'), dict) else {}
        recent = max(_epoch(st.get('finished_at')) or 0, _epoch(st.get('started')) or 0, st.get('heartbeat') or 0,
                     _epoch(landed.get('at')) or 0,
                     mtime if st.get('status') in LIVE + HELD else 0)
        if st.get('status') not in LIVE + HELD and at - recent > since:
            continue
        shown.append((s, st, mtime))
    folded, titles = fold_runs(shown), None
    if lane:  # report --lane: pick on the cheap fields, so the lanes it drops are never built
        cheap = [(s, os.path.basename(str(st.get('goal') or '?')), st.get('branch')) for s, st, _, _ in folded]
        titles = dict(zip((c[0] for c in cheap), tell_apart([(n, b, s) for s, n, b in cheap])))
        folded = [f for f, c in zip(folded, cheap) if picked(lane, *c)]
    for s, st, mtime, previous in folded:
        try:
            out.append(dict(lane_report(s, st, d), previous_runs=previous))
        except Exception:
            continue
    order = {'goalmissing': 2, 'blocked': 0, 'quarantined': 0, 'owner': 1, 'rulesblocked': 1, 'stalled': 1, 'doneopen': 2, 'doneunproven': 2, 'noprog': 2, 'spendcap': 3, 'weeklycap': 3, 'budget': 3,
             'running': 4, 'paused': 4, 'stopped': 5, 'ended': 5, 'parked': 5, 'landedopen': 6, 'landedgone': 6, 'done': 6}
    out.sort(key=lambda r: (order.get(r['verdict'], 5), r['goal_name']))
    for r, t in zip(out, tell_apart([(r['goal_name'], r.get('branch'), r['surface']) for r in out])):
        r['title'] = titles.get(r['surface'], t) if titles else t
    return out


def short_branch(branch):
    """'nightlane/fix-morning' → 'fix-morning' (the prefix every lane branch shares says nothing)."""
    return re.sub(r'^nightlane/', '', str(branch or '').strip())


def tell_apart(items):
    """Headings for (name, branch, surface) rows. A name more than one row shares gets its branch added,
    `NIGHTLANE-x.md (fix-morning)`; when the branch is missing or shared too, the surface is added. A unique name
    stays as it is."""
    names = [n for n, _, _ in items]
    pairs = [(n, short_branch(b)) for n, b, _ in items]
    out = []
    for (n, b, s), (_, sb) in zip(items, pairs):
        if names.count(n) < 2:
            out.append(n)
            continue
        tags = [sb] if sb else []
        if not sb or pairs.count((n, sb)) > 1:
            tags.append(str(s))
        out.append(f"{n} ({', '.join(tags)})")
    return out


def lane_title(r):
    """The lane's heading name: the goal file name, plus its branch when another lane shares the name."""
    return r.get('title') or r['goal_name']


def spend_text(sp):
    """'1.2M / 2.0M tokens · $1.23 / $5.00' for a lane with a cap or a price; '' otherwise."""
    if not isinstance(sp, dict):
        return ''
    bits = []
    if sp.get('max_tokens'):
        bits.append(f"{ap.fmt_tokens(sp.get('tokens'))} / {ap.fmt_tokens(sp['max_tokens'])} tokens")
    if sp.get('cost_usd') or sp.get('max_cost_usd'):
        cost = f"${float(sp.get('cost_usd') or 0):.2f}"
        n = sp.get('unpriced') or 0  # cycles on an agent without a price (codex, gemini)
        bits.append(cost + (f" / ${float(sp['max_cost_usd']):.2f}" if sp.get('max_cost_usd') else '')
                    + (f" (+{n} unpriced cycle{'' if n == 1 else 's'})" if n else ''))
    return ' · '.join(bits)


def agents_of(st):
    """[(agent, cycles, fallback?)] in first-seen order from the cycle facts; [] for a lane whose cycles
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


def wrap(text, width, first='   - ', rest='     '):
    """An owner question whole, wrapped to `width`, continuation lines indented under it (never cut)."""
    return textwrap.wrap(text, width=max(width, len(first) + 20), initial_indent=first, subsequent_indent=rest,
                         break_long_words=False, break_on_hyphens=False) or [first.rstrip()]


NUDGE_DAYS = 7


def nudge_count(at=None, days=NUDGE_DAYS):
    """How many times the owner had to type only to make a tab move (selfcheck owner-nudge findings, each counting its
    nudges) in the last `days`; None when selfcheck has never written its file (nothing to say)."""
    from nightlane import selfcheck
    path = selfcheck.findings_path()
    if not os.path.exists(path):
        return None
    at = time.time() if at is None else at
    n = 0
    for x in selfcheck.load()['findings'].values():
        if isinstance(x, dict) and x.get('kind') == 'owner-nudge' and isinstance(x.get('at'), (int, float)) \
                and at - x['at'] <= days * 86400:
            c = x.get('count')
            n += c if isinstance(c, int) and c > 0 else 1
    return n


def nudge_line(w, at=None):
    """The owner-babysitting metric for the top of the morning report ('' when selfcheck has no file yet)."""
    n = nudge_count(at)
    if n is None:
        return ''
    return w['nudges'].format(n=n) if n else w['nudges0']


def render(reports, lang=None, at=None, width=None):
    w = WORDS.get(lang or default_lang()) or WORDS['en']
    at = at or time.time()
    width = width or shutil.get_terminal_size((100, 24)).columns
    lines = [f"{w['title']} · {stamp(dt.datetime.fromtimestamp(at), w is WORDS['tr'])} · {summary(reports, w)}"]
    nl = nudge_line(w, at)
    if nl:
        lines.append(nl)
    if not reports:
        return '\n'.join(lines)
    for r in reports:
        v, c = r['verified'], r['claimed']
        lines.append('')
        head = w[r['verdict']].format(**r['verdict_args'])
        head = i18n.singular(head) if w is WORDS['en'] else head  # '1 units open' → '1 unit open'
        lines.append(f"{ICON.get(r['verdict'], '•')} {lane_title(r)} — {head}")
        if r.get('outcome'):  # the one-line result first
            lines.append(f"  ➜ {outcome_text(r, lang)}")
        ld = r.get('landed') if isinstance(r.get('landed'), dict) else None
        if ld and ld.get('into'):  # `nightlane land` took it into its base
            lines.append('  ⤵ ' + w['landed'].format(b=ld['into'], s=str(ld.get('sha') or '?')[:7]))
            if r.get('goal_copy'):
                lines.append('  ' + w['goalcopy'].format(p=verify.short_path(r['goal_copy'])))
        elif r.get('worktree'):  # the work sits on a lane branch, not in your checkout
            lines.append(f"  ⎇ {w['branch']} {r.get('branch') or '?'} · {w['wt']} {r['worktree']}")
        if v['git']:
            bits = [w['commits'].format(n=v['commits'])]
            if v['diffstat']:
                ds = v['diffstat']
                bits.append(f"{ds['files']} files +{ds['insertions']}/-{ds['deletions']}")
            if not r.get('goal_missing'):
                bits.append(w['units_v'].format(u=', '.join(v['units'])) if v['units'] else w['units_none'])
        else:
            bits = [w['nogit']]
        if v['tokens']:
            bits.append(w['tokens'].format(t=_fmt_num(v['tokens'])))
        lines.append(f"  {w['verified']}: " + ' · '.join(bits))
        if r.get('files'):
            lines += wrap(w['r_files'].format(f=files_text(r['files'])), width, first='  ', rest='    ')
        sp = spend_text(r.get('spend'))
        if sp:
            lines.append('  ' + w['spend'].format(s=sp))
        ag = agents_text(r.get('agents'), w)
        if ag:
            lines.append('  ' + w['agents'].format(a=ag))
        if r.get('tests'):  # no new failures / new failures / not run since start
            t = w[r['tests'][0]].format(**r['tests'][1])
            lines.append('  ' + (i18n.singular(t) if w is WORDS['en'] else t))
        if r.get('goal_missing'):  # no units to speak of; show what the lane did instead
            if c['result']:
                lines.append(f"  {w['claimed']}: " + w['result'].format(r=verify.clip(c['result'], 160)))
            lines += commit_rows(r, w)
            if r['questions']:
                lines.append(f"  ❓ {w['questions']}:")
                for q in r['questions'][:5]:
                    lines += wrap(goalfile.relabel(q, lang or default_lang()), width)
            lines += decided_rows(r, w, lang, width)
            lines += result_tail(r, w, lang, width) if r.get('outcome') else []
            continue
        cl = []
        if c['units_ticked'] is not None:
            cl.append(w['ticked'].format(n=c['units_ticked'], d=c['done'], t=c['total']))
        else:
            cl.append(f"{c['done']}/{c['total']}")
        if c['unproven']:
            cl.append(w['unproven'].format(u=', '.join(c['unproven'])))
        if c['result']:
            cl.append(w['result'].format(r=verify.clip(c['result'], 160)))
        cl = [i18n.singular(x) for x in cl] if w is WORDS['en'] else cl
        lines.append(f"  {w['claimed']}: " + ' · '.join(cl))
        rows = unit_rows(r, w)
        lines += rows
        lines += ['  ' + w['r_rules'].format(d=verify.clip(d, 160)) for d in r.get('rules_other') or []]
        if r['questions']:
            lines.append(f"  ❓ {w['questions']}:")
            for q in r['questions'][:5]:
                lines += wrap(goalfile.relabel(q, lang or default_lang()), width)
        lines += decided_rows(r, w, lang, width)
        lines += open_finding_rows(r, w, width)
        nxt = r['next_text'] or r['next']
        if r['verdict'] in ('doneopen', 'openwork'):  # the agent said DONE, yet units are open: the next step is a run
            nxt = run_cmd(r)
        if c['unproven'] and not c.get('settled') and not any(verify_cmd(r) in x for x in rows):  # said once
            lines.append('  → ' + w['check'].format(u=', '.join(c['unproven']), cmd=verify_cmd(r)))
        if nxt and r['verdict'] != 'done' and (c['done'] < c['total'] or not c['unproven']):  # units still open
            lines.append('  → ' + w['next'].format(n=verify.clip(nxt, 200)))
        lines += result_tail(r, w, lang, width) if r.get('outcome') else []
    return '\n'.join(lines)


OPEN_SHOWN = 5


def open_finding_rows(r, w, width):
    """'⚠ Open review findings (2):' and one '<file>:<line> — <what>' row each (none open: no rows)."""
    f = r.get('open_findings') or []
    if not f:
        return []
    out = [f"  ⚠ {w['open_findings'].format(n=len(f))}:"]
    for x in f[:OPEN_SHOWN]:
        out += wrap(x, width)
    if len(f) > OPEN_SHOWN:
        out.append(f'   … +{len(f) - OPEN_SHOWN}')
    return out


DECIDED_SHOWN = 8


def decided_rows(r, w, lang, width):
    """The lane's `Decided:` lines of this run, each with its undo hint (none: no rows)."""
    ds = r.get('decided') or []
    if not ds:
        return []
    lg = 'tr' if w is WORDS['tr'] else 'en'
    out = [f"  ✎ {w['decided']}:"]
    for d in ds[:DECIDED_SHOWN]:
        out += wrap(decide.decided_line(d, lg), width)
    if len(ds) > DECIDED_SHOWN:
        out.append(f'   … +{len(ds) - DECIDED_SHOWN}')
    return out


NEEDS_YOU = ('goalmissing', 'owner', 'rulesblocked', 'noprog', 'doneopen', 'doneunproven', 'stalled', 'blocked', 'quarantined')


def needs_you(r):
    """A lane the owner has to look at: an unproven tick (not a landed lane's once git has the commit it landed at),
    a question, or a run that ended badly."""
    return bool((r['claimed']['unproven'] and not r['claimed'].get('settled')) or r.get('questions')
                or r['verdict'] in NEEDS_YOU
                or r.get('stuck_min') is not None or (r.get('open_findings') and not decide.landed(r)))


def summary(reports, w):
    """The header's verdict: how many lanes ran and which ones need the owner."""
    if not reports:
        return w['sum_none']
    n, you = len(reports), [lane_title(r) for r in reports if needs_you(r)]
    lanes = (w['lane'] if n == 1 else w['lanes']).format(n=n)
    head = (w['sum_you'].format(lanes=lanes, k=len(you), names=', '.join(you[:3]) + (' …' if len(you) > 3 else ''))
            if you else w['sum_ok'].format(lanes=lanes))
    return head + (proof_text(reports, w) if n > 1 else '')


def proof_text(reports, w):
    """A morning of several lanes says what git proves across them and how many lanes are
    ready to land (a lane already landed is not counted again)."""
    v = sum(len(r['verified'].get('units') or []) for r in reports if r['verified'].get('git'))
    m = sum(r['claimed'].get('total') or 0 for r in reports)
    ready = sum(1 for r in reports if r.get('outcome') == 'r_ready'
                and not (isinstance(r.get('landed'), dict) and r['landed'].get('into')))
    bits = [w['sum_proof'].format(v=min(v, m) if m else v, m=m)]
    if ready:
        bits.append(w['sum_ready'].format(n=ready))
    return ''.join(' · ' + b for b in bits)


def _goal_arg(r):
    """The goal path short, the way `nightlane verify` prints it (relative, else `~/…`, else absolute)."""
    return verify.short_arg(str(r.get('goal') or r['goal_name']))


def verify_cmd(r):
    """The command that shows which ticks git proves for this lane's goal."""
    return 'nightlane verify ' + _goal_arg(r)


def run_cmd(r):
    """The command that does this lane's open units."""
    return 'nightlane run ' + _goal_arg(r)


PR_VERDICT = {'done': 'done', 'owner': 'waiting on you', 'rulesblocked': 'blocked by nightlane\'s checks', 'budget': 'budget ended', 'spendcap': 'spend cap reached', 'weeklycap': 'weekly cap reached',
              'stopped': 'stopped by command', 'noprog': 'stopped: no progress', 'doneopen': 'said DONE with units open',
              'landedopen': 'landed with units open', 'landedgone': 'landed, goal file gone', 'parked': 'parked: waiting on a date or an event',
              'doneunproven': 'all ticked, some not proven', 'running': 'still running', 'stalled': 'stalled',
              'paused': 'paused', 'blocked': 'blocked', 'quarantined': 'quarantined', 'ended': 'ended'}


def _md(text):
    """One Markdown table cell or inline text: no pipes or newlines breaking the row."""
    return str(text).replace('\\', '\\\\').replace('|', '\\|').replace('\r', ' ').replace('\n', ' ').strip()


def pick(reports, lane):
    """The reports for --lane: a surface, a goal file name (with or without .md), or a branch (with or without
    `nightlane/`); all when None."""
    if not lane:
        return reports
    return [r for r in reports if picked(lane, r['surface'], r['goal_name'], r.get('branch'))]


def picked(lane, surface, goal_name, branch):
    """True when --lane `lane` names this lane: its surface, goal file name (with or without .md) or branch."""
    low = lane.lower()
    return low in (str(surface).lower(), goal_name.lower(), goal_name.lower().rsplit('.md', 1)[0],
                   str(branch or '').lower(), short_branch(branch).lower() or None)


def render_pr_body(reports, at=None):
    """The morning report as a GitHub PR description: per lane a headline, the lane's branch, a
    VERIFIED/CLAIMED table of the units ticked in this run, what needs you, and the commits. English only (a PR is
    read by the whole team); GitHub-flavoured Markdown, no HTML beyond <details>."""
    at = at or time.time()
    if not reports:
        return ('## nightlane report\n\nNo lanes ran in this window.\n\n'
                '<sub>Generated by `nightlane report --pr-body`.</sub>\n')
    out = []
    for r in reports:
        v, c = r['verified'], r['claimed']
        units = c.get('units') or []
        n_ok = sum(u['status'] == 'VERIFIED' for u in units)
        gone = r.get('goal_missing')
        word = (WORDS['en'][r['verdict']].format(**r['verdict_args']) if gone
                else PR_VERDICT.get(r['verdict'], r['verdict']))
        head = f"## nightlane: {_md(lane_title(r))} — {_md(word)}"
        out += [head, '']
        if r.get('outcome'):  # the verdict line first
            out += [f"**Result: {_md(outcome_text(r, 'en'))}**", '']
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
        if not gone:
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
        if r.get('files'):
            out += ['Files: ' + ', '.join(f'`{_md(x)}`' for x in r['files'][:30])
                    + (f" … +{len(r['files']) - 30}" if len(r['files']) > 30 else ''), '']
        if gone:
            pass
        elif units:
            mark = ':white_check_mark:' if n_ok == len(units) else ':warning:'
            out += [f'{mark} **{n_ok}/{len(units)} unit(s) ticked in this run are proven by git.**', '',
                    '| | Unit | Status | Commit | Size |', '|---|---|---|---|---|']
            for u in units:
                icon = ':white_check_mark:' if u['status'] == 'VERIFIED' else ':x:'
                title = re.sub(r'\s*[—–-]\s*$', '', goalfile.DONE_RE.sub('', goalfile.strip_done(u['title']))).strip() or u['title']
                if u['id'] and title.startswith(u['id']):
                    title = title[len(u['id']):].strip()
                name = _md(f"{u['id']} {title}" if u['id'] else title)[:90]
                if u['commit']:
                    commit = f"`{u['commit']['sha'][:7]}` {_md(u['commit']['subject'][:60])}"
                elif u['sha']:
                    commit = f"`{_md(u['sha'])}` (not a commit of this lane)"
                else:
                    commit = 'no `done: <sha>`'
                out.append(f"| {icon} | {name} | {u['status']} | {commit} | {size_text(u.get('size'), WORDS['en'])} |"
                           .replace('|  |', '| |'))
            out.append('')
            checks = [f"- {_md(u['id'] or u['title'][:40])}: {_md(d)}" for u in units for d in u.get('rules') or []]
            checks += [f'- {_md(d)}' for d in r.get('rules_other') or []]
            if checks:
                out += ['**Rules checks (by nightlane):**', ''] + checks + ['']
        else:
            out += ['_No unit was ticked in this run._', '']
        needs = []
        if r['verdict'] in ('blocked', 'quarantined'):
            needs.append(f"The lane is {r['verdict']}: {_md(r['verdict_args'].get('why', ''))}")
        if gone and r['verdict'] == 'goalmissing':  # not a landed lane's (landedgone): that is history
            needs.append(f"The goal file is gone ({_md(r['verdict_args']['p'])}): it was moved or deleted after the "
                         'lane ran. Its commits are listed below.')
        needs += [f"Question: {_md(q)}" for q in r['questions'][:5]]
        unproven = [u for u in units if u['status'] == 'CLAIMED']
        if unproven and not c.get('settled'):  # landed, git has its landing commit: nothing to check
            needs.append('Check the claimed unit(s) before merging: '
                         + ', '.join(_md(u['id'] or u['title'][:40]) for u in unproven))
        if r['verdict'] in ('stalled', 'noprog', 'doneopen'):
            needs.append(f"The lane {PR_VERDICT[r['verdict']]}; see the progress file.")
        out += ['### Needs you', '']
        out += [f'- {n}' for n in needs] if needs else ['Nothing. Review the diff as usual.']
        out.append('')
        nxt = r['next_text'] or r['next']
        if nxt and not gone and r['verdict'] != 'done' and (c['done'] < c['total'] or not unproven):
            out += [f"**Next:** {_md(nxt)}", '']
        if c['result']:
            out += [f"**Last result (claimed by the lane):** {_md(c['result'])}", '']
        out += pr_result_tail(r)
        commits = r.get('commits') or []
        if commits:
            out += [f'<details><summary>{len(commits)} commit(s)</summary>', '']
            out += [f"- `{x['sha'][:7]}` {_md(x['subject'][:100])}" for x in commits[:50]]
            if len(commits) > 50:
                out.append(f'- … and {len(commits) - 50} more')
            out += ['', '</details>', '']
    out.append(f"<sub>Generated by `nightlane report --pr-body` · {stamp(dt.datetime.fromtimestamp(at))}. "
               'VERIFIED: the unit\'s `done: <sha>` is a commit of this lane. CLAIMED: ticked in the goal file, '
               'but git does not show it.</sub>')
    return '\n'.join(out) + '\n'


def pr_result_tail(r):
    """Review, Decided for you, how to try it, land / throw away — as Markdown."""
    out = []
    if r.get('doc_lag'):
        w = WORDS['en']
        out += [f"- {_md(doc_lag_text(c, docs, w))}" for c, docs in r['doc_lag'][:DOC_LAG_SHOWN]]
        if len(r['doc_lag']) > DOC_LAG_SHOWN:
            out.append(f"- {_md(w['r_doc_lag_more'].format(n=len(r['doc_lag']) - DOC_LAG_SHOWN))}")
        out.append('')
    if r.get('review'):
        out += [f"**Review:** {_md(r['review'])}", '']
    if r.get('decided'):
        out += ['### Decided for you', '']
        out += [f"- {_md(decide.decided_line(d, 'en'))}" for d in r['decided'][:20]] + ['']
    if not r.get('outcome') or r.get('status') in LIVE:
        return out
    cmds = ([f"cd {r['try_dir']}"] if r.get('try_dir') else []) + ([r['verify_all']] if r.get('verify_all') else [])
    if cmds:
        out += ['### How to try it', '', '```sh'] + cmds + ['```', '']
    if r.get('outcome') == 'r_ready':
        out += ['### Land it or throw it away', '', f"- Land it: `{r['land']}`"]
    else:  # not ready to merge, so no land line
        out += ['### Throw it away or redo a unit', '']
    if r.get('throw'):
        out.append(f"- Throw it away: `{r['throw']}`")
    if r.get('redo') and r['outcome'] != 'r_ready':
        out.append(f"- Redo one unit: `{r['redo']}`")
    return out + ['']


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
