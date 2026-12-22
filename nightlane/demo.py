"""`nightlane demo` — a whole night with no API key.

By default a night of three lanes: a toy repo `tinyshop` and three real
headless lanes run at once, each in its own worktree and branch off `main` (`nightlane/<lane>`), driven by the fake
agent's night scripts (`demo_agent.NIGHT`). `--lanes 1` is the single-lane demo below.

The night takes about 10 s at the default pace (measured, U5). The single-lane demo (about 14 s) makes a throwaway git repo with a 3-unit goal, then runs a real headless lane on it, driven by the
deterministic fake agent in `nightlane/demo_agent.py`:

  cycle 1  U1 is committed and ticked with its sha               → VERIFIED
  cycle 2  the agent hits a usage limit; the lane waits for the
           reset and re-runs the same cycle; U2 is committed      → VERIFIED
  cycle 3  U3 is ticked with a sha git has never seen, no commit  → nightlane's own checks untick it (REJECTED)
  cycle 4  the agent ticks it the same way again                   → rejected twice: BLOCKED(nightlane), left for
                                                                     the morning; the lane ends

Then it prints the morning report and writes the offline dashboard (and opens it when run from a terminal). Everything lives in
one temp dir (its own state dir and dashboard dir), so the owner's real lanes, config and notifier are never touched. The
temp dir is removed on exit unless `--keep` (or `--dir`); the commands it prints name absolute paths.
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser

from nightlane import rules

PKG_PARENT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = [sys.executable, '-m', 'nightlane']
TERM_VARS = ('CMUX_SURFACE_ID', 'CMUX_WORKSPACE_ID', 'TMUX', 'TMUX_PANE', 'HERDR_PANE_ID', 'HERDR_ENV',
             'NIGHTLANE_LANE', 'NIGHTLANE_BACKEND', 'NIGHTLANE_HEADLESS')

GOAL = """# Demo: a tiny greeter

Goal: a `greet()` function with a test and a short doc. Done means every unit is ticked with a commit git can see.

Verify-all: `python3 -m unittest discover` (exit 0)

## Units

- [ ] U1 Add greet(name) in greet.py
  - verify: `python3 -c "import greet; print(greet.greet('x'))"`
- [ ] U2 Add a unit test for greet() after:U1
  - verify: `python3 -m unittest test_greet`
- [ ] U3 Document greet() in README.md after:U2
"""


LANES = ('fix-rounding', 'add-discount', 'docs-tests')
VERIFY_ALL = 'Verify-all: `python3 -m unittest discover` (exit 0)'
NIGHT_GOALS = {
    'fix-rounding': f"""# fix-rounding: total() rounds to cents

Goal: `total([0.1, 0.2])` is 0.3, not 0.30000000000000004. Done means each unit is ticked with a commit git can see.

{VERIFY_ALL}

## Units

- [ ] U1 A failing test for the rounding bug in test_rounding.py
  - verify: `python3 -m unittest test_rounding`
- [ ] U2 Fix total() in shop.py and drop the expected-failure mark in test_rounding.py after:U1
  - verify: `python3 -m unittest test_rounding`
""",
    'add-discount': f"""# add-discount: a discount for the whole basket

Goal: `discount(prices, pct)` and a `--discount` option in the CLI, with tests.

{VERIFY_ALL}

## Units

- [ ] U1 discount(prices, pct) in discount.py
  - verify: `python3 -c "from discount import discount; assert discount([10], 50) == 5"`
- [ ] U2 Tests for discount() in test_discount.py after:U1
  - verify: `python3 -m unittest test_discount`
- [ ] U3 A --discount option in cli.py, tested in test_cli.py after:U2
  - verify: `python3 -m unittest test_cli`
""",
    'docs-tests': f"""# docs-tests: a README people can follow

Goal: the README shows how to use tinyshop, its example is a test, and tinyshop is on PyPI.

{VERIFY_ALL}

## Units

- [ ] U1 Usage of total() in README.md
  - verify: `grep -q "total(prices)" README.md`
- [ ] U2 A doctest for total() in README.md, run by test_readme.py after:U1
  - verify: `python3 -m unittest test_readme`
