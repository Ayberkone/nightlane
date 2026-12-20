"""A fresh review before a lane is called done.

When every unit is ticked (the plan's own last unit "Review: …" aside, which this review stands in for), nightlane
runs one review round in a fresh context: a new agent process on headless (optionally another agent or model,
`--review-agent` / `--review-model`, config `[lane] review_agent` / `review_model`), `/clear` + the review prompt on
a tab. The reviewer gets the goal, its units and AC, `git diff <base>...HEAD` and nightlane's own tick-check results,
and answers in a fixed format, one line per finding:

    FINDING: must-fix | path/to/file.py:12 | what is wrong | why it matters
    FINDING: nit | path/to/file.py:40 | what | why
    REVIEW: CLEAN                                   (no finding at all)

Every finding becomes a new unit `R<n>` (the finding is its AC) the lane works like any other, nits too
(`Review nit: …`; a must-fix is `Review finding: …`): a lane never ends with a known problem left, so a round with
only nits is not clean. At most MAX_ROUNDS rounds: findings of the last round become R units too, with no further round.
An answer with neither a FINDING line nor `REVIEW: CLEAN` gets the prompt once more with a one-line format
reminder (a round of its own); still off-format after MAX_ROUNDS, the plan's own "Review: …" unit stays open and the
lane works it as a normal unit (`review.fallback`) — it never finishes DONE with that unit open. A "Review: …"
unit with a check of its own (`own_check`: a verify line that is not Verify-all and not a no-op) is not stood in for.
`--no-review` (or `[lane] review = "off"`, NIGHTLANE_LANE_REVIEW) turns it off. Everything goes to the lane's events (kind `review`) and `st['review']`.

Python 3 stdlib only. No import of core at module level (core imports this lazily).
"""
import os
import re

from nightlane import goalfile, verify

MAX_ROUNDS = 2
PREFIX = 'NIGHTLANE REVIEW'
DIFF_CHARS = 60000  # more than this → the reviewer gets the start and runs `git diff` itself for the rest
FINDING_RE = re.compile(r'^\s*(?:[-*]\s*)?\**FINDING\**\s*:\**\s*\**(must[- ]?fix|nit)\**\s*\|\s*([^|\n]*?)\s*\|'
                        r'\s*([^|\n]+?)\s*(?:\|\s*([^\n]*?))?\s*$', re.I | re.M)
CLEAN_RE = re.compile(r'^\s*(?:[-*]\s*)?\**REVIEW\**\s*:\**\s*\**CLEAN\b', re.I | re.M)
REVIEW_UNIT_RE = re.compile(r'^(?:\*\*)?(?:U\d+(?:[a-z]\d*)*\s+)?(?:\[P\]\s+)?\**(?:Review|Final check)\b\s*:', re.I)


def add_args(p):
    """`--no-review`, `--review-agent`, `--review-model` for `run`, `start` and `headless`."""
    from nightlane import agents
    p.add_argument('--no-review', action='store_true',
                   help='skip the fresh review of the whole diff that runs once every unit is ticked')
    p.add_argument('--review-agent', choices=agents.NAMES, default=None,
                   help='headless: the agent that reviews (default: [lane] review_agent, else the lane\'s agent)')
    p.add_argument('--review-model', default=None,
                   help='the model the review runs on (default: [lane] review_model, else the lane\'s model)')


def remember_args(st, a):
    """Copy the review flags (and the config defaults) into a lane's state; a continued lane keeps what it had."""
    from nightlane import config
    if getattr(a, 'no_review', False):
        st['no_review'] = True
    agent = getattr(a, 'review_agent', None) or config.get('NIGHTLANE_LANE_REVIEW_AGENT')
    model = getattr(a, 'review_model', None) or config.get('NIGHTLANE_LANE_REVIEW_MODEL')
    if agent:
        st['review_agent'] = agent
    if model:
        st['review_model'] = model


