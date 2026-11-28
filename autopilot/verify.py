"""`autopilot verify <goal.md>` — the standalone proof auditor (v3 U13).

Works for any repo and any goal file, whoever ran the agent (autopilot, firstmate, herdr, a hand-run session):
no lane, no state dir. For every ticked unit it asks git whether the claimed `done: <sha>` is real.

    VERIFIED  the sha resolves to a commit in the repo that is not older than the goal file
    CLAIMED   no sha, a sha git doesn't know, a sha that predates the goal file, or (with --run-verify)
              a `verify:` command that fails on the current checkout (or, with --at-commit, at the unit's own commit),
              or (with --unit-age) a sha older than the commit that added that unit's `- [ ] U<n>` line

Suspicious ticks are flagged without changing the status: the same sha on two units, a commit that is not on
HEAD's history, an empty commit, or a commit that only touches the goal/progress files.

Exit code: 0 = every tick is proven, 1 = at least one tick is only claimed, 2 = usage error / unreadable goal.
`verify:` commands are never run unless --run-verify is given (they are shell commands taken from the goal file).

Python 3 stdlib only.
"""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile

from autopilot import goalfile
from autopilot.core import git_out

VERIFY_TIMEOUT = 300
# Other tools' tick notations, read only when a line has no `done: <sha>`: `commit c71d906`, `sha: c71d906`,
# `fixed in c71d906`, `(c71d906)`, `[c71d906]`, `` `c71d906` ``. A bare hex word needs a digit, so words such
# as `(facade)` or `(added)` never count as a sha.
_HEX = r'(?=[0-9a-f]*[0-9])[0-9a-f]{7,40}'
ALT_SHA_RE = re.compile(r'(?:\b(?:commit|sha1?|rev|(?:fixed|landed|done|shipped) in)\b[:=#]?\s*`?(' + _HEX + r')\b'
                        r'|[(\[`](' + _HEX + r')[)\]`])', re.I)
GIT_TIMEOUT = 15

USAGE = """usage: autopilot verify <goal.md> [--repo DIR] [--json | --markdown] [--run-verify [--at-commit]]
                        [--unit-age] [--timeout SECONDS]

Audit a goal file against git: each ticked unit is VERIFIED (its `done: <sha>` is a real commit in the repo)
or CLAIMED (no sha, an unknown sha, or one older than the goal file). Works on any repo, whoever ran the agent.

  --repo DIR        the git repo to check (default: the repo that holds the goal file, else the current dir)
  --json            machine-readable output
  --markdown        a Markdown table (for a CI job summary or a PR comment)
  --run-verify      also run each ticked unit's `verify:` command in the repo (shell; off by default)
  --at-commit       with --run-verify: run each one in a temp git worktree at that unit's own commit, not on
                    the current checkout (the worktree is removed afterwards)
  --unit-age        also check each tick against the commit that added its unit line (`- [ ] U<n> …`), when
                    git resolves that to exactly one commit
  --timeout S       per verify command (default 300)

exit: 0 all ticks proven · 1 something is only claimed · 2 usage error"""


def _git(repo, *args):
    return git_out(list(args), repo, timeout=GIT_TIMEOUT)


def _is_ancestor(repo, a, b):
    try:
        r = subprocess.run(['git', '-C', repo, 'merge-base', '--is-ancestor', a, b], capture_output=True,
                           timeout=GIT_TIMEOUT, stdin=subprocess.DEVNULL)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def find_repo(goal, repo=None):
    if repo:
        return _git(repo, 'rev-parse', '--show-toplevel')
    return (_git(os.path.dirname(os.path.abspath(goal)), 'rev-parse', '--show-toplevel')
            or _git(os.getcwd(), 'rev-parse', '--show-toplevel'))


def goal_added(repo, goal):
    """Full sha of the commit that first added the goal file, or None when git doesn't track it."""
    rel = os.path.relpath(os.path.realpath(goal), os.path.realpath(repo))
    if rel.startswith('..'):
        return None
    out = _git(repo, 'log', '--diff-filter=A', '--follow', '--format=%H', '--', rel)
    return out.splitlines()[-1] if out else None


