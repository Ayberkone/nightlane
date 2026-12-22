"""A baseline at lane start — what was already broken before the lane changed anything.

When a lane starts (`nightlane start`, `nightlane headless`, and so `nightlane run`; never when it continues), nightlane
runs the goal's `Verify-all:` command once on the lane's starting commit. It runs in the background, in a temporary
`git worktree` checked out at that commit, so cycle 1 is not held up and the agent's edits can't leak into it. The
result lands in `<state>/<lane>.baseline.json` and is copied into the lane state (`st['baseline']`) the first time
someone reads it (`read`):

    {"status": "done" | "timeout" | "error", "exit": 1, "duration": 312.4, "failed": ["tests.test_a.T.test_x"],
     "tail": [...last 20 lines, only when no test id could be read...], "sha": "...", "cmd": "..."}

`duration` is monotonic (it stops while the Mac sleeps); `slept` (seconds) is added when the wall clock ran more than
2 min past it, i.e. the machine slept during the run.

Failing test ids are read from unittest (`FAIL: test_x (mod.Class)` / `ERROR: …`), pytest (`FAILED path::test`,
`ERROR path::test`), vitest (` FAIL  file > test`: id `file > test`) and jest (`FAIL file`, then `  ● describe › test`:
id `file > describe › test`) output; a pnpm workspace line prefix (`<package dir> <script>: `) puts the package dir in
front of the file. Settings: `baseline = off` (NIGHTLANE_BASELINE) or `--no-baseline` skip it;
`baseline_timeout` (NIGHTLANE_BASELINE_TIMEOUT: minutes, or a duration like 30m / 1h). Without it the timeout
follows the repo: twice the longest full Verify-all run measured in the repo (its main checkout, so every lane worktree
counts) in the last 14 days, never under 20 min, at most 2 h. The measured runs are finished baselines (`home` names
the repo) and the gate's final runs and `nightlane land` checks (`<state>/suite-runs.jsonl`); a timeout is no length.
A baseline that times out is tried once more, with double the time, in the same background process; while that runs
the result file says `status: running` with the retry's own `started` and `timeout`. A goal with no Verify-all line
gets nothing.
"""
import fcntl
import glob
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

from nightlane import config, goalfile

TIMEOUT_DEFAULT = 20 * 60  # also the floor of a measured timeout
TIMEOUT_MAX = 2 * 3600  # a measured timeout is at most this
RECENT_DAYS = 14  # runs older than this are no measure of the suite now
RUNS_FILE = 'suite-runs.jsonl'  # final runs and land checks: {"home", "secs", "kind", "cmd", "at"}
RUNS_KEEP = 200  # rows kept in RUNS_FILE
OFF_WORDS = ('off', '0', 'false', 'no', 'none')
TAIL_LINES = 20
IDS = 2  # a baseline record's `ids`: the reader that also reads vitest and jest ids recorded it (absent: only
         # unittest and pytest ids could be recorded, so a JavaScript id the gate reads now is not "new")
GIT_TIMEOUT = 120

# unittest: "FAIL: test_x (tests.test_a.T)" (3.9/3.10) or "FAIL: test_x (tests.test_a.T.test_x)" (3.11+),
# maybe followed by a subtest's " [label]" / " (key=value)"
UNITTEST_RE = re.compile(r'^(FAIL|ERROR): (\S+) \(([^)\s]+)\)')
# pytest's short summary: "FAILED tests/test_a.py::test_x - AssertionError" / "ERROR tests/test_b.py - ImportError"
PYTEST_RE = re.compile(r'^(FAILED|ERROR) (\S+?)(?: - .*)?$')
# vitest's "Failed Tests" block: " FAIL  test/a.test.ts > suite > test" (maybe " |project| " before the file), or a
# file that could not run: " FAIL  test/a.test.ts [ test/a.test.ts ]"
VITEST_RE = re.compile(r'^\s*FAIL\s+(?:\|[^|]+\|\s+)?(\S+) (?:> (.+?)|\[ \S+ \])\s*$')
# jest: "FAIL src/a.test.js" or "FAIL src/a.test.js (5.1 s)" per file, "PASS …" per passing file, then
# "  ● describe › test" per failing test of the last FAIL file ("  ● Console" is logged output, not a test)
JEST_FILE_RE = re.compile(r'^\s*(FAIL|PASS) (\S+)(?: \([^)]*\))?\s*$')
JEST_TEST_RE = re.compile(r'^\s+● (.+?)\s*$')
# pnpm's workspace prefix on every line of `pnpm -r <script>`: "packages/server test: …"
WORKSPACE_RE = re.compile(r'^(\S+) (\S+?): (.*)$')