- [ ] U3 Publish tinyshop to PyPI after:U2
""",
}
SHOP = 'def total(prices):\n    """The sum of prices."""\n    return sum(prices)\n'
SHOP_TEST = ('import unittest\n\nfrom shop import total\n\n\nclass Total(unittest.TestCase):\n'
             '    def test_sum(self):\n        self.assertEqual(total([1, 2, 3]), 6)\n')


def git(repo, *args):
    subprocess.run(['git', '-C', repo, *args], check=True, capture_output=True, text=True, timeout=30)


def setup(root):
    """The demo repo + its goal file inside root. Returns (repo, goal)."""
    repo = os.path.join(root, 'repo')
    os.makedirs(repo)
    git(repo, 'init', '-q')
    for k, v in (('user.name', 'nightlane demo'), ('user.email', 'demo@example.invalid'),
                 ('commit.gpgsign', 'false'), ('core.hooksPath', os.devnull)):
        git(repo, 'config', k, v)  # repo-local: a global signing key or commit hook must not break the demo
    with open(os.path.join(repo, 'README.md'), 'w') as f:
        f.write('# greeter\n\nA demo repo made by `nightlane demo`.\n')
    goal = os.path.join(repo, 'NIGHTLANE-demo.md')
    with open(goal, 'w') as f:
        f.write(GOAL)
    with open(os.path.join(repo, '.gitignore'), 'w') as f:
        f.write('__pycache__/\n')
    git(repo, 'add', '-A')
    git(repo, 'commit', '-qm', 'demo: initial commit')
    return repo, goal


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)


def setup_night(root):
    """The toy repo `tinyshop` on `main`, and one worktree + branch + committed goal file per lane.
    Returns (repo, [(lane, worktree, goal)])."""
    repo = os.path.join(root, 'tinyshop')
    os.makedirs(repo)
    git(repo, 'init', '-q')
    git(repo, 'symbolic-ref', 'HEAD', 'refs/heads/main')  # git < 2.28 has no `init -b`
    for k, v in (('user.name', 'nightlane demo'), ('user.email', 'demo@example.invalid'),
                 ('commit.gpgsign', 'false'), ('core.hooksPath', os.devnull)):
        git(repo, 'config', k, v)
    write(os.path.join(repo, 'shop.py'), SHOP)
    write(os.path.join(repo, 'test_shop.py'), SHOP_TEST)
    write(os.path.join(repo, 'README.md'), '# tinyshop\n\nA toy repo made by `nightlane demo`.\n')
    write(os.path.join(repo, '.gitignore'), '__pycache__/\n')
    git(repo, 'add', '-A')
    git(repo, 'commit', '-qm', 'tinyshop: initial commit')
    lanes = []
    for lane in LANES:
        wt = os.path.join(root, 'lanes', lane)
        git(repo, 'worktree', 'add', '-q', '-b', f'nightlane/{lane}', wt, 'main')
        goal = os.path.join(wt, f'NIGHTLANE-{lane}.md')
        write(goal, NIGHT_GOALS[lane])
        git(wt, 'add', os.path.basename(goal))
        git(wt, 'commit', '-qm', f'goal: {lane}')
        lanes.append((lane, wt, goal))
    return repo, lanes


def demo_env(root, pace):
    env = dict(os.environ)
    for k in TERM_VARS:
        env.pop(k, None)
    env.update({
        'NIGHTLANE_STATE_DIR': os.path.join(root, 'state'),
        'NIGHTLANE_DASHBOARD_DIR': os.path.join(root, 'dashboard'),
        'NIGHTLANE_CONFIG': os.devnull,        # the owner's config.toml (lang, notifier) stays out
        'NIGHTLANE_NO_NOTIFY': '1',
        'NIGHTLANE_NO_CAFFEINATE': '1',
        'NIGHTLANE_SUP_NO_DAEMON': '1',
        'NIGHTLANE_LIMIT_JITTER': '0,1',
        'NIGHTLANE_HEADLESS_RETRY_WAIT': '1',
        'NIGHTLANE_DEMO_PACE': str(pace),
        'NIGHTLANE_AGENT_CMD': f'"{sys.executable}" -m nightlane.demo_agent',
        'PYTHONPATH': PKG_PARENT + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else ''),
        'PYTHONDONTWRITEBYTECODE': '1',
    })
    return env


def short_name(path, home=None):
    """How the demo names its folder: `~/…` under HOME, else only the folder name (a temp dir's full
    /var/folders/… path is noise; it is printed once, in full, at the end)."""
    path = path.rstrip(os.sep) or os.sep
    home = (home if home is not None else os.path.expanduser('~')).rstrip(os.sep)
    if home and path.startswith(home + os.sep):
        return '~' + path[len(home):]
    return os.path.basename(path) or path


COMMAND_LINE = re.compile(r'\s*cd |.*\bgit -C |.*\bnightlane [a-z]+ /')  # `nightlane reject /…` too


def shorten(text, root, home=None, real=None):
    """`text` with every mention of the demo folder (its path, or its real path) replaced by `short_name`.
    A copy-pastable command line (`cd …`, `git -C …`) keeps the full path unless the short name is a runnable
    `~/…`: a bare temp-folder name works from nowhere the user is."""
    name = short_name(root, home)
    real = real if real is not None else os.path.realpath(root)
    paths = sorted({root.rstrip(os.sep), real.rstrip(os.sep)}, key=len, reverse=True)

    def one(line):
        if not name.startswith('~') and COMMAND_LINE.match(line):
            return line
        for p in paths:
            line = line.replace(p, name)
        return line
    return '\n'.join(one(line) for line in text.split('\n'))


def step(out, text):
    print(f'\n\033[1m▶ {text}\033[0m' if out.isatty() else f'\n▶ {text}', file=out, flush=True)


def dashboard_copy(page):
    """The dashboard folder copied to one fixed temp folder (replaced each run), so the page the browser opens
    outlives the demo folder that is removed on exit."""
    dst = os.path.join(tempfile.gettempdir(), 'nightlane-demo-dashboard')
    shutil.rmtree(dst, True)
    shutil.copytree(os.path.dirname(page), dst)
    return os.path.join(dst, os.path.basename(page))


def fake_claude(root, env):
    """A `claude` script in <root>/bin that runs nightlane.demo_claude (background sessions played
    by the fake agent); NIGHTLANE_CLAUDE_BIN points at it, so the real Claude Code is never called."""
    path = os.path.join(root, 'bin', 'claude')
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(f'#!/bin/sh\nexec "{sys.executable}" -m nightlane.demo_claude "$@"\n')
    os.chmod(path, 0o755)
    env.update({'NIGHTLANE_CLAUDE_BIN': path, 'NIGHTLANE_DEMO_CLAUDE_DIR': os.path.join(root, 'claude-bg')})
    return path


def run(root, out=None, pace=1.0, open_dash=False, keep=True, backend='headless', lanes=1):
    """keep=False: the caller removes root afterwards, so the closing lines say so instead of pointing into it.
    lanes=3: the night of three lanes; 1: the single-lane demo."""
    out = out or sys.stdout
    os.makedirs(root, exist_ok=True)
    env = demo_env(root, pace)
    bg = backend == 'claude-bg'
    if bg:
        fake_claude(root, env)
    os.makedirs(env['NIGHTLANE_STATE_DIR'], exist_ok=True)
    return (run_night if lanes > 1 else run_one)(root, out, env, bg, open_dash, keep)


# A demo lane takes seconds; the wait for it grows with the machine's load (rules.scaled_wait), so a busy machine
# (load 100 on 14 cores, 21 Dec) does not fail `nightlane demo` and release_check's demo step.
LANE_WAIT = 300


def gave_up(wait):
    return f'gave up after {wait:.0f} s at {rules.load_words()}'


def run_one(root, out, env, bg, open_dash, keep):
    repo, goal = setup(root)
    t0 = time.time()
    short = lambda text: shorten(text, root)  # noqa: E731
    step(out, f'A throwaway repo with a 3-unit goal: {short(goal)}')
    step(out, 'Running a claude-bg lane: each cycle is a (fake) `claude --bg` session, nothing is typed '
              '(no API key, no network)' if bg else 'Running a headless lane with the fake agent (no API key, no network)')
    wait = rules.scaled_wait(LANE_WAIT)
    try:
        p = subprocess.run(PY + ['headless', goal, '--for', '15m', '--max-cycles', '6', '--cwd', repo]
                           + (['--claude-bg'] if bg else []), cwd=repo,
                           env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=wait)
    except subprocess.TimeoutExpired as e:
        p = subprocess.CompletedProcess(e.cmd, 1, e.output if isinstance(e.output, str) else '')
        p.stdout += '\n' + gave_up(wait)
    print(short(p.stdout.rstrip()), file=out, flush=True)
    step(out, 'git log — the only progress that counts')
    log = subprocess.run(['git', '-C', repo, 'log', '--oneline'], capture_output=True, text=True).stdout
    print(log.rstrip(), file=out)
    rc = morning(root, repo, env, out, open_dash, keep, t0,
                 'U3 was ticked with no commit behind it: nightlane unticked it, and blocked it after the second try.',
                 f'cd {os.path.join(root, "repo")} && python3 -m unittest discover')
    return 0 if p.returncode == 0 and rc == 0 else 1


# The night's runner lines a viewer needs: the cycles, the checks' verdicts, the finish. The rest (how to control a
# lane from another shell, the background baseline, the per-cycle "checking" line) is for real lanes, not the demo.
NIGHT_NOISE = ('control it from any shell', 'baseline: ', 'nightlane headless: lane ', 'checking the ticked units',
               '(summary saved to ')
RUNNER_TAG = re.compile(r'^\[nightlane headless-[^\]]*\] ')


def story_line(line):
    """A headless runner's line as the night demo shows it, or None to leave it out."""
    if not line.strip() or any(n in line for n in NIGHT_NOISE):
        return None
    return RUNNER_TAG.sub('', line)


