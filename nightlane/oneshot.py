"""`nightlane "<task>"`: one command that plans the task and runs it.

The forms, all meaning "plan this and run it":

    nightlane "add a greet function"      # a quoted task (one argument with a space in it)
    nightlane do fix the login bug        # `do` + the words (also a single word: `nightlane do refactor`)
    nightlane '#42'                       # a GitHub issue by number, or its URL
    nightlane -f task.md                  # the task written in a file

A single unknown word is never a task (it is far more often a typo of a command): `cli.main` answers it with
`unknown command`, the closest command and the `nightlane do <word>` line.
"""
import argparse
import os
import re
import shlex
import shutil
import sys
import time

ISSUE_NUM_RE = re.compile(r'#\d+')
ISSUE_URL_RE = re.compile(r'https?://[^/\s]+/[^/\s]+/[^/\s]+/issues/\d+/?')
# flags that may come first (`nightlane --yes "task"`); after the task any flag of the parser is fine
LEADING_FLAGS = ('-f', '--file', '-y', '--yes', '--dry-run', '--for', '--until', '--pr', '--max-cost', '--max-tokens',
                 '--model', '--backend')
PASSED = ('max_cost', 'max_tokens', 'model', 'backend')  # handed to `nightlane run` as they are


class Task:
    def __init__(self, kind, source, yes=False, dry_run=False, for_=None, until=None, pr=False, max_cost=None,
                 max_tokens=None, model=None, backend=None):
        self.kind, self.source = kind, source  # kind: text | issue | file
        self.max_cost, self.max_tokens, self.model, self.backend = max_cost, max_tokens, model, backend
        self.yes, self.dry_run, self.for_, self.until = yes, dry_run, for_, until
        self.pr = pr  # nightlane opens a draft PR at the end
        self.number = self.title = None  # an issue task's number and title, once agent_plan has read it

    def plan_argv(self):
        """The `nightlane plan` arguments for this task (an issue file and a task file both go via --from-issue,
        which reads a local file as the issue's text)."""
        return [self.source] if self.kind == 'text' else ['--from-issue', self.source]

    def __repr__(self):
        return f'Task({self.kind!r}, {self.source!r})'


def _is_issue(word):
    return bool(ISSUE_NUM_RE.fullmatch(word) or ISSUE_URL_RE.fullmatch(word))


def is_task(argv):
    """Does `nightlane <argv>` mean "plan this and run it"? Only when it says so: `do`, -f, an issue, a flag of the
    task form first, or a first argument with a space in it (a quoted task). Never a bare single word."""
    if not argv:
        return False
    first = argv[0]
    if first == 'do' or first in LEADING_FLAGS or _is_issue(first):
        return True
    return not first.startswith('-') and len(first.split()) > 1


class _Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kw):
        kw['allow_abbrev'] = False  # `--dry` is not `--dry-run`
        super().__init__(*args, **kw)

    def error(self, message):  # one line from cli(), not argparse's usage block + exit
        raise ValueError(f'{message} (nightlane do --help)')


def parser(prog='nightlane do'):
    p = _Parser(prog=prog, description=(
        'Plan a task and run it unattended: nightlane "<task>" | nightlane do <task> | nightlane \'#42\' | '
        'nightlane <issue URL> | nightlane -f task.md'))
    p.add_argument('words', nargs='*', help='the task, in plain words (or #N / an issue URL)')
    p.add_argument('-f', '--file', metavar='TASK.md', help='read the task from this file')
    p.add_argument('-y', '--yes', action='store_true', help='start without asking (needed when there is no terminal)')
    p.add_argument('--dry-run', action='store_true', help='show the plan and the exact run, start nothing')
    p.add_argument('--for', dest='for_', metavar='DURATION', help='how long it may run (e.g. 6h; default: until done, '
                                                                   'at most 10h)')
    p.add_argument('--until', metavar='HH:MM', help='stop at this time instead')
    p.add_argument('--pr', action='store_true',
                   help='when the lane ends ready to merge or partial, nightlane pushes its branch and opens a draft '
                        'PR (gh pr create --draft); the agent itself still never pushes. Needs gh, logged in')
    from nightlane import core, run
    core.add_budget_args(p)
    p.add_argument('--model', default=None, help='passed to the agent as --model')
    p.add_argument('--backend', choices=run.CHOICES, default=None,
                   help='where the lane runs (default: NIGHTLANE_BACKEND, else the terminal you are in, else headless)')
    return p