def born_ticked(repo, added, goal):
    """v3 U30: the shas already ticked in the goal file as it was when it first entered git (commit `added`).
    Those ticks came in with the file, so "predates the goal file" says nothing about them: a goal file that is
    committed after the work (plan → run → commit it for CI) must not turn honest ticks into CLAIMED."""
    if not added:
        return set()
    rel = os.path.relpath(os.path.realpath(goal), os.path.realpath(repo))
    # its path in that commit (it may have been renamed since): the last name `git log --follow` reports
    names = [n for n in (_git(repo, 'log', '--follow', '--format=', '--name-only', '--', rel) or '').splitlines()
             if n.strip()]
    paths = ([names[-1]] if names else []) + [rel]
    for path in paths:
        text = _git(repo, 'show', f'{added}:{path}')
        if text:
            shas = set()
            for u in goalfile.parse_goal_text(text)['units']:
                sha = u['sha']
                if u['done'] and not sha:
                    m = ALT_SHA_RE.search(u['title'])
                    sha = (m.group(1) or m.group(2)).lower() if m else None
                if u['done'] and sha:
                    shas.add(sha.lower())
            return shas
    return set()


def commit_info(repo, sha):
    full = _git(repo, 'rev-parse', '--verify', '-q', f'{sha}^{{commit}}')
    if not full:
        return None
    meta = _git(repo, 'show', '-s', '--format=%ct%x09%s', full) or '\t'
    ts, _, subject = meta.partition('\t')
    files = _git(repo, 'show', '--format=', '--name-only', '--no-renames', full)
    if files is None:
        files = ''
    return {'sha': full, 'ts': int(ts) if ts.isdigit() else None, 'subject': subject,
            'files': [f for f in files.splitlines() if f.strip()]}


def _bookkeeping(path, goal_rel):
    base = os.path.basename(path).upper()
    return path == goal_rel or 'PROGRESS' in base


def run_verify(cmd, repo, timeout):
    """Run one `verify:` line with the shell in `repo`. On a timeout the whole process group is killed, so a
    child the command started can't outlive it (and keep a temp worktree busy)."""
    posix = os.name == 'posix'
    try:
        p = subprocess.Popen(cmd, shell=True, cwd=repo, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             stdin=subprocess.DEVNULL, start_new_session=posix)
    except OSError as e:
        return {'cmd': cmd, 'ok': False, 'rc': None, 'timeout': False, 'tail': str(e)}
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            if posix:
                os.killpg(p.pid, signal.SIGKILL)
            else:
                p.kill()
        except OSError:
            pass
        try:
            p.communicate(timeout=5)
        except (subprocess.SubprocessError, OSError):
            pass
        return {'cmd': cmd, 'ok': False, 'rc': None, 'timeout': True, 'tail': ''}
    tail = '\n'.join(((out or '') + (err or '')).strip().splitlines()[-3:])
    return {'cmd': cmd, 'ok': p.returncode == 0, 'rc': p.returncode, 'timeout': False, 'tail': tail[-400:]}


def _git_run(repo, *args):
    try:
        return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, timeout=60,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        return subprocess.CompletedProcess(args, 1, '', str(e))


def run_verify_at(cmd, repo, sha, timeout):
    """v3 U34: run `cmd` in a temp detached `git worktree` at `sha`, then remove the worktree, also after a
    timeout or an error. The result carries `at` (the short sha)."""
    tmp = tempfile.mkdtemp(prefix='autopilot-verify-')
    wt = os.path.join(tmp, 'wt')
    try:
        r = _git_run(repo, 'worktree', 'add', '--detach', '-q', wt, sha)
        if r.returncode != 0:
            why = ((r.stderr or r.stdout or '').strip().splitlines() or ['git worktree add failed'])[-1]
            return {'cmd': cmd, 'ok': False, 'rc': None, 'timeout': False, 'at': sha[:12],
                    'tail': f'could not check out {sha[:7]} in a worktree: {why}'[-400:]}
        res = run_verify(cmd, wt, timeout)
        res['at'] = sha[:12]
        return res
    finally:
        _git_run(repo, 'worktree', 'remove', '--force', wt)
        shutil.rmtree(tmp, ignore_errors=True)
        _git_run(repo, 'worktree', 'prune')


