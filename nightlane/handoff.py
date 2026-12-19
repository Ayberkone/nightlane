"""A finished lane writes its hand-off for the manager — nightlane itself, not the model.

When a lane finishes (any reason except "stopped by command"), one block goes to the end of the manager handoff
file (queue.json `handoff`; when none is set, <state dir>/handoff.md): when, which goal, branch and worktree, why it
finished, units proven/claimed/total, the lane's commits, owner questions and the last **Next:** line. A hidden
marker line keys each block like the supervisor's `end:` alert (goal name + finished_at), so a second writer (the
next supervisor tick) never adds it twice. Stdlib only; never raises.
"""
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os

MARK = '<!-- nightlane:handoff {key} -->'
SKIP_REASON = 'stopped by command'  # the manager (or owner) stopped it on purpose: nothing to hand over


def _state_dir(state_dir=None):
    if state_dir:
        return state_dir
    from nightlane import core
    return core.STATE_DIR


def _queue(d):
    try:
        with open(os.path.join(d, 'supervisor', 'queue.json')) as f:
            q = json.load(f)
    except (OSError, ValueError):
        q = {}
    return q if isinstance(q, dict) else {}


def path(state_dir=None):
    """The manager handoff file: queue.json `handoff` (set by `supervisor manager <tab> <file>`), else
    <state dir>/handoff.md."""
    d = _state_dir(state_dir)
    h = _queue(d).get('handoff')
    return h if isinstance(h, str) and h else os.path.join(d, 'handoff.md')


def target(st, state_dir=None):
    """The hand-off file of the manager of this lane's own repo (its registered file, else
    <state dir>/handoff.md); None when managers are registered but none for the lane's repo: then the hand-off stays
    in the lane's report. With no manager of a known repo it is `path()`, as before per-repo managers."""
    d = _state_dir(state_dir)
    try:
        from nightlane import supervisor
        e = supervisor.route(_queue(d), st)
    except Exception:
        return path(state_dir)
    if e is None:
        return None
    return e.get('handoff') or os.path.join(d, 'handoff.md')


def key(st):
    return f"{os.path.basename(str(st.get('goal') or '?'))}:{st.get('finished_at')}"


def heading(st):
    """'2026-11-30 12:00 — NIGHTLANE-x.md finished (model reported DONE)': the line the manager is pointed at."""
    when = str(st.get('finished_at') or '')
    with contextlib.suppress(ValueError):
        when = f'{dt.datetime.fromisoformat(when):%Y-%m-%d %H:%M}'
    return (f"{when} — {os.path.basename(str(st.get('goal') or '?'))} finished "
            f"({st.get('finished_reason') or '?'})")


def block(s, st):
    """The hand-off text for one finished lane (markdown, English: the reader is the manager's model)."""
    from nightlane import report
    w = report.WORDS['en']
    r = report.lane_report(s, st)
    c, v = r['claimed'], r['verified']
    lines = [MARK.format(key=key(st)), f'## {heading(st)}', '']
    where = r.get('worktree') or r.get('repo')
    known = facts(st) if r['commits'] is None or r.get('goal_missing') else []  # say what IS known
    lines.append(f"- Branch: {r.get('branch') or '-'} · worktree: {where or '-'} · tab {s}"
                 + ''.join(f' · {k}' for k in known))
    claimed = c['units_ticked'] if isinstance(c['units_ticked'], int) else '?'
    n = st.get('cycle')
    cycles = '1 cycle' if n == 1 else f"{n if n is not None else '?'} cycles"
    if r.get('goal_missing'):
        lines.append(f"- Units: not counted — the goal file is gone ({st.get('goal')}); {cycles}")
    elif v['git']:
        lines.append(f"- Units: {len(v['units'])} of {claimed} units ticked this run proven by git; "
                     f"{c['done']}/{c['total']} done in the goal file ({cycles})")
    else:
        lines.append(f"- Units: {c['done']}/{c['total']} done in the goal file ({cycles}); "
                     f"{claimed} ticked this run, not checked against git")
    if r['commits'] is None:
        lines.append(f"- Commits: not listed — {'; '.join(known)}" if known else
                     f"- Commits: not listed — no git history to read in {where or 'the lane'}")
    elif not r['commits']:
        lines.append('- Commits: none')
    else:
        lines.append(f"- Commits ({len(r['commits'])}):")
        lines += report.commit_rows(r, w)
        lines += squash_offer(r)
    asked = owner_questions(st, r['questions'])  # `nightlane ask` questions first, with their options
    if asked:
        lines.append('- Questions for the owner:')
        lines += [f'  - {q}' for q in asked]
    else:
        lines.append('- Questions for the owner: none')
    if r.get('manager_questions'):  # another lane's files or work: the manager answers these
        lines.append('- Questions for the manager:')
        lines += [f'  - {q}' for q in r['manager_questions']]
    if r.get('open_findings'):  # a review finding (must-fix or nit) whose unit is still open: a known problem
        lines.append('- Open review findings:')
        lines += [f'  - {x}' for x in r['open_findings']]
    lines.append(f"- Next: {r.get('next_text') or '-'}")
    return '\n'.join(lines) + '\n'