def parse(argv):
    """argv (with or without the leading `do`) → Task. Raises ValueError with a one-line reason."""
    argv = list(argv)
    if argv[:1] == ['do']:
        argv = argv[1:]
    p = parser()
    a, extra = p.parse_known_args(argv)
    if extra:
        from nightlane import core
        raise ValueError(f'unknown option {extra[0]!r}{core.option_hint(p, extra[0])} (nightlane do --help)')
    if a.for_ and a.until:
        raise ValueError('--for and --until are one or the other')
    words = ' '.join(' '.join(a.words).split())
    if a.file and words:
        raise ValueError('give the task in words or with -f FILE, not both')
    if a.file:
        kind, source = 'file', a.file
    elif not words:
        raise ValueError('no task given: nightlane "<what you want done>"')
    elif len(a.words) == 1 and _is_issue(a.words[0]):
        kind, source = 'issue', a.words[0]
    else:
        kind, source = 'text', words
    return Task(kind, source, yes=a.yes, dry_run=a.dry_run, for_=a.for_, until=a.until, pr=a.pr,
                **{k: getattr(a, k) for k in PASSED})


CAP = '10h'  # "until done", but never longer than a night
NAME_TRIES = 50


def _lane_branches(root):
    """The local branches under nightlane/ (full names, e.g. 'nightlane/add-x'), read with one git call: a check
    per candidate name was 50 `git rev-parse` processes for every `nightlane "<task>"`."""
    from nightlane import worktree
    ok, out = worktree._git(root, 'for-each-ref', '--format=%(refname)', 'refs/heads/' + worktree.PREFIX)
    return {r[len('refs/heads/'):] for r in out.splitlines() if r.startswith('refs/heads/')} if ok else set()


def _out(buf_fn, *args):
    """Run `fn(args, out=buf)` and return (rc, what it wrote)."""
    import io
    buf = io.StringIO()
    rc = buf_fn(*args, out=buf)
    return rc, buf.getvalue()


def issue_number(task):
    """An issue task's number (from the issue read, else from `#524` / the issue URL); None for other tasks."""
    if task.kind != 'issue':
        return None
    if task.number:
        return int(task.number)
    m = re.search(r'(\d+)/?$', task.source.strip())
    return int(m.group(1)) if m else None


def base_name(text, number=None):
    """The lane name the plan's title gives (before any -2, -3 …); an issue lane's starts with its number."""
    from nightlane import plan
    m = re.search(r'^#\s+(.+)$', text, re.M)
    name = plan.slug(m.group(1) if m else 'task')
    return f'{number}-{name}' if number else name


def lane_name(text, root, goal_dir, which_exists=None, free=(), number=None):
    """A slug from the plan's title that no lane branch, worktree or goal file uses yet: add-x, add-x-2, …
    Names in `free` (earlier lanes of this task that never started, removed before the start:) count as free."""
    from nightlane import worktree
    base = base_name(text, number)
    branches = _lane_branches(root)
    for n in range(1, NAME_TRIES + 1):
        name = base if n == 1 else f'{base}-{n}'
        goal = os.path.join(root, goal_dir, f'NIGHTLANE-{name}.md')
        branch = worktree.PREFIX + name
        taken = name not in free and (
            branch in branches or os.path.exists(goal) or os.path.exists(worktree.default_path(root, goal)))
        if not taken:
            return name, goal, branch
    raise ValueError(f'no free lane name for {base!r}; remove old nightlane/{base}* branches')


LAUNCH_FRESH = 120  # s: a tab launched this recently may still be starting (its lane file comes within a minute)