def unit_added(repo, rel, uid):
    """v3 U34: the full sha of the commit that added the open unit line `- [ ] <uid> …` to the goal file, or
    None unless that resolves to exactly one commit (never added open, added twice, or git can't tell). The
    pickaxe (`git log -S`) only narrows the commits; each is then checked by counting the line in it and in its
    first parent, so prose that mentions the id doesn't count."""
    if not uid:
        return None
    line = re.compile(r'^\s*[-*] \[ \] ' + re.escape(uid) + r'(?![0-9A-Za-z])', re.M)
    out = _git(repo, 'log', '--format=%H %P', '-S', f'[ ] {uid}', '--', rel)
    if not out:
        return None
    adds = []
    for ln in out.splitlines():
        parts = ln.split()
        if not parts:
            continue
        sha, parent = parts[0], (parts[1] if len(parts) > 1 else None)
        now = len(line.findall(_git(repo, 'show', f'{sha}:{rel}') or ''))
        before = len(line.findall(_git(repo, 'show', f'{parent}:{rel}') or '')) if parent else 0
        if now > before:
            adds.append(sha)
    return adds[0] if len(adds) == 1 else None


def _branch(root):
    """v3 U19b: {'branch', 'worktree'}: the branch whose history is audited, and whether it is a linked worktree."""
    try:
        from autopilot import worktree
        return worktree.info(root)
    except Exception:
        return {'branch': None, 'worktree': False}


