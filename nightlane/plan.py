"""`nightlane plan` (v3 U23): turn a one-line idea or a GitHub issue into a goal file with ids, deps and verify lines.

Writing the goal file is a newcomer's hardest step, so this writes a working one:

    nightlane plan "add a --json flag to the export command"
    nightlane plan --from-issue 42            # or an issue URL (needs `gh`), or a file: .md/.txt or gh's JSON
    nightlane plan --from-milestone 3         # or its title; one unit per open issue (needs `gh`)
    nightlane plan "…" --agent claude         # ask the headless agent to fill it in, then validate the result

- The default is a **deterministic template**: no API call, same input → same file. An issue's own task list
  (`- [ ] …`) becomes the units; otherwise the idea gets five units (failing test → implement → edge cases ∥ docs →
  final check). Every unit gets an id, `after:` deps and a `verify:` line with the repo's test command (guessed from
  pyproject/package.json/Cargo.toml/go.mod/Makefile).
- `--agent claude|codex|gemini` runs that agent once through its headless adapter (the same argv the runner uses)
  with the template as the shape to follow. Its answer is accepted only when `validate()` passes: units with ids,
  unique ids, known `after:` ids, no dependency cycle, a `verify:` on every open unit. Otherwise nothing is written.
- It writes the goal file and an empty PROGRESS file next to it and never overwrites either without `--force`.

Python 3 stdlib only.
"""
import argparse, json, os, re, shlex, shutil, subprocess, sys

from nightlane import goalfile

UNKNOWN_VERIFY = "echo 'set your test command in the goal file' && exit 1"
TIMEOUT = 600


# ------------------------------------------------------------------ repo facts
def guess_verify(repo):
    """The repo's test command, best guess. Unknown → a command that fails until the owner sets one."""
    def has(*p):
        return os.path.exists(os.path.join(repo, *p))

    def read(*p):
        return goalfile.read_text(os.path.join(repo, *p)) or ''

    if has('package.json'):
        try:
            if (json.loads(read('package.json')).get('scripts') or {}).get('test'):
                return 'npm test'
        except (ValueError, AttributeError):
            pass
    if has('Cargo.toml'):
        return 'cargo test'
    if has('go.mod'):
        return 'go test ./...'
    if has('pyproject.toml') or has('setup.py') or has('setup.cfg') or has('tests'):
        if has('pytest.ini') or '[tool.pytest' in read('pyproject.toml') or '[tool:pytest]' in read('setup.cfg'):
            return 'python3 -m pytest'
        return 'python3 -m unittest discover -s tests' if has('tests') else 'python3 -m unittest'
    if re.search(r'^test\s*:', read('Makefile'), re.M):
        return 'make test'
    return UNKNOWN_VERIFY


def git_branch(repo):
    try:
        out = subprocess.run(['git', '-C', repo, 'symbolic-ref', '--short', '-q', 'HEAD'], capture_output=True,
                             text=True, timeout=10)
        b = out.stdout.strip()
        return b if out.returncode == 0 and b and b != 'HEAD' else None
    except (OSError, subprocess.SubprocessError):
        return None


# v3 U38: words that carry no meaning in a file name ("Add a CLI that greets the user" -> cli-greets-user)
STOP = frozenset('a an the and or but of to for in on at by with from into onto as is are be that this these those '
                 'it its so then than via make add create build implement write new please let lets we our my i '
                 'can should will would must'.split())


def slug(text, words=5, limit=40):
    """A short file-name slug: lower-case ASCII words, stop-words dropped, at most `words` words and `limit` chars,
    cut at a word boundary (never mid-word). Falls back to the plain words when every word is a stop-word."""
    ws = [w for w in re.split(r'[^a-z0-9]+', text.lower()) if w]
    ws = [w for w in ws if w not in STOP] or ws
    out = []
    for w in ws[:words]:
        if out and len('-'.join(out + [w])) > limit:
            break
        out.append(w[:limit])
    return '-'.join(out) or 'plan'