def _plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def earlier_lanes(root, goal_dir, base, now=None):
    """The lanes an earlier `nightlane "<task>"` made for this task (branch nightlane/<base>[-N] whose own commits
    include its `goal: <name>` start commit, or on another repo that has its refs/nightlane/start/ ref). [{name, branch, path, goal, started, why}]; `why` says what shows it
    started: commits after the plan, a lane file, uncommitted changes, a tab launched a moment ago. A branch without
    that start commit is someone else's and is not listed (it is only 'taken')."""
    from nightlane import run, worktree
    now = now or time.time()
    wts = worktree.worktrees(root)
    tabs = _queue_tabs()
    found = []
    branches = _lane_branches(root)
    for n in range(1, NAME_TRIES + 1):
        name = base if n == 1 else f'{base}-{n}'
        branch = worktree.PREFIX + name
        if branch not in branches:
            continue
        ok, log = worktree._git(root, 'log', '--format=%s', f'HEAD..{branch}')
        subjects = log.splitlines() if ok and log else []
        if f'goal: {name}' not in subjects and not worktree.lane_start(root, branch):  # or its start ref
            continue
        goal = os.path.join(root, goal_dir, f'NIGHTLANE-{name}.md')
        i, wt = next(((i, w) for i, w in enumerate(wts) if w.get('branch') == branch), (None, None))
        wt_goal = worktree.map_goal(goal, root, wt['path']) if wt else None
        why = []
        extra = [s for s in subjects if not s.startswith('goal: ')]
        if extra:
            why.append(_plural(len(extra), 'commit'))
        if wt_goal and run.lane_started(wt_goal, 0):
            why.append('it has a lane file')
        if wt and i == 0:
            why.append('it is checked out in your checkout')
        elif wt and os.path.isdir(wt['path']):
            ok, st = worktree._git(wt['path'], 'status', '--porcelain')
            if not ok or st.strip():
                why.append('uncommitted changes')
        if wt_goal and any(os.path.realpath(str(e.get('goal') or '')) == os.path.realpath(wt_goal)
                           and not e.get('failed') and now - (e.get('ts') or 0) < LAUNCH_FRESH for e in tabs):
            why.append(f'its tab was launched under {LAUNCH_FRESH // 60} minutes ago')
        found.append({'name': name, 'branch': branch, 'path': wt['path'] if wt else None, 'goal': wt_goal,
                      'started': bool(why), 'why': why})
    return found


def _queue_tabs():
    import json
    from nightlane import supervisor
    try:
        with open(supervisor.QUEUE) as f:
            tabs = (json.load(f) or {}).get('tabs') or {}
    except (OSError, ValueError, AttributeError):
        return []
    return [e for e in tabs.values() if isinstance(e, dict)]


def earlier_lines(lanes, dry_run=False):
    """The plan's `earlier:` lines (one per earlier lane of the task)."""
    out = []
    for e in lanes:
        if e['started']:
            out.append(f"{'earlier:':<12}{e['branch']} already ran on this task ({', '.join(e['why'])}); it is kept "
                       f"and this starts a new lane beside it")
        else:
            out.append(f"{'earlier:':<12}{e['branch']} never started (only its plan commit); "
                       + ('it would be removed' if dry_run else 'starting removes it')
                       + ' and this lane takes its place')
    return out


def remove_lane(root, lane):
    """Remove a never-started earlier lane: its worktree (clean but for git-ignored deps) and its branch."""
    from nightlane import worktree
    if lane.get('path'):
        if os.path.isdir(lane['path']):
            ok, err = worktree._git(root, 'worktree', 'remove', '--force', lane['path'])
            if not ok:
                return err.splitlines()[-1] if err else 'git worktree remove failed'
        worktree._git(root, 'worktree', 'prune')
    ok, err = worktree._git(root, 'branch', '-D', lane['branch'])
    if ok and worktree.lane_start(root, lane['branch']):
        worktree._git(root, 'update-ref', '-d', worktree.START_REF + lane['branch'])
    return None if ok else (err.splitlines()[-1] if err else 'git branch -D failed')


INTERNAL = ('--deps-said', '--worktree-new')  # flags only the one-command start passes to `nightlane run`


