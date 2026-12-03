"""wave6-oneshot U4 (W51): the plan of `nightlane "<task>"` is checked before anything starts.

What a lane would only find out at 3 a.m. is caught here, on the base (the user's checkout, before the worktree):

- the plan must validate (`plan.validate`: ids, deps, a `verify:` line on every open unit);
- every verify command's program exists (static: PATH, a relative path, a `cd` folder) and runs. A unit whose test
  is new may fail on the base, but for the right reason (test not found, an assertion), not a broken command
  (exit 126/127, `python -m <missing module>`, a missing npm script / make target). A broken unit verify is fixed
  (it falls back to Verify-all); a broken Verify-all stops the start;
- the last unit is "Review: …" (a self-review of the whole diff against the task; the review cycle proper is W53);
- more open units than the budget has cycles → the cut is proposed (the rest goes under `## Later`);
- an agent plan's units name the files they touch and their AC (a note when they don't).

`AGENT_ASK` is what the one-command path adds to the task when it asks the agent for the plan: those rules, and the
way back when the task is too vague (at most 3 `QUESTION: … [default: …]` lines instead of a plan).
"""
import os
import re
import shlex
import shutil
import subprocess

from nightlane import decide, goalfile, plan

VERIFY_TIMEOUT = 60      # still running after this = it runs (a full suite can take minutes)
MAX_QUESTIONS = 3
CYCLE_MINUTES = 20       # what one cycle costs, for "too big for the budget"
MAX_CYCLES = 25          # run's default --max-cycles (core.DEFAULT_MAX_CYCLES; a test keeps them equal)
REVIEW_TITLE = ('Review: self-review the whole diff against the task; fix what is missing or wrong; Verify-all '
                'passes.')
BUILTINS = frozenset('echo exit true false test [ [[ cd export set unset : printf source . eval exec command '
                     'shift read wait trap ulimit umask'.split())
WRAPPERS = frozenset('env time nice nohup timeout xargs'.split())
BROKEN_RE = re.compile(r'Missing script|No rule to make target|command not found|is not recognized as an internal',
                       re.I)
QUESTION_RE = re.compile(r'^\s*(?:[-*]\s*|\d+[.)]\s*)?QUESTION:\s*(.+?)\s*\[default:\s*(.*?)\]\s*$', re.M | re.I)
UNIT_LINE_RE = re.compile(r'^- \[[ xX]\] (U[\w.]+)')
# fix-long-turn U3: a unit that waits on / polls a deploy or CI run (an outside job) keeps the reply open for hours.
# "check the deploy once" is fine; "wait until the deploy is live", "poll CI", "until CI is green" are not.
OUTSIDE_JOB = r'(?:deploy\w*|re-?deploy\w*|CI|CI run|pipeline|rollout|GitHub Actions?|workflow run|checks? on the PR)'
OUTSIDE_WAIT_RE = re.compile(
    r'\b(?:wait(?:s|ing)?|poll(?:s|ing)?|watch(?:es|ing)?|keep checking|sleep(?:s|ing)?)\b[^.;\n]{0,60}?\b'
    + OUTSIDE_JOB + r'\b'
    + r'|\buntil\b[^.;\n]{0,40}?\b' + OUTSIDE_JOB + r'\b[^.;\n]{0,30}?\b(?:is|are|goes|turns|passes|finishes|'
    r'live|green|done|up)\b', re.I)
AGENT_ASK = (
    '\n\nRules for this plan (nightlane runs it overnight with nobody to ask):\n'
    '- under each unit, after its `- verify:` line, add `- files: <the files it will touch>` and `- AC: <what done '
    'means>`;\n'
    '- each unit fits one cycle of about 20 minutes (one commit); split bigger ones;\n'
    '- every verify command must run in this repo as it is now (a new test may fail until the unit is done, but the '
    'program must exist);\n'
    f'- the last unit is `{REVIEW_TITLE}` after all the others, its verify the Verify-all command;\n'
    '- no unit waits on a deploy or CI run; keep this rule in the HARD RULES word for word: '
    f'{plan.OUTSIDE_WAIT}\n'
    f'- keep this rule in the HARD RULES word for word, and plan by it (no unit that only waits on a question the '
    f'agent can answer itself): {decide.RULE}\n'
    f'- if the task is too vague to plan, reply with no plan at all, only at most {MAX_QUESTIONS} lines '
    '`QUESTION: <question> [default: <the answer you would pick>]`.')


