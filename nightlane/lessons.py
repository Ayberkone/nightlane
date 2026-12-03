"""W107 lessons across nights. When a lane finishes or lands, the `Learned:` lines of its progress file are merged
into `.nightlane/LESSONS.md` in the repo's main checkout (shared by every worktree): deduped, newest first, at most
MAX lines. The file is kept out of git with a line in the repo's `info/exclude`, unless the user tracks it. Every
cycle prompt of a later lane tells the agent to read it first."""
import os
import re
import subprocess

MAX = 40
REL = os.path.join('.nightlane', 'LESSONS.md')
HEADER = ('# Lessons from past nightlane lanes\n\n'
          'Newest first. Merged from the `Learned:` lines of finished lanes; edit or delete freely.\n\n')
LEARNED_RE = re.compile(r'^\s*(?:[-*]\s*)?\**Learned:\**\s*(.*)$')
EMPTY = {'', '-', 'none', 'n/a', 'nothing', 'nothing new'}


def _git(cwd, *args):
    try:
        r = subprocess.run(['git', '-C', cwd, *args], capture_output=True, text=True, timeout=10,
                           stdin=subprocess.DEVNULL)
        return r.stdout.strip() if r.returncode == 0 else None
    except Exception:  # noqa: BLE001  no git, a timeout, a test's mocked subprocess: lessons never break a cycle
        return None


def repo_home(where):
    """The main checkout of the repo `where` is in (a worktree → its main checkout); None outside git or bare."""
    if not where:
        return None
    d = where if os.path.isdir(where) else os.path.dirname(where)
    if not os.path.isdir(d):
        return None
    common = _git(d, 'rev-parse', '--git-common-dir')  # relative to d, or absolute (old git has no --path-format)
    common = os.path.realpath(os.path.join(d, common)) if common else None
    if common and os.path.basename(common.rstrip(os.sep)) == '.git':
        return os.path.dirname(common.rstrip(os.sep))
    return _git(d, 'rev-parse', '--show-toplevel') or None


def path(where):
    """`<main checkout>/.nightlane/LESSONS.md` for a path in a repo, or None."""
    home = repo_home(where)
    return os.path.join(home, REL) if home else None


def _key(line):
    return re.sub(r'[\s`*_.]+', ' ', line).strip().lower()


def learned(progress_text):
    """The `Learned:` lines of a progress file, newest entry first (within an entry, in written order)."""
    entries, cur = [], []
    for raw in (progress_text or '').splitlines():
        if raw.startswith('### '):
            entries.append(cur)
            cur = []
            continue
        m = LEARNED_RE.match(raw)
        if m and m.group(1).strip().lower().rstrip('.') not in EMPTY:
            cur.append(m.group(1).strip())
    entries.append(cur)
    return [x for e in reversed(entries) for x in e]


def existing(text):
    return [ln[2:].strip() for ln in (text or '').splitlines() if ln.startswith('- ') and ln[2:].strip()]


def merge(new, old, cap=MAX):
    """New lines first, then old ones, deduped (case, spaces and markup ignored), at most `cap`."""
    out, seen = [], set()
    for line in list(new) + list(old):
        k = _key(line)
        if k and k not in seen:
            seen.add(k)
            out.append(line)
    return out[:cap]


def keep_out_of_git(home):
    """Add `/.nightlane/LESSONS.md` to the repo's info/exclude unless git ignores or tracks it already."""
    rel = REL.replace(os.sep, '/')
    if _git(home, 'ls-files', '--error-unmatch', rel) is not None:
        return
    if _git(home, 'check-ignore', '-q', '--no-index', rel) is not None:
        return
    ex = _git(home, 'rev-parse', '--git-path', 'info/exclude')
    if not ex:
        return
    ex = os.path.join(home, ex)
    line = '/' + rel
    text = ''
    if os.path.exists(ex):
        with open(ex, encoding='utf-8') as f:
            text = f.read()
    if line in text.splitlines():
        return
    os.makedirs(os.path.dirname(ex), exist_ok=True)
    with open(ex, 'a', encoding='utf-8') as f:
        f.write(('' if not text or text.endswith('\n') else '\n')
                + '# nightlane: lessons across lanes, never committed unless you add it\n' + line + '\n')


def promote(progress, where=None):
    """Merge `progress`'s Learned: lines into the repo's LESSONS.md. → (path, number of new lines) or (None, 0).
    Never raises: a lesson that can't be written must not stop a lane from finishing or landing."""
    try:
        with open(progress, encoding='utf-8', errors='ignore') as f:
            new = learned(f.read())
    except (OSError, TypeError):
        return None, 0
    if not new:
        return None, 0
    try:
        home = repo_home(where or progress)
        if not home:
            return None, 0
        p = os.path.join(home, REL)
        text = ''
        if os.path.exists(p):
            with open(p, encoding='utf-8', errors='ignore') as f:
                text = f.read()
        old = existing(text)
        lines = merge(new, old)
        added = len({_key(x) for x in lines} - {_key(x) for x in old})
        if lines == old[:MAX] and text:
            return p, 0
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = f'{p}.{os.getpid()}.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(HEADER + ''.join(f'- {x}\n' for x in lines))
        os.replace(tmp, p)
        keep_out_of_git(home)
        return p, added
    except OSError:
        return None, 0


def prompt_line(where):
    """' Read <path> first: lessons from past lanes in this repo.' when the file has lessons, else ''."""
    p = path(where)
    if not p or not os.path.isfile(p):
        return ''
    try:
        with open(p, encoding='utf-8', errors='ignore') as f:
            if not existing(f.read()):
                return ''
    except OSError:
        return ''
    return f'Read {p} first: lessons from past lanes in this repo.'