def run_argv(task, goal, branch, root, backend, new=False):
    """The `nightlane run` arguments of the one-command start: safe defaults, the user's --for / --until.
    `new`: the start made the worktree a moment ago (run says "created", not "reusing"). `--backend` only when the
    user typed one: run picks the same one itself, and reads a `--backend headless` it is given as typed (a lane
    headless only because the tab backend did not answer), which a config pick is not."""
    argv = [goal, '--worktree', '--branch', branch]
    argv += ['--until', task.until] if task.until else ['--for', task.for_ or CAP]
    typed = ['--backend', backend] if getattr(task, 'backend', None) else []
    argv += ['--permission-mode', 'auto', *typed, '--cwd', root, '--deps-said']
    for flag, v in (('--model', getattr(task, 'model', None)), ('--max-tokens', getattr(task, 'max_tokens', None)),
                    ('--max-cost', getattr(task, 'max_cost', None))):
        argv += [flag, f'{v:g}' if isinstance(v, float) else str(v)] if v else []
    return argv + (['--worktree-new'] if new else []) + (['--pr'] if getattr(task, 'pr', False) else [])


def task_line(task, width=None):
    """`task:       #524 <issue title>` for an issue that was read (cut to the line width with …), else the
    task as given."""
    title = getattr(task, 'title', None)
    if task.kind != 'issue' or not title:
        return f'task:       {task.source}'
    number = getattr(task, 'number', None)
    line = f"task:       {f'#{number}' if number else task.source} {title}"
    width = width or shutil.get_terminal_size((100, 24)).columns
    return line if len(line) <= width else line[:max(width - 1, 0)].rstrip() + '…'


def summary(task, g, verify_all, branch, backend, cap, deps=None, width=None):
    """The ~10 lines shown before Enter."""
    lines = [task_line(task, width)]
    units = g['units']
    for i, u in enumerate(units[:6]):
        from nightlane import plancheck
        t = f"{u['id']} {plancheck.title(u)}" if u['id'] else u['title']
        title = t if len(t) <= 60 else t[:57] + '...'
        lines.append(f"{'units:' if i == 0 else '':<12}{title}  — verify: {u['verify'] or 'none'}")
    if len(units) > 6:
        lines.append(f"{'':<12}… and {len(units) - 6} more (nightlane --dry-run shows them all)")
    lines += [f'Verify-all: {verify_all or "none"}',
              f'where:      branch {branch} in its own worktree (your checkout is not touched); '
              + ('at the end nightlane pushes it and opens a draft PR (ready or partial); the agent never pushes'
                 if getattr(task, 'pr', False) else 'never pushes'),
              f'how:        {backend}, permission mode auto'
              + (f', model {task.model}' if getattr(task, 'model', None) else '') + f'; {cap}',
              *([f'deps:       {deps}'] if deps else []),
              'result:     nightlane report   (now: nightlane status --all)']
    return lines


AGENT = 'claude'  # the agent the lane runs with (run's default)


def _answer(ask, question, default):
    """One question with a default Enter accepts; no `ask` (--yes, --dry-run) = the default, said aloud."""
    if ask is None:
        print(f'question: {question} → {default} (the default)', file=sys.stderr)
        return default
    try:
        got = ask(f'{question} [Enter: {default}] ')
    except (KeyboardInterrupt, EOFError):
        got = None
    if got is None:
        raise KeyboardInterrupt
    return got.strip() or default


def agent_plan(task, template, root, ask=None, ask_agent=None):
    """→ (plan text, source). The agent writes the plan from the template; when it can't, the template is used and
    the reason said in one line. A vague task: the agent's questions (at most 3) are asked once, then it plans."""
    from nightlane import plan, plancheck
    ask_agent = ask_agent or plan.ask_agent
    issue = None
    if task.kind != 'text':
        try:
            issue = plan.read_issue(task.source)
        except ValueError:
            issue = None
    if issue and task.kind == 'issue':  # the start's task line shows the title, without reading it again
        task.number, task.title = issue.get('number'), (issue.get('title') or '').strip() or None
    idea = task.source if task.kind == 'text' else (issue or {}).get('title') or task.source
    ask_more = plancheck.agent_ask(root)  # + this repo's documented check and test folders
    print(f'planning with {AGENT} (about a minute) …', file=sys.stderr, flush=True)  # not a silent minute
    got, err = ask_agent(AGENT, idea + ask_more, template, root, issue)
    if not err:
        qs = plancheck.questions(got)
        if qs:
            answers = [(q, _answer(ask, q, d)) for q, d in qs]
            more = '\n\nThe answers to your questions (plan now, no more questions):\n' + '\n'.join(
                f'- {q} {a}' for q, a in answers)
            got, err = ask_agent(AGENT, idea + ask_more + more, template, root, issue)
            if not err and plancheck.questions(got):
                err = 'it still had questions'
    if not err and not plan.validate(got):
        got = replan_verifies(got, ask_agent, idea + ask_more, template, root, issue)
    if not err:
        errs = plan.validate(got)
        if not errs:
            print(f'planned by {AGENT} (read-only)', file=sys.stderr)
            return got, AGENT
        err = f'its plan is not usable ({errs[0]})'
    print(f'planned without the agent: {err}; using the template', file=sys.stderr)
    return template, 'template'