REMINDER = ("Your last answer had no `FINDING:` line and no `REVIEW: CLEAN` line, so nightlane could not read it. "
            "Answer again in exactly the format below: one `FINDING:` line per finding, or `REVIEW: CLEAN`.")


def own_check(u, verify_all=None):
    """The unit's verify checks something of its own — not missing, not the goal's Verify-all, not a no-op
    like `true` or `echo` (a shell builtin) — so the unit has work the review round cannot stand in for (a
    walk-through, a test module to write)."""
    v = (u.get('verify') or '').strip()
    if not v or (verify_all and v == verify_all.strip()) or goalfile.RUN_VERIFY_ALL_RE.match(v):
        return False
    from nightlane import plancheck
    words = v.split()
    return words[0] not in plancheck.BUILTINS


def is_review_unit(u, verify_all=None):
    """The oneshot plan's last unit "Review: …" (plancheck.REVIEW_TITLE): the review round counts for it — unless
    its verify is a check of its own (R1): then the agent works it like any other unit."""
    return bool(REVIEW_UNIT_RE.match(u.get('title') or '')) and not own_check(u, verify_all)


def _verify_all(goal):
    m = goalfile.VERIFY_ALL_RE.search(goalfile.read_text(goal) or '')
    return m.group(1) if m else None


def open_review_units(goal):
    """The ids of the goal's unticked "Review: …" units the review stands in for."""
    g = goalfile.parse_goal(goal)
    va = _verify_all(goal)
    return [goalfile.unit_id(u['title']) or verify._short(u['title'])
            for u in (g or {}).get('units') or [] if not u['done'] and is_review_unit(u, va)]


def fallback_open(st):
    """After an unreadable review the plan's Review unit is worked as a normal unit; while it is open the lane
    may not finish DONE. Returns the ids still open (empty when there is no such fallback)."""
    if not ((st.get('review') or {}).get('fallback')):
        return []
    return open_review_units(st.get('goal'))


def state(st):
    return st.setdefault('review', {'rounds': [], 'done': False, 'open': [], 'nits': []})


def off():
    """`[lane] review = "off"` in the config (or NIGHTLANE_LANE_REVIEW=off)."""
    from nightlane import config
    return (config.get('NIGHTLANE_LANE_REVIEW') or 'on').strip().lower() in ('off', '0', 'false', 'no', 'none')


def due(st):
    """True when the lane should run a review round now: review on, rounds left, not finished, and every unit except
    the "Review: …" ones is ticked."""
    if st.get('no_review') or not st.get('repo') or off():
        return False
    r = st.get('review') or {}
    if r.get('done') or len(r.get('rounds') or []) >= MAX_ROUNDS:
        return False
    g = goalfile.parse_goal(st.get('goal'))
    if not g or not g['units']:
        return False
    va = _verify_all(st.get('goal'))
    work = [u for u in g['units'] if not is_review_unit(u, va)]
    return bool(work) and all(u['done'] for u in work)


def base_ref(st):
    """What the diff is taken against: where the goal's Base: branch stood at the lane start, else the start sha."""
    return st.get('base_sha') or st.get('start_sha')


def diff_text(st):
    repo, base = st.get('repo'), base_ref(st)
    if not repo or not base:
        return '', ''
    rng = f'{base}...HEAD'
    out = verify._git(repo, 'diff', '--stat', rng) or ''
    full = verify._git(repo, 'diff', rng) or ''
    if len(full) > DIFF_CHARS:
        full = full[:DIFF_CHARS] + f'\n[… diff cut at {DIFF_CHARS} characters; run `git diff {rng}` for the rest]'
    return rng, (out.strip() + '\n\n' + full).strip()


CHECKLIST = '\n'.join('- ' + x for x in (
    'auth and tenant checks: every new route, handler or query checks who is asking and only touches their own data',
    'docs out of step with code: a README, docs page, help text or config table that still says the old thing',
    'off-by-one: ranges, slices, limits, pagination, "at most N", first/last item, empty input',
    'injection and XSS: user input reaching a shell, SQL, a file path, eval or HTML without escaping or quoting',
    'unchecked errors: a failed call, missing file, bad response or exception that is ignored or swallowed',
))


