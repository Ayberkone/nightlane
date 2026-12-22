"""`nightlane verify <goal.md>` — the standalone proof auditor.

Works for any repo and any goal file, whoever ran the agent (nightlane, firstmate, herdr, a hand-run session):
no lane, no state dir. For every ticked unit it asks git whether the claimed `done: <sha>` is real.

    VERIFIED  the sha resolves to a commit in the repo (or in a git repo nested in it, dated by commit time since it
              shares no history with the root) that is not older than the goal file
              (a tick with no sha counts when exactly one commit newer than the goal file has a subject that
              starts with the unit's id, e.g. `feat: U4 …`; the output says "matched by commit subject"; a plain
              item with no id counts when exactly one such commit's subject IS the item's text, normalised —
              a subject that only contains it, or shares its words, is shown as `maybe: <sha> <subject>` and stays
              CLAIMED; the commit that first added the goal file counts too when it also holds other changes)
    CLAIMED   no sha (or two or more such commits), a sha git doesn't know, a sha that predates the goal file, or (with --run-verify)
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
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile

from nightlane import goalfile
from nightlane.core import git_out

VERIFY_TIMEOUT = 300
# Other tools' tick notations, read only when a line has no `done: <sha>`: `commit c71d906`, `sha: c71d906`,
# `fixed in c71d906`, `(c71d906)`, `[c71d906]`, `` `c71d906` ``. A bare hex word needs a digit, so words such
# as `(facade)` or `(added)` never count as a sha.
_HEX = r'(?=[0-9a-f]*[0-9])[0-9a-f]{7,40}'
ALT_SHA_RE = re.compile(r'(?:\b(?:commit|sha1?|rev|(?:fixed|landed|done|shipped) in)\b[:=#]?\s*`?(' + _HEX + r')\b'
                        r'|[(\[`](' + _HEX + r')[)\]`])', re.I)
GIT_TIMEOUT = 15

USAGE = """usage: nightlane verify [<goal.md>...] [--repo DIR] [--json | --markdown] [--run-verify [--at-commit]]
                        [--unit-age] [--timeout SECONDS] [--strict]
       nightlane verify <goal.md> --suite

Audit a goal file against git: each ticked unit is VERIFIED (its `done: <sha>` is a real commit in the repo)
or CLAIMED (no sha, an unknown sha, or one older than the goal file). Works on any repo, whoever ran the agent.
Give several goal files to check each one (exit 0 only if every file is proven; --json then prints a list).
No goal file: it finds the plan in the repo root, then docs/: .claude/plans/active/NIGHTLANE-*.md (all of
them), PLAN.md, TODO.md, TASKS.md, ROADMAP.md, then any *plan*.md with a checkbox, and says which it checks.

  --repo DIR        the git repo to check (default: the repo that holds the goal file, else the current dir)
  --json            machine-readable output
  --markdown        a Markdown table (for a CI job summary or a PR comment)
  --run-verify      also run each ticked unit's `verify:` command in the repo (shell; off by default)
  --at-commit       with --run-verify: run each one in a temp git worktree at that unit's own commit, not on
                    the current checkout (the worktree is removed afterwards)
  --unit-age        also check each tick against the commit that added its unit line (`- [ ] U<n> …`), when
                    git resolves that to exactly one commit
  --timeout S       per verify command (default 300)
  --strict          also exit 1 when a tick is flagged suspicious (same commit on two units, an empty or
                    goal-file-only commit, a commit not in HEAD's history)
  --suite           run the goal's `Verify-all:` command in the current folder instead, once a machine-wide test
                    slot is free (at most `[suite] slots` full suites at once, default cpu count / 6) and exit with its code

exit: 0 all ticks proven · 1 something is only claimed (with --strict: or suspicious) · 2 usage error"""


def _git(repo, *args):
    return git_out(list(args), repo, timeout=GIT_TIMEOUT)


def _is_ancestor(repo, a, b):
    try:
        r = subprocess.run(['git', '-C', repo, 'merge-base', '--is-ancestor', a, b], capture_output=True,
                           timeout=GIT_TIMEOUT, stdin=subprocess.DEVNULL)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        from nightlane import core
        core.GIT_FAILURES[0] += 1  # a "no" from a timeout or a failed start: the count read now is not pinned (core.save_units)
        return False


CWD_NOTE = 'the folder this ran from: the goal file is outside git and no lane repo for it is left'


def repo_source(goal, repo=None):
    """(root, how) — the repo a goal's ticks are checked in and why. how: 'given' (--repo), 'lane' (a lane
    runs or ran this goal: its own repo, core.lane_repo), 'goal' (the goal file's own repo) or 'cwd' (none of those:
    the folder this ran from, said out loud by render/accept). root is None when nothing is a git repo."""
    if repo:
        return _git(repo, 'rev-parse', '--show-toplevel'), 'given'
    from nightlane import core
    st = core.lane_for_goal(goal)
    root = core.lane_repo(st) if st else None
    if root:
        return root, 'lane'
    own = _git(os.path.dirname(os.path.abspath(goal)), 'rev-parse', '--show-toplevel')
    if own:
        return own, 'goal'
    cwd = _git(os.getcwd(), 'rev-parse', '--show-toplevel')
    return cwd, ('cwd' if cwd else None)


def find_repo(goal, repo=None):
    return repo_source(goal, repo)[0]


def goal_added(repo, goal):
    """Full sha of the commit that first added the goal file, or None when git doesn't track it."""
    rel = os.path.relpath(os.path.realpath(goal), os.path.realpath(repo))
    if rel.startswith('..'):
        return None
    out = _git(repo, 'log', '--diff-filter=A', '--follow', '--format=%H', '--', rel)
    return out.splitlines()[-1] if out else None


def lane_start(repo, goal):
    """For a goal file git doesn't track (a lane on another repo keeps it out of git), the commit the lane
    started from (refs/nightlane/start/<branch>); ticks are dated against it as against a goal commit."""
    from nightlane import worktree
    if _git(repo, 'ls-files', '--', os.path.relpath(os.path.realpath(goal), os.path.realpath(repo))):
        return None
    return worktree.lane_start(repo, _branch(repo).get('branch'))


