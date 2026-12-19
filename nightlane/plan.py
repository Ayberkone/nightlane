"""`nightlane plan`: turn a one-line idea or a GitHub issue into a goal file with ids, deps and verify lines.

Writing the goal file is a newcomer's hardest step, so this writes a working one:

    nightlane plan "add a --json flag to the export command"
    nightlane plan --from-issue 42            # or an issue URL (needs `gh`), or a file: .md/.txt or gh's JSON
    nightlane plan --from-milestone 3         # or its title; one unit per open issue (needs `gh`)
    nightlane plan "…" --agent codex          # ask this headless agent to fill it in, then validate the result
    nightlane plan "…" --template             # the offline template, even when claude is logged in

- When claude is installed and logged in (preflight's login check), it writes the plan, the same
  way the one-command start does (`oneshot.agent_plan`); when it can't, the template is used and the reason is said.
  `--template` (or NIGHTLANE_PLAN_AGENT=off) always writes the template, which says so on the first line it prints.
- The template is **deterministic**: no API call, same input → same file. An issue's own task list
  (`- [ ] …`) becomes the units; otherwise the idea is split into its steps (`;`, `then`, `, <verb> …`, a numbered
  list), one unit each (code + the test that pins it, so every verify: can pass) plus docs and a final check. A step
  is `after:` the ones before it only when the idea orders it ("then", "after that", "once …", a numbered list);
  other steps get `[P]` and can run in parallel. Docs and the final check come after all steps. A one-step idea
  gets build → edge cases ∥ docs → final check; a one-step bug fix (fix/bug/failing/crash…) gets reproduce (an
  expected-failure test) → fix → final check. Every unit gets an id, `after:` deps and a `verify:` line with the
  repo's test command (guessed from pyproject/package.json/Cargo.toml/go.mod/Makefile).
- `--agent claude|codex|gemini` runs that agent once through its headless adapter (the same argv the runner uses)
  with the template as the shape to follow. Its answer is accepted only when `validate()` passes: units with ids,
  unique ids, known `after:` ids, no dependency cycle, a `verify:` on every open unit. Otherwise nothing is written.
- It writes the goal file and an empty PROGRESS file next to it and never overwrites either without `--force`.

Python 3 stdlib only.
"""
import argparse, json, os, re, shlex, shutil, subprocess, sys

from nightlane import decide, goalfile

UNKNOWN_VERIFY = "echo 'set your test command in the goal file' && exit 1"
TIMEOUT = 600


# ------------------------------------------------------------------ repo facts
NPM_PLACEHOLDER = 'no test specified'  # `npm init` writes a test script that only fails
PYTEST_RE = re.compile(r'(?<![\w-])pytest(?![\w-])')


def guess_verify(repo):
    """The repo's test command, best guess. Unknown → a command that fails until the owner sets one."""
    def has(*p):
        return os.path.exists(os.path.join(repo, *p))

    def read(*p):
        return goalfile.read_text(os.path.join(repo, *p)) or ''

    if has('package.json'):
        try:
            test = (json.loads(read('package.json')).get('scripts') or {}).get('test')
        except (ValueError, AttributeError):
            test = None
        if test and NPM_PLACEHOLDER not in str(test):
            return 'pnpm test' if has('pnpm-lock.yaml') else 'yarn test' if has('yarn.lock') else 'npm test'
    if has('Cargo.toml'):
        return 'cargo test'
    if has('go.mod'):
        return 'go test ./...'
    try:
        reqs = [f for f in os.listdir(repo) if f.startswith('requirements') and f.endswith('.txt')]
    except OSError:
        reqs = []
    pyfiles = ('pyproject.toml', 'setup.py', 'setup.cfg', 'tox.ini', 'Pipfile', *reqs)
    if any(has(f) for f in pyfiles) or has('tests'):
        if (has('pytest.ini') or has('conftest.py') or has('tests', 'conftest.py')
                or any(PYTEST_RE.search(read(f)) for f in pyfiles)):
            return 'python3 -m pytest'
        if has('tests'):
            return 'python3 -m unittest discover -s tests'
    if re.search(r'^test\s*:', read('Makefile'), re.M):
        return 'make test'
    if any(has(f) for f in pyfiles):
        return 'python3 -m unittest'
    return UNKNOWN_VERIFY