# fix-first-run U3: a goal straight from the template ("# <Goal title>", "U1 First unit.") would run all night on
# nothing. Only the template's own slot shapes count, because real goals use `<…>` as prose variables
# ("PLAN-<wave>-lanes.md", "needs you: <question>"): a `# <…>` title, `Goal: <…>`, the HARD RULES line
# "Work only in `<repo>` on branch `<branch>`", a unit sub-bullet whose value starts with a slot (`- AC: <…>`,
# `- BLOCKED(owner): <…>`), a `<…>` unit title, and a unit titled like one of the template's examples. HTML comments
# (the PROGRESS format) are skipped.
TEMPLATE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'templates', 'goal-template.md')
SLOT = r'<[A-Za-z][^<>`\n]*>'
SLOT_LINES = (
    re.compile(r'^#\s*(' + SLOT + r')\s*$'),                          # the title
    re.compile(r'^Goal:\s*(' + SLOT + r')'),                           # the Goal: paragraph
    re.compile(r'Work only in `(<repo>)`|on branch `(<branch>)`'),     # the HARD RULES line init can't fill
    re.compile(r'^\s*- \[[ xX]\] U[\w.]+\s+(?:\[P\]\s+)?(' + SLOT + r')'),  # a unit title
    re.compile(r'^\s+- [\w() -]+:\s*(' + SLOT + r')'),                 # a unit's AC / BLOCKED / files value
)
PLACEHOLDER = ('refusing to start: the goal file still has a template placeholder, {slot!r} at {where}:{line}. '
               'Fill in the goal (title, Goal:, units), then run this again.')


def _unit_key(line):
    m = re.match(r'^\s*- \[[ xX]\] U[\w.]+\s+(.*)$', line)
    return re.sub(r'\s+', ' ', m.group(1)).strip().lower() if m else None


def _template_units():
    try:
        with open(TEMPLATE_PATH) as f:
            return {k for k in map(_unit_key, f.read().splitlines()) if k}
    except OSError:
        return set()


def placeholder(text):
    """(line number, the slot) of the first template placeholder left in a goal, or None."""
    text = re.sub(r'<!--.*?-->', lambda m: re.sub(r'[^\n]', ' ', m.group(0)), text, flags=re.S)
    examples = _template_units()
    for n, line in enumerate(text.splitlines(), 1):
        if n == 1 and SLOT_LINES[0].match(line):
            return n, line.strip()
        for rx in SLOT_LINES[1:]:
            m = rx.search(line)
            if m:
                return n, next(g for g in m.groups() if g)
        key = _unit_key(line)
        if key and key in examples:
            return n, line.strip()[len('- [ ] '):]
    return None


def placeholder_text(path, hit):
    """The one refusal line for `hit` = placeholder(...) in the goal file at `path`."""
    rel = os.path.relpath(path)
    return PLACEHOLDER.format(slot=hit[1], where=path if rel.startswith('..') else rel, line=hit[0])


def title(u):
    """A unit's title without its id, [P] and after: (goalfile keeps them in `title`)."""
    t = re.sub(r'^U[\w.]+\s+(\[P\]\s+)?', '', u['title'])
    return re.sub(r'\s+after:\S+\s*$', '', t)


class Checked:
    def __init__(self, text):
        self.text = text      # the plan, with the fixes applied
        self.lines = []       # `fixed: …` / `note: …`, in order
        self.stop = None      # why it must not start, with the fix
        self.cut = None       # (question, the plan with the cut) when it is too big for the budget