def squash_offer(r):
    """The lane's unit commits as one commit with a repo-style message, as lines the owner can copy (run in
    the base branch's checkout). [] when the lane has no unit commits or no branch. The here-doc is not indented,
    so a copied message gets no leading spaces."""
    from nightlane import draftpr, land
    branch = r.get('branch')
    subjects = [c['subject'] for c in reversed(r.get('commits') or [])]
    if not branch or not any(land.clean_subject(s) for s in subjects):
        return []
    head, body = land.squash_message(subjects, draftpr.title(r.get('goal'), ''))
    msg = [head] + ([''] + [f'- {b}' for b in body] if body else [])
    if any(x.strip() == 'EOF' for x in msg):
        return []
    keep_out = [f"git reset -q -- '{PLAN_GLOB}'"] if plans_in_branch(r) else []  # the lane's own goal/progress
    return (['- Squash it into one commit with a repo-style message (in the base branch\'s checkout):', '',
             '```sh', f'git merge --squash {branch}'] + keep_out + ["git commit -F- <<'EOF'"] + msg
            + ['EOF', '```', ''])


PLAN_GLOB = ':(glob).claude/plans/active/NIGHTLANE-*.md'


def plans_in_branch(r):
    """True when the lane's commits change its goal/progress files (nightlane's own repo commits them)."""
    from nightlane import core
    repo, branch = r.get('worktree') or r.get('repo'), r.get('branch')
    start = r.get('own_from') or r.get('start_sha')  # own_from: a plan file a merge of the base brought is not its
    if not (repo and start and branch and os.path.isdir(str(repo))):
        return False
    return bool(core.git_out(['diff', '--name-only', f'{start}..{branch}', '--', PLAN_GLOB], repo))


TEST_NAME = 'nightlane-test-'  # CONTRIBUTING: throwaway workspaces/lanes of live checks are named so


def throwaway(st):
    """A lane from a live check (goal file or branch named `nightlane-test-*`): never the manager's news."""
    names = (os.path.basename(str(st.get('goal') or '')), str(st.get('branch') or '').rsplit('/', 1)[-1])
    return any(TEST_NAME in n.lower() for n in names)


def due(st):
    """A finish that gets a hand-off block (not stopped on purpose, not a live check's throwaway lane)."""
    return not (st.get('status') != 'finished' or not st.get('finished_at') or st.get('finished_reason') == SKIP_REASON
                or throwaway(st))


def log_line(s, st, state_dir=None):
    """R2 (fix-followups): write this finish's block and return the lane-log line that says where it really went: the file of
    the lane's own repo's manager (`target`), or 'no manager for <repo>: kept in its report' when that repo has none.
    None when there is nothing to say (skipped, already written, could not write)."""
    p = write(s, st, state_dir)
    if p:
        return f'hand-off written to {p}'
    if due(st) and target(st, state_dir) is None:
        try:
            from nightlane import supervisor
            home = supervisor.lane_home(st)
        except Exception:
            home = None
        repo = os.path.basename(os.path.normpath(home or st.get('repo') or '')) or '?'
        return f'no manager for {repo}: kept in its report'
    return None


def write(s, st, state_dir=None):
    """Append the block for this finish once. Returns the file written to, or None (skipped / already there /
    could not write)."""
    if not due(st):
        return None
    p = target(st, state_dir)  # only the lane's own repo's manager gets it
    if not p:
        return None
    mark = MARK.format(key=key(st))
    try:
        os.makedirs(os.path.dirname(os.path.abspath(p)), exist_ok=True)
        with open(p, 'a+') as f:
            fcntl.flock(f, fcntl.LOCK_EX)  # the hook and the supervisor may both try at once
            f.seek(0)
            old = f.read()
            if mark in old:
                return None
            text = block(s, st)
            f.write(('\n' if old and not old.endswith('\n\n') else '') + text)
        return p
    except Exception:
        return None


def gone(st):
    """Why this lane's hand-off is no news any more, or None. 'throwaway test lane' for a live check's
    lane; 'worktree removed' when its worktree folder is
    gone; 'branch merged into <base>' when its branch has commits since the start and its tip is in the base branch
    (queue base, else the goal's `Base:` line). A branch with no commits is never "merged": its questions still
    matter."""
    if throwaway(st):
        return 'throwaway test lane'
    try:
        from nightlane import core, goalfile
        wt = st.get('worktree')
        if wt and not os.path.isdir(str(wt)):
            return 'worktree removed'
        repo, branch = wt or st.get('repo'), st.get('branch')
        base = st.get('base') or goalfile.goal_base(st.get('goal'))
        if not (repo and branch and base):
            return None
        tip = core.git_out(['rev-parse', '--verify', '-q', f'{branch}^{{commit}}'], repo)
        if not tip or tip == st.get('start_sha'):
            return None
        if core.git_out(['merge-base', '--is-ancestor', tip, base], repo) is not None:
            return f'branch merged into {base}'
    except Exception:
        return None
    return None


