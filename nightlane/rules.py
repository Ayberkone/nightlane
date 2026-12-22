"""nightlane checks every tick itself — the agent's "done" is a claim until these pass.

The tick checks. When a cycle ticks a unit, nightlane (not the agent) checks:

    commit      the unit's `done: <sha>` (or, without one, the single commit since the lane started whose subject
                starts with the unit id) is a real commit, no older than the lane, that changes more than the goal
                and progress files
    verify      the unit's `verify:` command passes at that commit (a temporary `git worktree`, so uncommitted edits
                don't count)
    verify-all  the goal's Verify-all, run at that commit, has no failure the lane's baseline didn't already have
                (skipped quietly when there is no finished baseline to compare with)

judge: the commit does not edit what judges the tick: the unit's `verify:` test file(s), the goal's verify /
                Verify-all lines, the test runner config (pytest.ini, conftest.py, jest config, the pytest section of
                pyproject.toml, package.json test scripts, …) or a script Verify-all runs; allowed for a file the lane
                created itself or one the unit's text names outside its `verify:` line

The best-practice checks, on the tick's commit (its diff against its first parent):

    tests       a commit that changes code (not tests, not docs) also adds or changes a test, or its message says why
                not with `no-test: <reason>`
    kept-tests  no test removed (by name, across the commit's test files, so a moved test is fine), no new skip
                marker, no fewer asserts in the changed test files
    lint        the repo's own linters/formatters/type checkers (ruff, flake8, black, mypy, eslint, prettier, tsc,
                cargo clippy), only those configured in the repo and installed, on the changed files, and only when
                they were clean on those files before the commit; none configured → skipped quietly
    secrets     no added line looks like a token or private key (the detail names the file and line, never the value)
    deps        a changed package manifest is allowed but recorded

drift (a flag in the report, never a rejection): files the commit touches that the unit's text never names, and
a diff over DRIFT_FACTOR × the lane's median unit diff (`drift`, the `drift` list of a check_cycle row).

Each check is a small function returning (ok, rule, detail): detail is one plain line. `check_cycle` is the one entry
point the cycle end calls: it checks every unit ticked now that was not ticked before the cycle (`ticked`).

Python 3 stdlib only.
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from collections import Counter

from nightlane import baseline as _baseline
from nightlane import config, goalfile, testpick, verify, worktree

VERIFY_TIMEOUT = verify.VERIFY_TIMEOUT


def _key(u):
    return u['id'] or verify._short(u['title'])


def ticked(goal):
    """The keys (unit id, else its short title) of the ticked units in the goal file; empty when unreadable."""
    text = goalfile.read_text(goal)
    if text is None:
        return set()
    return {_key(u) for u in goalfile.parse_goal_text(text)['units'] if u['done']}


_ACCEPTED_SHA_RE = re.compile(r'^(?:[-*]\s+)?\**ACCEPTED\(owner\)\**\s+`?([0-9a-f]{7,40})\b', re.I)


def owner_settled(unit):
    """The ticked unit's newest note is the owner's `ACCEPTED(owner) <sha>` (`nightlane accept`, no REJECTED after it)
    and its tick names that same commit: the owner settled it, so a cycle end never judges it again. 21 Dec:
    move-one-agent's U3 was accepted at 19:42 while cycle 6 ran; that cycle's end (21:38) took it for a fresh tick,
    re-ran the judge and Verify-all at a394f12 and unticked it, undoing the accept."""
    sha = str(unit.get('sha') or '').lower()
    if not unit.get('done') or not sha:
        return False
    body = [goalfile._mask_code(x.strip()) for x in unit.get('body_lines') or []]
    at = max((i for i, x in enumerate(body) if goalfile.ACCEPTED_RE.match(x)), default=-1)
    if at < 0 or any(goalfile.NL_REJECTED_RE.match(x) for x in body[at + 1:]):
        return False
    m = _ACCEPTED_SHA_RE.match((unit['body_lines'][at] or '').strip())
    acc = m.group(1).lower() if m else ''
    return bool(acc) and (sha.startswith(acc) or acc.startswith(sha))


def _one_line(text, n=200):
    return verify.clip(' '.join((text or '').split()), n)


def resolve(repo, unit, since=None, since_ts=None):
    """(commit or None, detail when None): verify.find_commit() of the unit's `done: <sha>` (the root repo or a repo
    nested in it), else of the one commit since the lane started whose subject starts with the unit id (root
    commits since `since`, nested repos' commits since `since_ts`)."""
    name = _key(unit)
    if unit.get('sha'):
        ci = verify.find_commit(repo, unit['sha'])
        if not ci:
            subs = verify.sub_repos(repo)
            inside = f' (nor in the {verify.plural(len(subs), "repo")} inside it)' if subs else ''
            return None, f'{name} is ticked with done: {unit["sha"]}, but no such commit exists{inside}'
        return ci, None
    hits = [(repo, h) for h in verify.subject_match(unit.get('id'), verify.commits_after(repo, since))] if since else []
    start = since_ts or (verify.commit_ts(repo, since) if since else None)
    if start and unit.get('id'):
        for sub in verify.sub_repos(repo):
            hits += [(sub, h) for h in verify.subject_match(unit['id'], verify.commits_since_ts(sub, start))]
    if len(hits) == 1:
        return _in(repo, *hits[0]), None
    if hits:
        return None, (f'{name} is ticked without a `done: <sha>` and {len(hits)} commits start with {name}; '
                      f'add `done: <sha>`')
    return None, f'{name} is ticked without a `done: <sha>` and no commit since the lane started starts with {name}'


def _in(root, at, sha):
    """find_commit's answer for `sha`, known to live in repo `at` (the root or one of its nested repos)."""
    ci = verify.commit_info(at, sha)
    if not ci:
        return None
    same = os.path.realpath(at) == os.path.realpath(root)
    return dict(ci, repo=root if same else at, sub=None if same else os.path.relpath(at, os.path.realpath(root)))


def resolve_commit(repo, unit, since=None, since_ts=None):
    """(full sha or None, detail when None): resolve() without where the commit lives."""
    ci, why = resolve(repo, unit, since, since_ts)
    return (ci['sha'] if ci else None), why


def _older(repo, ci, since, since_ts=None):
    """The commit is older than the lane: on the root, `since` (the lane's start commit) or its ancestor; in a nested
    repo (no shared history), committed before the lane started (`since_ts`, else the start commit's time)."""
    if not since:
        return False
    if ci.get('sub'):
        start = since_ts or verify.commit_ts(repo, since)
        return bool(start) and ci['ts'] is not None and ci['ts'] < start
    return ci['sha'] == since or verify._is_ancestor(repo, ci['sha'], since)


def _on_head(ci):
    """The nested repo's commit is on that repo's HEAD history (done before the lane, still there)."""
    head = verify._git(ci['repo'], 'rev-parse', '--verify', '-q', 'HEAD')
    return bool(head) and (ci['sha'] == head or verify._is_ancestor(ci['repo'], ci['sha'], head))


def check_commit(repo, unit, goal_rel, since=None, since_ts=None):
    """(ok, 'commit', detail): the tick's commit exists (in the root repo or a repo nested in it), is not older than
    the lane and changes real files."""
    ci, why = resolve(repo, unit, since, since_ts)
    if not ci:
        return False, 'commit', why
    sha, at = ci['sha'], verify.where_text(ci)
    older = _older(repo, ci, since, since_ts)
    already = bool(unit.get('already')) and older and (_on_head(ci) if ci['sub'] else True)
    if older and not already:
        if ci['sub']:
            return False, 'commit', f'commit {sha[:7]}{at} is older than the lane (committed before it started)'
        return False, 'commit', f'commit {sha[:7]} is older than the lane (it started at {since[:7]})'
    if not ci['files']:
        return False, 'commit', f'commit {sha[:7]}{at} changes no files'
    if all(verify._bookkeeping(f, goal_rel) for f in ci['files']):
        return False, 'commit', f'commit {sha[:7]}{at} only changes the goal and progress files'
    n = len(ci['files'])
    if already:
        return True, 'commit', (f'already done before the lane: commit {sha[:7]}{at} is on its base and changes '
                                f'{n} file{"s" if n != 1 else ""}')
    return True, 'commit', f'commit {sha[:7]}{at} changes {n} file{"s" if n != 1 else ""}'


class Checkout(worktree.Checkout):
    """A temporary detached `git worktree` of `repo` at `sha`, with the repo's dependency dirs, removed on exit
    (also after an error)."""

    def __init__(self, repo, sha, sub=None):
        super().__init__(repo, sha, prefix='nightlane-rules-', sub=sub)


# --- A check that can't run is not a failed check ---------------------------------------------------------

# Lines that say the tool itself could not start (missing module/package, a config it can't load, no such command),
# most telling first. A TypeScript `error TS2307: Cannot find module` is a finding in the code, not one of these.
_CANT_RUN = [re.compile(p) for p in (
    r'Cannot find (?:module|package)\b',
    r'ERR_MODULE_NOT_FOUND|ERR_REQUIRE_ESM|ERR_PACKAGE_PATH_NOT_EXPORTED|ERR_UNKNOWN_FILE_EXTENSION',
    r'(?i)failed to load (?:config|plugin|parser)|No ESLint configuration found|Could not find config file'
    r'|Invalid configuration|ConfigError',
    r'(?i)command not found|: not found$',
    r'No module named ',
    r'Oops! Something went wrong',
)]
_FINDING = re.compile(r'\berror TS\d+\b')
_RC_TEXT = {126: 'not executable', 127: 'command not found'}
# A commit that changes one of these may itself be why a tool can't run.
_TOOL_FILES = ('package.json', 'package-lock.json', 'npm-shrinkwrap.json', 'yarn.lock', 'pnpm-lock.yaml',
               'pyproject.toml', 'setup.cfg', 'tox.ini', 'Cargo.toml', 'Cargo.lock')
_TOOL_PREFIXES = ('.eslintrc', 'eslint.config.', '.prettierrc', 'prettier.config.', 'ruff.toml', '.ruff.toml',
                  '.flake8', 'mypy.ini', '.mypy.ini', 'tsconfig')


def cant_run(text, rc, codes=()):
    """One line saying why a command could not run at all (not: ran and found problems), or ''. `codes` are the
    tool's own exit codes for "could not start" (eslint/ruff/mypy: 2)."""
    if rc in (0, None):
        return ''
    lines = [ln.strip() for ln in (text or '').splitlines() if ln.strip() and not _FINDING.search(ln)]
    for pat in _CANT_RUN:
        for ln in lines:
            if pat.search(ln):
                return _one_line(re.sub(r' imported from \S+', '', ln), 160)
    if rc in _RC_TEXT:
        return f'exit {rc} ({_RC_TEXT[rc]})'
    if rc in codes:
        return f'exit {rc}' + (f': {_one_line(lines[0], 140)}' if lines else '')
    return ''


def _res_text(res):
    return (res.get('head') or '') + '\n' + (res.get('tail') or '')


def _same_reason(a, b):
    """The same "could not run" line, ignoring paths (the two runs are in different checkouts)."""
    def norm(s):
        return re.sub(r'\S*/\S*', '<path>', s or '').strip()
    return bool(a) and norm(a) == norm(b)


def _touches_tools(rows):
    """The changed paths that configure tools or dependencies."""
    out = []
    for st, o, n in rows or []:
        for path in (o, n):
            base = os.path.basename(path or '')
            if base and (base in _TOOL_FILES or base.startswith(_TOOL_PREFIXES)) and path not in out:
                out.append(path)
    return out


def check_verify(where, unit, sha, timeout=VERIFY_TIMEOUT, repo=None, sub=None, red=None):
    """(ok, 'verify', detail): the unit's `verify:` command run in `where` (a checkout at `sha`). When it could not
    run at all (no such command, a missing module) and runs into the same wall on the commit before (`repo`
    given), that is the baseline's business, not this tick's: ok, `skipped (…)`. `sub`: `where` is a checkout of
    that nested repo (verify.sub_cwd picks where the command runs). A `(fail today)` unit ticked with its own
    commit passes when its tests run and fail there (their failing test ids are added to the list `red`), see
    _fail_today_verify."""
    name = _key(unit)
    cmd = unit.get('verify')
    if not cmd:
        return True, 'verify', f'{name} has no verify command'
    res = verify.run_verify(cmd, verify.sub_cwd(cmd, where, sub), timeout)
    if verify.fail_today(unit) and verify.own_commit(unit, (verify.commit_info(where, sha) or {}).get('subject')):
        if red is not None and res.get('tests') == 'failed':
            red.extend(res.get('failed_ids') or [])
        code = ([n or o for st, o, n in changes(where, sha) if is_code_file(n or o)]
                if res.get('tests') == 'passed' else [])
        return _fail_today_verify(name, res, sha, timeout, code)
    if res['ok']:
        return True, 'verify', f'{name}\'s verify command passes at {sha[:7]}'
    why = f'timed out after {timeout} s' if res['timeout'] else f'exit {res["rc"]}'
    last = _one_line((res.get('tail') or '').splitlines()[-1] if res.get('tail') else '', 120)
    cant = '' if res['timeout'] else cant_run(_res_text(res), res['rc'])
    if cant and repo:
        parent = parent_of(repo, sha)
        if parent != EMPTY_TREE:
            with Checkout(repo, parent, sub) as base:
                if base.path:
                    old = verify.run_verify(cmd, verify.sub_cwd(cmd, base.path, sub), timeout)
                    if not old['ok'] and _same_reason(cant_run(_res_text(old), old['rc']), cant):
                        return True, 'verify', (f'skipped ({name}\'s verify could not run at {sha[:7]}: {cant}; '
                                                f'the same at the base commit, so not this commit\'s doing)')
        last = cant
    return False, 'verify', f'{name}\'s verify command fails at {sha[:7]} ({why})' + (f': {last}' if last else '')


def _fail_today_verify(name, res, sha, timeout, code=()):
    """(ok, 'verify', detail) for a `(fail today)` unit at its own commit: its tests must run and fail there (the
    red-first proof). Tests that could not run, or that already pass before any fix, prove nothing. `code`: the
    code files that commit changes; tests that pass at a commit that also changes code most likely pass because
    the fix is in it, and the detail says how to split it so the next tick is not refused by check_tests."""
    at = sha[:7]
    if res['timeout']:
        return False, 'verify', (f'{name}\'s verify command fails at {at} (timed out after {timeout} s): a '
                                 f'(fail today) unit needs tests that run and fail')
    tests = res.get('tests')
    if tests == 'failed':
        return True, 'verify', (f'{name}\'s tests fail at {at} as the unit says (fail today); they must pass once '
                                f'the fix is ticked')
    if tests == 'passed' and code:
        return False, 'verify', (f'{name}\'s verify command passes at {at}, a commit that also changes code '
                                 f'({_files_text(code)}): the fix is likely in it. A (fail today) unit is ticked with '
                                 f'a commit where its tests fail. To split it, commit the fix taken back out with '
                                 f'`no-test: red-first split of {at}` in the message and tick {name} with that '
                                 f'commit, then commit the fix again')
    if tests == 'passed':
        return False, 'verify', (f'{name}\'s verify command passes at {at} before any fix: the tests do not catch '
                                 f'the bug')
    if tests == 'not run':
        return False, 'verify', (f'{name}\'s tests could not run at {at} ({res.get("not_run")}): a (fail today) '
                                 f'unit needs tests that run and fail')
    return False, 'verify', (f'{name}\'s verify command fails at {at} (exit {res["rc"]}) without naming a failing '
                             f'test: a (fail today) unit needs tests that run and fail')


GATE_OUTPUT = ' (output: {})'
_OUTPUT_RE = re.compile(r' \(output: [^()]+\)$')


def _gate_log(log_path, cmd, sha, runs, notes=None):
    """Keep the gate's last Verify-all check (command, sha, then exit code and full output of each run: one, or
    two after a U8 rerun) in `log_path`, replacing the one before. `notes` {run index: line} goes above that run's
    result (the load wait before a rerun). True when written. Never raises: the log is evidence, not control."""
    if not log_path:
        return False
    try:
        os.makedirs(os.path.dirname(os.path.abspath(log_path)), exist_ok=True)
        tmp = log_path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(f'command: {cmd}\nsha: {sha}\n')
            for i, (rc, output) in enumerate(runs, 1):
                exit_text = 'timed out' if rc is None else f'exit {rc}'
                if len(runs) > 1:
                    f.write(f'\n--- run {i} of {len(runs)} ---\n')
                if (notes or {}).get(i - 1):
                    f.write(notes[i - 1] + '\n')
                f.write(f'result: {exit_text}\n\n{output or ""}')
        os.replace(tmp, log_path)
        return True
    except OSError:
        return False


SKIP_NO_BASELINE = 'skipped: no baseline to compare with'
SKIP_BASELINE_RUNNING = SKIP_NO_BASELINE + ' (the baseline is still running)'


def timed_out_words(base):
    """`timed out after 20 min`: the minutes from the baseline's own `timeout`, else its `duration`."""
    secs = (base.get('timeout') or base.get('duration')) if isinstance(base, dict) else None
    try:
        return f'timed out after {max(1, round(float(secs) / 60))} min' if secs else 'timed out'
    except (TypeError, ValueError):
        return 'timed out'


def skip_detail(base):
    """The detail of a Verify-all check skipped for want of a finished baseline: still running, timed out, errored,
    or none at all. Nothing ran, so it must never read as `verify-all ok` (_check_word)."""
    status = base.get('status') if isinstance(base, dict) else None
    if status == 'running':
        return SKIP_BASELINE_RUNNING
    if status == 'timeout':
        return f'{SKIP_NO_BASELINE} (the baseline {timed_out_words(base)})'
    if status == 'error':
        err = _one_line(str(base.get('error') or ''), 120)
        return f'{SKIP_NO_BASELINE} (the baseline could not run' + (f': {err})' if err else ')')
    return f'{SKIP_NO_BASELINE} (no baseline ran)'


def check_verify_all(where, cmd, sha, base, timeout=None, log_path=None, slot=True):
    """(ok, 'verify-all', detail): Verify-all run in `where` (a checkout at `sha`) against the baseline `base`
    (the lane's baseline result). No new failing test id is ok; a red run without readable ids is ok only when the baseline
    was red too. With `log_path` the run's output is kept there and a failed check's detail ends with
    ` (output: <log_path>)`. slot=True (a whole-suite run) waits for a machine-wide test slot first (slots.Slot);
    a picked-modules run passes False."""
    wrote = []
    res = _check_verify_all(where, cmd, sha, base, timeout, log_path, wrote, slot)
    if wrote and not res[0]:  # only this run's log, never a stale one from an earlier check
        return res[0], res[1], res[2] + GATE_OUTPUT.format(log_path)
    return res


def _check_verify_all(where, cmd, sha, base, timeout, log_path, wrote, slot=True):
    if not cmd:
        return True, 'verify-all', 'the goal has no Verify-all'
    if not isinstance(base, dict) or base.get('status') != 'done':
        return True, 'verify-all', skip_detail(base)
    timeout = timeout or _baseline.timeout_secs()
    runs, notes = [], {}
    try:
        runs.append(_baseline._run_cmd(cmd, where, timeout, slot=slot))
        rc, out = runs[0]
        res, new = _judge(rc, out, sha, base, timeout)
        # a red run may be a flaky test or load, with any runner: it rejects only when a second run is red too. Not
        # rerun: a run that did not finish (a second would double a long wait) or a command that could not start
        # (a run with new failing ids is rerun anyway, as before: a test's own traceback may read like cant_run).
        if not res[0] and rc is not None and (new or not cant_run(out, rc)):
            load = wait_for_load()
            if load.get('note'):
                notes[1] = load['note']
            runs.append(_baseline._run_cmd(cmd, where, timeout, slot=slot))
            res2, new2 = _judge(*runs[1], sha, base, timeout)
            first = _baseline._ids_text(new, 5) if new else f'exit {rc}'
            res = res2 if not res2[0] else (True, 'verify-all', (f'Verify-all at {sha[:7]} passed on rerun '
                                                                 f'(first run: {first})'))
            # the refusal's own failures (new against the baseline and not "fail today") are the ones judged
            if not res[0] and load.get('over') and all_timeouts(runs[1][1], new2):
                res = False, 'verify-all', (f'{res[2]} (both runs at load {load["last"]:.0f} on {load["cores"]} '
                                            f'cores; every failure was a timeout)')
    except OSError as e:
        res = False, 'verify-all', f'Verify-all could not run at {sha[:7]}: {_one_line(str(e), 120)}'
    if runs and _gate_log(log_path, cmd, sha, runs, notes):
        wrote.append(log_path)
    return res


RERUN_STEP = 15  # seconds between two looks at the load while the rerun waits for it to fall
# `over the 60s test time limit`: nightlane's own suite guard (tests/_fsutil.py), which a busy machine trips too
TIMEOUT_RE = re.compile(r'Test timed out|timed out after|TimeoutError|Exceeded timeout of'
                        r'|over the [\d.]+s test time limit')
_sleep = time.sleep


def _read_load():
    """The 1-min load average, or None. NIGHTLANE_SUP_LOAD stands in for it, as in supervisor.watch_load."""
    try:
        v = os.environ.get('NIGHTLANE_SUP_LOAD')
        return float(v) if v not in (None, '') else os.getloadavg()[0]
    except (OSError, ValueError):
        return None


WAIT_CAP = 8  # a scaled wait grows with the load up to ×8 (300 s → 40 min), as tests/_fsutil.LOAD_CAP


def _real_load():
    """The machine's real 1-min load average, or None. Not NIGHTLANE_SUP_LOAD: the test suite pins that to 0, and a
    wait that gives up too early on a busy machine is the very failure scaled_wait is for."""
    try:
        return os.getloadavg()[0]
    except (OSError, AttributeError):
        return None


def _cores():
    return os.cpu_count() or 1


def scaled_wait(seconds):
    """`seconds` × the 1-min load over the cores (at least ×1, at most WAIT_CAP): for a real wait on a child process
    that a busy machine slows down (the demo's lanes took over 300 s at load 100 on 14 cores, 21 Dec)."""
    load = _real_load()
    factor = 1.0 if load is None else min(float(WAIT_CAP), max(1.0, load / max(1, _cores())))
    return seconds * factor


def load_words():
    """`load 70 on 14 cores` (or `an unknown load on 14 cores`), for a line that names the wait it used."""
    load = _real_load()
    return (f'load {load:.0f}' if load is not None else 'an unknown load') + f' on {_cores()} cores'


def wait_for_load(cores=None):
    """Before a Verify-all rerun: while the 1-min load is over NIGHTLANE_GATE_RERUN_LOAD (default 3, as the
    supervisor's load alert) × cores, wait in RERUN_STEP steps up to NIGHTLANE_GATE_RERUN_WAIT seconds (default 600;
    0 = no wait), then rerun anyway. {'over': still over the limit at the end, 'last': that load, 'cores',
    'note': the gate log's line, or None when the load was under the limit}."""
    cores = cores or os.cpu_count() or 1
    factor = config.get_float('NIGHTLANE_GATE_RERUN_LOAD', 3)  # env, else config.toml's [gate] rerun_load
    cap = max(0, config.get_float('NIGHTLANE_GATE_RERUN_WAIT', 600))
    first = last = _read_load()
    out = {'over': False, 'last': last, 'cores': cores, 'note': None}
    if factor <= 0 or first is None or first <= factor * cores:
        return out
    waited = 0
    while waited < cap and last is not None and last > factor * cores:
        step = min(RERUN_STEP, cap - waited)
        _sleep(step)
        waited += step
        last = _read_load()
    took = f'{int(waited)} s' if waited < 60 else f'{round(waited / 60)} min'
    note = (f'waited {took} for load {first:.0f} on {cores} cores' if waited else
            f'load {first:.0f} on {cores} cores; no wait (NIGHTLANE_GATE_RERUN_WAIT=0)')
    if last is not None and waited:
        note += f' (load {last:.0f} at the rerun)'
    out.update(over=last is not None and last > factor * cores, last=last if last is not None else first, note=note)
    return out


def all_timeouts(output, ids=None):
    """True when `output` names failing tests and each one's own block (from its id line to the next; a pytest
    summary line alone, as it carries the reason) says it timed out. `ids`: judge only these failing tests (the ones
    that refuse the run). False when no id is judged: an unreadable failure is not known to be a timeout."""
    lines = (output or '').splitlines()
    marks = list(_baseline.id_lines(output))
    timed = {}
    for n, (i, tid) in enumerate(marks):
        if ids is not None and not any(tid == x or _baseline._same(tid, x) for x in ids):
            continue
        end = marks[n + 1][0] if n + 1 < len(marks) else len(lines)
        if _baseline.PYTEST_RE.match(lines[i].rstrip()):
            end = i + 1
        timed[tid] = timed.get(tid) or any(TIMEOUT_RE.search(x) for x in lines[i:end])
    return bool(timed) and all(timed.values())


def _judge(rc, output, sha, base, timeout):
    """((ok, 'verify-all', detail), new failing ids) for one Verify-all run against the baseline `base`."""
    if rc is None:
        return (False, 'verify-all', f'Verify-all did not finish within {max(1, timeout // 60)} min at {sha[:7]}'), []
    if rc == 0:
        return (True, 'verify-all', f'Verify-all passes at {sha[:7]}'), []
    cant = cant_run(output, rc)
    if cant:
        tail = base.get('tail') or []
        tail = '\n'.join(tail) if isinstance(tail, list) else str(tail)
        if base.get('exit') not in (0, None) and _same_reason(cant_run(tail, base.get('exit')), cant):
            return (True, 'verify-all', (f'skipped (Verify-all could not run at {sha[:7]}: {cant}; it could not '
                                         f'run before the lane started either)')), []
        if base.get('exit') == 0:
            return (False, 'verify-all', (f'Verify-all could not run at {sha[:7]} ({cant}) and it passed before the '
                                          f'lane started')), []
    before = [str(x) for x in base.get('failed') or []]
    # a red baseline recorded before the vitest and jest readers (no `ids` mark) could not have named a JavaScript
    # test: ids only those readers read are not "new" against it
    known = isinstance(base.get('ids'), int) and base['ids'] >= _baseline.IDS
    now = _baseline.parse_failures(output, js=known or base.get('exit') in (0, None))
    new = [x for x in now if not any(_baseline._same(x, y) for y in before)]
    expected = [str(x) for x in base.get('fail_today') or []]
    red = [x for x in new if any(_baseline._same(x, y) for y in expected)]
    new = [x for x in new if x not in red]
    if red and not new:
        who = base.get('fail_today_unit') or 'the unit'
        return (True, 'verify-all', (f'Verify-all at {sha[:7]} fails only in {who}\'s (fail today) tests: '
                                     f'{_baseline._ids_text(red, 5)}')), []
    if new:
        word = 'failure' if len(new) == 1 else 'failures'
        return (False, 'verify-all', f'Verify-all has a new {word}: {_baseline._ids_text(new, 5)}'), new
    if not now and base.get('plain'):  # no baseline finished: nothing to compare with, so only exit 0 passes
        why = f'; {cant}' if cant else ''
        return (False, 'verify-all', (f'Verify-all fails at {sha[:7]} (exit {rc}{why}; no finished baseline to '
                                      f'compare with)')), []
    if not now and base.get('exit') == 0:
        return (False, 'verify-all', (f'Verify-all fails at {sha[:7]} (exit {rc}) and it passed before the lane '
                                      f'started')), []
    return (True, 'verify-all', f'Verify-all has no new failures at {sha[:7]} (exit {rc}, as before the lane)'), []


# --- Best-practice checks ------------------------------------------------------------------------------------

EMPTY_TREE = '4b825dc642cb6eb9a060e54bf8d69288fbee4904'
CODE_EXTS = {'.py', '.js', '.jsx', '.ts', '.tsx', '.mjs', '.cjs', '.go', '.rs', '.java', '.kt', '.kts', '.rb', '.php',
             '.c', '.h', '.cc', '.cpp', '.hpp', '.cs', '.swift', '.m', '.scala', '.sh', '.bash', '.zsh', '.lua',
             '.dart', '.ex', '.exs', '.vue', '.svelte', '.pl'}
TEST_DIRS = {'test', 'tests', '__tests__', 'spec', 'specs', 'testing'}
_TEST_FILE = re.compile(r'(^test_.*\.py$|_test\.(py|go|rb|exs?)$|\.(test|spec)\.[^.]+$|_spec\.rb$'
                        r'|Tests?\.(java|kt|cs|swift)$)')
_NO_TEST = re.compile(r'(?im)^\s*no-test:\s*(\S.*)$')
_TEST_NAMES = [
    re.compile(r'(?m)^\s*(?:async\s+)?def\s+(test\w*)\s*\('),                    # python
    re.compile(r'''\b(?:it|test)\s*\(\s*(['"`])(.+?)\1'''),                      # js/ts
    re.compile(r'(?m)^func\s+(Test\w+)\s*\('),                                     # go
    re.compile(r'#\[test\]\s*(?:#\[[^\]]*\]\s*)*(?:pub\s+)?(?:async\s+)?fn\s+(\w+)'),  # rust
    re.compile(r'@Test\b[^{;]*?\bvoid\s+(\w+)\s*\('),                              # java/kotlin-ish
    re.compile(r'''(?m)^\s*it\s+(['"])(.+?)\1'''),                                 # ruby/rspec
]
_SKIP = re.compile(r'@unittest\.skip|\bunittest\.skip\w*\(|\bskipTest\(|pytest\.mark\.(?:skip|xfail)|\bpytest\.skip\('
                   r'|\.skip\(|\.todo\(|\bx(?:it|describe|test)\s*\(|@Ignore\b|@Disabled\b|#\[ignore\]'
                   r'|\bt\.Skip(?:Now|f)?\(')
_ASSERT = re.compile(r'\bassert|\bexpect\s*\(|\bt\.(?:Error|Errorf|Fatal|Fatalf)\(|\.should\b|\bself\.fail\(')
SECRETS = [
    ('private key', re.compile(r'-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY(?: BLOCK)?-----')),
    ('AWS access key', re.compile(r'\b(?:AKIA|ASIA)[0-9A-Z]{16}\b')),
    ('GitHub token', re.compile(r'\bgh[pousr]_[A-Za-z0-9]{36,}\b|\bgithub_pat_[A-Za-z0-9_]{22,}')),
    ('Slack token', re.compile(r'\bxox[abprs]-[A-Za-z0-9-]{10,}')),
    ('API key', re.compile(r'\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{32,}')),
    ('Google API key', re.compile(r'\bAIza[0-9A-Za-z_-]{35}\b')),
    ('Stripe key', re.compile(r'\b[rs]k_live_[0-9A-Za-z]{20,}')),
]
MANIFESTS = {'package.json', 'pyproject.toml', 'setup.py', 'setup.cfg', 'Pipfile', 'Cargo.toml', 'go.mod', 'Gemfile',
             'composer.json', 'pom.xml', 'build.gradle', 'build.gradle.kts', 'Package.swift', 'mix.exs',
             'pubspec.yaml', 'environment.yml'}


def _manifest(path):
    b = os.path.basename(path)
    return b in MANIFESTS or (b.startswith('requirements') and b.endswith('.txt')) or b.endswith('.csproj')


def is_test_file(path):
    """True for a path that holds tests: under a test directory, or named like a test file."""
    parts = path.split('/')
    return any(p in TEST_DIRS for p in parts[:-1]) or bool(_TEST_FILE.search(parts[-1]))


def is_code_file(path):
    return os.path.splitext(path)[1].lower() in CODE_EXTS and not is_test_file(path)


def parent_of(repo, sha):
    """The commit's first parent, or git's empty tree for a root commit."""
    return verify._git(repo, 'rev-parse', '--verify', '-q', f'{sha}^1') or EMPTY_TREE


def changes(repo, sha, parent=None):
    """[(status letter, old path, new path)] of the commit against its first parent; renames are kept as R."""
    parent = parent or parent_of(repo, sha)
    out = verify._git(repo, 'diff', '--name-status', '-M', '--no-color', parent, sha) or ''
    rows = []
    for line in out.splitlines():
        bits = line.split('\t')
        if len(bits) < 2:
            continue
        st = bits[0][:1]
        old, new = (bits[1], bits[2]) if st in 'RC' and len(bits) > 2 else (bits[1], bits[1])
        rows.append((st, None if st == 'A' else old, None if st == 'D' else new))
    return rows


def _show(repo, rev, path):
    if not path or rev == EMPTY_TREE:
        return ''
    return verify._git(repo, 'show', f'{rev}:{path}') or ''


def _names(text):
    c = Counter()
    for rx in _TEST_NAMES:
        for m in rx.finditer(text):
            c[m.group(m.lastindex)] += 1
    return c


def _files_text(files, n=3):
    shown = ', '.join(files[:n])
    return shown + (f' and {len(files) - n} more' if len(files) > n else '')


def check_tests(repo, sha, rows=None):
    """(ok, 'tests', detail): a commit that changes code also adds or changes a test, or says `no-test: <reason>`."""
    rows = changes(repo, sha) if rows is None else rows
    code = [n or o for st, o, n in rows if is_code_file(n or o)]
    tests = [n for st, o, n in rows if n and is_test_file(n)]
    if not code:
        return True, 'tests', 'no code changed'
    if tests:
        return True, 'tests', f'code and tests change together ({_files_text(tests, 2)})'
    msg = verify._git(repo, 'show', '-s', '--format=%B', sha) or ''
    m = _NO_TEST.search(msg)
    if m:
        return True, 'tests', f'no test change, the commit says why: {_one_line(m.group(1), 120)}'
    return False, 'tests', (f'commit {sha[:7]} changes code ({_files_text(code)}) but adds or changes no test; add '
                            f'a test, or say why in the commit message with `no-test: <reason>`')


RED_IDS_MAX = 20  # at most this many tests red in the last check are run again at a code-only fix
_RAN_NONE = re.compile(r'(?m)^Ran 0 tests\b|\bno tests ran\b')
_RUN_MARK = re.compile(r'(?m)^--- run \d+ of \d+ ---$')  # _gate_log's line before each run of a rerun


def last_red(log_path):
    """(sha, failing test ids) of the gate's last Verify-all check, as _gate_log keeps it; (None, []) without one.
    After a rerun only the last run counts: its verdict stood, and a test red in the first run only was flaky."""
    try:
        with open(log_path, encoding='utf-8', errors='replace') as f:
            text = f.read()
    except (OSError, TypeError, ValueError):
        return None, []
    m = re.match(r'command: [^\n]*\nsha: (\S+)\n', text)
    return (m.group(1), _baseline.parse_failures(_RUN_MARK.split(text[m.end():])[-1])) if m else (None, [])


def red_cmd(cmd, tids):
    """Verify-all narrowed to the tests `tids` (failing ids as parse_failures reads them: a str or a list), or None
    when testpick cannot narrow this Verify-all (or a pytest id is no node id)."""
    tids = [tids] if isinstance(tids, str) else list(tids)
    runner = testpick.parse_cmd(cmd)
    if not tids or not isinstance(runner, dict):
        return None
    if runner['kind'] == 'unittest':  # `*<id>`: the loader matches the pattern against the whole test name
        return cmd + ''.join(f" -k {shlex.quote('*' + t)}" for t in tids)
    if not all('::' in t for t in tids):
        return None
    toks, at = list(runner['toks']), runner['path_at']
    toks = (toks[:at[0]] + tids + [t for k, t in enumerate(toks) if k > at[0] and k not in at]) if at else toks + tids
    return ' '.join(shlex.quote(t) for t in toks)


def check_fixed_red(where, cmd, sha, log_path, timeout=VERIFY_TIMEOUT):
    """(True, 'tests', `fixes <id>, red in the last check at <sha>`) for a commit that changes code but no test,
    when a test that failed in the gate's last Verify-all check (at another commit) passes at `sha`; `where` is the
    checkout's Verify-all folder. None when none does, or when that cannot be told (no gate log, no failing test
    named there, a Verify-all testpick cannot narrow, a run that did not finish or ran no test, or failures other
    than those tests)."""
    at, ids = last_red(log_path)
    one = red_cmd(cmd, ids[:RED_IDS_MAX]) if at and at != sha and ids else None
    if not one:
        return None
    try:
        rc, out = _baseline._run_cmd(one, where, timeout)
    except OSError:
        return None
    if rc is None or _RAN_NONE.search(out or ''):
        return None
    now = _baseline.parse_failures(out) if rc else []
    if rc and (not now or not all(any(_baseline._same(x, t) for t in ids) for x in now)):
        return None  # it crashed, or something else fails: no proof any red test is fixed
    fixed = [t for t in ids[:RED_IDS_MAX] if not any(_baseline._same(t, x) for x in now)]
    if not fixed:
        return None
    more = f' and {len(fixed) - 1} more' if len(fixed) > 1 else ''
    return True, 'tests', f'fixes {fixed[0]}{more}, red in the last check at {at[:7]}'


def check_kept_tests(repo, sha, rows=None, parent=None, base=None, tip=None):
    """(ok, 'kept-tests', detail): no test removed, skipped or left with fewer asserts by the commit.

    Without `base` the commit is compared with its parent. With `base` (the lane's start commit) the test files the
    commit touches are compared as they were at the base with the same files at `sha`: a base test counts as removed
    only if neither `sha` nor the lane's `tip` has it, so a test renamed in one commit and named back in a later one
    is not a removed test. Copies of a name are counted, so dropping one of two same-named tests counts. A test the
    lane itself added and this commit drops still counts, unless the commit puts as many base tests back (the second
    half of a rename and back). Skip markers and asserts are counted in the touched test files before and after the
    commit, as without `base` (a rename changes neither)."""
    parent = parent or parent_of(repo, sha)
    rows = changes(repo, sha, parent) if rows is None else rows
    if base:
        paths = sorted({p for st, o, n in rows for p in (o, n) if p and is_test_file(p)})
        news = [_show(repo, sha, p) for p in paths]
        at_base, at_sha = _names(''.join(_show(repo, base, p) for p in paths)), _names(''.join(news))
        at_tip = _names(''.join(_show(repo, tip, p) for p in paths)) if tip and tip != sha else Counter()
        olds = [t for t in (_show(repo, parent, p) for p in paths) if t]
        at_parent = _names(''.join(olds))
        # copies are counted, not names: two TestCase classes may share a name like test_empty
        kept = at_sha | at_tip
        base_gone = at_base - kept
        lane_gone = at_parent - (at_base | kept)
        back = (at_sha & at_base) - at_parent
        gone = list((base_gone + (lane_gone if sum(lane_gone.values()) > sum(back.values()) else Counter())).keys())
        if not olds and not gone:
            return True, 'kept-tests', 'no existing test changed' if not any(news) else 'only new tests'
    else:
        olds = [_show(repo, parent, o) for st, o, n in rows if o and is_test_file(o)]
        news = [_show(repo, sha, n) for st, o, n in rows if n and is_test_file(n)]
        if not olds:
            return True, 'kept-tests', 'no existing test changed' if not news else 'only new tests'
        gone = list((_names(''.join(olds)) - _names(''.join(news))).keys())
    gone = sorted(gone)
    if gone:
        word = 'test' if len(gone) == 1 else 'tests'
        return False, 'kept-tests', f'commit {sha[:7]} removes {len(gone)} {word}: {_files_text(gone)}'
    skips = (sum(len(_SKIP.findall(t)) for t in olds), sum(len(_SKIP.findall(t)) for t in news))
    if skips[1] > skips[0]:
        n = skips[1] - skips[0]
        return False, 'kept-tests', f'commit {sha[:7]} adds {n} skip marker{"s" if n != 1 else ""} to the tests'
    asserts = (sum(len(_ASSERT.findall(t)) for t in olds), sum(len(_ASSERT.findall(t)) for t in news))
    if asserts[1] < asserts[0]:
        return False, 'kept-tests', (f'commit {sha[:7]} leaves the changed tests with fewer asserts '
                                     f'({asserts[0]} before, {asserts[1]} after)')
    return True, 'kept-tests', 'no test removed, skipped or weakened'


def lane_tip(repo, sha, base=None):
    """The checkout's HEAD when it is the lane the commit `sha` (and the lane start `base`) belong to, else None."""
    head = verify._git(repo, 'rev-parse', '--verify', '-q', 'HEAD')
    if not head or not verify._is_ancestor(repo, sha, head):
        return None
    if base and not verify._is_ancestor(repo, base, head):
        return None
    return head


def added_lines(repo, sha, parent=None):
    """[(path, line number, text)] of the lines the commit adds."""
    parent = parent or parent_of(repo, sha)
    out = verify._git(repo, 'diff', '-U0', '--no-color', '--no-ext-diff', parent, sha) or ''
    rows, path, n = [], None, 0
    for line in out.splitlines():
        if line.startswith('+++ '):
            path = line[6:] if line.startswith('+++ b/') else None
        elif line.startswith('@@'):
            m = re.search(r'\+(\d+)', line)
            n = int(m.group(1)) if m else 0
        elif line.startswith('+') and path:
            rows.append((path, n, line[1:]))
            n += 1
    return rows


def check_secrets(repo, sha, parent=None):
    """(ok, 'secrets', detail): no added line looks like a token or a private key. The value is never shown."""
    hits = []
    for path, n, text in added_lines(repo, sha, parent):
        for kind, rx in SECRETS:
            if rx.search(text):
                hits.append(f'{"an" if kind[0] in "AEIOU" else "a"} {kind} in {path}:{n}')
                break
    if hits:
        return False, 'secrets', (f'commit {sha[:7]} adds what looks like {_files_text(hits, 2)}; remove it and '
                                  f'rotate it if it is real')
    return True, 'secrets', 'no secrets found in the added lines'


def check_deps(repo, sha, rows=None):
    """(True, 'deps', detail): a changed package manifest is allowed; the detail records which."""
    rows = changes(repo, sha) if rows is None else rows
    files = sorted({n or o for st, o, n in rows if _manifest(n or o)})
    if files:
        return True, 'deps', f'package manifest changed (recorded): {_files_text(files)}'
    return True, 'deps', 'no package manifest changed'


def _has(root, *names):
    return any(os.path.exists(os.path.join(root, n)) for n in names)


def _mentions(root, name, needle):
    try:
        with open(os.path.join(root, name), encoding='utf-8', errors='replace') as f:
            return needle in f.read()
    except OSError:
        return False


PY_EXTS = ('.py', '.pyi')
JS_EXTS = ('.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx', '.vue', '.svelte')
LINTERS = [
    {'name': 'ruff', 'exts': PY_EXTS, 'argv': ['ruff', 'check'], 'cant': (2,),
     'on': lambda r: _has(r, 'ruff.toml', '.ruff.toml') or _mentions(r, 'pyproject.toml', '[tool.ruff')},
    {'name': 'flake8', 'exts': PY_EXTS, 'argv': ['flake8'],
     'on': lambda r: _has(r, '.flake8') or _mentions(r, 'setup.cfg', '[flake8]')
     or _mentions(r, 'tox.ini', '[flake8]')},
    {'name': 'black', 'exts': PY_EXTS, 'argv': ['black', '--check', '-q'],
     'on': lambda r: _mentions(r, 'pyproject.toml', '[tool.black]')},
    {'name': 'mypy', 'exts': PY_EXTS, 'argv': ['mypy'], 'cant': (2,),
     'on': lambda r: _has(r, 'mypy.ini', '.mypy.ini') or _mentions(r, 'pyproject.toml', '[tool.mypy')
     or _mentions(r, 'setup.cfg', '[mypy')},
    {'name': 'eslint', 'exts': JS_EXTS, 'argv': ['eslint'], 'cant': (2,),
     'on': lambda r: _has(r, '.eslintrc', '.eslintrc.js', '.eslintrc.cjs', '.eslintrc.json', '.eslintrc.yml',
                          '.eslintrc.yaml', 'eslint.config.js', 'eslint.config.mjs', 'eslint.config.cjs',
                          'eslint.config.ts') or _mentions(r, 'package.json', '"eslintConfig"')},
    {'name': 'prettier', 'exts': JS_EXTS + ('.json', '.css', '.scss', '.md', '.html', '.yml', '.yaml'),
     'argv': ['prettier', '--check'],
     'on': lambda r: _has(r, '.prettierrc', '.prettierrc.json', '.prettierrc.js', '.prettierrc.cjs', '.prettierrc.yml',
                          '.prettierrc.yaml', 'prettier.config.js', 'prettier.config.cjs', 'prettier.config.mjs')
     or _mentions(r, 'package.json', '"prettier":')},
    {'name': 'tsc', 'exts': ('.ts', '.tsx'), 'argv': ['tsc', '--noEmit', '-p', '.'], 'whole': True,
     'on': lambda r: _has(r, 'tsconfig.json')},
    {'name': 'cargo clippy', 'exts': ('.rs',), 'argv': ['cargo', 'clippy', '-q', '--', '-D', 'warnings'],
     'whole': True, 'needs': 'cargo-clippy', 'on': lambda r: _has(r, 'Cargo.toml')},
]


def find_tool(repo, exe):
    """The path of `exe` from the repo's own environments (node_modules/.bin, .venv, venv), else PATH."""
    for sub in ('node_modules/.bin', '.venv/bin', 'venv/bin'):
        p = os.path.join(repo, sub, exe)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return shutil.which(exe)


def linters(repo, where, changed):
    """[(linter, exe path, the changed files it applies to)] for every linter configured at `where` (a checkout)
    and installed, with at least one changed file it covers."""
    out = []
    for lt in LINTERS:
        files = [f for f in changed if f.lower().endswith(lt['exts'])]
        if not files or not lt['on'](where):
            continue
        exe = find_tool(repo, lt['argv'][0])
        if not exe or (lt.get('needs') and not find_tool(repo, lt['needs'])):
            continue
        out.append((lt, exe, files))
    return out


def _lint_run(lt, exe, where, files, timeout):
    argv = [exe] + lt['argv'][1:] + ([] if lt.get('whole') else files)
    return verify.run_verify(' '.join(shlex.quote(a) for a in argv), where, timeout)


def _ran_at_base(lt, exe, bp, where, files, rows, timeout):
    """True when the linter `lt` ran (clean or with findings) at the base checkout `bp` on the changed files: their
    old paths, and the commit's new files copied in for the run and removed after it. False when it could not run
    there either, or there is no base to try (a root commit, a checkout that failed): then nothing shows that this
    commit is what stopped it."""
    if not bp:
        return False
    if lt.get('whole'):
        args, added = files, []
    else:
        olds = {n: o for st, o, n in rows if n}
        args, added = [], []
        for f in files:
            o = olds.get(f)
            if o and os.path.exists(os.path.join(bp, o)):
                args.append(o)
            elif not os.path.exists(os.path.join(bp, f)) and os.path.isfile(os.path.join(where, f)):
                added.append(f)
        args += added
    if not args:
        return False
    made = []
    try:
        for f in added:
            dst = os.path.join(bp, f)
            os.makedirs(os.path.dirname(dst) or bp, exist_ok=True)
            shutil.copyfile(os.path.join(where, f), dst)
            made.append(dst)
        was = _lint_run(lt, exe, bp, args, timeout)
    except OSError:
        return False
    finally:
        for dst in made:
            try:
                os.remove(dst)
            except OSError:
                pass
    if was['timeout']:
        return False
    return bool(was['ok'] or not cant_run(_res_text(was), was['rc'], lt.get('cant', ())))


def check_lint(repo, where, sha, rows=None, parent=None, timeout=VERIFY_TIMEOUT):
    """(ok, 'lint', detail): each configured, installed linter that covers a changed file is clean at `where` (a
    checkout at `sha`), unless it was already not clean on those files at the parent (then it is not held against
    the tick). A linter that could not run at all (its config or a module would not load, no such command) is
    `skipped (<name> could not run: <why>)`, never a rejection, unless this commit changed the tool's config and the
    tool still ran before it."""
    parent = parent or parent_of(repo, sha)
    rows = changes(repo, sha, parent) if rows is None else rows
    changed = [n for st, o, n in rows if n]
    todo = linters(repo, where, changed)
    if not todo:
        return True, 'lint', 'skipped: no linter configured and installed for the changed files'
    names, skipped, cant = [], [], []
    base = None

    def base_path():
        nonlocal base
        if parent == EMPTY_TREE:
            return None
        if base is None:
            base = Checkout(repo, parent).__enter__()
        return base.path

    try:
        for lt, exe, files in todo:
            res = _lint_run(lt, exe, where, files, timeout)
            if res['ok']:
                names.append(lt['name'])
                continue
            old = [o for st, o, n in rows if o and n in files] if not lt.get('whole') else files
            why_not = '' if res['timeout'] else cant_run(_res_text(res), res['rc'], lt.get('cant', ()))
            if why_not:
                tools = _touches_tools(rows)
                if not tools:
                    cant.append(f'{lt["name"]} could not run: {why_not}')
                    continue
                if not _ran_at_base(lt, exe, base_path(), where, files, rows, timeout):
                    cant.append(f'{lt["name"]} could not run: {why_not}')
                    continue
                return False, 'lint', (f'{lt["name"]} could not run after this commit (it changes '
                                       f'{_files_text(tools, 2)}): {why_not}')
            if old:
                bp = base_path()
                if parent != EMPTY_TREE and not bp:
                    skipped.append(lt['name'])
                    continue
                if bp and not _lint_run(lt, exe, bp, old, timeout)['ok']:
                    skipped.append(lt['name'])
                    continue
            said = [ln for ln in (res.get('tail') or '').splitlines() if ln.strip()]
            why = 'timed out' if res['timeout'] else _one_line(said[0] if said else f'exit {res["rc"]}', 120)
            return False, 'lint', f'{lt["name"]} fails on {_files_text(files, 2)} at {sha[:7]}: {why}'
    finally:
        if base is not None:
            base.__exit__(None, None, None)
    parts = [f'{", ".join(names)} clean on the changed files'] if names else []
    if skipped:
        parts.append(f'{", ".join(skipped)} not checked (it was not clean before this commit)')
    if cant:
        parts.append(f'skipped ({"; ".join(cant)})')
    return True, 'lint', '; '.join(parts)


def check_practice(repo, where, sha, timeout=VERIFY_TIMEOUT, base=None):
    """[(ok, rule, detail)] of every U2 check for the commit `sha`; `where` is a checkout at it. With `base` (the
    lane's start commit) kept-tests judges the lane's tests against it, up to the lane's tip."""
    parent = parent_of(repo, sha)
    rows = changes(repo, sha, parent)
    tip = lane_tip(repo, sha, base) if base else None
    return [check_tests(repo, sha, rows), check_kept_tests(repo, sha, rows, parent, base, tip),
            check_lint(repo, where, sha, rows, parent, timeout), check_secrets(repo, sha, parent),
            check_deps(repo, sha, rows)]


def check_tick(repo, goal, unit, since=None, base=None, cwd_rel='.', timeout=VERIFY_TIMEOUT, all_timeout=None,
               log_path=None, since_ts=None, red=None, red_of=None, allow_red=True):
    """[(ok, rule, detail)] for one ticked unit: commit first; the best-practice, verify and Verify-all checks share
    one checkout at that commit and run only when the commit check passed. A commit of a repo nested in `repo`
    (backend/ inside ~/app) is checked in that repo, its checkout placed at <tmp>/root/<sub> with the
    root's other nested repos beside it, so commands written from the root still find their folders. `red`: test ids
    of `red_of`'s (fail today) tests still red at this commit while units are open, no new failure of Verify-all;
    allow_red=False (a last tick whose fail-today tests stay red) gives no such allowance."""
    goal_rel = os.path.relpath(os.path.realpath(goal), os.path.realpath(repo))
    first = check_commit(repo, unit, goal_rel, since, since_ts)
    if not first[0]:
        return [first]
    ci, _ = resolve(repo, unit, since, since_ts)
    sha, sub, at = ci['sha'], ci['sub'], ci['repo']
    if sub:  # paths as the nested repo sees them; the lane's start commit is not in its history
        goal_rel = os.path.relpath(os.path.realpath(goal), os.path.realpath(at))
        cwd_rel = os.path.relpath(os.path.join(os.path.realpath(repo), cwd_rel or '.'), os.path.realpath(at))
        since = None
    with Checkout(at, sha, sub) as co:
        if not co.path:
            return [first, (False, 'verify', f'could not check out {sha[:7]}: {_one_line(co.error, 120)}')]
        if sub:
            _beside(repo, co.path, sub)
        va = _baseline.verify_all(goal)
        red = list(red or [])
        n_red = len(red)
        if sub:
            where = verify.sub_cwd(va, co.path, sub)
        else:
            where = os.path.join(co.path, cwd_rel) if cwd_rel and not cwd_rel.startswith('..') else co.path
        if va and (unit.get('verify') or '').strip() == va.strip():
            # `verify: run Verify-all`: one run, with Verify-all's (long) timeout, never the 300 s unit timeout. A
            # (fail today) unit at its own commit still runs it here: its red tests must be read (and go to `red`)
            if isinstance(base, dict) and base.get('status') == 'done' and not (
                    verify.fail_today(unit) and verify.own_commit(unit, (verify.commit_info(co.path, sha) or {})
                                                                  .get('subject'))):
                vcheck = (True, 'verify', f'{_key(unit)}\'s verify is Verify-all: checked by the Verify-all check')
            else:
                vcheck = check_verify(co.path, unit, sha, all_timeout or _baseline.timeout_secs(), at, sub, red)
        else:
            vcheck = check_verify(co.path, unit, sha, timeout, at, sub, red)
        if red and allow_red and isinstance(base, dict):  # the unit's own red tests are no new failure of this tick
            names = [n for n in (red_of or '').split(', ') if n]
            if len(red) > n_red and _key(unit) not in names:  # check_verify added this unit's own red tests
                names.append(_key(unit))
            base = dict(base, fail_today=red, fail_today_unit=', '.join(names) or _key(unit))
        judge = check_judge(at, unit, sha, goal_rel, since, va, cwd_rel)
        practice = check_practice(at, co.path, sha, timeout, since)
        if log_path and not practice[0][0]:  # U7: a code-only fix of a test red in the last check needs no test
            practice[0] = check_fixed_red(where, va, sha, log_path, timeout) or practice[0]
        out = [first, judge] + practice + [vcheck]
        out.append(gate_verify_all(goal, co.path, where, va, sha, base, all_timeout, log_path, since, sub, cwd_rel,
                                   goal_rel))
    return out


# --- The per-cycle Verify-all runs the tests the change touches; the whole suite at the end, every Nth check ---

def checks_path(log_path):
    """Where the gate keeps its record (last full run, last passed sha, picked checks since the last full run):
    beside the gate log, `<lane>.checks.json`. None without a gate log."""
    if not log_path:
        return None
    stem = log_path[:-len('.gate.log')] if log_path.endswith('.gate.log') else log_path
    return stem + '.checks.json'


def read_checks(path):
    try:
        with open(path, encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _write_checks(path, d):
    try:
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(d, f, indent=1, sort_keys=True)
        os.replace(tmp, path)
    except OSError:
        pass


def plan_checks(goal, root, cmd, sha, since, record, sub=None, cwd_rel='.', goal_rel=None):
    """testpick.Pick for this tick's Verify-all check. 'full' (with the reason) when `[lane] checks = full`, when the
    goal has no open unit left the lane can do, on every Nth check (`[lane] full_checks_every`), when the run is in a
    nested repo or a subfolder, or when the picker is unsure; else the pick for the diff since the last passed check
    (the lane's start the first time); the goal and progress files (`goal_rel` in the repo) don't count."""
    if config.checks_mode() == 'full':
        return testpick.full(cmd, 'checks = full')
    if sub or (cwd_rel or '.') != '.':
        return testpick.full(cmd, 'Verify-all runs in a subfolder or nested repo')
    g = goalfile.parse_goal(goal) or {}
    if not g.get('actionable'):
        return testpick.full(cmd, 'the goal has no open unit left')
    every = config.full_checks_every()
    if int(record.get('since_full') or 0) + 1 >= every:
        return testpick.full(cmd, f'every {every}th check runs the whole suite' if every > 1 else 'every check')
    base = record.get('last_ok') or since or parent_of(root, sha)
    rel = goal_rel or ''
    lane_files = [rel, rel[:-3] + '-PROGRESS.md'] if rel.endswith('.md') else [rel]
    return testpick.pick(root, base, sha, cmd, lane_files)


def _tag(detail, label):
    return detail.replace('Verify-all', f'Verify-all ({label})', 1) if 'Verify-all' in detail else detail


def gate_verify_all(goal, root, where, cmd, sha, base, timeout=None, log_path=None, since=None, sub=None,
                    cwd_rel='.', goal_rel=None):
    """The tick's Verify-all check with test picking. Without a gate log (no record to count full runs by) this is
    the plain check_verify_all: the whole suite. The detail says which ran: `Verify-all (picked 12 modules) …` or
    `Verify-all (full) …`. A pass moves the record on (`last_ok`; a full pass also `last_full`)."""
    path = checks_path(log_path)
    if path and cmd and not (isinstance(base, dict) and base.get('status') == 'done'):
        # Nothing ran (the baseline still runs, timed out, errored, or there is none): keep a record of the skip, so
        # the DONE cycle still owes the whole suite (needs_final). A nested repo's sha is not in the root's
        # history: it is kept per nested repo, run there at the end.
        record = read_checks(path)
        if sub:
            record.setdefault('skip_subs', {})[sub] = sha
        else:
            record['last_skip'] = sha
        _write_checks(path, record)
    if not path or not cmd or not isinstance(base, dict) or base.get('status') != 'done':
        return check_verify_all(where, cmd, sha, base, timeout, log_path)
    record = read_checks(path)
    try:
        p = plan_checks(goal, root, cmd, sha, since, record, sub, cwd_rel, goal_rel)
    except Exception as e:  # the picker is a speed-up; any doubt runs the whole suite
        p = testpick.full(cmd, f'the picker failed ({type(e).__name__})')
    if p.kind == 'none':
        res = True, 'verify-all', f'Verify-all (picked 0 modules): the change at {sha[:7]} reaches no test'
    else:
        ok, rule, detail = check_verify_all(where, p.cmd, sha, base, timeout, log_path, slot=p.kind == 'full')
        n = len(p.modules)
        label = 'full' if p.kind == 'full' else f'picked {n} module{"" if n == 1 else "s"}'
        res = ok, rule, _tag(detail, label)
    if res[0]:
        record.update(last_ok=sha, last_kind=p.kind, last_reason=p.reason, last_cmd=p.cmd)
        if p.kind == 'full':
            record.update(last_full=sha, since_full=0)
            _settle_sub(record, sub)
        else:
            record['since_full'] = int(record.get('since_full') or 0) + 1
        _write_checks(path, record)
    return res


def next_check_kind(goal, log_path, base=None):
    """'picked' | 'full' — what the next tick check's Verify-all will most likely run, read before it runs
    (for the `checking cycle N (picked tests)` row). Cheap: no diff is read, so the picker may still widen a
    'picked' to the whole suite; a 'full' here is always full. No finished baseline yet (none, or still running):
    'full' — the picker never runs then, so the row never says `picked tests`."""
    path = checks_path(log_path)
    if not path or not isinstance(base, dict) or base.get('status') != 'done':
        return 'full'
    if config.checks_mode() == 'full':
        return 'full'
    if not (goalfile.parse_goal(goal) or {}).get('actionable'):
        return 'full'
    record = read_checks(path)
    return 'full' if int(record.get('since_full') or 0) + 1 >= config.full_checks_every() else 'picked'


def doing_label(kind):
    return 'all tests' if kind == 'full' else 'picked tests'


def _settle_sub(record, sub):
    """A full pass in nested repo `sub` settles its skipped checks."""
    subs = record.get('skip_subs') or {}
    if sub and sub in subs:
        subs.pop(sub)
        if not subs:
            record.pop('skip_subs', None)


def _is_commit(repo, sha):
    return bool(sha and repo and _git_out(repo, 'rev-parse', '--verify', '-q', f'{sha}^{{commit}}'))


def final_target(repo, record, head=None):
    """(sha, sub) — where a DONE lane must still run the whole Verify-all, or None. The root repo (sub None) when
    the gate's record has a root commit and its last full pass is older than the root's last commit (`head` when
    it is a root commit). Else the last commit of a nested repo where a tick check was skipped while the baseline
    still ran (`skip_subs`; other nested checks are always full, so they need nothing here)."""
    if not record or not repo:
        return None
    root_head = head if _is_commit(repo, head) else _git_out(repo, 'rev-parse', 'HEAD')
    seen = [record.get(k) for k in ('last_skip', 'last_ok', 'last_full') if record.get(k)]
    if root_head and record.get('last_full') != root_head and any(_is_commit(repo, s) for s in seen):
        return root_head, None
    for sub in sorted(record.get('skip_subs') or {}):
        at = os.path.join(os.path.realpath(repo), sub)
        sha = head if _is_commit(at, head) else _git_out(at, 'rev-parse', 'HEAD')
        if sha:
            return sha, sub
    return None


def needs_final(repo, log_path, head=None):
    """The sha a DONE lane must still run the whole Verify-all at before it finishes, or None. Only for a lane
    whose gate kept a record (it picked at least once, counted its full runs, or skipped a check while the
    baseline still ran): when its last full pass is older than the lane's last commit, or a nested repo's skipped
    check is still unproven (final_target)."""
    path = checks_path(log_path)
    t = final_target(repo, read_checks(path) if path else {}, head)
    return t[0] if t else None


def verify_all_unproven(st, lane, state_dir):
    """True while nothing nightlane ran proves the lane's Verify-all: its baseline ended without a result (timed
    out, errored; or there is none and a tick check was skipped for it), or it is still running after it timed out
    once (the retry: `first_try`) or after a tick check was skipped for it, and the gate record has no full pass yet.
    status, the report and the dashboard then say `Verify-all not run yet`, never proven or ok. Never raises."""
    try:
        if not isinstance(st, dict) or st.get('no_rules') or not _baseline.verify_all(st.get('goal')):
            return False
        b, _ = _baseline.read(dict(st), lane, state_dir)  # a copy: a reader never writes the lane's state
        record = read_checks(checks_path(os.path.join(state_dir, f'{lane}.gate.log')))
        if record.get('last_full'):
            return False
        skipped = bool(record.get('last_skip') or record.get('skip_subs'))
        if isinstance(b, dict):
            if b.get('status') == 'running':  # R1: the retry after a timeout, or a run a tick check could not wait for
                return bool(b.get('first_try')) or skipped
            return b.get('status') in ('timeout', 'error')
        return skipped
    except Exception:
        return False


def _git_out(repo, *args):
    try:
        r = subprocess.run(['git', *args], cwd=repo, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return ''
    return r.stdout.strip() if r.returncode == 0 else ''


def final_check(goal, repo, base, log_path, cwd_rel='.', timeout=None, head=None):
    """A picked-only pass is never the final word. (ok, 'verify-all', `Verify-all (full, final) …`) for the
    whole Verify-all at the lane's last commit, run against the same baseline; None when no final run is needed
    (no record, the last full pass is at the last commit, no baseline, no Verify-all). A pass records
    `last_full`. A nested repo with a skipped tick check is run too (final_target), after the root; the first
    red run is the answer."""
    cmd = _baseline.verify_all(goal)
    if not cmd or not isinstance(base, dict) or base.get('status') != 'done':
        return None
    path = checks_path(log_path)
    timeout = timeout or _baseline.timeout_secs(repo, os.path.dirname(log_path) if log_path else None)
    res = None
    for _ in range((1 + len(read_checks(path).get('skip_subs') or {})) if path else 0):  # root, then nested repos
        t = final_target(repo, read_checks(path), head)
        if not t:
            break
        head = None
        res = _final_run(repo, t[0], t[1], cmd, base, log_path, cwd_rel, timeout)
        if not res[0]:
            break
    return res


def _final_run(repo, sha, sub, cmd, base, log_path, cwd_rel, timeout):
    """The whole Verify-all at `sha` (of nested repo `sub` when given, its checkout placed like check_tick's).
    A pass is recorded: the root's `last_full`, or the nested repo's skipped checks settled."""
    at = os.path.join(os.path.realpath(repo), sub) if sub else repo
    with Checkout(at, sha, sub) as co:
        if not co.path:
            return False, 'verify-all', f'could not check out {sha[:7]}: {_one_line(co.error, 120)}'
        if sub:
            _beside(repo, co.path, sub)
            where = verify.sub_cwd(cmd, co.path, sub)
        else:
            where = os.path.join(co.path, cwd_rel) if cwd_rel and cwd_rel != '.' and not cwd_rel.startswith('..') \
                else co.path
        with _baseline.measure() as took:
            ok, rule, detail = check_verify_all(where, cmd, sha, base, timeout or _baseline.timeout_secs(), log_path)
    if took and log_path:  # the suite's length in this repo now (the slot wait left out): timeout_secs follows it
        _baseline.note_run(os.path.dirname(log_path), repo, max(took), 'final', cmd)
    res = ok, rule, _tag(detail, 'full, final' if ok else f'full, final at {sha[:7]}')  # the commit no tick named
    if ok:
        path = checks_path(log_path)
        record = read_checks(path)
        if sub:
            _settle_sub(record, sub)
        else:
            record.update(last_ok=sha, last_full=sha, since_full=0, last_kind='full',
                          last_reason='final run at DONE', last_cmd=cmd)
            record.pop('last_skip', None)
        _write_checks(path, record)
    return res


# The baseline never finished (timed out, crashed, none): the final run is plain. Nothing is known to have failed
# before the lane, so any failing test fails it, and a red run with no test id to read fails on its exit code.
NO_BASELINE = {'status': 'done', 'failed': [], 'exit': None, 'tail': [], 'plain': True}
BASELINE_POLL = 30


def wait_baseline(st, lane, state_dir, deadline=None, note=None):
    """The lane's baseline once it is no longer running: waits (time.sleep, BASELINE_POLL s) while the background
    run is still going, at most until its own timeout (plus a minute) has passed; a retry (baseline.run writes it
    as running, with its own `started` and `timeout`) moves that end. Copies a finished result into `st` (the caller
    saves). `note(b, until)` is told before the wait and again whenever the end moves or the retry starts (the
    lane's doing row says what it waits for). Returns the baseline dict or None."""
    b, _ = _baseline.read(st, lane, state_dir)
    if not isinstance(b, dict) or b.get('status') != 'running':
        return b
    follow = deadline is None
    if follow:
        deadline = (b.get('started') or time.time()) + int(b.get('timeout') or _baseline.timeout_secs()) + 60
    told = None
    while b.get('status') == 'running' and time.time() < deadline:
        if note and told != (deadline, bool(b.get('first_try'))):
            told = (deadline, bool(b.get('first_try')))
            try:
                note(b, deadline)
            except Exception:  # a row never stops the wait
                pass
        time.sleep(max(1, min(BASELINE_POLL, deadline - time.time())))
        b, _ = _baseline.read(st, lane, state_dir)
        if follow and b.get('status') == 'running' and b.get('started'):
            deadline = max(deadline, b['started'] + int(b.get('timeout') or _baseline.timeout_secs()) + 60)
    return b


def final_row(goal, check):
    """A check_cycle row that puts a failed final run on the goal's last ticked unit (apply() unticks it with the
    REJECTED(nightlane) note, so the lane has work again); None when no unit is ticked."""
    text = goalfile.read_text(goal)
    done = [u for u in goalfile.parse_goal_text(text)['units'] if u['done']] if text is not None else []
    if not done:
        return None
    return {'unit': _key(done[-1]), 'ok': bool(check[0]), 'checks': [check], 'drift': []}


def final_gate(st, lane, state_dir, head=None, today=None, wait_note=None):
    """The DONE lane's last check: (check, actions). `check` is None when no final run was needed; a failed
    run unticks the last ticked unit (`actions` as apply() returns them). Runs minutes: the caller beats. A
    baseline still running (or its retry) is waited for first: `wait_note(b, until)` is told while it waits and
    `wait_note(None, None)` once the run itself starts (default core.final_wait_note: the lane's doing row says
    which, saved, so status does not read "final check: the whole test suite" while only the baseline runs)."""
    repo = st.get('repo')
    cwd_rel = os.path.relpath(st.get('cwd') or repo, repo) if repo else '.'
    log_path = os.path.join(state_dir, f'{lane}.gate.log')
    b, _ = _baseline.read(st, lane, state_dir)
    if (not isinstance(b, dict) or b.get('status') != 'done') and _baseline.verify_all(st['goal']) \
            and needs_final(repo, log_path, head):
        if isinstance(b, dict) and b.get('status') == 'running':
            if wait_note is None:
                from nightlane import core
                wait_note = core.final_wait_note(st, lane, head or _git_out(repo, 'rev-parse', 'HEAD'))
            # every tick check was skipped: the final run is the only one
            b = wait_baseline(st, lane, state_dir, note=wait_note)
            if wait_note:
                try:
                    wait_note(None, None)
                except Exception:
                    pass
        if not isinstance(b, dict) or b.get('status') != 'done':  # still running, timed out or errored: run it plain
            b = NO_BASELINE
    check = final_check(st['goal'], repo, b, log_path, cwd_rel, head=head)
    if not check or check[0]:
        return check, []
    row = final_row(st['goal'], check)
    if not today:
        import datetime as _dt
        today = _dt.date.today().isoformat()
    return check, (apply(st['goal'], [row], today) if row else [])


def _beside(root, wt, sub):
    """Link the root's other nested repos (their live folders) next to checkout `wt` of nested repo `sub`, so a
    command that spans them (`cd backend && … && cd ../frontend && …`) runs."""
    top = wt[:-len(sub)].rstrip(os.sep)
    for other in verify.sub_repos(root):
        rel = os.path.relpath(other, os.path.realpath(root))
        dst = os.path.join(top, rel)
        if rel == sub or os.path.lexists(dst) or sub.startswith(rel + os.sep) or rel.startswith(sub + os.sep):
            continue
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            os.symlink(other, dst)
        except OSError:
            pass


def check_cycle(goal, repo, before, since=None, baseline=None, cwd_rel='.', timeout=VERIFY_TIMEOUT,
                all_timeout=None, log_path=None, since_ts=None):
    """The cycle end's entry point: [{'unit', 'ok', 'checks': [(ok, rule, detail)]}] for every unit ticked in the
    goal file now whose key is not in `before` (`ticked(goal)` taken when the cycle started). `since` is the lane's
    starting commit, `since_ts` when the lane started (dates commits of nested repos), `baseline` its baseline result,
    `log_path` where the Verify-all output is kept. [] when nothing was newly ticked or the goal can't be
    read."""
    text = goalfile.read_text(goal)
    if text is None or not repo:
        return []
    out = []
    g = goalfile.parse_goal_text(text)
    units = g['units']
    goal_rel = os.path.relpath(os.path.realpath(goal), os.path.realpath(repo))
    # a unit the owner accepted during the cycle is ticked now and was not at its start, but it is settled, not fresh
    fresh = [u for u in units if u['done'] and _key(u) not in (before or ()) and not owner_settled(u)]
    reds = red_units(repo, units, since, since_ts) if fresh else []
    blocked = [_key(x) for x in units if not x['done'] and x.get('stuck')]
    left = (f'no workable unit is left open ({", ".join(blocked)} {"is" if len(blocked) == 1 else "are"} blocked)'
            if blocked else 'no unit is left open')
    for u in fresh:
        later, red, red_of = [], [], None
        last = not g['actionable'] and u is fresh[-1]
        ci, _ = resolve(repo, u, since, since_ts)
        if ci and reds:
            later, red, names = check_fail_today(u, ci, reds, timeout, last=last, left=left)
            red_of = ', '.join(names) if red else None
        checks = check_tick(repo, goal, u, since, baseline, cwd_rel, timeout, all_timeout, log_path, since_ts,
                            red, red_of, allow_red=not last or all(c[0] for c in later))
        if checks[0][0]:  # a tick whose commit check failed runs nothing else
            checks += later
        row = {'unit': _key(u), 'ok': all(c[0] for c in checks), 'checks': checks, 'drift': []}
        if row['ok']:  # drift of a passed tick only (a rejected one is unticked); a flag, never part of 'ok'
            ci, _ = resolve(repo, u, since, since_ts)
            row['drift'] = drift(repo, u, ci['sha'], goal_rel, units, since, since_ts) if ci else []
        out.append(row)
    return out


# --- A "(fail today)" unit's tests must pass once the fix is ticked ---

def red_units(repo, units, since=None, since_ts=None):
    """[(unit, commit)] for the ticked `(fail today)` units with a `verify:` ticked with their own commit (red there
    by design: check_verify)."""
    out = []
    for u in units:
        if u['done'] and u.get('verify') and verify.fail_today(u):
            ci, _ = resolve(repo, u, since, since_ts)
            if ci and verify.own_commit(u, ci.get('subject')):
                out.append((u, ci))
    return out


def check_fail_today(unit, ci, reds, timeout=VERIFY_TIMEOUT, last=False, left='no unit is left open'):
    """([(ok, 'fail-today', detail)], red test ids, names of the units they belong to) for the tick of `unit` at
    commit `ci`: each fail-today unit in `reds` ticked with an earlier commit runs its `verify:` at this one. Green
    passes. Still red passes while units are open (its failing ids and name return, for Verify-all) and fails on the
    `last` tick, when no unit is left open. On the last tick, a fail-today unit ticked at its own commit, or one
    whose red commit this tick's commit does not come strictly after (an `already done` sha), is run at its repo's
    HEAD instead; when its red commit is HEAD, no later commit can show it green and the last tick fails. `left`
    says why the tick is the last in the rejection ('no unit is left open', or which open units are blocked)."""
    rows, red, names = [], [], []
    for f, fci in reds:
        if fci['repo'] != ci['repo']:
            continue
        own = _key(f) == _key(unit)
        if own and not last:
            continue
        target = ci['sha']
        if last and (own or target == fci['sha'] or not verify._is_ancestor(ci['repo'], fci['sha'], target)):
            target = verify._git(ci['repo'], 'rev-parse', '--verify', '-q', 'HEAD')
        name, at = _key(f), (target or '')[:7]
        if target and target == fci['sha']:
            if last:
                rows.append((False, 'fail-today', (f'{name} is ticked last at its own commit {at}, and {left}: '
                                                   f'its tests fail there by design and must pass at a later '
                                                   f'commit, once the fix is ticked') if own else
                             (f'{name}\'s tests fail at its own commit {at}, the repo\'s HEAD, and {left}: they '
                              f'must pass at a later commit, once the fix is ticked')))
            continue
        if not target or not verify._is_ancestor(ci['repo'], fci['sha'], target):
            continue
        res = verify.run_verify_at(f['verify'], ci['repo'], target, timeout, ci['sub'])
        if res['ok']:
            rows.append((True, 'fail-today', f'{name}\'s tests pass at {at}'))
            continue
        # red by its tests, or a run that proved nothing (timeout, would not load, checkout failed): say which
        state = (f'{name}\'s tests still fail at {at}' if res.get('tests') == 'failed' else
                 f'{name}\'s tests could not run at {at} ({verify.why_not_run(res)})')
        if last:
            rows.append((False, 'fail-today', f'{state}, and {left}: they must pass once the fix is ticked'))
        else:
            rows.append((True, 'fail-today', f'{state} (fail today); they must pass before the last unit is ticked'))
            if res.get('failed_ids'):
                red += res['failed_ids']
                names.append(name)
    return rows, red, names


# --- A locked judge (the tick may not edit what judges it) ---

# Whole files that configure the test runner; a change to any of them can change what passes.
JUDGE_FILES = ('pytest.ini', 'conftest.py', 'noxfile.py', '.mocharc', 'jest.config.', 'vitest.config.', 'karma.conf.',
               'phpunit.xml', 'playwright.config.', 'cypress.config.', 'ava.config.')
# Files where only the test runner's own section counts: {file name: header regex}.
JUDGE_SECTIONS = {'pyproject.toml': re.compile(r'^\[tool\.pytest\b'), 'setup.cfg': re.compile(r'^\[tool:pytest\]'),
                  'tox.ini': re.compile(r'^\[(?:pytest|tox\b|testenv\b)')}
_JUDGE_PKG_KEYS = ('jest', 'mocha', 'ava', 'vitest', 'c8', 'nyc')
_SCRIPT_EXTS = ('.sh', '.bash', '.py', '.js', '.mjs', '.cjs', '.ts', '.rb', '.pl', '.ps1')
_VERIFY_LINE = re.compile(r'^\s*(?:[-*]\s*)?(?:verify|verify-all)\s*:', re.I)
_MODULE = re.compile(r'^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+$')


def _cmd_paths(cmd):
    """The repo-relative paths a command line may name: path tokens (pytest node ids cut at `::`) and dotted
    modules (`tests.test_x.T.test_a` → tests/test_x.py, tests/test_x/T.py, …)."""
    try:
        toks = shlex.split(cmd or '')
    except ValueError:
        toks = (cmd or '').split()
    out = set()
    for t in toks:
        t = t.split('::')[0].rstrip(':;,')
        if not t or t.startswith('-') or any(c.isspace() for c in t):
            continue
        t = t[2:] if t.startswith('./') else t
        if _MODULE.match(t) and os.path.splitext(t)[1] not in _SCRIPT_EXTS + ('.md', '.txt', '.json', '.toml'):
            bits = t.split('.')
            out.update('/'.join(bits[:i]) + '.py' for i in range(1, len(bits) + 1))
        if '/' in t or os.path.splitext(t)[1]:
            out.add(t.rstrip('/'))
    return out


def _section(text, rx):
    """The lines of the INI/TOML sections whose header matches `rx`."""
    keep, out = False, []
    for line in (text or '').splitlines():
        if line.startswith('['):
            keep = bool(rx.match(line))
        if keep:
            out.append(line.rstrip())
    return out


def _pkg_test(text):
    import json
    try:
        d = json.loads(text or '{}')
    except ValueError:
        return text  # unreadable: any change counts
    if not isinstance(d, dict):
        return text
    scripts = d.get('scripts') if isinstance(d.get('scripts'), dict) else {}
    return ({k: v for k, v in scripts.items() if k.split(':')[0] in ('test', 'pretest', 'posttest')},
            {k: d.get(k) for k in _JUDGE_PKG_KEYS})


def _runner_change(repo, parent, sha, old):
    """True when the commit changes the test runner part of the existing file `old`."""
    base = os.path.basename(old)
    if base.startswith(JUDGE_FILES):
        return True
    if base in JUDGE_SECTIONS:
        rx = JUDGE_SECTIONS[base]
        return _section(_show(repo, parent, old), rx) != _section(_show(repo, sha, old), rx)
    if base == 'package.json':
        return _pkg_test(_show(repo, parent, old)) != _pkg_test(_show(repo, sha, old))
    return False


def _unit_names(unit):
    """The unit's _named() from its title and body (a `files:` line counts), without its `verify:` line(s), which
    always name the judge, and without nightlane's own notes (a REJECTED(nightlane) line names the judge it rejected)."""
    body = [b for b in unit.get('body_lines') or []
            if not _VERIFY_LINE.match(b) and not goalfile.NOTE_LINE_RE.match(b)]
    return _named({'title': unit.get('title'), 'body_lines': body})[0]


def check_judge(repo, unit, sha, goal_rel, since=None, verify_all=None, cwd_rel='.'):
    """(ok, 'judge', detail): the commit leaves alone what judges the tick: the unit's `verify:` test file(s), the
    goal's verify / Verify-all lines, the test runner config and the files Verify-all runs. A file the lane created
    itself (absent at `since`, the lane start) is its own; a file the unit's text names (outside `verify:`) is
    allowed."""
    parent = parent_of(repo, sha)
    judge_at = since if since and verify._is_ancestor(repo, since, sha) else parent
    named = _unit_names(unit)
    pre = '' if not cwd_rel or cwd_rel in ('.', './') or cwd_rel.startswith('..') else cwd_rel.rstrip('/') + '/'
    unit_tests = {p for p in _cmd_paths(unit.get('verify')) if is_test_file(p)}
    setup = {pre + p for p in _cmd_paths(verify_all) if is_test_file(p) or p.endswith(_SCRIPT_EXTS)}
    hits = []
    for st, old, new in changes(repo, sha, parent):
        if not old or verify._bookkeeping(old, goal_rel):
            continue
        if not verify._git(repo, 'rev-parse', '--verify', '-q', f'{judge_at}:{old}'):
            continue  # the lane made it: its own to change
        base = os.path.basename(old)
        if old in named or base in named or os.path.splitext(old)[0] in named:
            continue
        if old in unit_tests:
            hits.append(f"{old} ({_key(unit)}'s verify test)")
        elif old in setup:
            hits.append(f'{old} (what Verify-all runs)')
        elif _runner_change(repo, parent, sha, old):
            hits.append(f'{old} (test runner config)')
    if goal_rel and not goal_rel.startswith('..') and os.path.basename(goal_rel) not in named:
        lines = lambda t: {x.strip() for x in t.splitlines() if _VERIFY_LINE.match(x)}  # noqa: E731
        gone = sorted(lines(_show(repo, parent, goal_rel)) - lines(_show(repo, sha, goal_rel)))
        if gone:
            hits.append(f'{goal_rel} (its verify line {_one_line(gone[0], 80)})')
    if hits:
        return False, 'judge', (f'commit {sha[:7]} edits what judges the tick: {_files_text(hits, 2)}; a unit may '
                                f'change its own judge only when its text names the file')
    return True, 'judge', 'no verify test, verify line or test runner config changed'


# --- The drift flag (a flag in the report, never a rejection) ---

DRIFT_FACTOR = 3       # a unit's diff over this many times the lane's median unit diff is drift
DRIFT_FLOOR = 50       # ... and only when it is at least this many changed lines (tiny lanes are noise)
DRIFT_MIN_UNITS = 2    # the median needs at least this many other units of the lane
_TOKEN = re.compile(r'[A-Za-z0-9_.\-/]+')
_TEST_STEM = re.compile(r'^(?:test_)?(.+?)(?:_test|\.test|\.spec|_spec)?$')


def _named(unit):
    """(names, dirs) the unit's text names: paths, file names, dotted modules (as paths) and directories."""
    text = '\n'.join([unit.get('title') or ''] + list(unit.get('body_lines') or []))
    names, dirs = set(), set()
    for t in _TOKEN.findall(text):
        t = t.strip('.-')
        if not t:
            continue
        if '/' in t:
            dirs.add(t.strip('/'))
            names.update(p for p in t.split('/') if '.' in p)
        if '.' in t:
            names.add(t)
            if '/' not in t:
                names.add(t.replace('.', '/'))  # tests.test_gate_drift_flag → tests/test_gate_drift_flag(.py)
    return names, dirs


def _stem(base):
    return _TEST_STEM.match(os.path.splitext(base)[0]).group(1)


def outside_unit(unit, files, goal_rel):
    """The files of `files` the unit's text never names (the goal, progress and CHANGELOG files never count). A test
    file is named when the file it tests is (`tests/test_rules.py` for `rules.py`)."""
    names, dirs = _named(unit)
    stems = {_stem(os.path.basename(n)) for n in names if os.path.splitext(n)[1]}
    out = []
    for f in files:
        base = os.path.basename(f)
        if verify._bookkeeping(f, goal_rel) or base.upper().startswith('CHANGELOG'):
            continue
        if f in names or base in names or os.path.splitext(f)[0] in names:
            continue
        parts = f.split('/')
        if any('/'.join(parts[:i]) in dirs for i in range(1, len(parts))):
            continue
        if is_test_file(f) and _stem(base) in stems:
            continue
        out.append(f)
    return out


def diff_size(repo, sha, goal_rel, parent=None):
    """Lines added + removed by the commit, without the goal/progress files (binary files count 0)."""
    out = verify._git(repo, 'diff', '--numstat', '--no-color', '--no-renames', parent or parent_of(repo, sha), sha)
    n = 0
    for line in (out or '').splitlines():
        bits = line.split('\t')
        if len(bits) == 3 and not verify._bookkeeping(bits[2], goal_rel):
            n += sum(int(b) for b in bits[:2] if b.isdigit())
    return n


def size_drift(size, others):
    """One plain line when `size` is over DRIFT_FACTOR × the median of `others` (and at least DRIFT_FLOOR), else
    None."""
    if len(others) < DRIFT_MIN_UNITS or size < DRIFT_FLOOR:
        return None
    xs = sorted(others)
    mid = len(xs) // 2
    med = xs[mid] if len(xs) % 2 else (xs[mid - 1] + xs[mid]) / 2
    if med <= 0 or size <= DRIFT_FACTOR * med:
        return None
    return f"diff of {size} lines is {size / med:.1f}× the lane's median unit diff ({med:g} lines)"


def drift(repo, unit, sha, goal_rel, units, since=None, since_ts=None):
    """[plain line] The drift of one ticked unit's commit: files outside the unit, a diff far over the lane's
    median. `units` are the goal's units (the other ticked ones of this lane give the median). Commits of nested
    repos are measured in their own repo."""
    ci = verify.find_commit(repo, sha) or {'files': [], 'repo': repo, 'sha': sha}
    out = []
    far = outside_unit(unit, _rooted(ci), goal_rel)
    if ci.get('sub'):  # the unit may name a nested repo's file from the root or from inside that repo
        inner = {f'{ci["sub"]}/{f}' for f in outside_unit(unit, ci['files'], goal_rel)}
        far = [f for f in far if f in inner]
    if far:
        out.append(f'touched {len(far)} file{"s" if len(far) != 1 else ""} outside the unit: {_files_text(far)}')
    others = []
    for u in units or []:
        if not u.get('done') or _key(u) == _key(unit):
            continue
        o, _ = resolve(repo, u, since, since_ts)
        if o and not _older(repo, o, since, since_ts):
            others.append(diff_size(o['repo'], o['sha'], goal_rel))
    big = size_drift(diff_size(ci['repo'], ci['sha'], goal_rel), others)
    if big:
        out.append(big)
    return out


def _rooted(ci):
    """The commit's files as root-relative paths (`frontend/app/x.tsx` for a nested repo's commit)."""
    sub = ci.get('sub')
    return [f'{sub}/{f}' if sub else f for f in ci.get('files') or []]


def drift_events(result):
    """The `rules` event lines of a check_cycle row's drift: `U2 drift: touched 3 files outside the unit: …`."""
    return [f"{result['unit']} drift: {d}" for d in result.get('drift') or []]


def first_failure(result):
    """(rule, detail) of a check_cycle row's first failed check, or None when it passed."""
    for ok, rule, detail in result.get('checks') or []:
        if not ok:
            return rule, detail
    return None


# --- A broken rule unticks the unit ---

REJECT_LIMIT = 2  # the same unit rejected this many times → BLOCKED(nightlane), not retried
BLOCKED_TEXT = 'rejected twice, see above'


def _unit_spans(lines):
    """[(key, start, end)] per checkbox line: `end` is the line after the unit's body (next checkbox or heading)."""
    out, cur = [], None
    for i, line in enumerate(lines):
        m = goalfile.CHECK_RE.match(line)
        if m or goalfile.HEAD_RE.match(line):
            if cur:
                out.append((cur[0], cur[1], i))
            cur = None
        if m:
            title = m.group(3).strip()
            cur = (goalfile.unit_id(title) or verify._short(title), i)
    if cur:
        out.append((cur[0], cur[1], len(lines)))
    return out


def apply(goal, results, today):
    """Untick every failed unit of `results` (check_cycle rows) in the goal file: `- [x]` → `- [ ]`, its `done: <sha>`
    dropped (the next tick names a new commit) and `- REJECTED(nightlane): <rule>: <detail> (at <sha>) — <today>`
    added under it. The REJECT_LIMIT-th rejection also adds `- BLOCKED(nightlane): rejected twice, see above`.
    Returns [{'unit', 'action': 'rejected'|'blocked', 'rule', 'detail'}]; [] when nothing failed or the goal can't
    be read or written."""
    failed = {r['unit']: r for r in results or [] if not r.get('ok')}
    text = goalfile.read_text(goal) if failed else None
    if text is None:
        return []
    lines = text.split('\n')
    actions = []
    for key, start, end in reversed(_unit_spans(lines)):
        r = failed.get(key)
        m = goalfile.CHECK_RE.match(lines[start])
        if not r or not m or m.group(2) not in 'xX':
            continue
        rule, detail = first_failure(r) or ('checks', 'a check failed')
        body = lines[start + 1:end]
        while body and not body[-1].strip():
            body.pop()
        live = goalfile.since_accepted(body)  # rejections before the owner's ACCEPTED line are settled
        before = sum(1 for b in live if goalfile.NL_REJECTED_RE.match(goalfile._mask_code(b.strip())))
        # the unit's own note goes whole (never a leftover ", tests <sha>."), with any body line that only held a
        # note (`  - done: <sha>`); a `done: <sha>` its title quotes stays word for word
        kept, shas = goalfile.drop_notes([lines[start], *body])
        title = goalfile.CHECK_RE.match(kept[0]).group(3).rstrip()
        indent = m.group(1)
        lead = lines[start][len(indent):len(indent) + 1]  # '-' or '*'
        new = [f'{indent}{lead} [ ] {title}']
        new += [b for b in kept[1:] if b is not None]
        at = f' (at {shas[0][:7]})' if shas else ''
        # the note must not read as the unit's own `done: <sha>` once it is unticked
        keep = ''
        m_out = _OUTPUT_RE.search(detail or '')
        if m_out:  # the log path survives the clip
            keep, detail_text = m_out.group(0), (detail or '')[:m_out.start()]
        else:
            detail_text = detail
        note = goalfile.quote_done(_one_line(detail_text, 240)) + keep
        new.append(f'{indent}  - REJECTED(nightlane): {rule}: {note}{at} — {today}')
        action = 'rejected'
        blocked = any(goalfile.BLOCK_NL_RE.match(goalfile._mask_code(b.strip())) for b in live)
        if blocked:
            action = 'blocked'  # ticked again after it was blocked: untick it, one more note, no second BLOCKED
        elif before + 1 >= REJECT_LIMIT:
            new.append(f'{indent}  - BLOCKED(nightlane): {BLOCKED_TEXT}')
            action = 'blocked'
        tail = lines[start + 1 + len(body):end]  # the blank lines after the body stay where they were
        lines[start:end] = new + tail
        actions.append({'unit': key, 'action': action, 'rule': rule, 'detail': detail})
    if not actions:
        return []
    try:
        with open(goal, 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines))
    except OSError:
        return []
    return list(reversed(actions))


def _check_word(ok, rule, detail):
    """`rule ok` / `rule failed`; a Verify-all check skipped for want of a finished baseline says so (`verify-all
    skipped (baseline still running)`, `… (baseline timed out after 20 min)`, `… (baseline could not run)`, `… (no
    baseline ran)`): nothing ran, so it must never read as `verify-all ok` in the lane log or `nightlane status`."""
    if ok and rule == 'verify-all' and detail == SKIP_BASELINE_RUNNING:
        return 'verify-all skipped (baseline still running)'
    if ok and rule == 'verify-all' and str(detail).startswith(SKIP_NO_BASELINE + ' ('):
        why = str(detail)[len(SKIP_NO_BASELINE) + 2:].split(':', 1)[0].rstrip(')')
        return f"verify-all skipped ({why[4:] if why.startswith('the ') else why})"
    if ok and FAIL_TODAY_WORDS.get(rule):  # a (fail today) pass is red by design: say so, never a bare `ok`
        for mark, word in FAIL_TODAY_WORDS[rule]:
            if mark in str(detail):
                return word
    return f"{rule} {'ok' if ok else 'failed'}"


# The check word of a passed check whose detail says a (fail today) unit's tests are red (or green again)
FAIL_TODAY_WORDS = {
    'verify': [('as the unit says (fail today)', 'verify red (fail today)')],
    'verify-all': [("'s (fail today) tests: ", 'verify-all ok (only fail-today tests red)')],
    'fail-today': [('tests still fail at', 'fail-today still red'),
                   ('tests could not run at', 'fail-today could not run yet'),
                   ('tests pass at', 'fail-today green')],
}


def event_text(result, action=None):
    """One plain line for the lane's `rules` event: `U2 rejected — kept-tests: … | commit ok, tests ok, …`."""
    checks = result.get('checks') or []
    summary = ', '.join(_check_word(ok, rule, detail) for ok, rule, detail in checks)
    if result.get('ok'):
        return f"{result['unit']} passed — {summary}"
    rule, detail = first_failure(result) or ('checks', '')
    word = (action or {}).get('action') or 'rejected'
    return f"{result['unit']} {word} — {rule}: {_one_line(detail, 200)} | {summary}"


# --- Code changed, its doc did not ---------------------------------------------------

DOC_EXTS = ('.md', '.rst', '.adoc', '.txt')
DOC_DIRS = ('docs', 'doc')
DOC_SKIP_DIRS = {'private', 'plans', 'lanes', 'archive', '.claude', '.nightlane'}
_GENERIC = {'__init__', '__main__', 'index', 'main', 'util', 'utils', 'helpers', 'common', 'setup', 'conftest', 'mod',
            'lib', 'app'}
DOC_LAG_MAX_DOCS = 400     # a repo with more doc pages than this is only partly scanned (README + docs/ first come)
DOC_LAG_MAX_BYTES = 200000  # a doc page larger than this is skipped


def is_doc_file(path):
    """A README anywhere, or a page under docs/ or doc/; never a CHANGELOG (every unit may add a line there), a
    progress file, or a page under a private / plans / lanes / archive directory."""
    parts = path.split('/')
    base = parts[-1].lower()
    if not base.endswith(DOC_EXTS) or base.startswith(('changelog', 'changes', 'history')):
        return False
    if base.endswith('-progress.md') or any(p.lower() in DOC_SKIP_DIRS for p in parts[:-1]):
        return False  # lane notes, plans and private pages are not docs a user reads
    return base.startswith('readme') or any(p in DOC_DIRS for p in parts[:-1])


def _doc_needles(path):
    """What a doc would write to name a code file: its path, its dotted module, its file name unless generic."""
    stem, _ = os.path.splitext(path)
    base = os.path.basename(path)
    out = [path]
    if '/' in stem and re.match(r'^[A-Za-z_][\w/]*$', stem):
        out.append(stem.replace('/', '.'))
    if os.path.splitext(base)[0].lower() not in _GENERIC:
        out.append(base)
    return [re.compile(r'(?<![\w./-])' + re.escape(n) + r'(?![\w/-]|\.\w)') for n in out]


def doc_lag(repo, files):
    """[(code file, [doc files])]: a changed code file (not a test) that a README or docs/ page names by path, dotted
    module or file name, where none of those docs changed too. A hint for the report and the review, never a check.
    Never raises; [] when git or the files can't tell."""
    try:
        if not repo or not files or not os.path.isdir(repo):
            return []
        changed = set(files)
        code = sorted(f for f in changed if is_code_file(f))
        if not code:
            return []
        listed = verify._git(repo, 'ls-files') or ''
        docs = [p for p in listed.splitlines() if is_doc_file(p)][:DOC_LAG_MAX_DOCS]
        texts = {}
        for p in docs:
            fp = os.path.join(repo, p)
            try:
                if os.path.getsize(fp) <= DOC_LAG_MAX_BYTES:
                    with open(fp, encoding='utf-8', errors='replace') as f:
                        texts[p] = f.read()
            except OSError:
                continue
        out = []
        for c in code:
            needles = _doc_needles(c)
            naming = [p for p, t in texts.items() if any(n.search(t) for n in needles)]
            if naming and not any(p in changed for p in naming):
                out.append((c, sorted(naming)))
        return out
    except Exception:
        return []