def replan_verifies(got, ask_agent, prompt, template, root, issue):
    """A plan whose verify lines are not one test from the suite is asked for once more, saying why. The new
    plan is used when it is usable; otherwise the first one stays (the plan check then fixes its verify lines)."""
    from nightlane import plan, plancheck
    bad = plancheck.bad_verifies(got)
    if not bad:
        return got
    print(f"asking {AGENT} again: {', '.join(u for u, _, _ in bad)} verify "
          f"{'line is' if len(bad) == 1 else 'lines are'} not a test from the suite …", file=sys.stderr)
    more = ('\n\nYour plan had verify lines that are not tests. A verify line is one test command from the '
            "repo's suite (e.g. `pytest tests/test_x.py -k name`) that runs the test the unit writes, never a "
            '`python -c` program or a grep on source files. Write the whole plan again with these fixed '
            '(no questions):\n' + '\n'.join(f'- {u}: `{c}` {why}' for u, c, why in bad))
    again, err = ask_agent(AGENT, prompt + more, template, root, issue)
    if err or plancheck.questions(again) or plan.validate(again):
        return got
    return again


def check_in_checkout(text, task, source, cwd=None):
    """Check the plan's verify commands where the lane will run them: a fresh checkout of HEAD with your
    git-ignored dependency dirs cloned in (as the lane's worktree gets them), not your working tree.
    → (plancheck result, bring_deps result)"""
    from nightlane import plancheck, worktree
    cwd = cwd or os.getcwd()
    ok, root = worktree._git(cwd, 'rev-parse', '--show-toplevel')
    with worktree.Checkout(root if ok else cwd, 'HEAD', prefix='nightlane-plan-') as co:
        if co.path:
            rel = os.path.relpath(cwd, root)
            where = co.path if rel.startswith(os.pardir) else os.path.normpath(os.path.join(co.path, rel))
            print('checking the plan\'s verify commands in a fresh checkout of HEAD (as the lane will have it) …',
                  file=sys.stderr)
            deps = co.deps
        else:
            where, deps = cwd, worktree.bring_deps(cwd, cwd)
            deps['install'] = worktree.install_hint(root if ok else cwd)
            print(f'checking the plan\'s verify commands on your checkout ({co.error}) …', file=sys.stderr)
        chk = plancheck.check(text, where, hours=budget_hours(task), source=source, install=deps.get('install'))
    return chk, deps


def with_install_rule(text, cmd):
    """The goal text with the 'dependencies are not installed: run <cmd>' rule after its 'Work only in' line (or
    at the end of the first rules list)."""
    from nightlane import worktree
    rule = worktree.install_rule(cmd)
    if rule in text:
        return text
    m = re.search(r'^- Work only in .*$', text, re.M)
    if m:
        return text[:m.end()] + '\n' + rule + text[m.end():]
    m = re.search(r'^## HARD RULES[^\n]*\n', text, re.M)
    if m:
        return text[:m.end()] + rule + '\n' + text[m.end():]
    return text.rstrip('\n') + '\n\n' + rule + '\n'


def budget_hours(task, now=None):
    from nightlane import core
    if task.until:
        import datetime as dt
        now = now or dt.datetime.now()
        h, m = map(int, task.until.split(':'))
        end = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if end <= now:
            end += dt.timedelta(days=1)
        return (end - now).total_seconds() / 3600
    return core.duration_secs(task.for_ or CAP) / 3600