def doc_lag_lines(st):
    """nightlane's mechanical hint for the reviewer, one '- … changed; … names it and did not' line each."""
    from nightlane import report, rules
    repo, base = st.get('repo'), base_ref(st)
    if not repo or not base:
        return []
    raw = verify._git(repo, 'diff', '--name-only', f'{base}...HEAD')
    w = report.WORDS['en']
    return ['- ' + report.doc_lag_text(c, docs, w) for c, docs in rules.doc_lag(repo, (raw or '').splitlines())]


def rules_lines(st):
    """nightlane's own tick checks, one line per checked tick (core.check_ticks stores them per cycle)."""
    out = []
    for c in st.get('cycles') or []:
        for r in (c.get('rules') or []) if isinstance(c, dict) else []:
            word = 'passed' if r.get('ok') else (r.get('action') or 'rejected')
            out.append(f"- {r.get('unit')}: {word}" + (f" ({r.get('failed')} check failed)" if r.get('failed') else ''))
    return out


def prompt(st):
    n = len(state(st)['rounds']) + 1
    rng, diff = diff_text(st)
    goal = goalfile.read_text(st.get('goal')) or ''
    rules = rules_lines(st) or ['- (no tick was checked)']
    lag = doc_lag_lines(st)
    rounds = state(st)['rounds']
    again = REMINDER + '\n\n' if rounds and not rounds[-1].get('readable', True) else ''
    return (
        f"{PREFIX} round {n}/{MAX_ROUNDS} — {again}you are reviewing a finished nightlane lane with a fresh pair of eyes; "
        f"you did not write this code. Read the goal (units and their AC), the whole diff and the tick-check results "
        f"below; open any file in the repo you need. Do NOT edit files, commit or start other agents.\n\n"
        f"Look for: a unit's AC not met, bugs, missing or weak tests, broken rules from the goal, unclear names or "
        f"words a first-time user would trip on.\n\n"
        f"Then check the spots agents often miss, each one on purpose:\n{CHECKLIST}\n\n"
        f"Answer with one line per finding, exactly:\n"
        f"FINDING: must-fix | <file>:<line> | <what is wrong> | <why it matters>\n"
        f"FINDING: nit | <file>:<line> | <what> | <why>\n"
        f"must-fix = a unit's AC is not met, or a bug; nit = small. Both are fixed: every finding is fixed before the "
        f"lane ends (each one becomes a unit of work), so write a finding only for what should change. When there is "
        f"no finding at all, add the line `REVIEW: CLEAN`. End with `NIGHTLANE: DONE`.\n\n"
        f"## Goal ({st.get('goal')})\n\n{goal.strip()}\n\n"
        f"## Tick checks by nightlane\n\n" + '\n'.join(rules) + "\n\n"
        + (f"## Docs that may be out of step (nightlane's hint: code changed, a doc that names it did not)\n\n"
           + '\n'.join(lag) + "\n\n" if lag else '') +
        f"## Diff `git diff {rng}`\n\n```diff\n{diff or '(no changes)'}\n```\n")


def parse(text):
    """(findings, readable): findings [{'kind': 'must-fix'|'nit', 'where', 'what', 'why'}]; readable is False when
    the answer has neither a FINDING line nor `REVIEW: CLEAN`."""
    text = text or ''
    found = []
    for m in FINDING_RE.finditer(text):
        kind = 'nit' if m.group(1).lower() == 'nit' else 'must-fix'
        found.append({'kind': kind, 'where': m.group(2).strip(' `'), 'what': m.group(3).strip(),
                      'why': (m.group(4) or '').strip()})
    return found, bool(found or CLEAN_RE.search(text))