SLEPT_NOTE_SECS = 120  # as core.SLEPT_NOTE_SECS: wall past monotonic by more than this = the machine slept


def parse_failures(output, js=True):
    """The failing test ids in a test run's output, in order, without duplicates ([] when none can be read).
    js=False reads only unittest and pytest ids (what a baseline recorded before vitest and jest ids were read)."""
    ids = []
    for _, tid in id_lines(output, js):
        if tid not in ids:
            ids.append(tid)
    return ids


def id_lines(output, js=True):
    """(line index, test id) for every line of `output` that names a failing test, repeats included."""
    jest_file = {}
    for i, line in enumerate((output or '').splitlines()):
        line = line.rstrip()
        m = UNITTEST_RE.match(line)
        if m:
            name, where = m.group(2), m.group(3)
            tid = where if where.endswith('.' + name) else f'{where}.{name}'
        else:
            m = PYTEST_RE.match(line)
            if m and ('::' in m.group(2) or m.group(2).endswith('.py')):
                tid = m.group(2)
            else:
                tid = _js_id(line, jest_file) if js else None
                if not tid:
                    continue
        yield i, tid


def _js_id(line, jest_file):
    """The vitest or jest test id `line` names, or None; `jest_file` keeps the last jest FAIL file per package."""
    for pkg, rest in ((None, line), *_workspace(line)):
        m = VITEST_RE.match(rest)
        if m:
            where = _in_pkg(pkg, m.group(1))
            return f'{where} > {m.group(2)}' if m.group(2) else where
        m = JEST_FILE_RE.match(rest)
        if m:
            jest_file[pkg] = _in_pkg(pkg, m.group(2)) if m.group(1) == 'FAIL' else None
            return None
        m = JEST_TEST_RE.match(rest)
        if m and jest_file.get(pkg) and m.group(1) != 'Console':
            return f'{jest_file[pkg]} > {m.group(1)}'
    return None


def _workspace(line):
    """[(package dir, the rest of the line)] for a line with pnpm's workspace prefix, else []."""
    m = WORKSPACE_RE.match(line)
    return [(m.group(1), m.group(3))] if m else []


def _in_pkg(pkg, path):
    return f"{pkg.rstrip('/')}/{path}" if pkg and pkg not in ('.', './') else path


def summarize(output, rc):
    """{'failed': [...], 'tail': [...]} for one run: the tail only when it failed and no test id could be read."""
    failed = parse_failures(output) if rc != 0 else []
    tail = output.rstrip().splitlines()[-TAIL_LINES:] if rc != 0 and not failed else []
    return {'failed': failed, 'tail': tail}


def enabled(no_flag=False):
    """False when `--no-baseline` was given or config `baseline = off`."""
    return not no_flag and (config.get('NIGHTLANE_BASELINE') or 'on').strip().lower() not in OFF_WORDS


def _configured():
    """config `baseline_timeout` in seconds (a bare number is minutes, else a duration: 30m, 1h); None when unset."""
    v = (config.get('NIGHTLANE_BASELINE_TIMEOUT') or '').strip()
    if re.fullmatch(r'\d+(\.\d+)?', v):
        return max(60, int(float(v) * 60))
    m = re.fullmatch(r'\s*(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?\s*', v, re.I)
    if v and m and (m.group(1) or m.group(2)):
        return max(60, int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60)
    return None