# ------------------------------------------------------------------ The repo's own check, its tests
DOC_FILES = ('CLAUDE.md', 'AGENTS.md', 'CONTRIBUTING.md', os.path.join('.github', 'CONTRIBUTING.md'),
             os.path.join('docs', 'CONTRIBUTING.md'))
CI_JOB_RE = re.compile(r"\bCI(?:'s)?\s+job\b|\b(?:only|runs?)\s+(?:in|on)\s+CI\b|\bleave\b[^.\n]*?\bto\s+(?:the\s+)?CI\b"
                       r"|\bCI\s+runs\s+(?:it|the\s+full)", re.I)
DEFAULT_RE = re.compile(r'\bthe\s+default\b|\bdefault\s+check\b|\bbefore\s+(?:every|each)\s+(?:commit|push)\b'
                        r'|\bafter\s+every\s+change\b|\brun\s+this\s+locally\b', re.I)
CHECK_CMD_RE = re.compile(r'^(?:npm|pnpm|yarn|npx|make|just|tox|nox|python3?|pytest|cargo|go|bundle|rake|\./)\S*\s.*?'
                          r'(?:test|check|verify|spec)', re.I)
QUICK_SCRIPTS = ('test:changed', 'test:quick', 'test:fast', 'test:local')
SKIP_DIRS = frozenset('.git node_modules .venv venv vendor dist build coverage .tox target __pycache__'.split())
TEST_FILE_RE = re.compile(r'(?:^|/)(?:__tests__|tests?|spec)/|\.(?:test|spec)\.[cm]?[jt]sx?$|(?:^|/)test_[^/]*\.py$'
                          r'|_test\.(?:py|go)$|_spec\.rb$')


def _code_lines(text):
    """The lines inside the ``` blocks of a Markdown text."""
    out, inside = [], False
    for ln in text.splitlines():
        if ln.strip().startswith('```'):
            inside = not inside
        elif inside:
            out.append(ln.strip())
    return out


def _pm(repo):
    return ('pnpm' if os.path.exists(os.path.join(repo, 'pnpm-lock.yaml'))
            else 'yarn' if os.path.exists(os.path.join(repo, 'yarn.lock')) else 'npm')


def documented_check(repo):
    """The check the repo's docs ask for after a change, when they also say the full suite is CI's job (CLAUDE.md /
    AGENTS.md / CONTRIBUTING.md). → {'cmd', 'why', 'full': [the commands the docs leave to CI]} or None."""
    default = ci = None
    full = []
    for name in DOC_FILES:
        text = goalfile.read_text(os.path.join(repo, name)) or ''
        if not text:
            continue
        for ln in _code_lines(text):
            cmd, _, note = ln.partition(' #')
            cmd, note = cmd.strip(), note.strip()
            if not note or not CHECK_CMD_RE.match(cmd + ' '):
                continue
            if CI_JOB_RE.search(note):
                full.append(cmd)
                ci = ci or name
            elif DEFAULT_RE.search(note) and not default:
                default = (cmd, f'{name}: `{cmd}` # {note}'[:160])
        for ln in text.splitlines():  # prose: "`npm test` is CI's job"
            if CI_JOB_RE.search(ln):
                ci = ci or name
                full += [c for c in re.findall(r'`([^`\n]+)`', ln) if CHECK_CMD_RE.match(c + ' ')]
    if not ci:
        return None
    if default:
        return {'cmd': default[0], 'why': default[1], 'full': full}
    try:
        scripts = json.loads(goalfile.read_text(os.path.join(repo, 'package.json')) or '{}').get('scripts') or {}
    except (ValueError, AttributeError):
        scripts = {}
    for s in QUICK_SCRIPTS:
        if s in scripts:
            return {'cmd': f'{_pm(repo)} run {s}', 'why': f'package.json script `{s}` ({ci}: the full suite is CI\'s '
                    'job)', 'full': full}
    if re.search(r'^check\s*:', goalfile.read_text(os.path.join(repo, 'Makefile')) or '', re.M):
        return {'cmd': 'make check', 'why': f'Makefile `check` ({ci}: the full suite is CI\'s job)', 'full': full}
    return None