def _one_line(s, n=200):
    return verify.clip(' '.join((s or '').split()), n)


def _body_end(lines, start):
    """The line after unit `start`'s own body (indented lines; a blank line inside the body is kept)."""
    end = start + 1
    i = start + 1
    while i < len(lines):
        line = lines[i]
        if line.strip() and not line[:1].isspace():
            break
        if line.strip():
            end = i + 1
        i += 1
    return end


def add_units(goal, findings, n_round, today):
    """Write each finding as a new unit `- [ ] R<n> …` after the goal's last unit, in the order given: `Review
    finding: …` for a must-fix, `Review nit: …` for a nit. Returns the new ids, one per finding."""
    text = goalfile.read_text(goal)
    must = list(findings)
    if text is None or not must:
        return []
    lines = text.split('\n')
    nums = [int(m.group(1)) for line in lines for c in [goalfile.CHECK_RE.match(line)] if c
            for m in [goalfile.R_ID_RE.match(c.group(3))] if m]
    last = max((i for i, line in enumerate(lines) if goalfile.CHECK_RE.match(line)), default=None)
    at = _body_end(lines, last) if last is not None else len(lines)
    new, ids = [], []
    k = max(nums or [0])
    for f in must:
        k += 1
        rid = f'R{k}'
        ids.append(rid)
        where = f" ({f['where']})" if f['where'] else ''
        # the finding's own words may quote `done: <sha>`; written as is, it would read as this unit's tick
        label = 'Review nit' if f['kind'] == 'nit' else 'Review finding'
        new.append(f"- [ ] {rid} {label}: {goalfile.quote_done(_one_line(f['what'], 160) + where)}")
        new.append(f"  - AC: fixed, with a test that shows it — "
                   f"{goalfile.quote_done(_one_line(f['why'] or f['what'], 240))} (review round {n_round}, {today})")
    lines[at:at] = new
    with open(goal, 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(lines))
    return ids


def tick_review_units(goal, sha, n_round, today):
    """The plan's open "Review: …" units are done by this review: ticked with `done: <HEAD>`. Returns their keys."""
    text = goalfile.read_text(goal)
    if text is None:
        return []
    lines = text.split('\n')
    keys = []
    mine = set(open_review_units(goal))  # R1: a Review unit with a check of its own is the agent's to tick
    for i in reversed(range(len(lines))):
        m = goalfile.CHECK_RE.match(lines[i])
        if not m or m.group(2) in 'xX' or not REVIEW_UNIT_RE.match(m.group(3).strip()):
            continue
        title = m.group(3).rstrip()
        if (goalfile.unit_id(title) or verify._short(title)) not in mine:
            continue
        lines[i] = f"{m.group(1)}- [x] {title}" + (f' done: {sha[:7]}' if sha else '')
        lines.insert(_body_end(lines, i), f"{m.group(1)}  - reviewed by nightlane: round {n_round}, clean — {today}")
        keys.append(goalfile.unit_id(title) or verify._short(title))
    if keys:
        with open(goal, 'w', encoding='utf-8') as fh:
            fh.write('\n'.join(lines))
    return keys


def note_open(goal, findings, today):
    """Findings left after the last round that could not become units: one line under each open "Review: …" unit
    (the morning reads it)."""
    text = goalfile.read_text(goal)
    if text is None:
        return
    lines = text.split('\n')
    mine = set(open_review_units(goal))
    for i in reversed(range(len(lines))):
        m = goalfile.CHECK_RE.match(lines[i])
        if m and m.group(2) == ' ' and REVIEW_UNIT_RE.match(m.group(3).strip()) \
                and (goalfile.unit_id(m.group(3).strip()) or verify._short(m.group(3).strip())) in mine:
            lines.insert(_body_end(lines, i), f"{m.group(1)}  - review: {len(findings)} finding"
                                              f"{'s' if len(findings) != 1 else ''} still open after "
                                              f"{MAX_ROUNDS} rounds — {today}")
    with open(goal, 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(lines))