def cli(argv, ask=input, tty=None):
    if any(x in ('-h', '--help') for x in argv):
        parser().print_help()
        return 0
    try:
        task = parse(argv)
    except ValueError as e:
        print(f'nightlane: {e}', file=sys.stderr)
        return 2
    if task.kind == 'file' and not os.path.isfile(task.source):  # before the agent/login checks
        print(f'nightlane: cannot read the task file: {task.source}', file=sys.stderr)
        return 2
    from nightlane import config, core, goalfile, plan, preflight, run, worktree
    if task.for_ and not core.duration_secs(task.for_):
        print(f'nightlane: --for wants a duration like 6h, 90m or 1h30m (got {task.for_!r})', file=sys.stderr)
        return 2
    if task.until and not re.fullmatch(r'\d{1,2}:\d{2}', task.until):
        print(f'nightlane: --until wants a time like 07:30 (got {task.until!r})', file=sys.stderr)
        return 2
    tty = sys.stdin.isatty() if tty is None else tty
    if not (task.yes or task.dry_run or tty):  # nobody to press Enter: say so before anything is planned
        line = ' '.join(['nightlane', *(shlex.quote(a) for a in argv), '--yes'])
        print(f'nightlane: not started: no terminal to confirm the plan in — to start without asking: {line}',
              file=sys.stderr)
        return 2
    backend = run.pick_backend(task.backend)
    # What can be caught now stops here, with one fix line; what can be fixed is fixed (one line each)
    pre = preflight.check(os.getcwd(), dry_run=task.dry_run, backend=backend, pr=task.pr)
    for line in pre.lines:
        print(line, file=sys.stderr)
    if not pre.ok:
        print(f'nightlane: not started: {pre.stop}', file=sys.stderr)
        return 1
    rc, text = _out(plan.cli, task.plan_argv() + ['--stdout', '--template'])  # agent_plan asks the agent
    if rc != 0:
        return rc
    interactive = tty and not task.yes and not task.dry_run
    # The agent plans (the template is the named fallback), then the plan is checked on the base
    try:
        text, source = agent_plan(task, text, os.getcwd(), ask if interactive else None)
    except KeyboardInterrupt:
        print('\nnightlane: not started (nothing written)', file=sys.stderr)
        return 1
    from nightlane import plancheck
    chk, deps = check_in_checkout(text, task, source)
    for line in chk.lines:
        print(line, file=sys.stderr)
    if chk.stop:
        print(f'nightlane: not started: {chk.stop}', file=sys.stderr)
        return 1
    text = chk.text
    if chk.cut:
        question, cut_text = chk.cut
        try:
            take = _answer(ask if interactive else None, question, 'yes')
        except KeyboardInterrupt:
            print('\nnightlane: not started (nothing written)', file=sys.stderr)
            return 1
        if take.lower() in ('y', 'yes'):
            text = cut_text
    root = worktree._git(os.getcwd(), 'rev-parse', '--show-toplevel')[1]
    goal_dir = os.path.expanduser(config.get('NIGHTLANE_GOAL_DIR', '.claude/plans/active'))
    # The same task run before. A lane that never started goes (after Enter) and this one takes its name;
    # one that did start is kept and named in the plan
    number = issue_number(task)
    earlier = earlier_lanes(root, goal_dir, base_name(text, number))
    unstarted = [e for e in earlier if not e['started']]
    try:
        name, goal, branch = lane_name(text, root, goal_dir, free={e['name'] for e in unstarted}, number=number)
    except ValueError as e:
        print(f'nightlane: not started: {e}', file=sys.stderr)
        return 1
    # the plan was written for the branch you are on; the lane works on its own
    text = re.sub(r'^(- Work only in .*?) on branch `[^`]+`', lambda m: f'{m.group(1)} on branch `{branch}`', text,
                  count=1, flags=re.M)
    if f'on branch `{branch}`' not in text:
        text = re.sub(r'^(- Work only in `[^`]+`)', lambda m: f'{m.group(1)} on branch `{branch}`', text, count=1,
                      flags=re.M)
    if deps.get('install'):
        text = with_install_rule(text, deps['install'])
    g = goalfile.parse_goal_text(text)
    va = goalfile.VERIFY_ALL_RE.search(text)
    cap = f'stops at {task.until}' if task.until else f'until done, at most {task.for_ or CAP}' + (
        '' if task.for_ else ' (--for / --until to change)')
    cap += (f', at most {task.max_tokens:,} tokens' if task.max_tokens else '') + (
        f', at most ${task.max_cost:g}' if task.max_cost else '')
    lines = summary(task, g, va.group(1).strip() if va else None, branch, backend, cap,
                    worktree.describe_deps(deps))
    lines += earlier_lines(earlier, dry_run=task.dry_run)
    wt_plan = worktree.plan(goal, root, branch)
    if 'error' in wt_plan:
        print(f"nightlane: not started: {wt_plan['error']}", file=sys.stderr)
        return 1
    wt_goal = wt_plan['goal']
    if task.dry_run:
        sys.stdout.write(text if text.endswith('\n') else text + '\n')
        print('\n' + '\n'.join(lines))
        args = [x for x in run_argv(task, wt_goal, branch, root, backend) if x not in INTERNAL]  # internal
        print('would run: nightlane run ' + ' '.join(shlex.quote(a) for a in args))
        print('dry run: nothing written, nothing started')
        return 0
    print('\n'.join(lines))
    if not task.yes:
        try:
            beside = any(e['started'] for e in earlier)
            answer = ask(f"Press Enter to start{' a new lane beside it' if beside else ''} (Ctrl-C to cancel): ")
        except (KeyboardInterrupt, EOFError):
            answer = None
        if answer is None or answer.strip().lower() not in ('', 'y', 'yes'):
            print('\nnightlane: not started (nothing written)', file=sys.stderr)
            return 1
    for e in unstarted:
        err = remove_lane(root, e)
        if err:
            print(f"nightlane: not started: could not remove the earlier lane {e['branch']} that never started: "
                  f"{err}", file=sys.stderr)
            return 1
        print(f"removed: the earlier lane {e['branch']} for this task never started (only its plan commit); its "
              f"worktree and branch are gone", file=sys.stderr)
    return start_lane(task, name, text, goal, root, branch, backend)