def repo_verify(repo):
    """Verify-all for a new plan: the check the repo documents, else the guessed test command."""
    doc = documented_check(repo)
    return doc['cmd'] if doc else guess_verify(repo)


def is_test_file(path):
    return bool(TEST_FILE_RE.search(path.replace(os.sep, '/')))


def _repo_files(repo, limit=20000):
    try:
        p = subprocess.run(['git', 'ls-files'], cwd=repo, capture_output=True, text=True, timeout=30)
        if p.returncode == 0 and p.stdout.strip():
            return p.stdout.splitlines()[:limit]
    except (OSError, subprocess.TimeoutExpired):
        pass
    out = []
    for d, dirs, files in os.walk(repo):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
        out += [os.path.relpath(os.path.join(d, f), repo).replace(os.sep, '/') for f in files]
        if len(out) >= limit:
            break
    return out


def _test_home(path):
    """Where a test file lives: `tests/unit/`, `tests/`, or `__tests__/` (folders next to the code)."""
    parts = path.split('/')
    if '__tests__' in parts:
        return '__tests__/ next to the code'
    for i, p in enumerate(parts[:-1]):
        if p in ('tests', 'test', 'spec'):
            sub = parts[i + 1] if i + 2 < len(parts) else None
            return '/'.join(parts[:i + 1] + ([sub] if sub else [])) + '/'
    return 'next to the code (' + re.sub(r'^.*?((?:\.test|\.spec|_test|_spec)\.\w+|test_\*\.py)$', r'\1',
                                         re.sub(r'test_[^/]*\.py$', 'test_*.py', parts[-1])) + ')'


def test_homes(repo, top=3):
    """[(where, how many test files)] most first: where the repo's tests are, so new ones go there too."""
    counts = {}
    for f in _repo_files(repo):
        if is_test_file(f) and re.search(r'\.(?:[cm]?[jt]sx?|py|go|rb)$', f) and not f.split('/')[0] in SKIP_DIRS:
            if f.endswith('.py') and not re.search(r'(?:^|/)test_[^/]*\.py$|_test\.py$', f):
                continue  # conftest.py, helpers
            if re.search(r'\.[cm]?[jt]sx?$', f) and not re.search(r'\.(?:test|spec)\.[cm]?[jt]sx?$', f):
                continue  # fixtures, helpers
            h = _test_home(f)
            counts[h] = counts.get(h, 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:top]


def main_test_homes(repo):
    """The test folders that hold a real share of the tests (at least a quarter of the biggest one's count)."""
    homes = test_homes(repo, top=5)
    return [(h, n) for h, n in homes if n * 4 >= homes[0][1]][:3] if homes else []


def repo_rules(repo):
    """The planning prompt's lines about this repo: its documented check and where its tests live."""
    out = []
    doc = documented_check(repo)
    if doc:
        out.append(f'- Verify-all is `{doc["cmd"]}`, the check this repo documents ({doc["why"]}); do not use the full '
                   'suite' + (f' (`{"`, `".join(dict.fromkeys(doc["full"]))}`)' if doc['full'] else '') +
                   ', the docs leave it to CI; a unit\'s verify runs only its own test file')
    homes = main_test_homes(repo)
    if homes:
        where = ', '.join(f'{h} ({n} files)' for h, n in homes)
        out.append(f'- new tests go where this repo keeps its tests: {where}; put a new test file in the first of '
                   'these that fits, named like the files already there')
    return out


# An idea of several steps becomes one unit per step
VERBS = frozenset('add fix remove delete drop rename update change document write support show print make let allow '
                  'handle refactor move replace test cover create implement build use keep log expose report '
                  'validate check wire deprecate extract improve port migrate emit return accept read store save '
                  'load send cache limit retry parse sort filter list display speed clean bump upgrade split merge '
                  'translate warn hide enable disable configure set run publish ship'.split())