def owner_questions(st, prose):
    """The open `nightlane ask` questions of the lane (id, options, how to answer), then the prose
    ones (**Ask:**, BLOCKED(owner)); a prose line that starts with an asked question's id is that question again."""
    from nightlane import ask
    opened = ask.open_questions(st)
    ids = {str(q.get('id')) for q in opened}
    rest = [p for p in prose or [] if (str(p).replace(':', ' ').split() or [''])[0] not in ids]
    return [ask.handoff_line(q) for q in opened] + rest


def facts(st):
    """What can still be said about a lane whose goal or git history can't be read: 'worktree removed',
    'branch merged into <base>', 'branch <b> no longer exists', 'goal file is gone'. Never raises."""
    out = []
    try:
        from nightlane import core, goalfile
        wt, repo, branch = st.get('worktree'), st.get('repo'), st.get('branch')
        if wt and not os.path.isdir(str(wt)):
            out.append('worktree removed')
        here = next((d for d in (wt, repo) if d and os.path.isdir(str(d))), None)
        base = st.get('base') or goalfile.goal_base(st.get('goal'))
        if here and branch:
            tip = core.git_out(['rev-parse', '--verify', '-q', f'{branch}^{{commit}}'], here)
            if not tip:
                out.append(f'branch {branch} no longer exists')
            elif (base and tip != st.get('start_sha')
                  and core.git_out(['merge-base', '--is-ancestor', tip, base], here) is not None):
                out.append(f'branch merged into {base}')
        elif branch and not here and repo and repo != wt:
            out.append('repository folder not found')
        g = st.get('goal')
        if g and not os.path.isfile(str(g)):
            out.append('goal file is gone')
    except Exception:
        pass
    return out


ASK_MARK = '<!-- nightlane:ask {key} -->'


def ask_key(st, q):
    """One question of one goal, the same however often a cycle asks it again."""
    from nightlane import goalfile
    norm = goalfile.norm_ask(q)  # "(still open from cycle 1) …" and `code` are the same question
    return hashlib.sha1(f"{os.path.basename(str(st.get('goal') or '?'))}\0{norm}".encode()).hexdigest()[:12]


def asked_before(text, st):
    """The questions this goal already put in the handoff file (reworded copies are not written again)."""
    name = os.path.basename(str(st.get('goal') or '?'))
    out = []
    for sec in ('\n' + (text or '')).split('\n## ')[1:]:
        head, _, body = sec.partition('\n')
        if f'— {name} asks the manager' in head:
            out += [ln[2:] for ln in body.split('\n') if ln.startswith('- ')]
    return out


def write_asks(s, st, state_dir=None, at=None):
    """The lane's open questions for the manager (`**Ask(manager):**`, and owner questions about another
    lane's files or work) go to the handoff file as they come, each once. Returns the file, or None."""
    if throwaway(st):
        return None
    try:
        from nightlane import goalfile, report
        g = goalfile.parse_goal(st.get('goal')) or goalfile.parse_goal_text('')
        p = goalfile.parse_progress(st.get('progress')) or goalfile.parse_progress_text('')
        owner = [f"{q['id'] or '?'}: {q['question']}" for q in g['owner_questions']] + list(p['asks'])
        _, qs = goalfile.split_for_manager(owner, g, p, st.get('goal'))
        if not qs:
            return None
        path_ = target(st, state_dir)
        if not path_:
            return None
        os.makedirs(os.path.dirname(os.path.abspath(path_)), exist_ok=True)
        with open(path_, 'a+') as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            f.seek(0)
            old = f.read()
            asked = asked_before(old, st)
            new = [q for q in dict.fromkeys(qs) if ASK_MARK.format(key=ask_key(st, q)) not in old
                   and not any(goalfile.same_ask(q, a) for a in asked)]
            if not new:
                return None
            when = f"{(at or dt.datetime.now()):%Y-%m-%d %H:%M}"
            lines = [f"## {when} — {os.path.basename(str(st.get('goal') or '?'))} asks the manager "
                     f"(cycle {st.get('cycle') or '?'}, tab {s})", '',
                     'These questions are for the manager, not the owner: they are about another lane\'s files '
                     'or work.', '']
            for q in new:
                lines += [ASK_MARK.format(key=ask_key(st, q)), f'- {q}']
            f.write(('\n' if old and not old.endswith('\n\n') else '') + '\n'.join(lines) + '\n')
        return path_
    except Exception:
        return None


def pointer(st, state_dir=None):
    """' Its hand-off: "<heading>" in <file>.' for the manager's wake prompt ('' when the lane writes none)."""
    if st.get('finished_reason') == SKIP_REASON or not st.get('finished_at'):
        return ''
    p = target(st, state_dir)
    if not p:
        return ''
    title = heading(st).split(' finished (')[0]  # '2026-11-30 12:00 — NIGHTLANE-x.md': the block's heading starts so
    return f' Its hand-off is the block "## {title} …" in {p}.'