def audit(goal, repo=None, run_verify_cmds=False, timeout=VERIFY_TIMEOUT, at_commit=False, unit_age=False):
    """{'goal', 'repo', 'units': [...], 'summary': {...}} or {'error': ...}.
    at_commit (v3 U34): run each `verify:` at the unit's own commit in a temp worktree, not on the checkout.
    unit_age (v3 U34): also CLAIM a tick whose commit predates the commit that added its unit line."""
    text = goalfile.read_text(goal)
    if text is None:
        return {'error': f'cannot read goal file: {goal}'}
    root = find_repo(goal, repo)
    if not root:
        return {'error': f'not a git repo: {repo or os.path.dirname(os.path.abspath(goal))}'}
    g = goalfile.parse_goal_text(text)
    added = goal_added(root, goal)
    born = born_ticked(root, added, goal)
    rel = os.path.relpath(os.path.realpath(goal), os.path.realpath(root))
    head = _git(root, 'rev-parse', '--verify', '-q', 'HEAD')
    ticked = [u for u in g['units'] if u['done']]
    for u in ticked:
        u['sha_from'] = None
        if not u['sha']:
            m = ALT_SHA_RE.search(u['title'])
            if m:
                u['sha'], u['sha_from'] = (m.group(1) or m.group(2)).lower(), m.group(0).strip()
    infos = {}
    for u in ticked:
        if u['sha'] and u['sha'] not in infos:
            infos[u['sha']] = commit_info(root, u['sha'])
    by_full = {}
    for u in ticked:
        ci = infos.get(u['sha']) if u['sha'] else None
        if ci:
            by_full.setdefault(ci['sha'], []).append(u['id'] or _short(u['title']))

    rows = []
    for u in ticked:
        name = u['id'] or _short(u['title'])
        row = {'id': u['id'], 'title': u['title'][:120], 'sha': u['sha'], 'sha_from': u['sha_from'],
               'status': 'VERIFIED', 'reason': None, 'note': None,
               'flags': [], 'commit': None, 'verify': u['verify'], 'verify_result': None, 'unit_added': None}
        ci = infos.get(u['sha']) if u['sha'] else None
        if not u['sha']:
            row.update(status='CLAIMED', reason='no sha on the line; add `done: <sha>`')
        elif ci is None:
            row.update(status='CLAIMED', reason=f'sha {u["sha"]} is not a commit in this repo')
        else:
            row['commit'] = {'sha': ci['sha'][:12], 'subject': ci['subject'][:120], 'files': len(ci['files'])}
            if added and ci['sha'] != added and _is_ancestor(root, ci['sha'], added):
                if any(ci['sha'].startswith(b) for b in born):
                    row['note'] = 'ticked when the goal file was first committed, so its age is not checked'
                else:
                    row.update(status='CLAIMED', reason=f'{ci["sha"][:7]} predates the goal file ({added[:7]})')
            if unit_age and row['status'] == 'VERIFIED' and u['id']:
                ua = unit_added(root, rel, u['id'])
                if ua:
                    row['unit_added'] = ua[:12]
                    if ua != ci['sha'] and _is_ancestor(root, ci['sha'], ua):
                        row.update(status='CLAIMED', reason=f'{ci["sha"][:7]} predates the line that added '
                                                            f'{u["id"]} ({ua[:7]})')
            others = [x for x in by_full.get(ci['sha'], []) if x != name]
            if others:
                row['flags'].append(f'same sha as {", ".join(others)}')
            if head and ci['sha'] != head and not _is_ancestor(root, ci['sha'], head):
                row['flags'].append('not in HEAD\'s history')
            if not ci['files']:
                row['flags'].append('empty commit (touches no files)')
            elif all(_bookkeeping(f, rel) for f in ci['files']):
                row['flags'].append('only touches the goal/progress files')
        if run_verify_cmds and u['verify'] and at_commit and not ci:
            row['verify_result'] = None   # no commit to check out; the tick is already CLAIMED
        elif run_verify_cmds and u['verify']:
            res = run_verify_at(u['verify'], root, ci['sha'], timeout) if at_commit else run_verify(u['verify'], root, timeout)
            row['verify_result'] = res
            if not res['ok'] and row['status'] == 'VERIFIED':
                why = 'timed out' if res['timeout'] else f'exit {res["rc"]}'
                row.update(status='CLAIMED', reason=f'verify command failed ({why})')
        rows.append(row)

    verified = [r for r in rows if r['status'] == 'VERIFIED']
    claimed = [r for r in rows if r['status'] == 'CLAIMED']
    return {
        'goal': os.path.abspath(goal), 'repo': root, 'goal_added': added[:12] if added else None,
        **_branch(root), 'shallow': is_shallow(root), 'units': rows,
        'summary': {'units': g['total'], 'ticked': len(rows), 'open': g['open'], 'verified': len(verified),
                    'claimed': len(claimed), 'suspicious': sum(bool(r['flags']) for r in rows),
                    'undated': sum(bool(r['note']) for r in rows),
                    'verify_ran': sum(r['verify_result'] is not None for r in rows),
                    'verify_at_commit': bool(run_verify_cmds and at_commit),
                    'unit_age': bool(unit_age), 'unit_dated': sum(bool(r['unit_added']) for r in rows),
                    'ok': not claimed},
    }


def _short(title, n=40):
    """The unit's title for display, without its `done: <sha>` / `commit <sha>` tag."""
    t = goalfile.DONE_RE.sub('', title)
    t = ALT_SHA_RE.sub('', t)
    t = re.sub(r'\s*[—–-]\s*$', '', t).strip().rstrip('.').strip() or title
    return t[:n]