# A one-step idea that is a bug fix gets reproduce → fix → review instead of edge cases + docs
BUG_RE = re.compile(r'\b(fix(?:es|ed|ing)?|bugs?|buggy|fail(?:s|ed|ing|ure)?|broken|breaks?|crash\w*|regression|wrong)\b', re.I)
DOCS_RE = re.compile(r'\b(docs?|document\w*|readme|changelog|usage)\b', re.I)
MAX_STEPS = 8


ORDER_SEP_RE = re.compile(r'then|after\s+that|,\s*(?=once\b)', re.I)
ORDER_WORD_RE = re.compile(r'(?:then|after\s+that|next|finally)\b[\s,]*', re.I)
HARD_RE = re.compile(r'(\s*;\s*|\s*,?\s*\b(?i:(?:and\s+)?(?:then|after\s+that))\b[\s,]*'
                     r'|\s*,\s*(?=(?i:once)\b)|(?<=[.!?])\s+(?=[A-Z]))')
NUMBERED_RE = re.compile(r'(?:^|\s)\d+[.)]\s+')


def split_steps(idea):
    """The idea's steps, in order, as (step, ordered): `ordered` is True when the idea says the step comes after the
    ones before it ("then", "after that", "once …", or a numbered list). Hard breaks: `;`, `then`, `after that`,
    `, once`, a new sentence. Soft breaks (`,` / `and`) only where the next words start with an action verb and both
    sides have two words or more, so "search and replace" or "a key and a value" stay one step; they never order.
    At most MAX_STEPS (the rest joins the last)."""
    text = ' '.join((idea or '').split()).rstrip('.!')
    marks = NUMBERED_RE.findall(text)
    if len(marks) >= 2 and re.match(r'1[.)]\s', text):
        items = [i.strip().rstrip('.!?; ') for i in NUMBERED_RE.split(text) if i.strip()]
        steps = [(item, n > 0) for n, item in enumerate(items) if item]
    else:
        parts = HARD_RE.split(text)
        steps = []
        for k in range(0, len(parts), 2):
            piece = parts[k].rstrip('.!? ')
            if not piece.strip():
                continue
            ordered = k > 0 and bool(ORDER_SEP_RE.search(parts[k - 1]))
            m = ORDER_WORD_RE.match(piece)
            if m and len(piece[m.end():].split()) >= 2:
                piece, ordered = piece[m.end():], True
            once = re.match(r'once\b[^,]*,\s*', piece, re.I)
            if once and piece[once.end():].strip():
                piece, ordered = piece[once.end():], True
            elif re.match(r'once\b', piece, re.I):
                ordered = True
            bits = re.split(r'(,\s*(?:and\s+)?|\s+and\s+)', piece)
            cur, first = bits[0], True
            for sep, bit in zip(bits[1::2], bits[2::2]):
                words = bit.split()
                if words and words[0].lower() in VERBS and len(words) >= 2 and len(cur.split()) >= 2:
                    steps.append((cur, ordered and first))
                    cur, first = bit, False
                else:
                    cur += sep + bit
            if cur.strip():
                steps.append((cur.strip(), ordered and first))
        if steps:
            steps[0] = (steps[0][0], False)
    if len(steps) > MAX_STEPS:
        steps = steps[:MAX_STEPS - 1] + [('; '.join(s for s, _ in steps[MAX_STEPS - 1:]), steps[MAX_STEPS - 1][1])]
    return steps or [(text, False)]


def split_idea(idea):
    """The idea's steps, in order (see split_steps)."""
    return [s for s, _ in split_steps(idea)]


def step_groups(steps):
    """[(step, after, parallel)] for split_steps output: an ordered step starts a new group and comes after every
    step of the group before it; steps in a group of two or more may run in parallel."""
    groups = []
    for n, (step, ordered) in enumerate(steps, 1):
        if ordered or not groups:
            groups.append([])
        groups[-1].append((n, step))
    out = []
    for g, group in enumerate(groups):
        after = [n for n, _ in groups[g - 1]] if g else []
        out += [(step, after, len(group) > 1) for _, step in group]
    return out


def _cap(s):
    return s[:1].upper() + s[1:]