def open_lines(st):
    """The review's findings still open when the lane ends, nits too (their R unit unticked, or one that could not
    become a unit), one line each:
    '<file>:<line> — <what>'. [] when the review ended clean or never ran."""
    r = (st or {}).get('review') or {}
    found = [f for f in r.get('open') or [] if isinstance(f, dict)]
    rows = [row for row in r.get('rounds') or [] if row.get('units')]
    if rows:  # a finding that became an R unit is open while that unit is (the lane ran out of cycles or time)
        g = goalfile.parse_goal((st or {}).get('goal'))
        still = {u.get('id') for u in (g or {}).get('units') or [] if not u['done']}
        for row in rows:
            # 'findings' lines up with 'units'; a round recorded before nits became units only has its must-fix
            musts = [f for f in row.get('findings') or row.get('must_fix') or [] if isinstance(f, dict)]
            found += [f for f, uid in zip(musts, row['units']) if uid in still]
    return [f"{f.get('where') or '-'} — {_one_line(f.get('what') or '?', 160)}" for f in found]


def count_text(must, nits):
    """'1 must-fix', '2 nits', '1 must-fix, 2 nits': what a round found, for the events and the lane log."""
    parts = [f'{len(must)} must-fix'] if must else []
    if nits:
        parts.append(f"{len(nits)} nit{'s' if len(nits) != 1 else ''}")
    return ', '.join(parts)


def finding_text(f):
    return f"{f['kind']} {f['where'] or '-'}: {_one_line(f['what'], 120)}"


def record(st, s, text, agent=None):
    """After a review round answered `text`: add an R unit per finding (must-fix and nit alike), tick the plan's
    Review unit (clean: no finding at all), or record the findings that could not become units (last round).
    Returns the cycle marker: 'CONTINUE' (R units to work) or 'DONE'. The caller
    saves `st`."""
    from nightlane import core
    r = state(st)
    n = len(r['rounds']) + 1
    today = core.now().date().isoformat()
    if isinstance(st.get('owner_reply'), dict):
        st['owner_reply']['cycle'] = st.get('cycle')  # this cycle's reply is the reviewer's (owner_push)
    findings, readable = parse(text)
    must = [f for f in findings if f['kind'] == 'must-fix']
    nits = [f for f in findings if f['kind'] == 'nit']
    row = {'round': n, 'at': core.now().isoformat(timespec='seconds'), 'must_fix': must, 'nits': nits,
           'findings': findings, 'readable': readable, 'units': []}
    if agent:
        row['agent'] = agent
    r['rounds'].append(row)
    r['nits'] = (r.get('nits') or []) + nits
    count = count_text(must, nits)
    if not readable:
        r['unreadable'] = True
        off_ = "the reviewer's answer had no FINDING line and no REVIEW: CLEAN"
        if n < MAX_ROUNDS:  # once more, with the format reminder at the top of the prompt
            core.event('review', st, s, f"round {n}: {off_} — asking once more with the format")
            return 'CONTINUE'
        r['done'] = True
        left = open_review_units(st.get('goal'))
        if left:  # the plan's own Review unit is not skipped: the lane works it like any other unit
            r['fallback'] = left
            core.event('review', st, s, f"round {n}: {off_} after {MAX_ROUNDS} rounds — {', '.join(left)} stays "
                                        f"open, the lane works it as a normal unit")
            return 'CONTINUE'
        core.event('review', st, s, f"round {n}: {off_} after {MAX_ROUNDS} rounds — recorded, every unit is ticked, "
                                    f"the lane ends without a review")
        return 'DONE'
    if not findings:
        sha = core.head_sha(st['repo']) if st.get('repo') else None
        keys = tick_review_units(st['goal'], sha, n, today)
        if keys:  # ticked by nightlane, not by the agent: the tick checks leave them alone
            st['ticked_before'] = sorted(set(st.get('ticked_before') or ()) | set(keys))
        r['done'] = True
        r['open'] = []
        core.event('review', st, s, f"round {n}: clean" + (f"; {', '.join(keys)} done" if keys else ''))
        return 'DONE'
    ids = add_units(st['goal'], findings, n, today)
    said = '; '.join(finding_text(f) for f in findings)[:300]
    if n >= MAX_ROUNDS:  # no further round, but a known finding is never left behind: the lane works it as a unit
        r['done'] = True  # and nightlane's tick checks (tests, judge against the finding) prove it like any other
        row['units'] = ids
        if not ids:  # could not be added to the goal: recorded open, and the lane cannot end DONE (hold_done)
            r['open'] = findings
            note_open(st['goal'], findings, today)
        core.event('review', st, s, f"round {n} (last): {count} → {', '.join(ids) or 'recorded open'} — "
                                    f"the lane fixes {'it' if len(findings) == 1 else 'them'} before it can end; "
                                    + said)
        return 'CONTINUE'

    row['units'] = ids
    core.event('review', st, s, f"round {n}: {count} → {', '.join(ids)} added — " + said)
    return 'CONTINUE' if ids else 'DONE'