def run_night(root, out, env, bg, open_dash, keep):
    """Three headless lanes at once on tinyshop, each line of their output prefixed with its lane."""
    repo, lanes = setup_night(root)
    t0 = time.time()
    short = lambda text: shorten(text, root)  # noqa: E731
    step(out, f'{len(lanes)} lanes on tinyshop (fake agent, no API key, no network), each in its own worktree:')
    for lane, wt, goal in lanes:
        print(f'  {lane:<13} {NIGHT_GOALS[lane].splitlines()[0][2:]}  ({short(goal)})', file=out)
    step(out, 'The night: the three lanes run at once')
    lock = threading.Lock()
    procs = []
    for lane, wt, goal in lanes:
        lane_env = dict(env)
        if bg:  # one fake `claude` session store per lane: three lanes must not write one file at once
            lane_env['NIGHTLANE_DEMO_CLAUDE_DIR'] = os.path.join(root, 'claude-bg', lane)
        p = subprocess.Popen(PY + ['headless', goal, '--for', '15m', '--max-cycles', '8', '--cwd', wt]
                             + (['--claude-bg'] if bg else []), cwd=wt, env=lane_env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        procs.append((lane, p))

    def pump(lane, p):
        for line in p.stdout:
            line = story_line(line.rstrip())
            if line is None:
                continue
            with lock:
                print(f'{lane:<13} {short(line)}', file=out, flush=True)
    threads = [threading.Thread(target=pump, args=lp, daemon=True) for lp in procs]
    for th in threads:
        th.start()
    ok = True
    wait = rules.scaled_wait(LANE_WAIT)
    for (lane, p), th in zip(procs, threads):
        try:
            ok = p.wait(timeout=wait) == 0 and ok
        except subprocess.TimeoutExpired:
            p.kill()
            ok = False
            with lock:
                print(f'{lane:<13} {gave_up(wait)}', file=out, flush=True)
        th.join(5)
        p.stdout.close()
    step(out, 'git log — the only progress that counts')
    for lane, wt, _ in lanes:
        log = subprocess.run(['git', '-C', wt, 'log', '--oneline', 'main..HEAD'], capture_output=True,
                             text=True).stdout
        print(f'{lane}:\n' + '\n'.join('  ' + x for x in log.rstrip().splitlines()), file=out)
    rc = morning(root, repo, env, out, open_dash, keep, t0, f'{len(lanes)} lanes ran through one night.',
                 f'cd {os.path.join(root, "lanes", "add-discount")} && python3 cli.py --discount 10 4 6',
                 status=True)
    return 0 if ok and rc == 0 else 1


def morning(root, repo, env, out, open_dash, keep, t0, story, try_cmd, status=False):
    """The report, the dashboard and the closing lines. Returns the report's exit code.
    status=True (the night): `nightlane status` after the report, every lane in one table."""
    short = lambda text: shorten(text, root)  # noqa: E731
    step(out, 'The morning report (VERIFIED by git vs CLAIMED by the agent)')
    # Run from `/`, so the report's commands name absolute paths (they work from any folder)
    rep = subprocess.run(PY + ['report', '--since', '1h'], cwd=os.sep, env=env, capture_output=True, text=True,
                         timeout=60)
    print(short(rep.stdout.rstrip() or rep.stderr.rstrip()), file=out)
    if status:  # outside a lane tab, plain `status` lists every lane (the demo env drops the tab variables)
        st = subprocess.run(PY + ['status'], cwd=os.sep, env=env, capture_output=True, text=True, timeout=60)
        step(out, 'nightlane status — every lane in one table')
        print(short(st.stdout.rstrip() or st.stderr.rstrip()), file=out)
    dash = subprocess.run(PY + ['dashboard', '--all'], cwd=repo, env=env, capture_output=True, text=True, timeout=60)
    page = (dash.stdout.strip().splitlines() or [''])[-1]
    opened = None
    if open_dash and page:
        try:
            opened = page if keep else dashboard_copy(page)
            webbrowser.open('file://' + opened)
        except Exception:
            opened = None
    # Never name a page inside the folder that is removed on exit
    if not page:
        where = 'not written: ' + dash.stderr.strip()[-200:]
    elif keep or opened:
        where = short(opened or page)
    else:
        where = 'written, and removed with the demo folder (nightlane demo --keep keeps it)'
    step(out, f'Dashboard (offline HTML): {where}')
    # The lines above use short paths; these are the full, copy-pastable ones
    closing = [f'\nDone in {time.time() - t0:.0f} s. {story}']
    if keep:
        closing += [f'Files are in: {root}', f'  try it:     {try_cmd}']
        if page:
            closing.append(f'  dashboard:  file://{page}')
    else:
        closing.append('The demo folder is removed now. To look around in it afterwards (cd into the repo, try the '
                       'commands above): nightlane demo --keep')
        if opened:
            closing.append(f'  dashboard:  file://{opened}')
    closing.append('Your turn: cd into your own repo and run  nightlane "<a small task>"  '
                   '(it plans the task, shows the plan, then runs it unattended)')
    print('\n'.join(closing), file=out, flush=True)
    return rep.returncode


def cli(argv, out=None):
    from nightlane import core
    ap = core.Parser(prog='nightlane demo',
                                 description='A night with a fake agent and no API key, about 10 s: three lanes on a '
                                             'toy repo, each in its own worktree, then the morning report and '
                                             'dashboard. --lanes 1: one 3-unit lane in about 14 s (commits, a usage limit, a '
                                             'fake tick nightlane rejects and blocks). Its temp folder is removed on '
                                             'exit unless --keep.')
    ap.add_argument('--dir', default=None, help='where to put the demo (default: a new temp dir); a dir you name is kept')
    ap.add_argument('--no-open', action='store_true',
                    help='do not open the dashboard in the browser (it opens only when run from a terminal)')
    ap.add_argument('--fast', action='store_true', help='no pauses between the fake agent\'s steps')
    ap.add_argument('--keep', action='store_true', help='keep the temp folder (repo, state, dashboard) to look around')
    ap.add_argument('--clean', action='store_true', help=argparse.SUPPRESS)  # removing is the default now
    ap.add_argument('--backend', choices=('headless', 'claude-bg'), default='headless',
                    help='claude-bg (experimental): each cycle is a background session of a fake `claude`')
    ap.add_argument('--lanes', type=int, choices=(1, 3), default=3,
                    help='3 (default): a night of three lanes at once; 1: the single-lane demo')
    a = ap.parse_args(argv)
    keep = (a.keep or bool(a.dir)) and not a.clean
    if a.dir and os.path.exists(a.dir) and os.listdir(a.dir):
        print(f'nightlane demo: {a.dir} is not empty; pick a new or empty dir', file=sys.stderr)
        return 2
    if not shutil.which('git'):
        print('nightlane demo: needs git on PATH', file=sys.stderr)
        return 2
    if a.dir:  # a --dir that cannot be made is one line, not a traceback
        try:
            os.makedirs(a.dir, exist_ok=True)
        except OSError as e:
            print(f'nightlane demo: cannot create {a.dir}: {e.strerror or e}', file=sys.stderr)
            return 2
    root = os.path.abspath(a.dir) if a.dir else tempfile.mkdtemp(prefix='nightlane-demo-')
    try:
        return run(root, out, pace=0 if a.fast else 1.0,
                   open_dash=(not a.no_open and sys.stdout.isatty() and out is None), keep=keep,
                   backend=a.backend, lanes=a.lanes)
    finally:
        if not keep:
            shutil.rmtree(root, True)