def git_branch(repo):
    try:
        out = subprocess.run(['git', '-C', repo, 'symbolic-ref', '--short', '-q', 'HEAD'], capture_output=True,
                             text=True, timeout=10)
        b = out.stdout.strip()
        return b if out.returncode == 0 and b and b != 'HEAD' else None
    except (OSError, subprocess.SubprocessError):
        return None


# Words that carry no meaning in a file name ("Add a CLI that greets the user" -> cli-greets-user)
STOP = frozenset('a an the and or but of to for in on at by with from into onto as is are be that this these those '
                 'it its so then than via make add create build implement write new please let lets we our my i '
                 'can should will would must additional'.split())
# Issue-title filler in front of the subject ("Proposal for …", "Suggestion: …", "Feature request: …")
LEAD_FILLER = re.compile(r'^\W*(?:(?:proposal|suggestion|feature\s+request|request|idea|rfc|enhancement)\b\W*'
                         r'(?:(?:for|to|of|about)\b\W*)?)+', re.I)


def slug(text, words=5, limit=40):
    """A short file-name slug: lower-case ASCII words, stop-words dropped, at most `words` words and `limit` chars,
    cut at a word boundary (never mid-word). Leading issue filler ("Proposal for", "Suggestion:") goes too.
    Falls back to the plain words when every word is a stop-word."""
    ws = [w for w in re.split(r'[^a-z0-9]+', text.lower()) if w]
    ws = [w for w in re.split(r'[^a-z0-9]+', LEAD_FILLER.sub('', text).lower()) if w not in STOP and w] or ws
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


TASK_RE = re.compile(r'^\s*([-*]|\d+[.)])\s*\[([ xX])\]\s+(.+?)\s*$')


def issue_tasks(body):
    """The issue's open task-list items (ticked ones are already done)."""
    return [t for t, _ in issue_steps(body)]


def issue_steps(body):
    """The open task-list items as (task, ordered), like split_steps: an item comes after the ones before it
    when it says so ("then …", "after that …", "once …, …"; the order words are dropped) or the list is numbered
    (`1. [ ] …`). The rest can run in parallel."""
    out = []
    for m in map(TASK_RE.match, (body or '').splitlines()):
        if not m or m.group(2) != ' ':
            continue
        task, ordered = m.group(3), m.group(1)[0].isdigit()
        w = ORDER_WORD_RE.match(task)
        if w and len(task[w.end():].split()) >= 2:
            task, ordered = _cap(task[w.end():]), True
        once = re.match(r'once\b[^,]*,\s*', task, re.I)
        if once and task[once.end():].strip():
            task, ordered = _cap(task[once.end():]), True
        elif re.match(r'once\b', task, re.I):
            ordered = True
        out.append((task, ordered))
    if out:
        out[0] = (out[0][0], False)
    return out


# ------------------------------------------------------------------ milestones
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
    title, ac = goalfile.quote_done(title), ac and goalfile.quote_done(ac)  # an issue's `done: <sha>` is no tick
    line = f"- [ ] U{n}{' [P]' if par else ''} {title}"
    if after:
        line += ' after:' + ','.join(f'U{a}' for a in after)
    out = [line, f'  - verify: `{verify}`']
    if ac:
        out.append(f'  - AC: {ac}')
    return out


# An agent that waits on a deploy/CI inside a cycle never ends its reply, so the Stop hook never
# fires and the lane sits for hours (1 Dec: 2 h+ of `Waiting for background work`). The same words go in core.RULES,
# the goal templates and render's HARD RULES (tests/test_long_turn_no_deploy_wait.py keeps them in step).
OUTSIDE_WAIT = ('Never wait on a deploy, CI run or other slow outside job inside a cycle (no polling loop, no `sleep`, '
                'no background wait): write `pending: <what> <id>` in the progress file, end the cycle with '
                '`NIGHTLANE: CONTINUE`, and check it ONCE next cycle.')


# A `U1 Regression tests (fail today)` unit fails by design at its own commit; the tick checks accept that
# (rules._fail_today_verify) and make the tests pass by the last tick (rules.check_fail_today). One line in render's
# HARD RULES and the goal templates (tests/test_fail_today_tick.py TheRuleIsWritten keeps them in step).
FAIL_TODAY = ('A unit titled `(fail today)` (its regression tests) is ticked with its own commit while its tests fail '
              'there (failing, not unable to run); they must pass once the fix is ticked.')