def hold_done(st, s, marker, reply=None):
    """A DONE while the fallback Review unit is open becomes CONTINUE (with an event): the lane only finishes
    DONE with every unit ticked. A DONE whose reply (`reply`, else the tab's last reply) or newest progress block
    names owner questions that were never asked becomes CONTINUE once per lane (owner_push).
    Returns the marker to use."""
    left = fallback_open(st) if marker == 'DONE' else []
    from nightlane import core
    if isinstance(st.get('owner_push'), dict):
        st['owner_push'].pop('note', None)  # the push's prompt line is shown for one cycle only
    if marker != 'DONE':
        st.pop('done_refused', None)  # a CONTINUE breaks a run of refused DONEs
    r = st.get('review') or {}
    if marker == 'DONE' and r.get('fallback') and not left and not r.get('fallback_done'):
        r['fallback_done'] = True  # the report's Review line says plainly how the lane ended
        one = len(r['fallback']) == 1
        core.event('review', st, s, f"the reviewer's answer could not be read in {len(r.get('rounds') or [])} rounds "
                                    f"— {', '.join(r['fallback'])} {'was' if one else 'were'} worked by the lane as "
                                    f"a normal unit and {'is' if one else 'are'} ticked")
    if left:
        core.event('review', st, s, f"the agent said DONE with {', '.join(left)} open — the review unit is not done; "
                                    f"the lane goes on until it is reviewed and ticked")
        return 'CONTINUE'
    if marker != 'DONE':
        return marker
    if r.get('open'):  # a finding that could not become a unit
        core.event('review', st, s, f"the agent said DONE with {len(r['open'])} review finding"
                                    f"{'s' if len(r['open']) != 1 else ''} open — the lane goes on")
        return 'CONTINUE'
    stand_in = set(stand_ins(st))  # Review / Final check units nightlane's own final run and review prove
    still = [u for u in open_units(st.get('goal')) if u not in stand_in]
    if still and not core.push_blocked(st):  # a lane that may not push ends `blocked: needs --allow-push` instead
        core.event('rules', st, s, f"the agent said DONE with {', '.join(still[:8])}{' …' if len(still) > 8 else ''} "
                                   f"open — not done; the lane goes on (it ends on its limits or after "
                                   f"{core.NO_PROGRESS_LIMIT} cycles without progress, never as DONE)")
        core.log(f"cycle {st.get('cycle')}: DONE refused — {', '.join(still)} still open", s)
        refused(st, still)
        return 'CONTINUE'
    st.pop('done_refused', None)
    return owner_push(st, s, reply)