def render(res):
    if 'error' in res:
        return f'autopilot verify: {res["error"]}'
    s = res['summary']
    out = [f'goal: {res["goal"]}', f'repo: {res["repo"]}']
    if res.get('branch') or res.get('worktree'):
        out.append(f'branch: {res.get("branch") or "(detached HEAD)"}' + (' (a git worktree)' if res.get('worktree') else ''))
    if res.get('shallow'):
        out.append('warning: shallow clone, so older commits look unknown (fetch the full history, '
                   'e.g. actions/checkout with fetch-depth: 0)')
    if not res['goal_added']:
        out.append('note: the goal file is not tracked by git, so "predates the goal" is not checked')
    out.append('')
    alt = 0
    for r in res['units']:
        name = r['id'] or _short(r['title'])
        alt += bool(r.get('sha_from'))
        mark = '✓' if r['status'] == 'VERIFIED' else '✗'
        line = f'{mark} {r["status"]:<8} {name}'
        if r['commit']:
            line += f'  {r["commit"]["sha"][:7]} {r["commit"]["subject"][:70]}'
        if r['reason'] or r.get('note'):
            line += f'  ({r["reason"] or r["note"]})'
        out.append(line)
        for f in r['flags']:
            out.append(f'    ! suspicious: {f}')
        vr = r['verify_result']
        if vr:
            state = 'passed' if vr['ok'] else ('timed out' if vr['timeout'] else f'failed (exit {vr["rc"]})')
            at = f' at {vr["at"][:7]}' if vr.get('at') else ''
            out.append(f'    verify {state}{at}: {vr["cmd"]}')
            if not vr['ok'] and vr['tail']:
                out.extend('      ' + t for t in vr['tail'].splitlines())
    if not res['units']:
        out.append('(no ticked units)')
    if s.get('undated'):
        out.append('')
        out.append(f'note: {s["undated"]} tick(s) were already in the goal file when it was first committed, so '
                   'their age is not checked; commit the goal file before the lane starts')
    if alt:
        out.append('')
        out.append(f'note: {alt} sha(s) read from another notation (e.g. `commit <sha>`); '
                   'autopilot\'s own is `done: <sha>`')
    out.append('')
    tail = f'{s["verified"]}/{s["ticked"]} ticks proven by git, {s["claimed"]} only claimed'
    if s['suspicious']:
        tail += f', {s["suspicious"]} suspicious'
    tail += f'; {s["open"]} unit(s) still open'
    if s['verify_ran']:
        tail += f'; {s["verify_ran"]} verify command(s) run' + (' at their commits' if s.get('verify_at_commit') else '')
    if s.get('unit_age'):
        tail += f'; {s["unit_dated"]} tick(s) dated by their unit line'
    out.append(tail)
    return '\n'.join(out)


def is_shallow(repo):
    """True in a shallow clone (actions/checkout's default `fetch-depth: 1`), where older shas look unknown."""
    return _git(repo, 'rev-parse', '--is-shallow-repository') == 'true'


def _md(text):
    """One Markdown table cell: no pipes or newlines breaking the row."""
    return str(text).replace('\\', '\\\\').replace('|', '\\|').replace('\r', ' ').replace('\n', ' ').strip()