# A goal is for one lane by default. The rules that only matter when several lanes of one repo run
# at once (other lanes' progress files and the handoff file, the manager, `nightlane-test-` tab names) live in an
# opt-in block: render(multi=True), and in the goal template between the LANES_START/LANES_END comment lines, which
# `for_lanes` keeps or drops (tests/test_goal_template_solo.py keeps the template block and LANES_RULES in step).
LANES_HEAD = '### Several lanes at once'
LANES_RULES = (
    decide.ALREADY_DONE_LANES,
    "Questions about files you may not touch, or another lane's work, are for the manager: write "
    "`**Ask(manager):** <question>` instead of `**Ask:**`.",
    'Live checks: a throwaway terminal tab or workspace you open for a check gets a `nightlane-test-` name, sends no '
    'desktop notifications, and you close it right after the check.')
LANES_PROGRESS = "**Ask(manager):** <question about another lane's files or work, only when there is one>"
LANES_START, LANES_END = '<!-- several lanes: start', '<!-- several lanes: end -->'


def for_lanes(text, multi):
    """The goal template `text` with its "Several lanes at once" block kept (multi) or dropped (solo, with the
    `**Ask(manager):**` line of the PROGRESS format); the block's comment lines go either way."""
    out, inside = [], None
    for line in text.splitlines(keepends=True):
        if inside is None and line.startswith(LANES_START):
            inside = 'comment'
        if inside == 'comment':
            if line.rstrip().endswith('-->'):
                inside = 'block'
            continue
        if inside == 'block' and line.startswith(LANES_END):
            inside = None
            continue
        if not multi and (inside == 'block' or line.startswith('**Ask(manager):**')):
            continue
        out.append(line)
    return re.sub(r'\n{3,}', '\n\n', ''.join(out))