# ------------------------------------------------------------------ issues
def read_issue(src, runner=subprocess.run):
    """--from-issue: a local file (Markdown/text, or `gh issue view --json` output), else an issue number or URL
    read with `gh issue view <src> --json number,title,body,url`. → {number, title, body, url}. Raises ValueError."""
    if os.path.isfile(src):
        text = goalfile.read_text(src) or ''
        try:
            d = json.loads(text)
            if isinstance(d, dict) and ('title' in d or 'body' in d):
                return {'number': d.get('number'), 'title': str(d.get('title') or ''), 'body': str(d.get('body') or ''),
                        'url': d.get('url')}
        except ValueError:
            pass
        lines = text.strip().splitlines()
        title = lines[0].lstrip('#').strip() if lines else os.path.basename(src)
        return {'number': None, 'title': title, 'body': '\n'.join(lines[1:]).strip(), 'url': None}
    if not re.fullmatch(r'#?\d+|https?://\S+', src):
        raise ValueError(f'--from-issue wants a file, an issue number or an issue URL (got {src!r})')
    if not shutil.which('gh'):
        raise ValueError('reading an issue by number/URL needs the GitHub CLI (`gh`, https://cli.github.com); '
                         'or save the issue text to a file and pass that')
    try:
        p = runner(['gh', 'issue', 'view', src.lstrip('#'), '--json', 'number,title,body,url'],
                   capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        raise ValueError(f'gh issue view failed: {e}')
    if p.returncode != 0:
        raise ValueError(f'gh issue view failed: {(p.stderr or p.stdout).strip()[:300]}')
    try:
        d = json.loads(p.stdout)
    except ValueError:
        raise ValueError('gh issue view printed no JSON')
    return {'number': d.get('number'), 'title': str(d.get('title') or ''), 'body': str(d.get('body') or ''),
            'url': d.get('url')}


TASK_RE = re.compile(r'^\s*[-*]\s*\[([ xX])\]\s+(.+?)\s*$')


def issue_tasks(body):
    """The issue's open task-list items (ticked ones are already done)."""
    return [m.group(2) for m in map(TASK_RE.match, (body or '').splitlines()) if m and m.group(1) == ' ']


# ------------------------------------------------------------------ milestones (v3 U41)
GH_REPO_RE = re.compile(r'[\w.-]+/[\w.-]+')
DEPENDS_RE = re.compile(r'^\W*(?:depends\s+on|blocked\s+by)\b:?(.*)$', re.I | re.M)


def _gh_json(args, runner, cwd=None, what='gh'):
    try:
        p = runner(['gh', *args], capture_output=True, text=True, timeout=60, cwd=cwd)
    except (OSError, subprocess.SubprocessError) as e:
        raise ValueError(f'{what} failed: {e}')
    if p.returncode != 0:
        raise ValueError(f'{what} failed: {(p.stderr or p.stdout).strip()[:300]}')
    try:
        return json.loads(p.stdout)
    except ValueError:
        raise ValueError(f'{what} printed no JSON')


def issue_deps(body):
    """Issue numbers named on "depends on #m" / "blocked by #m" lines (several per line are fine)."""
    out = []
    for m in DEPENDS_RE.finditer(body or ''):
        for n in re.findall(r'#(\d+)', m.group(1)):
            if int(n) not in out:
                out.append(int(n))
    return out


def read_milestone(ref, gh_repo=None, cwd=None, runner=subprocess.run):
    """--from-milestone: the milestone `ref` (its number, `#N`, or its title) and its open issues, read with
    `gh api repos/{owner}/{repo}/milestones` and `gh issue list --milestone`. `gh_repo` is OWNER/NAME; without it
    gh's own repo for `cwd` is used. → {number, title, description, url, repo, issues: [{number, title, body,
    url}, …] sorted by number}. Raises ValueError."""
    ref = (ref or '').strip()
    if not ref:
        raise ValueError('--from-milestone wants a milestone number or title')
    if gh_repo is not None and not GH_REPO_RE.fullmatch(gh_repo):
        raise ValueError(f'a GitHub repo is OWNER/NAME (got {gh_repo!r})')
    if not shutil.which('gh'):
        raise ValueError('reading a milestone needs the GitHub CLI (`gh`, https://cli.github.com)')
    if not gh_repo:
        d = _gh_json(['repo', 'view', '--json', 'nameWithOwner'], runner, cwd, 'gh repo view')
        gh_repo = (d or {}).get('nameWithOwner') if isinstance(d, dict) else None
        if not gh_repo:
            raise ValueError('gh does not know the GitHub repo here; pass --gh-repo OWNER/NAME')
    ms = _gh_json(['api', f'repos/{gh_repo}/milestones?state=all&per_page=100'], runner, cwd, 'gh api milestones')
    ms = [m for m in ms if isinstance(m, dict)] if isinstance(ms, list) else []
    num = ref.lstrip('#')
    hit = [m for m in ms if num.isdigit() and m.get('number') == int(num)]
    hit = hit or [m for m in ms if str(m.get('title') or '') == ref]
    hit = hit or [m for m in ms if str(m.get('title') or '').lower() == ref.lower()]
    if not hit:
        have = ', '.join(f"#{m.get('number')} {m.get('title')!r}" for m in ms[:10]) or 'none'
        raise ValueError(f'no milestone {ref!r} in {gh_repo} (milestones: {have})')
    m = hit[0]
    issues = _gh_json(['issue', 'list', '--repo', gh_repo, '--milestone', str(m.get('title')), '--state', 'open',
                       '--limit', '500', '--json', 'number,title,body,url'], runner, cwd, 'gh issue list')
    issues = sorted((i for i in (issues if isinstance(issues, list) else []) if isinstance(i, dict) and
                     isinstance(i.get('number'), int)), key=lambda i: i['number'])
    if not issues:
        raise ValueError(f"milestone #{m.get('number')} {m.get('title')!r} has no open issues; nothing to plan")
    return {'number': m.get('number'), 'title': str(m.get('title') or ''),
            'description': str(m.get('description') or ''), 'url': m.get('html_url'), 'repo': gh_repo,
            'issues': [{'number': i['number'], 'title': ' '.join(str(i.get('title') or '').split()),
                        'body': str(i.get('body') or ''), 'url': i.get('url')} for i in issues]}


def milestone_units(milestone):
    """[(title, [after unit numbers])] — one unit per open issue in number order; `after:` from its "depends on
    #m" lines, kept only when #m is another open issue of the milestone (a closed one is already done)."""
    idx = {i['number']: n for n, i in enumerate(milestone['issues'], 1)}
    out = []
    for n, i in enumerate(milestone['issues'], 1):
        link = f" ({i['url']})" if i.get('url') else ''
        after = [idx[d] for d in issue_deps(i['body']) if d in idx and idx[d] != n]
        out.append((f"#{i['number']} {i['title'].rstrip('.')}{link}.", after))
    return out


# ------------------------------------------------------------------ the template
def _quote(text, limit=1200):
    text = (text or '').strip()
    if len(text) > limit:
        text = text[:limit].rstrip() + ' …'
    return '\n'.join('> ' + ln if ln.strip() else '>' for ln in text.splitlines())


def _unit(n, title, verify, after=(), par=False, ac=None):
    line = f"- [ ] U{n}{' [P]' if par else ''} {title}"
    if after:
        line += ' after:' + ','.join(f'U{a}' for a in after)
    out = [line, f'  - verify: `{verify}`']
    if ac:
        out.append(f'  - AC: {ac}')
    return out


def render(idea, verify, branch=None, repo_name='this repo', issue=None, milestone=None):
    """The deterministic goal file for `idea` (and `issue` or `milestone`, if given)."""
    idea = (' '.join((idea or '').split()) or (issue or {}).get('title') or (milestone or {}).get('title')
            or 'the change')
    title = idea if len(idea) <= 80 else idea[:77].rstrip() + '…'
    ref = ''
    if issue and issue.get('number'):
        ref = f" (issue #{issue['number']}{', ' + issue['url'] if issue.get('url') else ''})"
    if milestone:
        ref = (f" (milestone #{milestone['number']} of {milestone['repo']}"
               f"{', ' + milestone['url'] if milestone.get('url') else ''}: its {len(milestone['issues'])} open "
               'issues, one unit each)')
    lines = [f'# {title}', '',
             f"Goal: {idea.rstrip('.!')}{ref}. Done means every unit below is ticked with the commit that did it, and "
             'Verify-all passes on the last commit.', '']
    if issue and issue.get('body', '').strip():
        lines += ['The issue, as written:', '', _quote(issue['body']), '']
    if milestone and milestone.get('description', '').strip():
        lines += ['The milestone, as written:', '', _quote(milestone['description']), '']
    lines += [f'Verify-all: `{verify}` (exit 0, and no test count lower than before)', '',
              '## HARD RULES',
              f"- Work only in {repo_name}" + (f' on branch `{branch}`' if branch else '') +
              '. Commit once per unit: `feat: U<n> <summary>`. Never push.',
              '- Do ONE unit per cycle, then append a block to the PROGRESS file (format at the end).',
              '- Tick a unit only with its commit: `- [x] U<n> Title. done: <sha>`, after its `verify:` passes.',
              '- When a unit needs an owner decision, do not guess: write `BLOCKED(owner): <question> — since '
              '<date>` under it, add `**Ask:**` to the progress block, and move to another ready unit.',
              '- If a unit turns out bigger than one cycle, split it here (U2a, U2b…) and do the first part.', '',
              '## Units', '']
    tasks = issue_tasks(issue.get('body')) if issue else []
    if milestone:
        mu = milestone_units(milestone)
        for i, (t, after) in enumerate(mu, 1):
            lines += _unit(i, t, verify, after=after)
        n = len(mu) + 1
        lines += _unit(n, 'Final check: Verify-all passes, the diff is reviewed, the milestone can be closed.',
                       verify, after=range(1, n))
    elif tasks:
        for i, t in enumerate(tasks, 1):
            lines += _unit(i, t.rstrip('.') + '.', verify, after=[i - 1] if i > 1 else ())
        n = len(tasks) + 1
        lines += _unit(n, 'Final check: Verify-all passes, the diff is reviewed, the issue can be closed.', verify,
                       after=range(1, n))
    else:
        lines += _unit(1, f'Pin it down: a failing test that shows what "{title}" means.', verify,
                       ac='the new test fails for the right reason before any implementation')
        lines += _unit(2, 'Implement it until the new test passes.', verify, after=[1])
        lines += _unit(3, 'Edge cases and error handling, each with a test.', verify, after=[2], par=True)
        lines += _unit(4, 'Docs: README / usage / changelog for the change.', verify, after=[2], par=True)
        lines += _unit(5, 'Final check: Verify-all passes and the whole diff is self-reviewed.', verify,
                       after=[3, 4])
    lines += ['', '<!-- PROGRESS block format (append to the progress file, newest last):', '',
              '### <YYYY-MM-DD HH:MM> cycle N — U<n>', 'Result: <what was done>',
              'Evidence: <test output line + sha>', 'Learned: <surprises, gotchas for the next cycle>',
              '**Ask:** <owner question, only when there is one>', '**Next:** U<m> — <one line>', '-->', '']
    return '\n'.join(lines)


# ------------------------------------------------------------------ validation
def validate(text):
    """Errors that make `text` unusable as a goal file ([] = fine). The contract nightlane relies on: units with
    ids, unique ids, `after:` ids that exist, no dependency cycle, and a `verify:` line on every open unit."""
    g = goalfile.parse_goal_text(text or '')
    units = g['units']
    if not units:
        return ['no units: a unit is a checkbox line like `- [ ] U1 Title`']
    errs = []
    noid = [u['title'][:50] for u in units if not u['id']]
    if noid:
        errs.append(f'{len(noid)} unit(s) without an id (`U<n>`), e.g. {noid[0]!r}')
    seen, dup = set(), set()
    for u in units:
        if u['id'] in seen:
            dup.add(u['id'])
        seen.add(u['id'])
    if dup - {None}:
        errs.append('duplicate ids: ' + ', '.join(sorted(dup - {None})))
    for u in units:
        for d in u['after']:
            if d not in seen:
                errs.append(f"{u['id']} is after:{d}, which does not exist")
    by = {u['id']: u for u in units if u['id']}

    def cyc(uid, path):
        if uid in path:
            return path[path.index(uid):] + [uid]
        for d in by.get(uid, {}).get('after', []):
            c = cyc(d, path + [uid])
            if c:
                return c
        return None

    for uid in by:
        c = cyc(uid, [])
        if c:
            errs.append('dependency cycle: ' + ' → '.join(c))
            break
    missing = [u['id'] or u['title'][:30] for u in units if not u['done'] and not u['verify']]
    if missing:
        errs.append('no `verify:` line on ' + ', '.join(missing))
    return errs


# ------------------------------------------------------------------ the agent
AGENT_RULES = ('You are writing a goal file for nightlane, a tool that runs a coding agent unattended one unit per '
               'cycle and only counts a unit as done when git proves it. Do not edit any file and do not run '
               'commands that change anything; only answer. Reply with the complete goal file in Markdown and '
               'nothing else.')


def agent_prompt(idea, skeleton, issue=None):
    parts = [f'Write the goal file for this task: {idea}']
    if issue and issue.get('body'):
        parts.append('The issue it comes from:\n' + _quote(issue['body'], 4000))
    parts.append(
        'Read the repository first so the units, file names and the verify commands are real. Keep the exact shape '
        'of the skeleton below: the `Goal:` and `Verify-all:` lines, the HARD RULES, and under `## Units` one '
        'checkbox line per unit that starts with an id (`- [ ] U1 …`), `after:U<n>,…` for its dependencies, `[P]` '
        'when it can run in parallel, and an indented `- verify: `<shell command>`` line on EVERY unit (a real '
        'command that exits 0 only when the unit is done). Each unit is one commit-sized step; 3 to 12 units. '
        'Keep the PROGRESS block format comment at the end.\n\nSkeleton:\n\n' + skeleton)
    return '\n\n'.join(parts)


def extract_markdown(text):
    """The goal file inside an agent's answer: a fenced ```markdown block if there is one, else the text from the
    first `# ` heading."""
    text = text or ''
    box = re.compile(r'^\s*[-*]\s*\[[ xX]\]', re.M)
    m = next((f for f in re.finditer(r'```(?:markdown|md)?[ \t]*\n(.*?)\n```', text, re.S) if box.search(f.group(1))),
             None)
    if m is None:
        m = re.search(r'```(?:markdown|md)[ \t]*\n(.*)', text, re.S)  # an unclosed fence
    if m:
        return m.group(1).strip() + '\n'
    h = re.search(r'^# ', text, re.M)
    return (text[h.start():] if h else text).strip() + '\n'


def ask_agent(name, idea, skeleton, repo, issue=None, agent_cmd=None, model=None, timeout=TIMEOUT):
    """→ (goal text | None, error | None). Runs the agent once, read-only, through its headless adapter."""
    from nightlane import agents
    try:
        ad = agents.get(name)
    except ValueError as e:
        return None, str(e)
    st = {'agent': name, 'agent_cmd': agent_cmd, 'model': model, 'permission_mode': 'plan'}
    argv = ad.argv(st, agent_prompt(idea, skeleton, issue), AGENT_RULES)
    env = dict(os.environ, NIGHTLANE_PLAN='1')
    for k in ('NIGHTLANE_LANE', 'CMUX_SURFACE_ID', 'TMUX_PANE', 'HERDR_PANE_ID'):
        env.pop(k, None)  # planning is not a lane cycle; the lane hooks must stay out of it
    try:
        p = subprocess.run(argv, cwd=repo, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           timeout=timeout)
    except FileNotFoundError:
        return None, f'{argv[0]!r} not found; install the {name} CLI or pass --agent-cmd'
    except subprocess.TimeoutExpired:
        return None, f'the agent took longer than {timeout} s'
    except OSError as e:
        return None, f'the agent did not start: {e}'
    res = ad.parse(p.stdout, p.stderr or '')
    if not isinstance(res, dict):
        return None, f'no usable output from {name} (exit {p.returncode}): {(p.stderr or p.stdout).strip()[:300]}'
    if res.get('is_error'):
        return None, f"{name} reported an error: {str(res.get('result') or '')[:300]}"
    return extract_markdown(str(res.get('result') or '')), None


# ------------------------------------------------------------------ cli
def cli(argv, out=None):
    out = out or sys.stdout
    p = argparse.ArgumentParser(prog='nightlane plan', description=(
        'Write a goal file (units with ids, after: deps and verify: lines) from a one-line idea or a GitHub issue. '
        'Deterministic by default; --agent asks a coding agent to fill it in and validates its answer.'))
    p.add_argument('idea', nargs='?', help='what you want done, in one line')
    p.add_argument('--from-issue', metavar='FILE|N|URL',
                   help='an issue: a local file (text or `gh issue view --json` output), or a number/URL read with gh')
    p.add_argument('--from-milestone', metavar='N|TITLE',
                   help='a GitHub milestone (number or title): one unit per open issue, read with gh')
    p.add_argument('--repo', default='.', help='the repository the goal is for (default: .); OWNER/NAME when it is '
                                              'not a local directory means --gh-repo')
    p.add_argument('--gh-repo', metavar='OWNER/NAME',
                   help='the GitHub repo of --from-milestone (default: the one gh sees for --repo)')
    p.add_argument('--out', help='goal file path (default: <repo>/.claude/plans/active/NIGHTLANE-<slug>.md)')
    p.add_argument('--name', help='the <slug> in the default path (default: from the idea)')
    p.add_argument('--verify', help='the test command for Verify-all and each unit (default: guessed from the repo)')
    p.add_argument('--agent', choices=('claude', 'codex', 'gemini'),
                   help='ask this agent (headless, read-only) to fill the plan in; its answer must validate')
    p.add_argument('--agent-cmd', help='the agent command (default: the CLI on PATH)')
    p.add_argument('--model', help='model for --agent')
    p.add_argument('--timeout', type=int, default=TIMEOUT, help=f'seconds for --agent (default {TIMEOUT})')
    p.add_argument('--stdout', action='store_true', help='print the goal file, write nothing')
    p.add_argument('--force', action='store_true', help='overwrite an existing goal file')
    a = p.parse_args(argv)
    if not a.idea and not a.from_issue and not a.from_milestone:
        p.print_usage(sys.stderr)
        print('nightlane plan: give an idea ("…"), --from-issue or --from-milestone', file=sys.stderr)
        return 2
    if a.from_issue and a.from_milestone:
        print('nightlane plan: --from-issue and --from-milestone are one or the other', file=sys.stderr)
        return 2
    gh_repo = a.gh_repo
    if not os.path.isdir(a.repo) and GH_REPO_RE.fullmatch(a.repo) and not gh_repo:
        gh_repo, a.repo = a.repo, '.'  # `--repo OWNER/NAME`: the GitHub repo; the goal goes in the current dir
    if a.name and not re.fullmatch(r'[\w.-]+', a.name):
        print(f'--name wants letters, digits, - _ . (got {a.name!r})', file=sys.stderr)
        return 2
    repo = os.path.abspath(a.repo)
    if not os.path.isdir(repo):
        print(f'no such directory: {repo}', file=sys.stderr)
        return 2
    issue = None
    if a.from_issue:
        try:
            issue = read_issue(a.from_issue)
        except ValueError as e:
            print(f'nightlane plan: {e}', file=sys.stderr)
            return 2
    milestone = None
    if a.from_milestone:
        try:
            milestone = read_milestone(a.from_milestone, gh_repo, cwd=repo)
        except ValueError as e:
            print(f'nightlane plan: {e}', file=sys.stderr)
            return 2
    idea = ' '.join((a.idea or (issue or {}).get('title') or (milestone or {}).get('title') or '').split())
    verify = a.verify or guess_verify(repo)
    text = render(idea, verify, branch=git_branch(repo), repo_name=f'`{os.path.basename(repo)}`', issue=issue,
                  milestone=milestone)
    source = 'template'
    if a.agent:
        got, err = ask_agent(a.agent, idea, text, repo, issue, a.agent_cmd, a.model, a.timeout)
        if err:
            print(f'nightlane plan: {err}; nothing written (run without --agent for the template)', file=sys.stderr)
            return 1
        errs = validate(got)
        if errs:
            print(f'nightlane plan: the {a.agent} plan is not a usable goal file; nothing written:', file=sys.stderr)
            for e in errs:
                print(f'  - {e}', file=sys.stderr)
            return 1
        text, source = got, a.agent
    errs = validate(text)
    if errs and milestone and source == 'template':  # "depends on" lines can loop; the issues need fixing
        print('nightlane plan: the milestone\'s issues do not make a usable goal file; nothing written:',
              file=sys.stderr)
        for e in errs:
            print(f'  - {e}', file=sys.stderr)
        return 1
    if errs:  # the template itself must always pass; this guards render() against regressions
        print('nightlane plan: internal error, the template does not validate: ' + '; '.join(errs), file=sys.stderr)
        return 1
    if a.stdout:
        out.write(text)
        return 0
    if a.out:
        goal = os.path.abspath(a.out)
    else:
        from nightlane import config
        name = a.name or (f"issue-{issue['number']}" if issue and issue.get('number') else
                          f"milestone-{milestone['number']}" if milestone else slug(idea))
        goal_dir = os.path.expanduser(config.get('NIGHTLANE_GOAL_DIR', '.claude/plans/active'))
        goal = os.path.join(repo, goal_dir, f'NIGHTLANE-{name}.md')
    if os.path.exists(goal) and not a.force:
        print(f'{goal} exists; pass --force to overwrite it or --out for another path', file=sys.stderr)
        return 1
    progress = (goal[:-3] if goal.endswith('.md') else goal) + '-PROGRESS.md'
    os.makedirs(os.path.dirname(goal), exist_ok=True)
    with open(goal, 'w', encoding='utf-8') as f:
        f.write(text)
    wrote_progress = not os.path.exists(progress)
    if wrote_progress:
        with open(progress, 'w', encoding='utf-8') as f:
            f.write(f'# Nightlane progress — {os.path.basename(goal)}\n\n')
    g = goalfile.parse_goal_text(text)
    rel = os.path.relpath(goal)
    out.write(f'+ {rel} ({g["total"]} units, {source}; ready now: {", ".join(g["ready"]) or "none"})\n')
    out.write(f'+ {os.path.relpath(progress)}\n' if wrote_progress else f'= {os.path.relpath(progress)} exists, kept\n')
    if verify == UNKNOWN_VERIFY and not a.agent:
        out.write('! no test command found in the repo: set Verify-all and the verify: lines (or pass --verify)\n')
    q = shlex.quote(rel)
    out.write(f'\nnext:\n  1. read {rel} and edit the units: they are the contract the agent works to\n'
              f'  2. commit it, so verify can date every tick: git add {q} && git commit -m "goal: {os.path.splitext(os.path.basename(goal))[0]}"\n'
              f'  3. nightlane run {q} --for 8h --permission-mode acceptEdits\n'
              f'  4. in the morning: nightlane verify {q}\n')
    return 0
