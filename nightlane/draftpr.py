"""wave6-decide U5: `nightlane "<task>" --pr` opens a draft PR when the lane ends. nightlane opens it, not the agent.

You choose it at the start (`--pr`); the lane's state then carries `pr: true`. The never-push guard still denies
the agent's own `git push`. When the lane ends "ready to merge" or "partial", nightlane itself pushes the lane's
branch and runs `gh pr create --draft` with the `nightlane report --pr-body` text. A lane that needs you gets no PR:
the lane-end notice says why. `gh_check` is the preflight half: no `gh`, `gh` not logged in, or no remote to push
to stops `nightlane "<task>" --pr` before anything is planned, with one fix line.

Python 3 stdlib only.
"""
import os
import re
import shutil
import subprocess
import tempfile

OPEN_ON = ('r_ready', 'r_partial')
TIMEOUT = 120  # seconds per git / gh call: a dead network must not hold the lane's end forever
QUIET = {'GIT_TERMINAL_PROMPT': '0', 'GH_PROMPT_DISABLED': '1', 'GH_NO_UPDATE_NOTIFIER': '1'}
URL_RE = re.compile(r'https?://\S+')


def _run(argv, cwd, run=subprocess.run):
    env = dict(os.environ, **QUIET)
    try:
        r = run(argv, cwd=cwd, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=TIMEOUT)
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)
    return r.returncode, ((r.stdout or '') + '\n' + (r.stderr or '')).strip()


def remote(repo, run=subprocess.run):
    """The remote to push to: `origin`, else the only/first one; None when the repo has none."""
    rc, out = _run(['git', '-C', repo, 'remote'], repo, run)
    names = out.split() if rc == 0 else []
    return 'origin' if 'origin' in names else (names[0] if names else None)


def gh_check(root, which=shutil.which, run=subprocess.run):
    """None when `--pr` can work in `root`, else the one-line reason with its fix."""
    if not which('gh'):
        return ('gh (the GitHub CLI) is not installed — fix: install it (https://cli.github.com), run `gh auth '
                'login`, then run this again (or leave out --pr)')
    rc, _ = _run(['gh', 'auth', 'status'], root, run)
    if rc != 0:
        return 'gh is not logged in — fix: run `gh auth login`, then run this again (or leave out --pr)'
    if not remote(root, run):
        return ('this repository has no remote to push the branch to — fix: `git remote add origin <url>`, then '
                'run this again (or leave out --pr)')
    return None


def title(goal, branch):
    """The goal file's first heading, without a leading "Goal:"; else the branch."""
    try:
        with open(goal, encoding='utf-8', errors='ignore') as f:
            for line in f:
                if line.startswith('# '):
                    t = re.sub(r'^(?:goal|nightlane goal)\s*[:—-]\s*', '', line[2:].strip(), flags=re.I)
                    if t:
                        return t[:120]
    except (OSError, TypeError):
        pass
    return branch


def manual(repo, rem, branch):
    return f'cd {repo} && git push -u {rem or "origin"} {branch} && gh pr create --draft --fill --head {branch}'


def open_pr(st, s, state_dir=None, run=subprocess.run, event=None):
    """At the lane's end: push the branch and open the draft PR when the lane asked for one (`st['pr']`) and ended
    ready or partial. Returns one line for the lane-end notice, or None when no PR was asked for."""
    if not st.get('pr'):
        return None
    if st.get('pr_url'):
        return f"draft PR: {st['pr_url']}"
    from nightlane import report
    say = event or (lambda detail: None)
    r = report.lane_report(s, st, state_dir)
    if r['outcome'] not in OPEN_ON:
        say(f'not opened: {report.outcome_text(r, "en")}')
        return 'draft PR: not opened, the lane needs you first'
    repo, branch = r.get('worktree') or r.get('repo'), r.get('branch')
    if not (repo and branch):
        say('not opened: the lane has no branch')
        return 'draft PR: not opened, the lane has no branch to push'
    rem = remote(repo, run)
    if not rem:
        say('not opened: no remote')
        return f'draft PR: not opened, the repository has no remote — to open it yourself: {manual(repo, rem, branch)}'
    rc, out = _run(['git', '-C', repo, 'push', '-u', rem, f'{branch}:{branch}'], repo, run)
    if rc != 0:
        why = (out.splitlines() or ['?'])[-1][:200]
        say(f'push failed: {why}')
        return f'draft PR: not opened, git push failed ({why}) — to open it yourself: {manual(repo, rem, branch)}'
    fd, body = tempfile.mkstemp(prefix='nightlane-pr-', suffix='.md')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(report.render_pr_body([r]))
        argv = ['gh', 'pr', 'create', '--draft', '--head', branch, '--title', title(r['goal'], branch),
                '--body-file', body]
        base = st.get('base')
        if base and base != branch and _run(['git', '-C', repo, 'rev-parse', '--verify', '-q',
                                             f'refs/remotes/{rem}/{base}'], repo, run)[0] == 0:
            argv += ['--base', base]
        rc, out = _run(argv, repo, run)
    finally:
        try:
            os.unlink(body)
        except OSError:
            pass
    urls = URL_RE.findall(out)
    if rc != 0 or not urls:
        why = (out.splitlines() or ['?'])[-1][:200]
        say(f'gh pr create failed: {why}')
        return (f'draft PR: not opened, gh pr create failed ({why}) — the branch is pushed; to open it yourself: '
                f'cd {repo} && gh pr create --draft --fill --head {branch}')
    st['pr_url'] = urls[-1]
    say(f'opened {urls[-1]}')
    return f'draft PR: {urls[-1]}'