def render(idea, verify, branch=None, repo_name='this repo', issue=None, milestone=None, multi=False):
    """The deterministic goal file for `idea` (and `issue` or `milestone`, if given); `multi` adds the "Several
    lanes at once" rules."""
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
              '<!-- Base: main   (optional: the branch this work lands on. Each cycle is told when it gets new '
              'commits touching files this lane changed. Remove the comment marks to use it.) -->', '',
              '## HARD RULES',
              f"- Work only in {repo_name}" + (f' on branch `{branch}`' if branch else '') +
              '. Commit once per unit: `feat: U<n> <summary>`. Never push.',
              '- Do ONE unit per cycle, then append a block to the PROGRESS file (format at the end).',
              '- Tick a unit only with its commit: `- [x] U<n> Title. done: <sha>`, after its `verify:` passes.',
              '- ' + FAIL_TODAY,
              '- ' + decide.RULE,
              '- ' + decide.ALREADY_DONE_SOLO,
              '- ' + OUTSIDE_WAIT,
              '- If a unit turns out bigger than one cycle, split it here (U2a, U2b…) and do the first part.', '']
    if multi:
        lines += [LANES_HEAD] + ['- ' + r for r in LANES_RULES] + ['']
    lines += ['## Units', '']
    tasks = issue_steps(issue.get('body')) if issue else []
    if milestone:
        mu = milestone_units(milestone)
        for i, (t, after) in enumerate(mu, 1):
            lines += _unit(i, t, verify, after=after)
        n = len(mu) + 1
        lines += _unit(n, 'Final check: Verify-all passes, the diff is reviewed, the milestone can be closed.',
                       verify, after=range(1, n))
    elif tasks:
        for i, (t, after, par) in enumerate(step_groups(tasks), 1):  # see issue_steps
            lines += _unit(i, t.rstrip('.') + '.', verify, after=after, par=par)
        n = len(tasks) + 1
        lines += _unit(n, 'Final check: Verify-all passes, the diff is reviewed, the issue can be closed.', verify,
                       after=range(1, n))
    else:
        pins = 'a new test fails without this change and passes with it'
        steps = split_steps(idea)
        if len(steps) == 1 and BUG_RE.search(idea):
            # A one-line bug fix is reproduce → fix → review; no docs or edge-cases unit
            lines += _unit(1, f'Reproduce: a test that shows the bug ({idea.rstrip(".!")}), marked as an expected '
                              'failure (unittest.expectedFailure / pytest.mark.xfail / test.failing) so the suite '
                              'stays green.', verify,
                           ac='the new test fails on the current code for the reason the bug describes')
            lines += _unit(2, 'Fix it: the smallest change that makes the reproducing test pass; drop its '
                              'expected-failure mark.', verify, after=[1],
                           ac='the test from U1 passes without the mark, and no other test breaks')
            lines += _unit(3, 'Final check: Verify-all passes and the whole diff is self-reviewed.', verify,
                           after=[2])
        elif len(steps) == 1:
            steps = [steps[0][0]]
            lines += _unit(1, f'{_cap(steps[0])}: the smallest working version, with a test that pins it.', verify,
                           ac=pins)
            lines += _unit(2, 'Edge cases and error handling, each with a test.', verify, after=[1], par=True)
            lines += _unit(3, 'Docs: README / usage / changelog for the change.', verify, after=[1], par=True)
            lines += _unit(4, 'Final check: Verify-all passes and the whole diff is self-reviewed.', verify,
                           after=[2, 3])
        else:
            for i, (step, after, par) in enumerate(step_groups(steps), 1):
                docs = bool(DOCS_RE.search(step))
                lines += _unit(i, _cap(step) + ('.' if docs else ', with a test that pins it.'), verify,
                               after=after, par=par, ac=None if docs else pins)
            n = len(steps) + 1
            if not any(DOCS_RE.search(s) for s, _ in steps):
                lines += _unit(n, 'Docs: README / usage / changelog for the change.', verify, after=range(1, n))
                n += 1
            lines += _unit(n, 'Final check: Verify-all passes and the whole diff is self-reviewed.', verify,
                           after=range(1, n))
    lines += ['', '<!-- PROGRESS block format (append to the progress file, newest last):', '',
              '### <YYYY-MM-DD HH:MM> cycle N — U<n>', 'Result: <what was done>',
              'Evidence: <test output line + sha>', decide.PROGRESS_LINE,
              'Learned: <surprises, gotchas for the next cycle>',
              '**Ask:** <owner question, only when there is one>'] + ([LANES_PROGRESS] if multi else []) + [
              '**Next:** U<m> — <one line>', '-->', '']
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


def default_agent(env=None, which=None):
    """The agent `plan` uses when none is named — claude when it is installed and logged in (the
    one-command start's own check), else None (the template). NIGHTLANE_PLAN_AGENT=off always means the template."""
    from nightlane import config, preflight
    if str(config.get('NIGHTLANE_PLAN_AGENT', 'auto')).lower() in ('off', 'template', '0', 'no', 'false'):
        return None
    if not (which or shutil.which)('claude'):
        return None
    return 'claude' if preflight.logged_in(env) else None


TEMPLATE_NOTE = 'template plan (no agent), next: edit its units before you run it, then commit it (steps below)'