def owner_push(st, s, reply=None):
    """A DONE over owner questions named in prose but never asked (GitHub issue #2): the first time in a lane →
    CONTINUE with an event, and the next prompt says to ask them (owner_note). Any later DONE goes through, however
    the agent reworded its mentions, and the hand-off quotes them as never asked (st['owner_unasked']). At most one
    push per lane, and it never counts as a refused DONE, so the lane still ends DONE, not stopped.
    After a review cycle the tab's last reply is the reviewer's: the agent's reply from the DONE that scheduled the
    review (st['owner_reply'], kept by core.end_cycle, marked by record) is checked instead."""
    from nightlane import core, handoff
    kept = st.get('owner_reply') if isinstance(st.get('owner_reply'), dict) else {}
    if reply is None and kept.get('cycle') is not None and kept.get('cycle') == st.get('cycle'):
        reply = kept.get('text')
    if reply is None:
        try:
            reply = core.last_reply(s)
        except Exception:
            reply = None
    said = handoff.unasked_mentions(st, reply)
    push = st.get('owner_push') if isinstance(st.get('owner_push'), dict) else {}
    if not said and push.get('said') and not handoff.settled(st, reply, push.get('asked', 0)):
        said = list(push['said'])  # the reply after the push just left them out: still never asked
    st['owner_unasked'] = said
    if not said:
        return 'DONE'
    if push.get('said'):  # pushed once already: a reworded reply must not hold the lane again
        return 'DONE'
    st['owner_push'] = {'said': said, 'note': True, 'asked': len(st.get('questions') or [])}
    core.event('rules', st, s, f"the agent said DONE naming owner question{'s' if len(said) != 1 else ''} it never "
                               f"asked (\"{said[0][:120]}\") — one more cycle to ask them; a second DONE ends the "
                               f"lane and the hand-off quotes them")
    return 'CONTINUE'


def owner_note(st):
    """One line for the next prompt after owner_push, or ''."""
    push = st.get('owner_push') if isinstance(st.get('owner_push'), dict) else {}
    if not push.get('note') or not push.get('said'):
        return ''
    quoted = '; '.join(f'"{m}"' for m in push['said'][:3])
    return (f"nightlane held your last `NIGHTLANE: DONE`: your reply or newest progress block names owner questions "
            f"that were never asked ({quoted}). Run `nightlane ask` for each owner question you mentioned "
            f"(`nightlane ask \"<question>\" --option <a> --option <b> --recommend 1`), or, if there are none, write "
            f"in the progress file that there are none (\"Owner questions: none\"). Then end with `NIGHTLANE: DONE` "
            f"again.")


REFUSED_LIMIT = 2  # DONE refused this many cycles in a row with nothing new ticked → the lane ends (never as DONE)


def refused(st, units):
    """Count a refused DONE in st['done_refused'] ({'units', 'ticked', 'count'}): the next prompt tells the agent
    why (refused_note), and core ends the lane once the count reaches REFUSED_LIMIT with nothing new ticked between.
    11 Dec: a lane whose units waited on staff traffic and a date said DONE 8 cycles in a row, 30 s apart, and was
    refused each time without being told why, until its cycle budget ran out."""
    from nightlane import rules
    ticked = sorted(rules.ticked(st.get('goal')))
    prev = st.get('done_refused') or {}
    count = prev.get('count', 0) + 1 if prev.get('ticked') == ticked else 1
    st['done_refused'] = {'units': list(units), 'ticked': ticked, 'count': count}
    return count


def refused_end(st):
    """The finish reason once DONE was refused REFUSED_LIMIT cycles in a row with nothing new ticked, else None."""
    d = st.get('done_refused') or {}
    if d.get('count', 0) < REFUSED_LIMIT:
        return None
    units = d.get('units') or []
    return (f"stopped: the agent said DONE {d['count']} cycles in a row with {', '.join(units[:6])}"
            f"{' …' if len(units) > 6 else ''} open")