def start_lane(task, name, text, goal, root, branch, backend):
    """Make (or reuse) the lane's worktree, write and commit its goal + progress files, start `nightlane run`."""
    from nightlane import run, worktree
    wt = worktree.ensure(goal, root, branch)
    if 'error' in wt:
        print(f"nightlane: not started: {wt['error']}", file=sys.stderr)
        return 1
    wt_goal = wt['goal']
    os.makedirs(os.path.dirname(wt_goal), exist_ok=True)
    with open(wt_goal, 'w', encoding='utf-8') as f:
        f.write(text)
    progress = worktree.progress_of(wt_goal)
    with open(progress, 'w', encoding='utf-8') as f:
        f.write(f'# Nightlane progress — {os.path.basename(wt_goal)}\n\n')
    if not worktree.own_repo(wt['path']):
        # Another repo's branch must not carry them (a PR from it would): git-excluded, and the lane's start
        # is a ref that `nightlane verify` dates the ticks against
        err = worktree.keep_plans_out(wt['path'], wt_goal)
        if err:
            print(f'note: could not keep the goal file out of git on {branch}: {err.splitlines()[-1]}',
                  file=sys.stderr)
    else:
        # committed on the lane branch, so `nightlane verify` can date every tick against it
        ok, err = worktree._git(wt['path'], 'add', '--', wt_goal, progress)
        if ok:
            ok, err = worktree._git(wt['path'], 'commit', '-q', '-m', f'goal: {name}', '--', wt_goal, progress)
        if not ok:
            print(f'note: could not commit the goal file on {branch}: {err.splitlines()[-1] if err else "?"}',
                  file=sys.stderr)
    # A worktree this command just made is "created", not "reusing" when `nightlane run` finds it there
    rc = run.cli(run_argv(task, wt_goal, branch, root, backend, new=wt['action'] != 'reuse'))
    if rc == 0:
        from nightlane import supervisor
        try:
            supervisor.ensure()
        except Exception as e:  # the lane runs either way; doctor reports a missing supervisor
            print(f'note: could not start the supervisor: {e}', file=sys.stderr)
    return rc