# ------------------------------------------------------------------ cli
def cli(argv, out=None):
    out = out or sys.stdout
    from nightlane import core
    p = core.Parser(prog='nightlane plan', description=(
        'Write a goal file (units with ids, after: deps and verify: lines) from a one-line idea or a GitHub issue. '
        'When claude is installed and logged in, it writes the plan (read-only) and its answer is validated; '
        'otherwise, or with --template, an offline template splits the idea into units.'))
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
    p.add_argument('--template', action='store_true',
                   help='write the offline template plan (no agent), even when claude is logged in')
    p.add_argument('--agent-cmd', help='the agent command (default: the CLI on PATH)')
    p.add_argument('--model', help='model for --agent')
    p.add_argument('--timeout', type=int, default=TIMEOUT, help=f'seconds for --agent (default {TIMEOUT})')
    p.add_argument('--stdout', action='store_true', help='print the goal file, write nothing')
    p.add_argument('--force', action='store_true', help='overwrite an existing goal file')
    p.add_argument('--multi', action='store_true',
                   help='add the "Several lanes at once" rules (added by itself when another lane of the repo is '
                        'running)')
    a = p.parse_args(argv)
    if not a.idea and not a.from_issue and not a.from_milestone:
        p.print_usage(sys.stderr)
        print('nightlane plan: give an idea ("…"), --from-issue or --from-milestone', file=sys.stderr)
        return 2
    if a.template and a.agent:
        print('nightlane plan: --template and --agent are one or the other', file=sys.stderr)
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
    verify = a.verify or repo_verify(repo)
    if a.out:
        goal = os.path.abspath(a.out)
    else:
        from nightlane import config
        name = a.name or (f"issue-{issue['number']}" if issue and issue.get('number') else
                          f"milestone-{milestone['number']}" if milestone else slug(idea))
        goal_dir = os.path.expanduser(config.get('NIGHTLANE_GOAL_DIR', '.claude/plans/active'))
        goal = os.path.join(repo, goal_dir, f'NIGHTLANE-{name}.md')
    from nightlane import run, worktree
    # On a protected branch `run` needs --worktree, and the lane works on nightlane/<goal>
    branch = worktree.branch_for(goal) if run.on_protected(repo) else git_branch(repo)
    multi = a.multi or run.project_lane_live(repo)  # solo by default
    text = render(idea, verify, branch=branch, repo_name=f'`{os.path.basename(repo)}`', issue=issue,
                  milestone=milestone, multi=multi)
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
    elif not a.template and not milestone and default_agent():
        # The same agent planning as the one-command start; the template is the named fallback
        from nightlane import oneshot
        task = oneshot.Task('text', idea) if not issue else oneshot.Task('issue', a.from_issue)

        def asker(name, prompt, skeleton, root, iss):
            return ask_agent(name, prompt, skeleton, root, iss, a.agent_cmd, a.model, a.timeout)
        text, source = oneshot.agent_plan(task, text, repo, None, asker)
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
    if os.path.exists(goal) and not a.force:
        print(f'{goal} exists; pass --force to overwrite it or --out for another path', file=sys.stderr)
        return 1
    progress = (goal[:-3] if goal.endswith('.md') else goal) + '-PROGRESS.md'
    wrote_progress = not os.path.exists(progress)
    try:  # an --out folder that cannot be made is one line, not a traceback
        os.makedirs(os.path.dirname(goal), exist_ok=True)
        with open(goal, 'w', encoding='utf-8') as f:
            f.write(text)
        if wrote_progress:
            with open(progress, 'w', encoding='utf-8') as f:
                f.write(f'# Nightlane progress — {os.path.basename(goal)}\n\n')
    except OSError as e:
        print(f'nightlane plan: cannot write {goal}: {e.strerror or e}', file=sys.stderr)
        return 2
    g = goalfile.parse_goal_text(text)
    rel = os.path.relpath(goal)
    note = TEMPLATE_NOTE if source == 'template' else 'next: edit its units, then commit it (steps below)'
    out.write(f'goal file written: {rel} — {note}\n')  # a template plan says so on the first line
    out.write(f'+ {rel} ({g["total"]} units, {source}; ready now: {", ".join(g["ready"]) or "none"})\n')
    out.write(f'+ {os.path.relpath(progress)}\n' if wrote_progress else f'= {os.path.relpath(progress)} exists, kept\n')
    if multi:
        out.write(f'+ "Several lanes at once" rules ({"--multi" if a.multi else "another lane of this repo is running"})\n')
    if verify == UNKNOWN_VERIFY and source == 'template':
        out.write('! no test command found in the repo: set Verify-all and the verify: lines (or pass --verify)\n')
    q = shlex.quote(rel)
    start = run.start_command(rel, repo)
    out.write(f'\nnext:\n  1. read {rel} and edit the units: they are the contract the agent works to\n'
              f'  2. commit it, so verify can date every tick: git add {q} && git commit -m "goal: {os.path.splitext(os.path.basename(goal))[0]}"\n'
              f'  3. {start}\n'
              f'  4. in the morning: nightlane verify {q}\n')
    return 0