# ------------------------------------------------------------------ verify commands
def _tokens(cmd):
    lex = shlex.shlex(cmd, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    return list(lex)


def segments(cmd):
    """The simple commands of a shell line (split at ; && || | and parentheses), each a list of words."""
    try:
        toks = _tokens(cmd)
    except ValueError:
        return [cmd.split()]
    out, cur = [], []
    for t in toks:
        if t and set(t) <= set(';&|()<>'):
            if cur:
                out.append(cur)
            cur = []
        else:
            cur.append(t)
    if cur:
        out.append(cur)
    return out


def static_problem(cmd, cwd, which=shutil.which):
    """Why `cmd` cannot run here (a program not found, a `cd` folder missing), or None."""
    here = cwd
    for words in segments(cmd):
        words = [w for w in words if not re.fullmatch(r'[A-Za-z_]\w*=.*', w)]
        while words and words[0] in WRAPPERS:
            words = [w for w in words[1:] if not w.startswith('-') and not re.fullmatch(r'[A-Za-z_]\w*=.*', w)]
            if words and re.fullmatch(r'\d+[smhd]?', words[0]):  # timeout 30 cmd
                words = words[1:]
        if not words:
            continue
        prog = words[0]
        if prog == 'cd':
            if len(words) > 1 and not words[1].startswith(('$', '-', '~')):
                target = os.path.join(here, words[1])
                if not os.path.isdir(target):
                    return f'folder {words[1]!r} does not exist'
                here = target
            continue
        if prog in BUILTINS or prog.startswith('$'):
            continue
        if '/' in prog:
            path = os.path.join(here, prog)
            if not (os.path.isfile(path) and os.access(path, os.X_OK)):
                return f'{prog!r} is not an executable file'
        elif not which(prog):
            return f'program {prog!r} not found'
    return None


def _module(cmd):
    m = re.search(r'(?:^|\s)-m\s+([\w.]+)', cmd)
    return m.group(1).split('.')[0] if m else None


# W72: why a command fails on the base, in plain words. A test the unit has not written yet (pytest exit 5 / all
# deselected / file not found, unittest "Ran 0 tests" / module or test missing) is the usual case.
NO_TEST = 'no test with that name yet (the unit writes it first)'
NO_TEST_RE = re.compile(r"no tests ran|^Ran 0 tests|^=+ \d+ deselected in [\d.]+s =+$|"
                        r"file or directory not found: \S*test|No module named '(?:[\w.]*\.)?test[\w.]*'|"
                        r"Failed to import test module|has no attribute '[Tt]est\w*'|No tests found", re.I | re.M)
STEP = '+nightlane-step: '        # PS4 for a traced `&&` chain: the last traced part is the one that failed
STEP_RE = re.compile(r'^\++nightlane-step: (.*)$', re.M)


def _chain(cmd):
    try:
        return '&&' in _tokens(cmd)
    except ValueError:
        return False


def _failed_part(cmd, trace):
    """The part of `cmd` a `set -x` trace line names, as the plan wrote it (else the traced words)."""
    try:
        words = shlex.split(trace)
    except ValueError:
        return trace.strip()
    for seg in segments(cmd):
        if seg == words:
            return shlex.join(seg) if any(not re.fullmatch(r'[\w@%+=:,./-]+', w) for w in seg) else ' '.join(seg)
    return trace.strip()


def fail_reason(cmd, rc, out, trace=None):
    """The words inside `fails for now (…)`."""
    if NO_TEST_RE.search(out) or (rc == 5 and re.search(r'pytest|unittest', cmd)):
        return NO_TEST
    if trace and _chain(cmd):
        return f'`{_failed_part(cmd, trace)}` failed (exit {rc})'
    last = out.splitlines()[-1].strip()[:160] if out else ''
    return f'exit {rc}: {last}' if last else f'exit {rc}'


def run_problem(cmd, cwd, timeout=VERIFY_TIMEOUT, runner=subprocess.run):
    """Run `cmd` once on the base → (broken reason | None, how it went). Failing is fine (a new test may not exist
    yet); a command that cannot run at all is not."""
    env = dict(os.environ)
    for k in ('NIGHTLANE_LANE', 'CMUX_SURFACE_ID', 'TMUX_PANE', 'HERDR_PANE_ID'):
        env.pop(k, None)
    from nightlane import worktree
    env = worktree.dep_env(cwd, env)  # W64: the checkout's venv first, as the lane will have it
    env['PYTHONDONTWRITEBYTECODE'] = '1'  # the check must not leave __pycache__ in the user's checkout
    chain = _chain(cmd)
    run = f"PS4='{STEP}'; set -x; {cmd}" if chain else cmd  # W72: trace a chain to name the part that failed
    try:
        p = runner(run, shell=True, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                   timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, f'still running after {timeout} s (it runs)'
    except OSError as e:
        return f'did not start: {e}', 'broken'
    err = p.stderr or ''
    steps = STEP_RE.findall(err) if chain else []
    err = STEP_RE.sub('', err) if chain else err
    out = '\n'.join(ln for ln in ((p.stdout or '') + '\n' + err).splitlines() if ln.strip()).strip()
    last = out.splitlines()[-1].strip()[:160] if out else f'exit {p.returncode}'
    if p.returncode == 0:
        return None, 'passes'
    mod = _module(cmd)
    if p.returncode in (126, 127) or BROKEN_RE.search(out) or (
            mod and re.search(rf"No module named '?{re.escape(mod)}'?\s*$", out, re.M)):
        return last, 'broken'
    return None, f'fails for now ({fail_reason(cmd, p.returncode, out, steps[-1] if steps else None)})'


def check_command(cmd, cwd, which=shutil.which, runner=subprocess.run, run=True):
    """→ (broken reason | None, how it went)."""
    if cmd == plan.UNKNOWN_VERIFY:
        return None, 'no test command'
    why = static_problem(cmd, cwd, which)
    if why:
        return why, 'broken'
    return run_problem(cmd, cwd, runner=runner) if run else (None, 'not run')



# ------------------------------------------------------------------ realrepo U4 (W66): what a verify line must be
READ_ONLY = frozenset('grep egrep fgrep rg ag test [ [[ cat ls head tail wc find stat file echo printf true diff cmp '
                      'cd !'.split())


def read_only(cmd):
    """True when every command of the line only reads files (grep, test -f, cat …): that is not a test (W66c)."""
    segs = segments(cmd)
    if not segs:
        return False
    for words in segs:
        words = [w for w in words if not re.fullmatch(r'[A-Za-z_]\w*=.*', w) and w != '!']
        while words and words[0] in WRAPPERS:
            words = words[1:]
        if words and words[0] not in READ_ONLY:
            return False
    return True


PY_RE = re.compile(r'^(?:python[\d.]*|pypy[\d.]*)$')
SOURCE_TEXT_RE = re.compile(r'\binspect\.getsource|\bgetsource\(|\.py[\'"]|\.read_text\(|\bopen\(')
INLINE_MAX = 80  # a `python -c` program longer than this is not a smoke check but a test written in the plan


def bad_verify(cmd):
    """Why a verify line is not one test command from the repo's suite, or None (W66c, W71a): it only reads files
    (grep, test -f, cat …), or it is a `python -c` program that checks source text or is too long for a smoke check."""
    if read_only(cmd):
        return 'only reads files (grep, test -f, cat …); that is not a test'
    for words in segments(cmd):
        words = [w for w in words if not re.fullmatch(r'[A-Za-z_]\w*=.*', w)]
        while words and words[0] in WRAPPERS:
            words = words[1:]
        if not words or not PY_RE.match(os.path.basename(words[0])) or '-c' not in words[1:]:
            continue
        i = words.index('-c', 1)
        code = words[i + 1] if i + 1 < len(words) else ''
        if SOURCE_TEXT_RE.search(code):
            return 'is a `python -c` assert on source text, not a test in the suite'
        if len(code) > INLINE_MAX:
            return 'is an inline `python -c` program, not one test command from the suite'
    return None


def bad_verifies(text):
    """[(unit id, verify line, why)] for the plan's verify lines that are not one test from the suite (W71b)."""
    out = []
    for u in goalfile.parse_goal_text(text or '')['units']:
        why = u.get('verify') and bad_verify(u['verify'])
        if why:
            out.append((u['id'], u['verify'], why))
    return out


def test_command(files, verify_all, root):
    """The command that runs just these test files with the repo's runner, or None (W66c)."""
    tests = [f for f in files if plan.is_test_file(f)]
    if not tests or not verify_all:
        return None
    va = verify_all
    if 'pytest' in va and all(f.endswith('.py') for f in tests):
        return 'python3 -m pytest ' + ' '.join(shlex.quote(f) for f in tests)
    if 'unittest' in va and all(f.endswith('.py') for f in tests):
        return 'python3 -m unittest ' + ' '.join(re.sub(r'\.py$', '', f).replace('/', '.') for f in tests)
    if re.search(r'\.[cm]?[jt]sx?$', tests[0]):
        pkg = (goalfile.read_text(os.path.join(root, 'package.json')) or '')
        for runner in ('vitest', 'jest'):
            if re.search(rf'"{runner}"', pkg) or runner in va:
                return f'npx {runner}' + (' run ' if runner == 'vitest' else ' ') + ' '.join(
                    shlex.quote(f) for f in tests)
    return None


def unit_files(text):
    """{unit id: [the files its `- files:` line names]}."""
    lines = text.split('\n')
    out = {}
    for s, e, bid in _blocks(lines):
        got = []
        for ln in lines[s + 1:e]:
            m = re.match(r'\s+- files:\s*(.*)', ln, re.I)
            if m:
                got += [w.strip('`*,;. ') for w in re.split(r'[\s,]+', m.group(1))]
        out[bid] = [w for w in got if w and ('/' in w or '.' in w) and not w.startswith('(')]
    return out


def use_documented(cmd, doc):
    """`cmd` with each `&&` part that runs the full suite the docs leave to CI replaced by the documented check."""
    if not doc:
        return cmd
    full = {re.sub(r'\s+', ' ', c.strip()) for c in doc['full']}
    full |= {'npm test', 'npm run test', 'pnpm test', 'yarn test', 'npx jest', 'jest'} if 'npm test' in full or any(
        'jest' in c for c in full) else set()
    parts = [p.strip() for p in cmd.split('&&')]
    new = [doc['cmd'] if re.sub(r'\s+', ' ', p) in full else p for p in parts]
    out = ' && '.join(dict.fromkeys(new))
    return out if new != parts else cmd


TEST_TITLE_RE = re.compile(r'^(?:add|write|pin|cover)\b.*\btests?\b|^(?:tests?|pin)\b|\bfailing tests?\b', re.I)
NOT_CODE_RE = re.compile(r'^(?:docs?|document|readme|changelog|review|final check)\b', re.I)
IDENT_RE = re.compile(r'`([^`\s]{3,})`|\b([a-z]+[A-Z]\w*|\w+_\w+)\b')


def _stems(files):
    out = set()
    for f in files:
        b = os.path.basename(f)
        b = re.sub(r'^test_|(?:\.test|\.spec|_test|_spec)?\.\w+$', '', b)
        if len(b) >= 3 and b not in ('index', 'init', '__init__', 'utils', 'helpers'):
            out.add(b.lower())
    return out


def _idents(t):
    return {(a or b).lower().strip('()') for a, b in IDENT_RE.findall(t)}


def tests_first(text):
    """(d) A unit that only writes tests never comes after the change it pins: move it before that unit and make
    the change wait for it. → (new text, [(test id, change id)])"""
    g = goalfile.parse_goal_text(text)
    files = unit_files(text)
    units = [u for u in g['units'] if u['id'] and not u['done']]
    pos = {u['id']: i for i, u in enumerate(units)}
    moves = []
    for t in units:
        tf = files.get(t['id']) or []
        is_test = (tf and all(plan.is_test_file(f) for f in tf)) or (not tf and TEST_TITLE_RE.search(title(t)))
        if not is_test or REVIEW_TITLE in t['title']:
            continue
        for b in units:
            bf = files.get(b['id']) or []
            if b is t or NOT_CODE_RE.search(title(b)) or REVIEW_TITLE in b['title']:
                continue
            if not bf or all(plan.is_test_file(f) for f in bf) or t['id'] in b['after']:
                continue
            related = (_stems(tf) & _stems(bf)) or (_idents(title(t)) & _idents(title(b)))
            if related and (pos[b['id']] < pos[t['id']] or b['id'] in t['after']):
                moves.append((t['id'], b['id']))
                break
    done = []
    for tid, bid in moves:
        new = _reorder(text, tid, bid)
        if new and not plan.validate(new):
            text = new
            done.append((tid, bid))
    return text, done


def _set_after(line, ids):
    line = re.sub(r'\s+after:\s*\S+\s*$', '', line)
    return line + (f' after:{",".join(ids)}' if ids else '')


def _reorder(text, tid, bid):
    lines = text.split('\n')
    blocks = {b[2]: b for b in _blocks(lines)}
    g = {u['id']: u for u in goalfile.parse_goal_text(text)['units'] if u['id']}
    ts, te, _ = blocks[tid]
    bs, _be, _ = blocks[bid]
    t_after = [x for x in g[tid]['after'] if x != bid]
    t_after += [x for x in g[bid]['after'] if x not in t_after and x != tid]  # the test waits for what the change did
    b_after = [x for x in g[bid]['after'] if x != tid] + [tid]
    lines[ts] = _set_after(lines[ts], [x for x in t_after if x != tid])
    lines[bs] = _set_after(lines[bs], b_after)
    block = lines[ts:te]
    if ts > bs:
        del lines[ts:te]
        lines[bs:bs] = block
    return '\n'.join(lines)


def test_place_notes(text, root):
    """(b) A new test file outside the folders where the repo keeps its tests → a note."""
    homes = plan.main_test_homes(root)
    if not homes:
        return []
    out = []
    for uid, fs in unit_files(text).items():
        for f in fs:
            if plan.is_test_file(f) and not os.path.exists(os.path.join(root, f)):
                if plan._test_home(f) not in dict(homes) and not any(f.startswith(h) for h, _ in homes):
                    out.append(f'note: {uid} puts a new test in {f}; this repo keeps its tests in '
                               f'{homes[0][0]} ({homes[0][1]} files)')
    return out


def agent_ask(root):
    """AGENT_ASK plus what this repo documents: its check and where its tests go (W66a/b), and the tests-first and
    real-test rules (W66c/d)."""
    extra = ['- a `verify:` is one test command from the repo\'s suite (the unit\'s own test file with the repo\'s '
             'runner, e.g. `pytest tests/test_x.py -k name`), never only grep / test -f / cat on the source and never '
             'a `python -c` program (no asserts on source text): the plan check replaces those;',
             '- a unit that changes behaviour comes after (or together with) the unit that writes its test, never '
             'before it.']
    try:
        extra += plan.repo_rules(root)
    except OSError:
        pass
    return AGENT_ASK + '\n' + '\n'.join(extra)


# ------------------------------------------------------------------ the plan's text
def outside_waits(text):
    """[(unit id, the words)] of each open unit whose text says to wait for / poll a deploy or CI run inside it."""
    lines = text.split('\n')
    out = []
    for s, e, uid in _blocks(lines):
        if not lines[s].startswith('- [ ]'):
            continue
        m = OUTSIDE_WAIT_RE.search(' '.join(ln.strip() for ln in lines[s:e]))
        if m:
            out.append((uid, m.group(0)))
    return out


def _blocks(lines):
    """[(start, end, id)] of each unit: its checkbox line and the indented lines under it."""
    out = []
    for i, ln in enumerate(lines):
        m = UNIT_LINE_RE.match(ln)
        if m:
            j = i + 1
            while j < len(lines) and lines[j].startswith((' ', '\t')) and lines[j].strip():
                j += 1
            out.append((i, j, m.group(1)))
    return out


def set_verify(text, uid, cmd):
    lines = text.split('\n')
    for s, e, bid in _blocks(lines):
        if bid == uid:
            for k in range(s + 1, e):
                if re.match(r'\s+- verify:', lines[k]):
                    lines[k] = re.sub(r'- verify:.*', lambda _m: f'- verify: `{cmd}`', lines[k])
    return '\n'.join(lines)


def ensure_review(text, verify_all):
    """The last unit is the review. A template's "Final check" is reworded; anything else gets one more unit."""
    g = goalfile.parse_goal_text(text)
    units = g['units']
    if not units:
        return text, None
    last = units[-1]
    if title(last).lower().startswith('review'):
        return text, None
    lines = text.split('\n')
    blocks = _blocks(lines)
    if not blocks:
        return text, None
    s, e, lid = blocks[-1]
    if not last['done'] and title(last).lower().startswith('final check'):
        lines[s] = re.sub(r'(^- \[ \] U[\w.]+(?: \[P\])? ).*?(\s+after:\S+)?$',
                          lambda m: m.group(1) + REVIEW_TITLE + (m.group(2) or ''), lines[s])
        return '\n'.join(lines), f'{lid} is the review: "{REVIEW_TITLE}"'
    nums = [int(m.group(1)) for u in units if u['id'] for m in [re.fullmatch(r'U(\d+)\w*', u['id'])] if m]
    new = f'U{max(nums or [0]) + 1}'
    after = ','.join(u['id'] for u in units if u['id'] and not u['done'])
    unit = [f'- [ ] {new} {REVIEW_TITLE}' + (f' after:{after}' if after else ''),
            f'  - verify: `{verify_all or plan.UNKNOWN_VERIFY}`']
    lines[e:e] = unit
    return '\n'.join(lines), f'added {new}, the review: "{REVIEW_TITLE}"'


def cut_to(text, keep):
    """The plan with only the first `keep` open units (and the review) as units; the rest listed under `## Later`."""
    lines = text.split('\n')
    blocks = _blocks(lines)
    g = goalfile.parse_goal_text(text)
    done = {u['id'] for u in g['units'] if u['done']}
    open_blocks = [b for b in blocks if b[2] not in done]
    review = open_blocks[-1] if open_blocks and title(goalfile.parse_goal_text(
        lines[open_blocks[-1][0]])['units'][0]).lower().startswith('review') else None
    body = [b for b in open_blocks if b is not review]
    moved = body[keep:]
    if not moved:
        return text, []
    moved_ids = {b[2] for b in moved}
    later = ['', '## Later (cut to fit the budget; plan these in a next lane)', '']
    for s, e, _ in moved:
        later.append('- ' + re.sub(r'^- \[ \] ', '', lines[s]))
    for s, e, _ in reversed(moved):
        del lines[s:e]
    text = '\n'.join(lines)
    if review:  # the review waits for every unit that stays, not for the ones that left
        kept = ','.join(b[2] for b in body[:keep] if b[2])
        s0 = review[0] - sum(e - s for s, e, _ in moved if s < review[0])
        head = re.sub(r' after:\S+', '', lines[s0].rstrip())
        lines[s0] = head + (f' after:{kept}' if kept else '')
        text = '\n'.join(lines)
    marker = text.find('\n<!-- PROGRESS')
    at = marker if marker >= 0 else len(text.rstrip('\n'))
    text = text[:at].rstrip('\n') + '\n' + '\n'.join(later) + '\n' + text[at:]
    return text, sorted(moved_ids, key=lambda x: (len(x), x))


def budget_words(hours):
    """1 → '1h', 1.5 → '1h30m', 1/3 → '20m' (not '0.333333h')."""
    h, m = divmod(int(round(hours * 60)), 60)
    return (f'{h}h' if h else '') + (f'{m}m' if m or not h else '')


def budget_cycles(hours):
    return max(1, min(MAX_CYCLES, int(hours * 60 // CYCLE_MINUTES)))


# ------------------------------------------------------------------ the check
def check(text, root, hours=10.0, source='template', which=shutil.which, runner=subprocess.run, run=True,
          install=None):
    """The plan as it will start (fixed where it can be), the lines to show, or why it must not start.
    `install` (W64): the checkout has a lockfile but no dependencies and the lane will run this first, so a command
    that can't run yet is a note, not a stop."""
    c = Checked(text)
    hit = placeholder(text)  # fix-first-run U3: first, it is the real cause when the template was never filled in
    if hit:
        c.stop = (f'the plan still has a template placeholder, {hit[1]!r} on line {hit[0]} — fix: fill it in, '
                  'then run this again')
        return c
    errs = plan.validate(text)
    if errs:
        c.stop = 'the plan is not usable: ' + '; '.join(errs)
        return c
    va = goalfile.VERIFY_ALL_RE.search(text)
    verify_all = va.group(1).strip().strip('`') if va else None
    doc = plan.documented_check(root)
    if verify_all and doc:  # W66a: the check the repo documents, not the full suite it leaves to CI
        better = use_documented(verify_all, doc)
        if better != verify_all:
            c.text = c.text.replace(f'`{verify_all}`', f'`{better}`', 1)
            c.lines.append(f'fixed: Verify-all `{verify_all}` runs the full suite, which the repo leaves to CI; it runs '
                           f'`{better}` instead, the check the repo documents ({doc["why"]})')
            verify_all = better
    c.text, moved = tests_first(c.text)  # W66d
    for tid, bid in moved:
        c.lines.append(f'fixed: {tid} (its tests) now comes before {bid}, the change it pins: tests first')
    files = unit_files(c.text)
    units = goalfile.parse_goal_text(c.text)['units']
    by_id = {u['id']: u for u in units if u['id']}
    for u in units:  # W66c: grep is not a test; W71a: nor is a `python -c` program in the plan
        if u['done'] or not u['verify'] or u['verify'] == plan.UNKNOWN_VERIFY:
            continue
        cmd = use_documented(u['verify'], doc)
        how = 'runs the full suite the repo leaves to CI' if cmd != u['verify'] else None
        bad = bad_verify(u['verify'])
        if bad:
            mine = [f for f in files.get(u['id']) or [] if plan.is_test_file(f)]
            if not mine:  # the change's test is written by the unit it waits for
                mine = [f for a in u['after'] if a in by_id for f in files.get(a) or [] if plan.is_test_file(f)]
            cmd = test_command(mine, verify_all, root) or verify_all
            how = bad
        if how and cmd and cmd != plan.UNKNOWN_VERIFY and not bad_verify(cmd):
            c.text = set_verify(c.text, u['id'], cmd)
            c.lines.append(f"fixed: {u['id']}'s verify `{u['verify']}` {how}; it runs `{cmd}` instead")
        elif how:
            c.stop = (f"{u['id']}'s verify `{u['verify']}` {how}, and there is no test command to use instead — fix: "
                      'give the repo a test command (or pass --verify), then run the same nightlane command again')
            return c
    c.lines += test_place_notes(c.text, root)  # W66b
    for uid, words in outside_waits(c.text):  # fix-long-turn U3
        c.lines.append(f'note: {uid} says "{words}" — a cycle must not wait on a deploy or CI run (the reply never '
                       'ends and the lane sits for hours); write it as: start it, note `pending: <what> <id>` in the '
                       'progress file, end the cycle, check it once next cycle')
    seen = {}

    def broken(cmd):
        if cmd not in seen:
            seen[cmd] = check_command(cmd, root, which, runner, run)
            if install and seen[cmd][0]:
                seen[cmd] = (None, f'does not run yet ({seen[cmd][0]}); it should once the lane has run `{install}`')
        return seen[cmd][0]

    if verify_all:
        why = broken(verify_all)
        if why:
            c.stop = (f'Verify-all `{verify_all}` does not run here ({why}) — fix: make `{verify_all}` run (install '
                      'what it needs), then run the same nightlane command again')
            return c
        if verify_all == plan.UNKNOWN_VERIFY:
            c.lines.append('note: no test command found in this repo; the verify lines fail until the lane sets one up '
                           '(Ctrl-C and add a test command first if you want one)')
    for u in goalfile.parse_goal_text(c.text)['units']:
        if u['done'] or not u['verify']:
            continue
        why = broken(u['verify'])
        if why:
            if verify_all and not broken(verify_all):
                c.text = set_verify(c.text, u['id'], verify_all)
                c.lines.append(f"fixed: {u['id']}'s verify `{u['verify']}` does not run here ({why}); it uses "
                               'Verify-all instead')
            else:
                c.stop = f"{u['id']}'s verify `{u['verify']}` does not run here ({why}) and there is no Verify-all"
                return c
    c.text, said = ensure_review(c.text, verify_all)
    if said:
        c.lines.append(f'fixed: {said}')
    if source != 'template':
        blocks = _blocks(c.text.split('\n'))
        lines = c.text.split('\n')
        bare = [bid for s, e, bid in blocks
                if not re.search(r'^\s+- (files|AC):', '\n'.join(lines[s:e]), re.M | re.I)
                and REVIEW_TITLE not in lines[s] and lines[s].startswith('- [ ]')]
        if bare:
            c.lines.append(f"note: {', '.join(bare)} name no files or AC; the lane works from the title")
    open_units = [u for u in goalfile.parse_goal_text(c.text)['units'] if not u['done']]
    fit = budget_cycles(hours)
    if len(open_units) > fit:
        cut, moved = cut_to(c.text, max(1, fit - 1))  # one work unit stays, even when only one cycle fits
        if moved:
            c.cut = (f'too big for the budget: {len(open_units)} units, about {fit} '
                     f"{'cycle fits' if fit == 1 else 'cycles fit'} in {budget_words(hours)} "
                     f"(~{CYCLE_MINUTES} min each). Cut {', '.join(moved)} to `## Later`?", cut)
    for cmd, (why, how) in seen.items():
        if not why and how not in ('passes', 'not run', 'no test command'):
            c.lines.append(f'note: `{cmd}` {how}')
    return c


def questions(answer):
    """The agent's `QUESTION: … [default: …]` lines (at most 3) when it answered with no plan."""
    if goalfile.parse_goal_text(answer or '')['units']:
        return []
    return [(q.strip(), d.strip()) for q, d in QUESTION_RE.findall(answer or '')][:MAX_QUESTIONS]