def timeout_secs(repo=None, state_dir=None):
    """The timeout of a whole Verify-all run in `repo`: config `baseline_timeout` when set; else twice the longest
    run measured there recently (longest_run), at least TIMEOUT_DEFAULT (20 min), at most TIMEOUT_MAX (2 h)."""
    v = _configured()
    if v:
        return v
    try:
        secs = longest_run(repo, state_dir) if repo else None
    except Exception:  # R4: a measurement is a hint; a bad file never stops the gate or the lane start
        secs = None
    return min(TIMEOUT_MAX, max(TIMEOUT_DEFAULT, int(2 * secs))) if secs else TIMEOUT_DEFAULT


def _num(v):
    """A real number (a JSON true/false is not one)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _home(where, cache=None):
    """The main checkout of the repo `where` is in (lessons.repo_home, real path); None outside git."""
    if not where:
        return None
    if cache is not None and where in cache:
        return cache[where]
    from nightlane import lessons
    h = lessons.repo_home(where)
    h = os.path.realpath(h) if h else None
    if cache is not None:
        cache[where] = h
    return h


def _read_json(path):
    try:
        with open(path) as f:
            v = json.load(f)
    except (OSError, ValueError):
        return None
    return v if isinstance(v, dict) else None


def longest_run(repo, state_dir=None, now=None):
    """The longest finished whole-suite run (seconds) of `repo`'s main checkout in the last RECENT_DAYS: finished
    baselines in `<state>/*.baseline.json` (placed by their `home`, else by their lane record's `repo`) and the
    rows note_run keeps (final runs, land checks). None when nothing was measured. A timeout is no length; a row
    or file whose fields have the wrong type is skipped (R4)."""
    cache = {}
    home = _home(repo, cache)
    if not home:
        return None
    state_dir = state_dir or config.state_dir()
    since = (now or time.time()) - RECENT_DAYS * 86400
    best = None
    for path in glob.glob(os.path.join(state_dir, '*.baseline.json')):
        res = _read_json(path)
        if not res or res.get('status') != 'done' or not _num(res.get('duration')):
            continue
        if not _num(res.get('finished')) or res['finished'] < since:
            continue
        where = res.get('home')
        if not where:  # written before `home` was kept: the lane's own record names its checkout
            lane = os.path.basename(path)[:-len('.baseline.json')]
            where = (_read_json(os.path.join(state_dir, f'{lane}.json')) or {}).get('repo')
        if isinstance(where, str) and where and _home(where, cache) == home:
            best = max(best or 0, float(res['duration']))
    try:
        with open(os.path.join(state_dir, RUNS_FILE)) as f:
            rows = f.read().splitlines()
    except OSError:
        rows = []
    for line in rows:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or not _num(row.get('secs')) or not _num(row.get('at')) or row['at'] < since:
            continue
        if isinstance(row.get('home'), str) and row['home'] and os.path.realpath(row['home']) == home:
            best = max(best or 0, float(row['secs']))
    return best


def note_run(state_dir, repo, secs, kind, cmd):
    """Keep the length of one finished whole-suite run of `repo` (kind 'final' or 'land') for timeout_secs. Never
    raises: a measurement is a hint, not a gate. The read-modify-write holds `<file>.lock` (R5: two runs finishing
    at once, in two lanes or two threads, each keep their row)."""
    home = _home(repo)
    if not state_dir or not home or not isinstance(secs, (int, float)):
        return
    path = os.path.join(state_dir, RUNS_FILE)
    row = {'home': home, 'secs': round(float(secs), 1), 'kind': kind, 'cmd': cmd, 'at': int(time.time())}
    try:
        os.makedirs(state_dir, exist_ok=True)
        with open(path + '.lock', 'a') as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)  # released when the file closes
            try:
                with open(path) as f:
                    rows = [x for x in f.read().splitlines() if x.strip()]
            except OSError:
                rows = []
            rows = (rows + [json.dumps(row)])[-RUNS_KEEP:]
            tmp = f'{path}.{os.getpid()}.{threading.get_ident()}.tmp'  # lanes in threads of one process too
            with open(tmp, 'w') as f:
                f.write('\n'.join(rows) + '\n')
            os.replace(tmp, path)
    except OSError:
        pass


_MEASURE = threading.local()


class measure:
    """`with measure() as took:` collects the lengths (seconds, slot wait left out) of the runs _run_cmd finishes
    inside the block, in this thread; a run that timed out adds nothing."""

    def __enter__(self):
        self.prev = getattr(_MEASURE, 'took', None)
        _MEASURE.took = []
        return _MEASURE.took

    def __exit__(self, *exc):
        _MEASURE.took = self.prev
        return False


def verify_all(goal):
    text = goalfile.read_text(goal) if goal else None
    m = goalfile.VERIFY_ALL_RE.search(text or '')
    return m.group(1).strip() if m else None


def result_path(state_dir, lane):
    return os.path.join(state_dir, f'{lane}.baseline.json')


def _write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


def _git(repo, *args):
    try:
        r = subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, timeout=GIT_TIMEOUT,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)
    return r.returncode == 0, (r.stdout if r.returncode == 0 else r.stderr).strip()


def _slot(cmd, cwd, lane=None, kind=None):
    """The machine-wide test slot for a whole-suite run of `cmd` in `cwd` (slots.Slot). lane: whose run it is
    (default: this tab's lane, the gate's case), so `nightlane status` says the lane waits for a slot; kind:
    'baseline' for the start baseline (its wait is no part of the agent's reply: slots.DETACHED)."""
    from nightlane import slots
    return slots.Slot(f'{os.path.basename(os.path.normpath(cwd or "."))}: {cmd}', lane=lane, cwd=cwd, kind=kind)


def _run_cmd(cmd, cwd, timeout, slot=False):
    """(exit code or None on timeout, combined output). The command and its children are killed on timeout.
    slot=True: a whole-suite run, it first takes a machine-wide test slot (slots.Slot; the wait is not part of
    `timeout`)."""
    if slot:
        with _slot(cmd, cwd):
            return _run_plain(cmd, cwd, timeout)
    return _run_plain(cmd, cwd, timeout)


_POPEN = subprocess.Popen  # the real class, taken at import: a test that fakes Popen hands back a fake pid
LEFTOVER_GRACE = 2.0  # seconds a finished command's leftover process gets after SIGTERM, before SIGKILL


def end_leftovers(p, grace=None, sleep=time.sleep):
    """End what a check command that has exited left running in its own process group (`p` was started with
    start_new_session, so the group id is its pid): a test's server or watcher whose cleanup never ran would
    otherwise outlive the run. On 22 Dec a test's dashboard server, listening on 0.0.0.0, had run for 10 days
    after its suite. SIGTERM first, SIGKILL after `grace` s for anything still there. Only a real child of this
    process is touched (a faked Popen's pid could be anyone's group); POSIX only. True when something was left.
    Never raises."""
    if os.name != 'posix' or not isinstance(p, _POPEN) or p.returncode is None or not isinstance(p.pid, int) \
            or p.pid <= 1:
        return False
    try:
        os.killpg(p.pid, signal.SIGTERM)
    except OSError:  # ESRCH: nothing left (the usual case)
        return False
    deadline = time.monotonic() + (LEFTOVER_GRACE if grace is None else grace)
    while time.monotonic() < deadline:
        try:
            os.killpg(p.pid, 0)
        except OSError:
            return True
        sleep(0.05)
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except OSError:
        pass
    return True


def _run_plain(cmd, cwd, timeout):
    t0 = time.monotonic()
    with tempfile.TemporaryFile(mode='w+') as out:
        from nightlane import worktree
        p = subprocess.Popen(cmd, shell=True, cwd=cwd, stdout=out, stderr=subprocess.STDOUT, env=worktree.dep_env(cwd),
                             stdin=subprocess.DEVNULL, start_new_session=True)
        try:
            rc = p.wait(timeout=timeout)
            end_leftovers(p)  # inside the slot: what the suite left running is gone before the next suite starts
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                p.kill()
            p.wait()
            rc = None
        took = getattr(_MEASURE, 'took', None)
        if took is not None and rc is not None:
            took.append(time.monotonic() - t0)
        out.seek(0)
        return rc, out.read()


def run(out_path, cmd, repo, sha, cwd, timeout, lane=None):
    """Run `cmd` on commit `sha` of `repo` (a temporary detached worktree; in `cwd` itself when there is no repo)
    and write the result to `out_path`. A timeout is tried once more with double the time (meanwhile the file says
    `running`, with the retry's `started` and `timeout`). Synchronous: the lane calls it in a background process
    (see `begin`). lane: the lane id its slot wait shows on (default: this tab's lane)."""
    res = {'cmd': cmd, 'sha': sha, 'started': int(time.time())}
    home = _home(repo or cwd)
    if home:
        res['home'] = home  # which repo's suite this measured (timeout_secs)
    wt = None
    where = cwd
    if repo and sha:
        wt = tempfile.mkdtemp(prefix='nightlane-baseline-')
        os.rmdir(wt)  # git worktree add wants to create it
        ok, why = _git(repo, 'worktree', 'add', '--detach', '-q', wt, sha)
        if not ok:
            res.update(status='error', error=f'could not check out the starting commit: {why}')
            _write(out_path, res)
            return res
        from nightlane import worktree
        deps = worktree.bring_deps(repo, wt)  # the base's tests need the same node_modules / venv as the lane
        said = worktree.describe_deps(deps)
        if said:
            res['deps'] = said
        rel = os.path.relpath(cwd, repo) if cwd else '.'
        where = os.path.join(wt, rel) if not rel.startswith('..') else wt
    rc, output = _timed_run(res, cmd, where, timeout, lane=lane)
    if rc is None:  # once more with double the time, so later ticks can compare again
        res['first_try'] = {'status': 'timeout', 'duration': res['duration'], 'timeout': timeout}
        timeout *= 2
        retry = dict(res, status='running', started=int(time.time()), timeout=timeout, pid=os.getpid())
        retry.pop('duration', None)
        retry.pop('slept', None)
        _write(out_path, retry)  # the lane waits for this run now (rules.wait_baseline follows its own clock)
        res.pop('slept', None)
        rc, output = _timed_run(res, cmd, where, timeout, out_path=out_path, retry=retry, lane=lane)
    res['timeout'] = timeout
    if rc is None:
        res.update(status='timeout', exit=None, failed=[], tail=output.rstrip().splitlines()[-TAIL_LINES:])
    else:
        res.update(status='done', exit=rc, ids=IDS, **summarize(output, rc))
    res['finished'] = int(time.time())
    if wt:
        _git(repo, 'worktree', 'remove', '--force', wt)
        shutil.rmtree(wt, ignore_errors=True)
        _git(repo, 'worktree', 'prune')
    _write(out_path, res)
    return res


def _timed_run(res, cmd, where, timeout, out_path=None, retry=None, lane=None):
    """One run of `cmd` in `where` with its slot: (exit or None, output); `duration` (and `slept`) go into `res`.
    With `retry`, its `started` is moved to when the slot was taken and written to `out_path` again. lane: whose
    slot wait it is (status shows it on that lane)."""
    # R2: the clock starts once the slot is taken, so `duration` is the suite's own length (the prompt says
    # "not counting the wait for a test slot")
    t0 = w0 = None
    try:
        with _slot(cmd, where, lane, kind='baseline'):
            t0, w0 = time.monotonic(), time.time()
            if retry:
                _write(out_path, dict(retry, started=int(w0)))
            rc, output = _run_cmd(cmd, where, timeout)
    except OSError as e:
        rc, output = -1, str(e)
    if t0 is None:  # the slot itself failed
        t0, w0 = time.monotonic(), time.time()
    res['duration'] = round(time.monotonic() - t0, 1)
    slept = time.time() - w0 - res['duration']  # time.monotonic stops while the Mac sleeps; time.time does not
    if slept > SLEPT_NOTE_SECS:
        res['slept'] = int(slept)
    return rc, output


def main(argv):
    """The background process: one JSON argument with run()'s keyword arguments."""
    kw = json.loads(argv[0])
    run(**kw)
    return 0


def spawn(job, state_dir, lane):
    """Start `main(job)` detached (own session, survives the shell); its stray output goes to <lane>.baseline.log.
    It runs with the state dir as cwd and this nightlane on sys.path, so a temp worktree of the nightlane repo
    itself can't shadow the package."""
    os.makedirs(state_dir, exist_ok=True)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = ('import sys; sys.path.insert(0, sys.argv[1]); from nightlane import baseline; '
            'sys.exit(baseline.main(sys.argv[2:]))')
    with open(os.path.join(state_dir, f'{lane}.baseline.log'), 'a') as log:
        p = subprocess.Popen([sys.executable, '-c', code, root, json.dumps(job)], cwd=state_dir, stdout=log,
                             stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    return p.pid


def begin(st, lane, state_dir, no_flag=False, spawner=None):
    """At a lane's first start: launch the baseline run in the background and note it in `st` (the caller saves).
    Returns a line to print, or '' when nothing was started (off, no Verify-all, or already known)."""
    if st.get('baseline') or not enabled(no_flag):
        return ''
    cmd = verify_all(st.get('goal'))
    if not cmd:
        return ''
    out = result_path(state_dir, lane)
    try:
        os.remove(out)  # a result left from an earlier lane with this id is not this lane's
    except OSError:
        pass
    timeout = timeout_secs(st.get('repo') or st.get('cwd'), state_dir)
    job = {'out_path': out, 'cmd': cmd, 'repo': st.get('repo'), 'sha': st.get('start_sha'),
           'cwd': st.get('cwd') or os.getcwd(), 'timeout': timeout, 'lane': lane}
    try:
        pid = (spawner or spawn)(job, state_dir, lane)
    except OSError as e:
        st['baseline'] = {'status': 'error', 'error': str(e), 'cmd': cmd}
        return f'note: could not start the baseline test run: {e}'
    st['baseline'] = {'status': 'running', 'cmd': cmd, 'sha': st.get('start_sha'), 'pid': pid,
                      'started': int(time.time()), 'timeout': timeout}
    return (f'baseline: running `{cmd}` once on the starting commit in the background (up to {timeout // 60} min), '
            f'to learn which tests already fail and how long it takes')


def read(st, lane, state_dir):
    """The baseline for this lane (dict) or None. A finished background run is copied into `st` (the caller saves);
    returns True as the second value when `st` changed."""
    b = st.get('baseline')
    if not isinstance(b, dict):
        return None, False
    if b.get('status') != 'running':
        return b, False
    try:
        with open(result_path(state_dir, lane)) as f:
            res = json.load(f)
    except (OSError, ValueError):
        return b, False
    if not isinstance(res, dict) or res.get('sha') != b.get('sha') or res == b:  # ==: a retry's note read again
        return b, False
    st['baseline'] = res
    return res, True


# --- What the cycle prompt and the report say about it ---

SHOW_IDS = 10
RECORD = ('After running Verify-all, write `Verify-all: passed` or `Verify-all: failed <test ids>` in the '
          'progress Evidence line.')
# suite-speed U7: seven full suites at once (13 Dec) made every run take 35+ min; the agent's runs take a slot too
# R1: the slot wait has no upper bound when the machine is busy, so a fixed tool timeout would cut the run off
# exactly then; through --suite it always goes to the background, whatever the suite's own length
SUITE = ('Run Verify-all as `nightlane verify <goal file> --suite`: it runs the same command, after waiting for a '
         'machine-wide test slot (only a few full suites run at once on this machine). That wait can be long when '
         'the machine is busy, so always run it in the background and wait for it inside this cycle with one '
         'blocking loop on its exit, never with a fixed tool limit.')


def _ids_text(ids, limit=SHOW_IDS):
    more = len(ids) - limit
    return ', '.join(ids[:limit]) + (f' and {more} more' if more > 0 else '')


def prompt_text(b):
    """The cycle prompt's sentences about the baseline `b` ('' when there is none)."""
    if not isinstance(b, dict):
        return ''
    out = []
    dur = b.get('duration') or 0
    if b.get('status') == 'done':
        if dur >= 60:
            out.append(f'Verify-all takes about {max(1, int(round(dur / 60)))} min, not counting the wait for a test slot.')
        failed = [str(x) for x in b.get('failed') or []]
        if failed:
            out.append(f'These tests already failed before this lane started: {_ids_text(failed)}. '
                       f"Don't fix or ask about them unless a unit says so; your goal is no NEW failures.")
        elif b.get('exit') not in (0, None):
            out.append(f"Verify-all already failed before this lane started (exit {b.get('exit')}). "
                       f"Don't fix or ask about that unless a unit says so; your goal is no NEW failures.")
    elif b.get('status') == 'timeout':
        out.append(f'Verify-all did not finish within {max(1, int(round(dur / 60)))} min when this lane started.')
    if b.get('slept'):
        out.append(f"(The machine slept {max(1, int(b['slept'] // 60))} min during that run; "
                   f'the time above leaves the sleep out.)')
    out.append(SUITE)
    out.append(RECORD)
    return ' '.join(out)


# "Verify-all: passed", "Verify-all → Ran 12 tests …, OK", "Verify-all = failed a.b.test_c" (not "run Verify-all")
RESULT_RE = re.compile(r'Verify-all\s*(?::|→|->|=)\s*', re.I)
NO_FAIL_RE = re.compile(r'\b(?:0|no) (?:failed|failures?|errors?)\b|\bfailures=0\b|\berrors=0\b', re.I)
FAIL_RE = re.compile(r'\bfail(?:ed|ures?|s)?\b|\berrors?\b', re.I)
PASS_RE = re.compile(r'\bOK\b|\bpass(?:ed|es)?\b|\bgreen\b|\bexit 0\b', re.I)
ID_RE = re.compile(r'[\w./-]+::[\w:\[\].-]+|[\w./-]+\.py\b|[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+')


def _verdict(rest):
    """[] passed, [ids] failed ('?' when no id is readable), None when `rest` is not a result."""
    if not rest or rest.startswith('`'):
        return None
    clean = NO_FAIL_RE.sub('', rest)
    if FAIL_RE.search(clean):
        ids = []
        for m in ID_RE.finditer(clean):
            tid = m.group(0).rstrip('.')
            if 'test' in tid.lower() and tid not in ids:
                ids.append(tid)
        return ids or ['?']
    if PASS_RE.search(rest):
        return []
    return None


def last_verify_text(text):
    """The newest Verify-all result the agent wrote: [] passed, [failing ids] ('?' = ids unknown), None = none."""
    for line in reversed((text or '').splitlines()):
        hits = list(RESULT_RE.finditer(line))
        for m in reversed(hits):
            nxt = hits[hits.index(m) + 1].start() if m is not hits[-1] else len(line)
            v = _verdict(line[m.end():nxt].strip())
            if v is not None:
                return v
    return None


def last_verify(progress):
    try:
        with open(progress, encoding='utf-8', errors='replace') as f:
            return last_verify_text(f.read())
    except (OSError, TypeError):
        return None


def _same(a, b):
    """One test named two ways: `test_a.A.test_x` (discovered from tests/) is `tests.test_a.A.test_x`."""
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    return any(long_.endswith(sep + short) for sep in ('.', '/'))


def tests_status(b, last):
    """(report word key, args) for a lane with baseline `b` and newest recorded Verify-all `last`; None: no baseline."""
    if not isinstance(b, dict):
        return None
    if last is None:
        return 'tests_notrun', {}
    if '?' in last:
        return 'tests_failed', {}
    before = [str(x) for x in b.get('failed') or []]
    new = [x for x in last if not any(_same(x, y) for y in before)]
    if new:
        return 'tests_new', {'ids': _ids_text(new)}
    return ('tests_ok', {'n': len(before)}) if before else ('tests_clean', {})