def born_ticked(repo, added, goal):
    """The shas already ticked in the goal file as it was when it first entered git (commit `added`).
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
    # a merge lists what it brought in (its diff against the first parent), not an empty combined diff
    files = _git(repo, 'show', '--format=', '--name-only', '--no-renames', '--diff-merges=first-parent', full)
    if files is None:
        files = ''
    return {'sha': full, 'ts': int(ts) if ts.isdigit() else None, 'subject': subject,
            'files': [f for f in files.splitlines() if f.strip()]}


# --- nested repos: a folder that holds independent git repos (no submodules) -----------------------------------
# ~/app is a repo whose backend/ and frontend/ are separate repos with their own .git. A tick there
# cites a BE/FE sha; git in the root does not know it. One resolver, shared by the gate, verify, the report and
# the board, so they all give the same answer.

SUB_REPO_DEPTH = 2          # folders below the root that are searched for a `.git` entry
SUB_REPO_TTL = 300          # seconds a scan is reused (long-running supervisors see new sub-repos within this)
_SKIP_DIRS = {'node_modules', 'worktrees', 'vendor', 'venv', 'dist', 'build', 'target', '__pycache__'}
_SUB_CACHE = {}             # realpath(root) -> (scanned at, [abs sub-repo dir])


def _git_common(path):
    common = _git(path, 'rev-parse', '--path-format=absolute', '--git-common-dir')
    return os.path.realpath(common) if common else None


def sub_repos(root):
    """[abs dir] of the independent git repos nested in `root` (a `.git` dir or file in a folder up to
    SUB_REPO_DEPTH below it), sorted. Hidden folders, dependency/build dirs and worktrees of `root` itself are
    skipped; a nested repo is not searched further. Cached per root for SUB_REPO_TTL seconds."""
    import time
    if not root or not os.path.isdir(root):
        return []
    key = os.path.realpath(root)
    hit = _SUB_CACHE.get(key)
    if hit and time.time() - hit[0] < SUB_REPO_TTL:
        return list(hit[1])
    own = _git_common(key)
    found, level = [], [key]
    for _ in range(SUB_REPO_DEPTH):
        nxt = []
        for d in level:
            try:
                names = sorted(os.listdir(d))
            except OSError:
                continue
            for n in names:
                p = os.path.join(d, n)
                if n.startswith('.') or n in _SKIP_DIRS or os.path.islink(p) or not os.path.isdir(p):
                    continue
                if os.path.lexists(os.path.join(p, '.git')):
                    if _git_common(p) not in (None, own):
                        found.append(p)
                    continue
                nxt.append(p)
        level = nxt
    _SUB_CACHE[key] = (time.time(), found)
    return list(found)


def find_commit(root, sha):
    """commit_info() of `sha` in the root repo, else in the first nested repo (sub_repos) that has it, plus
    'repo' (the repo it lives in) and 'sub' (that repo's path relative to the root, None for the root); None when
    no repo knows it."""
    if not root or not sha:
        return None
    ci = commit_info(root, sha)
    if ci:
        return dict(ci, repo=root, sub=None)
    for sub in sub_repos(root):
        ci = commit_info(sub, sha)
        if ci:
            return dict(ci, repo=sub, sub=os.path.relpath(sub, os.path.realpath(root)))
    return None


def commit_ts(repo, rev):
    """Committer time (epoch) of `rev` in `repo`, or None."""
    out = _git(repo, 'show', '-s', '--format=%ct', rev) if rev else None
    return int(out) if out and out.isdigit() else None


def where_text(ci):
    """' in frontend' for a commit found in a nested repo, '' for the root."""
    return f' in {ci["sub"]}' if ci and ci.get('sub') else ''


def subject_match(uid, rows):
    """The full shas in `rows` ([{sha, subject}]) whose subject starts with the unit id as a word,
    after an optional `type(scope)!:` prefix: `feat: U4 …`, `U4: …`, `fix(run): U4 …`, not `U41` or `see U4`.
    A tick without `done: <sha>` is proven only when exactly one commit newer than the goal file matches."""
    if not uid:
        return []
    pat = re.compile(r'^\s*(?:[A-Za-z]+(?:\([^)]*\))?!?:\s*)?' + re.escape(uid) + r'(?![0-9A-Za-z])')
    return [r['sha'] for r in rows or [] if pat.match(r.get('subject') or '')]


# Only these conventional-commit types are stripped before text matching. Any other `Word:` stays
# part of the subject, so `Revert: Add a --json flag` or `WIP: …` never proves `Add a --json flag` (`revert` and
# `wip` are left out on purpose: they say the opposite of done).
CC_TYPES = ('feat', 'feature', 'fix', 'bugfix', 'hotfix', 'docs', 'doc', 'style', 'refactor', 'perf', 'test',
            'tests', 'build', 'ci', 'chore')
_PREFIX_RE = re.compile(r'^(?:' + '|'.join(CC_TYPES) + r')(?:\([^)]*\))?!?:\s+', re.I)
_EDGE = ' \t`*_"\'.,;:!?()[]<>-–—'
MAYBE_MIN = 12   # a subject that only contains the item's text (or the reverse) is a "maybe" from here


def normalise_subject(text):
    """An item's text or a commit subject, compared by: no `done:`/`commit <sha>` tag, no backticks,
    no `type(scope)!:` prefix (a known type only, CC_TYPES), no surrounding punctuation or trailing
    period, one space, lower case."""
    t = goalfile.DONE_RE.sub('', text or '')
    t = ALT_SHA_RE.sub('', t).replace('`', '')
    t = ' '.join(t.split()).strip(_EDGE)
    t = _PREFIX_RE.sub('', t)
    return t.strip(_EDGE).lower()


def text_match(title, rows):
    """(exact, maybe) for a plain checklist item. exact = the rows whose normalised subject equals the
    item's normalised text; maybe = when none does, the rows whose subject contains it or is contained in it, the
    shorter side at least MAYBE_MIN characters. Only an exact single match proves a tick (never fooled)."""
    want = normalise_subject(title)
    if not want:
        return [], []
    exact, maybe = [], []
    for r in rows or []:
        got = normalise_subject(r.get('subject'))
        if not got:
            continue
        if got == want:
            exact.append(r)
        elif min(len(got), len(want)) >= MAYBE_MIN and (want in got or got in want):
            maybe.append(r)
    return exact, [] if exact else maybe


# Near matches: an agent's commit subject often paraphrases its plan item ("Set up project structure" for "Create
# project skeleton"). Such a commit is only ever suggested (`maybe:`), never proof: VERIFIED stays an exact tie.
_STOP = frozenset('a an the and or of to in on for with by from at as into under up is are be it its this that via '
                  'all so then when our my your their'.split())
_WORD_RE = re.compile(r'[a-z0-9]+')
_UID_TOKEN_RE = re.compile(r'^[ur]\d+(?:[a-z]\d*)*$')
NEAR_MIN = 0.35        # word-overlap score from which a commit is shown as `maybe:`
NEAR_GENERIC_W = 0.3   # weight of a verb every plan and every subject uses ("add", "create", …)


def _stem(w):
    """Light stemming, enough to pair `flags`/`flag`, `parsing`/`parse`, `added`/`add`."""
    if len(w) > 4 and w.endswith('ies'):
        w = w[:-3] + 'y'
    elif len(w) > 5 and w.endswith('ing'):
        w = w[:-3]
    elif len(w) > 4 and w.endswith('ed'):
        w = w[:-2]
    elif len(w) > 3 and w.endswith('s') and not w.endswith('ss'):
        w = w[:-1]
    return w[:-1] if len(w) > 3 and w.endswith('e') else w


_GENERIC = frozenset(_stem(w) for w in 'add create implement make set setup support write update use handle '
                     'introduce initial new improve change wire basic simple proper do get'.split())


def words(text):
    """The words an item or subject is compared by: normalised (normalise_subject), no stopwords, no `U<n>` ids,
    no one-letter words, lightly stemmed."""
    return {_stem(w) for w in _WORD_RE.findall(normalise_subject(text))
            if len(w) > 1 and w not in _STOP and not _UID_TOKEN_RE.match(w)}


def _weight(ws):
    return sum(NEAR_GENERIC_W if w in _GENERIC else 1.0 for w in ws)


def near_score(a, b):
    """How much two word sets (words()) overlap, 0..1 (weighted cosine; generic verbs count little). 0 unless they
    share at least one word that is not a generic verb."""
    shared = a & b
    if not shared or shared <= _GENERIC:
        return 0.0
    return _weight(shared) / ((_weight(a) * _weight(b)) ** 0.5)


def near_matches(title, rows, n=3):
    """The rows ([{sha, subject}]) whose subject shares the most words with `title`, best first, at most n, each
    scoring NEAR_MIN or more. Shown as `maybe:`, never proof."""
    want = words(title)
    if not want:
        return []
    scored = [(near_score(want, words(r.get('subject'))), i, r) for i, r in enumerate(rows or [])]
    return [r for s, _, r in sorted((x for x in scored if x[0] >= NEAR_MIN), key=lambda x: (-x[0], x[1]))[:n]]


def commit_files(repo, added, tip='HEAD'):
    """{full sha: [files]} for the commits after `added` on `tip`'s history (one git call)."""
    out = _git(repo, 'log', '--format=%x00%H', '--name-only', '--no-renames', f'{added}..{tip}') if added else None
    files = {}
    for chunk in (out or '').split('\x00'):
        lines = [x for x in chunk.splitlines() if x.strip()]
        if lines:
            files[lines[0]] = lines[1:]
    return files


def commits_after(repo, added, tip='HEAD'):
    """[{sha, subject}] for the commits after `added` (the goal file's first commit) on HEAD's history (or `tip`'s)."""
    out = _git(repo, 'log', '--format=%H%x09%s', f'{added}..{tip}') if added else None
    rows = []
    for line in (out or '').splitlines():
        sha, _, subject = line.partition('\t')
        rows.append({'sha': sha, 'subject': subject})
    return rows


def plan_commit_row(repo, sha, goal_rel):
    """[{sha, subject}] for the commit that first added the plan, when it also changed other files: the plan was
    written (often ticked) in the same commit as the work, so that commit is a candidate too. Its match says so
    in its note. [] for a commit that only added the plan (and the progress file)."""
    ci = commit_info(repo, sha) if sha else None
    if not ci or all(_bookkeeping(f, goal_rel) for f in ci['files']):
        return []
    return [{'sha': ci['sha'], 'subject': ci['subject']}]


def commits_since_ts(repo, ts):
    """[{sha, subject}] for the commits on HEAD's history committed at or after epoch `ts`."""
    out = _git(repo, 'log', '--format=%H%x09%s', f'--since=@{int(ts)}', 'HEAD') if ts else None
    return [dict(zip(('sha', 'subject'), line.split('\t', 1))) for line in (out or '').splitlines() if '\t' in line]


def _bookkeeping(path, goal_rel):
    base = os.path.basename(path).upper()
    return path == goal_rel or 'PROGRESS' in base


def timed_out(vr):
    """'timed out after 300 s' (as the gate says it), so a hanging check says which limit it hit (--timeout)."""
    return f'timed out after {vr["limit"]} s' if vr.get('limit') else 'timed out'


def why_not_run(vr):
    """Why a verify run that named no failing test proved nothing: its time limit, why the tests could not load, the
    error when it never started (no exit code: a checkout that failed), else its exit code."""
    if vr.get('timeout'):
        return timed_out(vr)
    if vr.get('not_run'):
        return vr['not_run']
    if vr.get('rc') is None:
        return ((vr.get('tail') or '').strip().splitlines() or ['it did not start'])[-1]
    return f'exit {vr["rc"]}, no failing test named'


def run_verify(cmd, repo, timeout):
    """Run one `verify:` line with the shell in `repo`. On a timeout the whole process group is killed, so a
    child the command started can't outlive it (and keep a temp worktree busy); after a normal end, what it left
    running in its group is ended too (baseline.end_leftovers)."""
    posix = os.name == 'posix'
    try:
        from nightlane import worktree
        p = subprocess.Popen(cmd, shell=True, cwd=repo, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             stdin=subprocess.DEVNULL, start_new_session=posix, env=worktree.dep_env(repo))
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
        return {'cmd': cmd, 'ok': False, 'rc': None, 'timeout': True, 'tail': '', 'limit': timeout}
    if posix:
        from nightlane import baseline
        baseline.end_leftovers(p)
    text = ((out or '') + (err or '')).strip()
    lines = text.splitlines()
    tail = '\n'.join(lines[-3:])
    tests, not_run = tests_outcome(text, p.returncode)
    # `head` keeps the first lines too: a tool that can't start says why there, before its stack trace
    return {'cmd': cmd, 'ok': p.returncode == 0, 'rc': p.returncode, 'timeout': False, 'tail': tail[-400:],
            'head': '\n'.join(lines[:30])[:3000], 'tests': tests, 'not_run': not_run,
            'failed_ids': _failed_ids(text) if p.returncode else []}


# --- A "(fail today)" unit: tests that fail by design until a later unit's fix lands --------------------------

FAIL_TODAY_RE = re.compile(r'\((?:fails?\s+today|red[\s-]+first)\)', re.I)
_LEAD_ID_RE = re.compile(r'^\s*(?:[A-Za-z]+(?:\([^)]*\))?!?:\s*)?([UR]\d+(?:[a-z]\d*)*)(?![0-9A-Za-z])')
# The tests could not load or none ran (a red run that proves nothing), most telling first
_NOT_RUN = [re.compile(p, re.M) for p in (
    r'Failed to import test module: \S+',  # unittest: a missing test module, or one with a syntax/import error
    r'^(?:E\s+)?(?:SyntaxError|IndentationError|ModuleNotFoundError|ImportError)\b.*',
    r'\bNo module named .*',
    r'^ERROR collecting .*|\bInterrupted: \d+ errors? during collection\b',
    r'\bNO TESTS RAN\b|^Ran 0 tests\b|\bno tests ran\b|\bcollected 0 items\b',
    r'\bNo tests found\b.*|\bno test files\b|\bwarning: no tests to run\b',
    r'\bCannot find (?:module|package)\b.*',
    r'(?i)\bcommand not found\b.*|: not found$',
)]
# The run got as far as its tests and some failed (unittest, pytest, go, cargo, mocha/jest, rspec, TAP)
_TESTS_FAILED = re.compile(
    r'^FAILED \((?:failures|errors)=\d+|^(?:FAIL|ERROR): \S+ \(|\b[1-9]\d* (?:failed|failing)\b|^--- FAIL: '
    r'|\btest result: FAILED\b|\b\d+ examples?, [1-9]\d* failures?\b|^not ok \d+|^# fail [1-9]', re.M)


def fail_today(unit):
    """The unit's title says its tests fail until a later unit's fix: `(fail today)`, `(fails today)`,
    `(red first)`, case aside."""
    return bool(FAIL_TODAY_RE.search((unit or {}).get('title') or ''))


def own_commit(unit, subject):
    """The commit subject does not start with another unit's id (`feat: U2 …` for U1 is U2's commit: the fix)."""
    m = _LEAD_ID_RE.match(subject or '')
    return not m or not (unit or {}).get('id') or m.group(1) == unit['id']


def tests_outcome(text, rc):
    """(outcome, why) of one test run: ('passed', ''), ('failed', '') when it ran tests and some failed,
    ('not run', <line>) when the tests could not load or none ran (also with exit 0), ('unknown', '') when it
    failed without naming a failing test. A module that cannot load beside a test that ran and failed is 'failed':
    one broken module (often one that was broken before) must not hide the rest of a whole-suite run."""
    for pat in _NOT_RUN:
        m = pat.search(text or '')
        if m:
            if rc != 0 and _ran_and_failed(text):
                return 'failed', ''
            return 'not run', clip(' '.join(m.group(0).split()), 160)
    if rc == 0:
        return 'passed', ''
    return ('failed' if _TESTS_FAILED.search(text or '') else 'unknown'), ''


def _ran_and_failed(text):
    """A failing test id in the output that is not a module that could not load (unittest's `_FailedTest`, a
    pytest collection error on a whole file)."""
    from nightlane import baseline
    return any(not tid.startswith('unittest.loader.') and not tid.endswith('.py')
               for tid in baseline.parse_failures(text))


def _failed_ids(text, n=200):
    from nightlane import baseline
    return baseline.parse_failures(text)[:n]


def _git_run(repo, *args):
    try:
        return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, timeout=60,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        return subprocess.CompletedProcess(args, 1, '', str(e))


def sub_cwd(cmd, wt, sub):
    """Where a command runs against a checkout `wt` of nested repo `sub` (made at <dir>/<sub>, see run_verify_at):
    from that <dir> (the root's place) when the command names the sub-repo's folder (`cd backend && …`),
    else inside the checkout."""
    if not sub:
        return wt
    root = wt[:-len(sub)].rstrip(os.sep) if wt.endswith(sub) else wt
    return root if re.search(r'(?<![\w.-])' + re.escape(sub) + r'(?![\w.-])', cmd or '') else wt


def run_verify_at(cmd, repo, sha, timeout, sub=None):
    """Run `cmd` in a temp detached `git worktree` at `sha`, then remove the worktree, also after a
    timeout or an error. The result carries `at` (the short sha). For a commit of nested repo `sub` the worktree
    sits at <tmp>/root/<sub>, so a command written from the root (`cd <sub> && …`) works too (sub_cwd)."""
    tmp = tempfile.mkdtemp(prefix='nightlane-verify-')
    wt = os.path.join(tmp, 'root', sub) if sub else os.path.join(tmp, 'wt')
    try:
        if sub:
            os.makedirs(os.path.dirname(wt), exist_ok=True)
        r = _git_run(repo, 'worktree', 'add', '--detach', '-q', wt, sha)
        if r.returncode != 0:
            why = ((r.stderr or r.stdout or '').strip().splitlines() or ['git worktree add failed'])[-1]
            return {'cmd': cmd, 'ok': False, 'rc': None, 'timeout': False, 'at': sha[:12],
                    'tail': f'could not check out {sha[:7]} in a worktree: {why}'[-400:]}
        from nightlane import worktree
        worktree.bring_deps(repo, wt)
        res = run_verify(cmd, sub_cwd(cmd, wt, sub), timeout)
        res['at'] = sha[:12]
        return res
    finally:
        _git_run(repo, 'worktree', 'remove', '--force', wt)
        shutil.rmtree(tmp, ignore_errors=True)
        _git_run(repo, 'worktree', 'prune')


def unit_added(repo, rel, uid):
    """The full sha of the commit that added the open unit line `- [ ] <uid> …` to the goal file, or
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
    """{'branch', 'worktree'}: the branch whose history is audited, and whether it is a linked worktree."""
    try:
        from nightlane import worktree
        return worktree.info(root)
    except Exception:
        return {'branch': None, 'worktree': False}


FULL_SHA_RE = re.compile(r'^[0-9a-f]{40}$')


def lane_record(goal, st=None):
    """The record of the lane that runs (or ran) this goal file — `st` when the caller has it, else looked up
    in the state dir. None for a goal no lane ran (a plain `nightlane verify` in any repo)."""
    if isinstance(st, dict):
        return st
    try:
        from nightlane import core
        return core.lane_for_goal(goal)
    except Exception:
        return None


LANDED_SHA_RE = re.compile(r'^[0-9a-f]{7,40}$')


def landed_sha(lane):
    """The sha a lane's record says it landed at (`nightlane land` writes it), or None."""
    ld = lane.get('landed') if isinstance(lane, dict) else None
    sha = ld.get('sha') if isinstance(ld, dict) else None
    return sha if isinstance(sha, str) and LANDED_SHA_RE.match(sha) else None


def landed_proven(lane, names):
    """The ticks of `names` (every ticked unit, as `id or title[:40]`) that were proven when the lane landed.
    A landed lane never drops to CLAIMED because its branch was deleted, its worktree removed or its commits
    squashed: the proof stands as it was at landing. `landed.proven` is the list kept at land time; an older
    record without it counts every tick when nothing was claimed at finish (its saved `units`) and no tick was
    added since. Empty for a lane that has not landed."""
    if not landed_sha(lane):
        return set()
    names = [n for n in names if n]
    kept = lane['landed'].get('proven')
    if isinstance(kept, list):
        return set(names) & {n for n in kept if isinstance(n, str)}
    saved = lane.get('units')
    if (isinstance(saved, list) and len(saved) == 3 and all(isinstance(x, int) for x in saved)
            and saved[1] == 0 and len(names) <= saved[0]):
        return set(names)
    return set()


def lane_refs(lane):
    """(start, tips) of a lane, read from its record without asking git: the commit it started from (its first
    run's, `lane_since`, when a later run carried it) and the ends of its own history (its branch, the head it
    finished on). A rev git doesn't know proves nothing later."""
    if not isinstance(lane, dict):
        return None, []
    start, branch, head = lane.get('lane_since') or lane.get('start_sha'), lane.get('branch'), lane.get('head_sha')
    tips = [f'refs/heads/{branch}' if isinstance(branch, str) and branch else None,
            head if isinstance(head, str) and FULL_SHA_RE.match(head) else None,
            landed_sha(lane)]  # the commit it landed at: a merged lane stays proven after its branch is deleted
    return (start if isinstance(start, str) and FULL_SHA_RE.match(start) else None), [t for t in tips if t]


def audit(goal, repo=None, run_verify_cmds=False, timeout=VERIFY_TIMEOUT, at_commit=False, unit_age=False, st=None):
    """{'goal', 'repo', 'units': [...], 'summary': {...}} or {'error': ...}.
    at_commit: run each `verify:` at the unit's own commit in a temp worktree, not on the checkout.
    unit_age: also CLAIM a tick whose commit predates the commit that added its unit line.
    st: the lane's record when the caller has it. For a lane's goal the answer is the lane's own: a goal
    file git doesn't track is dated by the lane's start commit, and a sha that is neither in HEAD's history nor
    in the lane's own (its branch, the head it finished on, the commit it landed at) is CLAIMED — the same on
    every screen. A landed lane keeps the proof it had at landing (landed_proven)."""
    text = goalfile.read_text(goal)
    if text is None:
        return {'error': f'cannot read goal file: {goal}'}
    root, repo_from = repo_source(goal, repo)
    if not root:
        return {'error': f'not a git repo: {repo or os.path.dirname(os.path.abspath(goal))}'
                         + ('' if repo else f' (nor {os.getcwd()}, the folder this ran from; no lane repo for it is left)'
                                            ' — pass --repo DIR')}
    g = goalfile.parse_goal_text(text)
    nested = len(NESTED_BOX_RE.findall(text))
    added = goal_added(root, goal)
    plan_commit = added  # the commit that first added the plan file (None when git doesn't track it)
    start = None if added else lane_start(root, goal)  # the lane's start commit is itself on the base
    lane = lane_record(goal, st)
    lane_from, lane_tips = lane_refs(lane)
    if not added and not start:  # no goal commit, no start ref: the lane's record knows where it started
        start = lane_from
    added = added or start
    born = born_ticked(root, added, goal)
    rel = os.path.relpath(os.path.realpath(goal), os.path.realpath(root))
    head = _git(root, 'rev-parse', '--verify', '-q', 'HEAD')
    ticked = [u for u in g['units'] if u['done']]
    newer = added_ts = None
    for u in ticked:
        u['sha_from'] = u['matched'] = u['ambiguous'] = None
        u['maybe'], u['same_text'] = [], []
        if not u['sha']:
            m = ALT_SHA_RE.search(u['title'])
            if m:
                u['sha'], u['sha_from'] = (m.group(1) or m.group(2)).lower(), m.group(0).strip()
        if not u['sha'] and added:   # no sha anywhere on the line; try the commit subjects
            if newer is None:
                newer = commits_after(root, added)
                if landed_sha(lane):  # a landed lane's commits are also the ones under its landing commit
                    seen = {r['sha'] for r in newer}
                    newer = newer + [r for r in commits_after(root, added, landed_sha(lane)) if r['sha'] not in seen]
                newer = newer + plan_commit_row(root, plan_commit, rel)
            if not u['id']:  # a plain checklist item, matched by its text
                exact, u['maybe'] = text_match(u['title'], newer)
                if len(exact) == 1:
                    u['sha'], u['matched'] = exact[0]['sha'], 'text'
                elif exact:
                    u['same_text'] = exact
                continue
            hits = subject_match(u['id'], newer)
            if len(hits) == 1:
                u['sha'], u['matched'] = hits[0], 'subject'
            elif hits:
                u['ambiguous'] = len(hits)
    want_near = [u for u in ticked if not u['id'] and not u['sha'] and not u['same_text'] and len(u['maybe']) < 3]
    if want_near and newer:  # paraphrased subjects: suggested as `maybe:`, never proof
        tied = [u['sha'].lower() for u in ticked if u['sha']]
        files = commit_files(root, added)
        pool = [r for r in newer if not any(r['sha'].startswith(t) for t in tied)  # it proves another tick
                and not (r['sha'] in files and all(_bookkeeping(f, rel) for f in files[r['sha']]))]  # ticks only
        for u in want_near:
            u['maybe'] = u['maybe'] + near_matches(u['title'], [r for r in pool if r not in u['maybe']],
                                                   3 - len(u['maybe']))
    infos = {}
    for u in ticked:
        if u['sha'] and u['sha'] not in infos:
            infos[u['sha']] = find_commit(root, u['sha'])
    by_full = {}
    for u in ticked:
        ci = infos.get(u['sha']) if u['sha'] else None
        if ci:
            by_full.setdefault(ci['sha'], []).append(u['id'] or _short(u['title']))

    at_landing = landed_proven(lane, [u['id'] or u['title'][:40] for u in ticked])
    rows = []
    for u in ticked:
        name = u['id'] or _short(u['title'])
        row = {'id': u['id'], 'title': u['title'][:120], 'sha': u['sha'][:12] if u['matched'] else u['sha'], 'sha_from': u['sha_from'],
               'status': 'VERIFIED', 'reason': None, 'note': None, 'matched': u['matched'],
               'flags': [], 'commit': None, 'verify': u['verify'], 'verify_result': None, 'unit_added': None,
               'with_plan': False, 'maybe': [{'sha': r['sha'][:12], 'subject': r['subject'][:120]} for r in u['maybe'][:3]]}
        ci = infos.get(u['sha']) if u['sha'] else None
        if not u['sha'] and u['same_text']:
            shas = ', '.join(r['sha'][:7] for r in u['same_text'][:5])
            row.update(status='CLAIMED', reason=f'{len(u["same_text"])} commits have this subject: {shas} '
                                                '(ambiguous); add `done: <sha>`')
        elif not u['sha'] and u['maybe']:
            m0 = u['maybe'][0]
            more = f' (+{len(u["maybe"]) - 1} more)' if len(u['maybe']) > 1 else ''
            row.update(status='CLAIMED', reason=f'no sha on the line; maybe: {m0["sha"][:7]} '
                                                f'{clip(m0["subject"], 60)}{more}')
        elif not u['sha'] and u['ambiguous']:
            row.update(status='CLAIMED', reason=f'no sha on the line and {u["ambiguous"]} commit subjects start '
                                                f'with {u["id"]} (ambiguous); add `done: <sha>`')
        elif not u['sha']:
            row.update(status='CLAIMED', reason='no sha on the line; add `done: <sha>`')
        elif ci is None:
            subs = sub_repos(root)
            inside = f' or the {plural(len(subs), "repo")} inside it' if subs else ''
            # In a repo with no commits yet, say so instead of blaming the sha
            empty = '' if head or subs else '; the repo has no commits yet'
            row.update(status='CLAIMED', reason=f'sha {u["sha"]} is not a commit in this repo{inside}{empty}')
        else:
            sub, at = ci['sub'], ci['repo']
            sub_head = _git(at, 'rev-parse', '--verify', '-q', 'HEAD') if sub else head
            row['commit'] = {'sha': ci['sha'][:12], 'subject': ci['subject'][:120], 'files': len(ci['files']),
                             'repo': sub}
            if sub:  # a nested repo shares no history with the root: date the commit by its time instead
                if added_ts is None:
                    added_ts = commit_ts(root, added) or 0
                older = bool(added) and ci['ts'] is not None and ci['ts'] < added_ts
            else:
                older = bool(added) and (ci['sha'] == start or ci['sha'] != added and _is_ancestor(root, ci['sha'], added))
            if older:
                if u.get('already') and sub_head and (ci['sha'] == sub_head or _is_ancestor(at, ci['sha'], sub_head)):
                    row['note'] = 'already done before the goal file (on the base), not redone'
                elif any(ci['sha'].startswith(b) for b in born):
                    row['note'] = 'ticked when the goal file was first committed, so its age is not checked'
                else:
                    since = 'the lane\'s start' if start else 'the goal file'
                    row.update(status='CLAIMED', reason=f'{ci["sha"][:7]}{where_text(ci)} predates {since} '
                                                        f'({added[:7]})')
            if unit_age and row['status'] == 'VERIFIED' and u['id'] and not u.get('already'):
                ua = unit_added(root, rel, u['id'])
                if ua:
                    row['unit_added'] = ua[:12]
                    ua_ts = commit_ts(root, ua) if sub else None
                    if (ci['ts'] is not None and ua_ts is not None and ci['ts'] < ua_ts if sub
                            else ua != ci['sha'] and _is_ancestor(root, ci['sha'], ua)):
                        row.update(status='CLAIMED', reason=f'{ci["sha"][:7]} predates the line that added '
                                                            f'{u["id"]} ({ua[:7]})')
            if u['matched'] and row['status'] == 'VERIFIED' and not row['note']:
                row['note'] = 'matched by commit subject'
                if ci['sha'] == plan_commit:  # the plan came in with the work: say so, it is not dated
                    row['note'] += '; the same commit added the plan, so git can\'t show the plan came first'
                    row['with_plan'] = True
            others = [x for x in by_full.get(ci['sha'], []) if x != name]
            if others:
                row['flags'].append(f'same sha as {", ".join(others)}')
            if sub_head and ci['sha'] != sub_head and not _is_ancestor(at, ci['sha'], sub_head):
                row['flags'].append(f'not in {sub}\'s HEAD history' if sub else 'not in HEAD\'s history')
                # For a lane's goal the strict answer wins: a commit only another branch holds is not this
                # lane's work, on any screen (a goal no lane ran keeps the flag alone)
                if (lane is not None and not sub and row['status'] == 'VERIFIED'
                        and not any(_is_ancestor(root, ci['sha'], t) for t in lane_tips)):
                    row.update(status='CLAIMED', reason=f'{ci["sha"][:7]} is on another branch: not in HEAD\'s '
                                                        f'history nor in this lane\'s own')
            if not ci['files']:
                row['flags'].append('empty commit (touches no files)')
            elif all(_bookkeeping(f, rel) for f in ci['files']):
                row['flags'].append('only touches the goal/progress files')
        if row['status'] == 'CLAIMED' and (u['id'] or u['title'][:40]) in at_landing:
            # git can no longer show it (branch deleted, squashed, cherry-picked), the landing record can
            row.update(status='VERIFIED', reason=None, note=f'proven when the lane landed at {landed_sha(lane)[:7]}')
        if run_verify_cmds and u['verify'] and at_commit and not ci:
            row['verify_result'] = None   # no commit to check out; the tick is already CLAIMED
        elif run_verify_cmds and u['verify']:
            res = (run_verify_at(u['verify'], ci['repo'], ci['sha'], timeout, ci['sub']) if at_commit
                   else run_verify(u['verify'], root, timeout))
            row['verify_result'] = res
            if at_commit and fail_today(u) and own_commit(u, ci.get('subject')):
                _fail_today_audit(row, u, ci, res, timeout)
            elif not res['ok'] and row['status'] == 'VERIFIED':
                why = timed_out(res) if res['timeout'] else f'exit {res["rc"]}'
                row.update(status='CLAIMED', reason=f'verify command failed ({why})')
        row['suspicious'] = bool(row['flags'])
        # How the tick found its commit, for --json readers
        row['match'] = ({'text': 'text', 'subject': 'id-subject'}.get(u['matched']) if u['matched']
                        else 'sha' if u['sha'] else None)
        rows.append(row)

    verified = [r for r in rows if r['status'] == 'VERIFIED']
    claimed = [r for r in rows if r['status'] == 'CLAIMED']
    return {
        'goal': os.path.abspath(goal), 'repo': root, 'repo_from': repo_from, 'goal_added': added[:12] if added else None,
        **_branch(root), 'shallow': is_shallow(root), 'units': rows,
        'summary': {'units': g['total'], 'ticked': len(rows), 'open': g['open'], 'verified': len(verified),
                    'claimed': len(claimed), 'suspicious': sum(bool(r['flags']) for r in rows),
                    'undated': sum(bool(r['note']) and not r['matched'] for r in rows),
                    'verify_ran': sum(r['verify_result'] is not None for r in rows),
                    'verify_at_commit': bool(run_verify_cmds and at_commit), 'verify_asked': bool(run_verify_cmds),
                    'unit_age': bool(unit_age), 'unit_dated': sum(bool(r['unit_added']) for r in rows),
                    'nested': nested, 'ok': not claimed},
    }


def _fail_today_audit(row, u, ci, res, timeout):
    """A `(fail today)` unit's verify run at its own commit (`res`): proven when red there by its tests and green at
    its repo's HEAD (`verify_later`); else CLAIMED, saying which half is missing."""
    own = ci['sha'][:7]
    if res['ok'] or res.get('tests') == 'passed':
        why = f'verify passes at {own} before any fix: the tests do not catch the bug'
    elif res.get('tests') != 'failed':
        why = f'its tests could not run at {own} ({why_not_run(res)}): no red-first proof'
    else:
        head = _git(ci['repo'], 'rev-parse', '--verify', '-q', 'HEAD')
        later = run_verify_at(u['verify'], ci['repo'], head, timeout, ci['sub']) if head and head != ci['sha'] else None
        row['verify_later'] = later
        if later and later['ok']:
            note = f'red at {own} as the unit says (fail today), green at {head[:7]}'
            row['note'] = f'{row["note"]}; {note}' if row.get('note') else note
            return
        at = (head or ci['sha'])[:7]
        why = (f'red at {own} as the unit says (fail today), '
               + (f'could not run at {at} ({why_not_run(later)})' if later and later.get('tests') != 'failed'
                  else f'still red at {at}'))
    if row['status'] == 'VERIFIED':
        row.update(status='CLAIMED', reason=why)


def _short(title, n=40):
    """The unit's title for display, without its `done: <sha>` / `commit <sha>` tag."""
    t = goalfile.DONE_RE.sub('', goalfile.strip_done(title))
    t = re.sub(r'\s*[(\[]\s*[)\]]', '', ALT_SHA_RE.sub('', t))  # a `(commit <sha>)` note leaves its brackets
    t = re.sub(r'\s*[—–-]\s*$', '', t).strip().rstrip('.').strip() or title
    return clip(t, n)


def clip(text, n):
    """`text` in at most n characters: cut at a word boundary and ended with "…", never mid-word (one long word is
    cut, still with "…")."""
    if len(text) <= n:
        return text
    cut = text[:n - 1]
    if not (text[n - 1].isspace() or cut[-1].isspace()) and ' ' in cut.strip():
        cut = cut[:cut.rstrip().rfind(' ')]
    return cut.rstrip(' ,;:—–-') + '…'


def plural(n, word):
    """'1 unit', '2 units': plain English, no 'unit(s)'."""
    return f'{n} {word}' + ('' if n == 1 else 's')


def short_path(path):
    """A path as the owner types it: relative under the current directory, else `~/…` under home, else absolute."""
    home, cwd = os.path.expanduser('~'), os.getcwd()
    for p, c in ((path, cwd), (os.path.realpath(path), os.path.realpath(cwd))):  # macOS: /var is /private/var
        if c != os.sep and (p == c or p.startswith(c.rstrip(os.sep) + os.sep)):  # under `/`: ~ or absolute reads better
            return os.path.relpath(p, c)
    return '~' + path[len(home):] if home != '/' and path.startswith(home + os.sep) else path


def short_arg(path):
    """short_path, quoted for the shell but with a leading `~/` left bare so the shell still expands it."""
    p = short_path(path)
    return '~/' + shlex.quote(p[2:]) if p.startswith('~' + os.sep) and len(p) > 2 else shlex.quote(p)


_home = short_path


def _run_hint(g, res):
    from nightlane import run  # lazy: run imports a lot
    return run.run_hint(g, res.get('repo'))


def item_arg(title, n=40):
    """A plain item's text as accept/reject take it: a word-boundary prefix of at most n chars
    (a unique prefix is enough), in double quotes when that is safe for the shell, else shell-quoted."""
    t = ' '.join(ALT_SHA_RE.sub('', goalfile.DONE_RE.sub('', title)).replace('`', '').split()).strip(_EDGE) or title
    if len(t) > n:
        cut = t[:n]
        t = (cut[:cut.rfind(' ')] if ' ' in cut else cut).rstrip(' ,;:-')
    return f'"{t}"' if re.fullmatch(r'[\w .,:;/+=@%^~#-]*', t) else shlex.quote(t)


def headline(res):
    """The first line answers "is it proven, and what now"."""
    s, g = res['summary'], short_arg(res['goal'])
    if not s['ticked'] and not s['open']:  # not "0 open — next: run it"
        return (f'✗ no units in {g}: a unit line looks like `- [ ] U1 <what>` (nightlane plan "<idea>" '
                'writes a goal file)')
    if not s['ticked']:
        return f'• no unit ticked yet, {s["open"]} open — next: {_run_hint(g, res)}'
    proven = f'{s["verified"]}/{s["ticked"]} ticks proven by git'
    sus = s.get('suspicious', 0)
    if s['claimed']:
        claimed = [r for r in res['units'] if r['status'] != 'VERIFIED']
        r0 = next((r for r in claimed if r['id']), None)
        sha = '<sha>'
        if r0:
            u = r0['id']
        elif any(r['id'] for r in res['units']):
            u = 'U<n>'
        else:  # a plain checklist has no ids, so name the item by its text, never `U<n>`
            r0 = claimed[0]
            u = item_arg(r0['title'])
            if r0.get('maybe'):
                sha = r0['maybe'][0]['sha'][:7]
        return (f'✗ {proven}, {s["claimed"]} only claimed' + (f', {sus} suspicious' if sus else '')
                + f' — next: check {u}, then nightlane accept {g} {u} --sha {sha}, or nightlane reject {g} {u}')
    if sus:  # a flagged tick is never a clean pass, so no ✓ and no "every unit is done"
        line = f'! {s["verified"]}/{s["ticked"]} ticks found in git, {sus} suspicious — see the flags below'
        return line + (f'; {plural(s["open"], "unit")} still open — next: {_run_hint(g, res)}' if s['open'] else '')
    if s['open']:
        return f'✓ {proven}; {plural(s["open"], "unit")} still open — next: {_run_hint(g, res)}'
    return f'✓ {proven}; every unit is done'


def prove_hint(res, md=False):
    """One sentence per run on what would prove a tick that has no commit at all, or None. md: the
    commands in backticks (a bare `<sha>` is an HTML tag to GitHub and would vanish)."""
    q = (lambda t: f'`{t}`') if md else (lambda t: t)
    bare = [r for r in res['units'] if r['status'] != 'VERIFIED' and not r['sha']]
    if not bare:
        return None
    head = f'To prove a tick: put its commit on the line ({q("done: <sha>")}) or '
    ids = [r['id'] for r in bare if r['id']]
    if len(ids) == len(bare):
        return head + f'start the commit subject with its id ({q(f"feat: {ids[0]} …")}).'
    if ids:
        return head + (f'commit with the item\'s text as the subject (for a unit with an id, start the subject with '
                       f'the id: {q(f"feat: {ids[0]} …")}).')
    return head + 'commit with the item\'s text as the subject.'


ROW_TITLE = 72      # an item's text in a row: long enough to find it in the plan
MAYBE_SHOWN = 2     # near matches shown under a row (--json keeps up to 3)
NONE_TIED = ('No tick could be tied to a commit. CLAIMED means git has no commit tied to the item yet, '
             'not that the work is missing.')


def is_bare(r):
    """A CLAIMED tick with no commit at all (no sha on the line, no commit subject tied to it)."""
    return r['status'] != 'VERIFIED' and not r['sha'] and '(ambiguous)' not in (r['reason'] or '')


def none_tied(res):
    """Every tick is CLAIMED with no commit tied to it: the run most likely to read as "the agent lied"."""
    return bool(res['units']) and all(is_bare(r) for r in res['units'])


def accept_hint(res, md=False):
    """The quickest way to tie a near match, when there is one: accept writes `done: <sha>` on the line."""
    r0 = next((r for r in res['units'] if is_bare(r) and r.get('maybe') and not r['id']), None)
    if not r0:
        return None
    cmd = f'nightlane accept {short_arg(res["goal"])} {item_arg(r0["title"])} --sha {r0["maybe"][0]["sha"][:7]}'
    q = (lambda t: f'`{t}`') if md else (lambda t: t)
    return (f'If a maybe: commit is the work, {q(cmd)} ties it ({q("done: <sha>")} on the line); '
            'a maybe: alone never proves a tick.')


def render(res):
    if 'error' in res:
        return f'nightlane verify: {res["error"]}'
    s = res['summary']
    repo = short_path(res['repo'])
    if res.get('repo_from') == 'cwd':  # name it, '.' says nothing about which repo that was
        home = os.path.expanduser('~')
        full = os.path.abspath(res['repo'])
        repo = f"{'~' + full[len(home):] if full == home or full.startswith(home + os.sep) else full} ({CWD_NOTE})"
    out = [headline(res), f'goal: {short_path(res["goal"])}', f'repo: {repo}']
    if res.get('branch') or res.get('worktree'):
        out.append(f'branch: {res.get("branch") or "(detached HEAD)"}' + (' (a git worktree)' if res.get('worktree') else ''))
    if res.get('shallow'):
        out.append('warning: shallow clone, so older commits look unknown (fetch the full history, '
                   'e.g. actions/checkout with fetch-depth: 0)')
    if not res['goal_added']:
        out.append('note: the goal file is not tracked by git, so "predates the goal" is not checked')
    out.append('')
    if none_tied(res):
        out += [NONE_TIED, '']
    alt = 0
    for r in res['units']:
        name = r['id'] or _short(r['title'], ROW_TITLE)
        alt += bool(r.get('sha_from'))
        mark = '✓' if r['status'] == 'VERIFIED' else '✗'
        line = f'{mark} {r["status"]:<8} {name}'
        if r['commit']:
            sub = r['commit'].get('repo')
            line += f'  {r["commit"]["sha"][:7]}{f" (in {sub})" if sub else ""} {clip(r["commit"]["subject"], 70)}'
        if is_bare(r) and not r['id']:  # a plain item: what would prove it is said once below, near matches
            line += '  (no commit tied to it)'  # get their own lines
        elif r['reason'] or r.get('note'):
            line += f'  ({r["reason"] or r["note"]})'
        out.append(line)
        if is_bare(r):
            out.extend(f'    maybe: {m["sha"][:7]} {clip(m["subject"], 70)}' for m in r['maybe'][:MAYBE_SHOWN])
        for f in r['flags']:
            out.append(f'    ! suspicious: {f}')
        vr = r['verify_result']
        if vr:
            state = 'passed' if vr['ok'] else (timed_out(vr) if vr['timeout'] else f'failed (exit {vr["rc"]})')
            at = f' at {vr["at"][:7]}' if vr.get('at') else ''
            out.append(f'    verify {state}{at}: {vr["cmd"]}')
            if not vr['ok'] and vr['tail']:
                out.extend('      ' + t for t in vr['tail'].splitlines())
        elif res['summary'].get('verify_asked') and not r['verify']:  # not silence
            out.append('    no `verify:` line, so nothing was run for this unit')
    if not res['units']:
        out.append('(no ticked units)')
    hint = prove_hint(res)
    if hint:
        out += ['', hint]
        quick = accept_hint(res)
        if quick:
            out.append(quick)
    if s.get('undated'):
        out.append('')
        out.append(f'note: {plural(s["undated"], "tick")} {"was" if s["undated"] == 1 else "were"} already in the goal file when it was first committed, so '
                   'their age is not checked; commit the goal file before the lane starts')
    if alt:
        out.append('')
        out.append(f'note: {plural(alt, "sha")} read from another notation (e.g. `commit <sha>`); '
                   'nightlane\'s own is `done: <sha>`')
    out.append('')
    tail = f'{s["verified"]}/{s["ticked"]} ticks proven by git, {s["claimed"]} only claimed'
    if s['suspicious']:
        tail += f', {s["suspicious"]} suspicious'
    tail += f'; {plural(s["open"], "unit")} still open'
    if s.get('nested'):
        tail += f' (every checkbox counts as one, the {plural(s["nested"], "nested one")} too)'
    if s['verify_ran']:
        tail += f'; {plural(s["verify_ran"], "verify command")} run' + (' at their commits' if s.get('verify_at_commit') else '')
    if s.get('unit_age'):
        tail += f'; {plural(s["unit_dated"], "tick")} dated by {"its" if s["unit_dated"] == 1 else "their"} unit line'
    out.append(tail)
    return '\n'.join(out)


def is_shallow(repo):
    """True in a shallow clone (actions/checkout's default `fetch-depth: 1`), where older shas look unknown."""
    return _git(repo, 'rev-parse', '--is-shallow-repository') == 'true'


def _md(text):
    """One Markdown table cell: no pipes or newlines breaking the row."""
    return str(text).replace('\\', '\\\\').replace('|', '\\|').replace('\r', ' ').replace('\n', ' ').strip()


def render_markdown(res, heading='nightlane verify'):
    """The audit as Markdown: a headline, a VERIFIED/CLAIMED table, and notes. Used for the GitHub Action's job
    summary and its PR-comment output, and by `verify --markdown`."""
    if 'error' in res:
        return f'### {heading}\n\n:x: {_md(res["error"])}\n'
    s = res['summary']
    flagged = s['ok'] and s.get('suspicious')  # found in git but flagged is not a clean pass
    icon = ':warning:' if flagged else ':white_check_mark:' if s['ok'] else ':x:'
    goal = os.path.relpath(res['goal'], res['repo']) if res.get('repo') else res['goal']
    top = (f'{s["verified"]}/{s["ticked"]} ticks found in git, {s["suspicious"]} suspicious' if flagged
           else f'{s["verified"]}/{s["ticked"]} ticks proven by git')
    out = [f'### {heading}: {top}', '',
           f'{icon} `{_md(goal)}`' + (f' on `{_md(res["branch"])}`' if res.get('branch') else '')
           + f': **{s["verified"]} verified**, **{s["claimed"]} claimed**'
           + (f', {s["suspicious"]} suspicious' if s['suspicious'] else '')
           + f', {s["open"]} open', '']
    if res.get('shallow'):
        out += ['> [!WARNING]', '> This is a shallow clone, so older commits look unknown. '
                'Use `actions/checkout` with `fetch-depth: 0`.', '']
    if none_tied(res):
        out += [NONE_TIED, '']
    if res['units']:
        out += ['| | Unit | Status | Commit | Note |', '|---|---|---|---|---|']
        for r in res['units']:
            mark = ':white_check_mark:' if r['status'] == 'VERIFIED' else ':x:'
            name = r['id'] or _short(r['title'], 120)
            if r['commit']:
                sub = r['commit'].get('repo')
                commit = (f'`{r["commit"]["sha"][:7]}`' + (f' (in {_md(sub)})' if sub else '')
                          + f' {_md(clip(r["commit"]["subject"], 60))}')
            else:
                commit = f'`{_md(r["sha"])}`' if r['sha'] else ''
            if is_bare(r) and not r['id']:
                reason = ['no commit tied to it'] + [f'maybe: `{m["sha"][:7]}` {clip(m["subject"], 60)}'
                                                     for m in r['maybe'][:MAYBE_SHOWN]]
            else:
                reason = [r['reason']] if r['reason'] else []
            notes = reason + ([r['note']] if r.get('note') else []) + [f'suspicious: {f}' for f in r['flags']]
            vr = r['verify_result']
            if vr:
                notes.append(('verify passed' if vr['ok'] else
                              ('verify ' + timed_out(vr) if vr['timeout'] else f'verify failed (exit {vr["rc"]})'))
                             + (f' at {vr["at"][:7]}' if vr.get('at') else ''))
            out.append(f'| {mark} | {_md(name)} | {r["status"]} | {commit} | {_md("; ".join(notes))} |')
    else:
        out.append('_No ticked units._')
    hint = prove_hint(res, md=True)
    if hint:
        out += ['', _md(hint)]
        quick = accept_hint(res, md=True)
        if quick:
            out += ['', _md(quick)]
    if s.get('nested'):
        out += ['', f'Every checkbox counts as one unit, the {plural(s["nested"], "nested one")} too.']
    alt = sum(bool(r.get('sha_from')) for r in res['units'])
    if alt:
        out += ['', f'{plural(alt, "sha")} read from another notation (e.g. `commit <sha>`); '
                'nightlane\'s own is `done: <sha>`.']
    if s['verify_ran']:
        out += ['', f'{s["verify_ran"]} `verify:` command{"" if s["verify_ran"] == 1 else "s"} run '
                + ('at each unit\'s own commit (temp worktrees).' if s.get('verify_at_commit') else 'on this checkout.')]
    if s.get('unit_age'):
        out += ['', f'{plural(s["unit_dated"], "tick")} checked against the commit that added '
                f'{"its" if s["unit_dated"] == 1 else "their"} unit line.']
    out += ['', '<sub>VERIFIED: the `done: <sha>` is a real commit no older than the goal file. '
            'CLAIMED: it is not, or its verify command failed.</sub>', '']
    return '\n'.join(out)


PLAN_NAMES = ('PLAN.md', 'TODO.md', 'TASKS.md', 'ROADMAP.md')
ACTIVE_DIR = os.path.join('.claude', 'plans', 'active')
_BOX_RE = re.compile(r'^\s*[-*+]\s+\[[ xX]\]\s', re.M)
NESTED_BOX_RE = re.compile(r'^[ \t]+[-*]\s*\[[ xX]\]', re.M)  # a checkbox under another one (indented)


def _listdir(path):
    try:
        return sorted(os.listdir(path))
    except OSError:
        return []


def _has_box(path):
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            return bool(_BOX_RE.search(f.read(1 << 20)))
    except OSError:
        return False


def find_plans(root):
    """The plan(s) `nightlane verify` checks when no goal file is given. Each kind is looked for in
    the root, then in docs/: every .claude/plans/active/NIGHTLANE-*.md (not -PROGRESS.md), then PLAN.md, TODO.md,
    TASKS.md, ROADMAP.md (any case), then any *plan*.md with at least one checkbox. [] when none is there."""
    dirs = [root, os.path.join(root, 'docs')]
    for d in dirs:
        active = os.path.join(d, ACTIVE_DIR)
        hits = [os.path.join(active, n) for n in _listdir(active)
                if n.startswith('NIGHTLANE-') and n.endswith('.md') and not n.endswith('-PROGRESS.md')
                and os.path.isfile(os.path.join(active, n))]
        if hits:
            return hits
    for name in PLAN_NAMES:
        for d in dirs:
            for n in _listdir(d):
                if n.lower() == name.lower() and os.path.isfile(os.path.join(d, n)):
                    return [os.path.join(d, n)]
    for d in dirs:
        for n in _listdir(d):
            low = n.lower()
            if 'plan' in low and low.endswith('.md') and os.path.isfile(os.path.join(d, n)) \
                    and _has_box(os.path.join(d, n)):
                return [os.path.join(d, n)]
    return []


def _found_line(root, found):
    from nightlane import i18n

    def rel(p):  # as it sits in the repo: `PLAN.md`, `docs/ROADMAP.md`, wherever this ran from
        return os.path.relpath(p, root)
    if len(found) == 1:
        return i18n.t('verify.found_one', path=rel(found[0]))
    return i18n.t('verify.found_many', n=len(found), folder=rel(os.path.dirname(found[0])))


def no_plan_line(root):
    """The one line a goal-less verify (or the Action with an empty `goal:`) says when no plan is found."""
    from nightlane import i18n
    names = ', '.join((os.path.join(ACTIVE_DIR, 'NIGHTLANE-*.md'),) + PLAN_NAMES + ('*plan*.md',))
    home = os.path.expanduser('~')
    where = '~' + root[len(home):] if home != '/' and root.startswith(home + os.sep) else root
    return i18n.t('verify.found_none', where=where, names=names)


def _search_root(repo):
    """Where a goal-less `nightlane verify` looks: the repo of --repo or of the current folder, else that folder."""
    start = repo or os.getcwd()
    return _git(start, 'rev-parse', '--show-toplevel') or os.path.abspath(start)


def run_suite(goals, cwd=None):
    """`nightlane verify <goal> --suite`: the goal's Verify-all, run in `cwd` (default: here) inside a machine-wide
    test slot (slots.Slot), output passed through; returns its exit code (2: no goal or no Verify-all line)."""
    if len(goals) != 1:
        print('nightlane verify --suite: give one goal file (its Verify-all: line is what runs)', file=sys.stderr)
        return 2
    m = goalfile.VERIFY_ALL_RE.search(goalfile.read_text(goals[0]) or '')
    if not m:
        print(f'nightlane verify --suite: no `Verify-all:` line in {goals[0]}', file=sys.stderr)
        return 2
    cmd, cwd = m.group(1).strip(), cwd or os.getcwd()
    from nightlane import slots, worktree
    with slots.Slot(f'{os.path.basename(cwd)}: {cmd}', cwd=cwd):  # the folder says whose wait it is (status)
        print(f'nightlane: running Verify-all: {cmd}', file=sys.stderr, flush=True)
        try:
            return subprocess.call(cmd, shell=True, cwd=cwd, env=worktree.dep_env(cwd), stdin=subprocess.DEVNULL)
        except OSError as e:
            print(f'nightlane verify --suite: could not run {cmd!r}: {e}', file=sys.stderr)
            return 2


def cli(argv):
    args = list(argv)
    if args and args[0] in ('-h', '--help'):
        print(USAGE)
        return 0
    goals, repo, as_json, run_v, timeout, as_md = [], None, False, False, VERIFY_TIMEOUT, False
    at_c, u_age, strict, suite = False, False, False, False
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
        elif a == '--strict':
            strict = True
        elif a == '--suite':
            suite = True
        elif a in ('--repo', '--timeout') and i + 1 < len(args):
            i += 1
            if a == '--repo':
                repo = args[i]
            else:
                try:
                    timeout = max(1, int(float(args[i])))
                except ValueError:
                    print(f'nightlane verify: bad --timeout {args[i]!r}', file=sys.stderr)
                    return 2
        elif a.startswith('-'):
            print(f'nightlane verify: unknown option {a!r}\n\n{USAGE}', file=sys.stderr)
            return 2
        elif a not in goals:  # the same file twice is checked once
            goals.append(a)
        i += 1
    if suite:
        return run_suite(goals)
    found_line = None
    if not goals:  # no argument → find the plan the way a newcomer would name it
        root = _search_root(repo)
        goals = find_plans(root)
        if not goals:
            print(no_plan_line(root), file=sys.stderr)
            return 2
        found_line = _found_line(root, goals)
    for goal in goals:
        if goal.endswith('-PROGRESS.md'):  # an easy slip: the two files sit side by side
            sib = goal[:-len('-PROGRESS.md')] + '.md'
            hint = f'nightlane verify {sib}' if os.path.isfile(sib) else 'pass its goal file'
            print(f'nightlane verify: {goal} is a progress file, not a goal; {hint}', file=sys.stderr)
            return 2
    if as_json and as_md:
        print('nightlane verify: --json and --markdown are exclusive', file=sys.stderr)
        return 2
    if at_c and not run_v:
        print('nightlane verify: --at-commit needs --run-verify (it says where the verify commands run)',
              file=sys.stderr)
        return 2
    results = [audit(g, repo, run_v, timeout, at_commit=at_c, unit_age=u_age) for g in goals]
    if found_line:  # stdout stays pure JSON / Markdown: the line goes to stderr there
        print(found_line, file=sys.stderr if (as_json or as_md) else sys.stdout)
    if as_json:
        print(json.dumps(results if len(results) > 1 else results[0], indent=2, ensure_ascii=False))
    elif as_md:
        print('\n'.join(render_markdown(r) for r in results))
    else:
        first = True
        for r in results:
            if 'error' in r:
                print(render(r), file=sys.stderr)
                continue
            if not first:
                print('\n' + '─' * 60 + '\n')
            print(render(r))
            first = False
        if len(results) > 1:
            good = sum('error' not in r and r['summary']['ok'] for r in results)
            bad = sum('error' not in r and not r['summary']['ok'] for r in results)
            errs = len(results) - good - bad
            line = f'{len(results)} goal files: {good} proven'
            if bad:
                line += f', {bad} not'
            if errs:
                line += f', {errs} could not be read'
            print('\n' + line)
    if any('error' in r for r in results):
        return 2
    if strict:  # opt in to failing on a flagged tick, not only on a claimed one
        sus = sum(r['summary'].get('suspicious', 0) for r in results)
        if sus:
            print(f'nightlane verify --strict: {sus} suspicious tick{"s" if sus != 1 else ""} '
                  '(see the flags) — exit 1', file=sys.stderr)
            return 1
    return 0 if all(r['summary']['ok'] for r in results) else 1