def refused_note(st):
    """One line for the next prompt after a refused DONE, or ''."""
    d = st.get('done_refused') or {}
    if not d.get('units'):
        return ''
    units = ', '.join(d['units'][:8]) + (' …' if len(d['units']) > 8 else '')
    return (f"nightlane refused your last `NIGHTLANE: DONE`: {units} {'is' if len(d['units']) == 1 else 'are'} "
            f"still open. Work the next one. A unit that cannot be worked now gets a line under it: "
            f"`- BLOCKED(wait): <until what date or event>` (a date gate, traffic, a deploy window), "
            f"`- BLOCKED(owner): <question>` (only the owner can answer), or `- BLOCKED(dep:U<n>)` (it comes after "
            f"that unit); then DONE ends the lane as parked or needs-you. A second DONE with nothing new ticked ends "
            f"the lane as stopped.")


def stand_ins(st):
    """Open "Review: …" / "Final check: …" units without a check of their own that nightlane closes itself at DONE
    (close_stand_ins): when the review is off, or done with no finding open and no fallback unit."""
    r = st.get('review') or {}
    if r.get('open') or r.get('fallback') or due(st):
        return []
    if not (st.get('no_review') or off() or not st.get('repo') or r.get('done')):
        return []
    return open_review_units(st.get('goal'))


def close_stand_ins(st, s):
    """Right before a lane finishes DONE (its final full Verify-all has passed, or it has none): tick the stand-in
    units with `done: <HEAD>` and say why, so a finished lane never reads "6/7 done". Returns their keys."""
    keys = stand_ins(st)
    goal = st.get('goal')
    text = goalfile.read_text(goal) if keys else None
    if text is None:
        return []
    from nightlane import core
    sha = core.head_sha(st['repo']) if st.get('repo') else None
    r = st.get('review') or {}
    rounds = len(r.get('rounds') or [])
    how = ('review off' if (st.get('no_review') or off() or not rounds)
           else f"review: {rounds} round{'s' if rounds != 1 else ''}, every finding fixed and ticked")
    va = _verify_all(goal)
    proof = f"the whole Verify-all passed at {sha[:7]}" if (va and sha) else 'no Verify-all in the goal'
    lines, done = text.split('\n'), []
    for i in reversed(range(len(lines))):
        m = goalfile.CHECK_RE.match(lines[i])
        if not m or m.group(2) != ' ':
            continue
        title = m.group(3).rstrip()
        key = goalfile.unit_id(title) or verify._short(title)
        if key not in keys:
            continue
        lines[i] = f"{m.group(1)}- [x] {title}" + (f' done: {sha[:7]}' if sha else '')
        lines.insert(_body_end(lines, i), f"{m.group(1)}  - closed by nightlane: {proof}; {how} — "
                                          f"{core.now().date().isoformat()}")
        done.append(key)
    if done:
        with open(goal, 'w', encoding='utf-8') as fh:
            fh.write('\n'.join(lines))
        st['ticked_before'] = sorted(set(st.get('ticked_before') or ()) | set(done))
        core.event('closed', st, s, f"{', '.join(reversed(done))} closed by nightlane: {proof}; {how}")
    return done


def open_units(goal):
    """Ids of the goal's open units the lane can still work (`actionable`): the ones that wait on the owner are left
    out, decide.end_of_cycle ends the lane on those with "needs you"."""
    g = goalfile.parse_goal(goal)
    return [u.get('id') or goalfile.unit_id(u['title']) or verify._short(u['title'])
            for u in (g or {}).get('units') or [] if not u['done'] and not u.get('stuck')]


def view(st):
    """The lane state as the reviewing agent sees it: --review-agent (with its own command) and --review-model."""
    agent = st.get('review_agent')
    v = dict(st)
    if agent and agent != (st.get('agent') or 'claude'):
        v.update(agent=agent, agent_cmd=st.get('review_agent_cmd') or os.environ.get('NIGHTLANE_REVIEW_AGENT_CMD'),
                 model=None)
    if st.get('review_model'):
        v['model'] = st['review_model']
    return v
