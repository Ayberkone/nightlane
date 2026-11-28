"""v3 U10: `autopilot demo` — a whole night in about 30 seconds, with no API key.

It makes a throwaway git repo with a 3-unit goal, then runs a real headless lane on it, driven by the
deterministic fake agent in `autopilot/demo_agent.py`:

  cycle 1  U1 is committed and ticked with its sha               → VERIFIED
  cycle 2  the agent hits a usage limit; the lane waits for the
           reset and re-runs the same cycle; U2 is committed      → VERIFIED
  cycle 3  U3 is ticked with a sha git has never seen, no commit  → CLAIMED only, flagged by the report

Then it prints the morning report and writes the offline dashboard (and opens it when run from a terminal). Everything lives in
one temp dir (its own state dir and dashboard dir), so the owner's real lanes, config and notifier are never touched.
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
import webbrowser

PKG_PARENT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TERM_VARS = ('CMUX_SURFACE_ID', 'CMUX_WORKSPACE_ID', 'TMUX', 'TMUX_PANE', 'HERDR_PANE_ID', 'HERDR_ENV',
             'AUTOPILOT_LANE', 'AUTOPILOT_BACKEND', 'AUTOPILOT_HEADLESS')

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


def git(repo, *args):
    subprocess.run(['git', '-C', repo, *args], check=True, capture_output=True, text=True, timeout=30)


def setup(root):
    """The demo repo + its goal file inside root. Returns (repo, goal)."""
    repo = os.path.join(root, 'repo')
    os.makedirs(repo)
    git(repo, 'init', '-q')
    for k, v in (('user.name', 'autopilot demo'), ('user.email', 'demo@example.invalid'),
                 ('commit.gpgsign', 'false'), ('core.hooksPath', os.devnull)):
        git(repo, 'config', k, v)  # repo-local: a global signing key or commit hook must not break the demo
    with open(os.path.join(repo, 'README.md'), 'w') as f:
        f.write('# greeter\n\nA demo repo made by `autopilot demo`.\n')
    goal = os.path.join(repo, 'AUTOPILOT-demo.md')
    with open(goal, 'w') as f:
        f.write(GOAL)
    with open(os.path.join(repo, '.gitignore'), 'w') as f:
        f.write('__pycache__/\n')
    git(repo, 'add', '-A')
    git(repo, 'commit', '-qm', 'demo: initial commit')
    return repo, goal


def demo_env(root, pace):
    env = dict(os.environ)
    for k in TERM_VARS:
        env.pop(k, None)
    env.update({
        'AUTOPILOT_STATE_DIR': os.path.join(root, 'state'),
        'AUTOPILOT_DASHBOARD_DIR': os.path.join(root, 'dashboard'),
        'AUTOPILOT_CONFIG': os.devnull,        # the owner's config.toml (lang, notifier) stays out
        'AUTOPILOT_NO_NOTIFY': '1',
        'AUTOPILOT_NO_CAFFEINATE': '1',
        'AUTOPILOT_SUP_NO_DAEMON': '1',
        'AUTOPILOT_LIMIT_JITTER': '0,1',
        'AUTOPILOT_HEADLESS_RETRY_WAIT': '1',
        'AUTOPILOT_DEMO_PACE': str(pace),
        'AUTOPILOT_AGENT_CMD': f'"{sys.executable}" -m autopilot.demo_agent',
        'PYTHONPATH': PKG_PARENT + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else ''),
        'PYTHONDONTWRITEBYTECODE': '1',
    })
    return env


def step(out, text):
    print(f'\n\033[1m▶ {text}\033[0m' if out.isatty() else f'\n▶ {text}', file=out, flush=True)


def run(root, out=None, pace=1.0, open_dash=False):
    out = out or sys.stdout
    os.makedirs(root, exist_ok=True)
    repo, goal = setup(root)
    env = demo_env(root, pace)
    os.makedirs(env['AUTOPILOT_STATE_DIR'], exist_ok=True)
    py = [sys.executable, '-m', 'autopilot']
    t0 = time.time()
    step(out, f'A throwaway repo with a 3-unit goal: {goal}')
    step(out, 'Running a headless lane with the fake agent (no API key, no network)')
    p = subprocess.run(py + ['headless', goal, '--for', '15m', '--max-cycles', '6', '--cwd', repo], cwd=repo,
                       env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=300)
    print(p.stdout.rstrip(), file=out, flush=True)
    step(out, 'git log — the only progress that counts')
    log = subprocess.run(['git', '-C', repo, 'log', '--oneline'], capture_output=True, text=True).stdout
    print(log.rstrip(), file=out)
    step(out, 'The morning report (VERIFIED by git vs CLAIMED by the agent)')
    rep = subprocess.run(py + ['report', '--since', '1h'], cwd=repo, env=env, capture_output=True, text=True,
                         timeout=60)
    print(rep.stdout.rstrip() or rep.stderr.rstrip(), file=out)
    dash = subprocess.run(py + ['dashboard', '--all'], cwd=repo, env=env, capture_output=True, text=True, timeout=60)
    page = (dash.stdout.strip().splitlines() or [''])[-1]
    step(out, f'Dashboard (offline HTML): {page or "not written: " + dash.stderr.strip()[-200:]}')
    if open_dash and page:
        try:
            webbrowser.open('file://' + page)
        except Exception:
            pass
    print(f'\nDone in {time.time() - t0:.0f} s. U3 is ticked but no commit proves it: that is the claim autopilot '
          f'catches.\nEverything is in {root}\nNext: `autopilot init` in your repo, then `autopilot run <goal.md>`.',
          file=out, flush=True)
    return 0 if p.returncode == 0 and rep.returncode == 0 else 1


def cli(argv, out=None):
    ap = argparse.ArgumentParser(prog='autopilot demo',
                                 description='A 3-unit lane in ~30 s with a fake agent: commits, a usage limit, '
                                             'a claimed-but-unproven tick, then the morning report and dashboard.')
    ap.add_argument('--dir', default=None, help='where to put the demo (default: a new temp dir)')
    ap.add_argument('--no-open', action='store_true',
                    help='do not open the dashboard in the browser (it opens only when run from a terminal)')
    ap.add_argument('--fast', action='store_true', help='no pauses between the fake agent\'s steps')
    ap.add_argument('--clean', action='store_true', help='delete the demo dir at the end')
    a = ap.parse_args(argv)
    if a.dir and os.path.exists(a.dir) and os.listdir(a.dir):
        print(f'autopilot demo: {a.dir} is not empty; pick a new or empty dir', file=sys.stderr)
        return 2
    if not shutil.which('git'):
        print('autopilot demo: needs git on PATH', file=sys.stderr)
        return 2
    root = os.path.abspath(a.dir) if a.dir else tempfile.mkdtemp(prefix='autopilot-demo-')
    try:
        return run(root, out, pace=0 if a.fast else 1.0, open_dash=(not a.no_open and sys.stdout.isatty() and out is None))
    finally:
        if a.clean:
            shutil.rmtree(root, True)