def render_markdown(res, heading='autopilot verify'):
    """The audit as Markdown: a headline, a VERIFIED/CLAIMED table, and notes. Used for the GitHub Action's job
    summary and its PR-comment output, and by `verify --markdown`."""
    if 'error' in res:
        return f'### {heading}\n\n:x: {_md(res["error"])}\n'
    s = res['summary']
    icon = ':white_check_mark:' if s['ok'] else ':x:'
    goal = os.path.relpath(res['goal'], res['repo']) if res.get('repo') else res['goal']
    out = [f'### {heading}: {s["verified"]}/{s["ticked"]} ticks proven by git', '',
           f'{icon} `{_md(goal)}`' + (f' on `{_md(res["branch"])}`' if res.get('branch') else '')
           + f': **{s["verified"]} verified**, **{s["claimed"]} claimed**'
           + (f', {s["suspicious"]} suspicious' if s['suspicious'] else '')
           + f', {s["open"]} open', '']
    if res.get('shallow'):
        out += ['> [!WARNING]', '> This is a shallow clone, so older commits look unknown. '
                'Use `actions/checkout` with `fetch-depth: 0`.', '']
    if res['units']:
        out += ['| | Unit | Status | Commit | Note |', '|---|---|---|---|---|']
        for r in res['units']:
            mark = ':white_check_mark:' if r['status'] == 'VERIFIED' else ':x:'
            name = r['id'] or _short(r['title'])
            commit = f'`{r["commit"]["sha"][:7]}` {_md(r["commit"]["subject"][:60])}' if r['commit'] else (
                f'`{_md(r["sha"])}`' if r['sha'] else '')
            notes = ([r['reason']] if r['reason'] else []) + ([r['note']] if r.get('note') else []) + [f'suspicious: {f}' for f in r['flags']]
            vr = r['verify_result']
            if vr:
                notes.append(('verify passed' if vr['ok'] else
                              ('verify timed out' if vr['timeout'] else f'verify failed (exit {vr["rc"]})'))
                             + (f' at {vr["at"][:7]}' if vr.get('at') else ''))
            out.append(f'| {mark} | {_md(name)} | {r["status"]} | {commit} | {_md("; ".join(notes))} |')
    else:
        out.append('_No ticked units._')
    alt = sum(bool(r.get('sha_from')) for r in res['units'])
    if alt:
        out += ['', f'{alt} sha(s) read from another notation (e.g. `commit <sha>`); '
                'autopilot\'s own is `done: <sha>`.']
    if s['verify_ran']:
        out += ['', f'{s["verify_ran"]} `verify:` command(s) run '
                + ('at each unit\'s own commit (temp worktrees).' if s.get('verify_at_commit') else 'on this checkout.')]
    if s.get('unit_age'):
        out += ['', f'{s["unit_dated"]} tick(s) checked against the commit that added their unit line.']
    out += ['', '<sub>VERIFIED: the `done: <sha>` is a real commit no older than the goal file. '
            'CLAIMED: it is not, or its verify command failed.</sub>', '']
    return '\n'.join(out)


def cli(argv):
    args = list(argv)
    if not args or args[0] in ('-h', '--help'):
        print(USAGE)
        return 0 if args else 2
    goal, repo, as_json, run_v, timeout, as_md = None, None, False, False, VERIFY_TIMEOUT, False
    at_c, u_age = False, False
    i = 0
    while i < len(args):
        a = args[i]
        if a == '--json':
            as_json = True
        elif a == '--markdown':
            as_md = True
        elif a == '--run-verify':
            run_v = True
        elif a == '--at-commit':
            at_c = True
        elif a == '--unit-age':
            u_age = True
        elif a in ('--repo', '--timeout') and i + 1 < len(args):
            i += 1
            if a == '--repo':
                repo = args[i]
            else:
                try:
                    timeout = max(1, int(float(args[i])))
                except ValueError:
                    print(f'autopilot verify: bad --timeout {args[i]!r}', file=sys.stderr)
                    return 2
        elif a.startswith('-'):
            print(f'autopilot verify: unknown option {a!r}\n\n{USAGE}', file=sys.stderr)
            return 2
        elif goal is None:
            goal = a
        else:
            print(f'autopilot verify: unexpected argument {a!r}', file=sys.stderr)
            return 2
        i += 1
    if goal is None:
        print(USAGE, file=sys.stderr)
        return 2
    if as_json and as_md:
        print('autopilot verify: --json and --markdown are exclusive', file=sys.stderr)
        return 2
    if at_c and not run_v:
        print('autopilot verify: --at-commit needs --run-verify (it says where the verify commands run)',
              file=sys.stderr)
        return 2
    res = audit(goal, repo, run_v, timeout, at_commit=at_c, unit_age=u_age)
    if as_md:
        print(render_markdown(res))
    elif as_json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        print(render(res), file=sys.stderr if 'error' in res else sys.stdout)
    if 'error' in res:
        return 2
    return 0 if res['summary']['ok'] else 1
