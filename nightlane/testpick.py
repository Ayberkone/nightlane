"""Pick the tests a cycle's change touches, so the per-cycle Verify-all check need not run the whole suite.

`pick(repo, base, sha, cmd)` reads the diff base..sha and returns a `Pick`:

    kind     'picked' — run `cmd`, the Verify-all narrowed to `modules`
             'full'   — run the whole Verify-all (`cmd` is the original); `reason` says why
             'none'   — the change reaches no test (only lane bookkeeping, or modules no test imports)
    modules  the picked test modules (unittest ids like `test_x`, or pytest file paths)
    reason   one plain-English line

A test module is picked when it changed, when it imports a changed module — directly (its own imports anywhere in
the file, `mock.patch('pkg.mod.x')` strings and `-m pkg` runs count) or through the module-level imports of the
modules it imports —, when it imports modules by a computed name, when it walks a folder that holds a changed file, or
when it names a changed file and its folder as strings. Imports inside the package's functions are not followed:
in a tightly coupled package they reach nearly every test, which is what the full run is for.

A documentation file (.md, .rst, .txt, .adoc) outside the Python packages and the test folders picks the tests that
may read it: those naming its path, its file name or one of its folders, its suffix (`'.md'`) or a glob that
matches it, as strings.

SAFETY: picking fails safe. Anything it can't be sure of says 'full': a test helper or conftest.py, test runner
config, any other non-Python file (tests may read it), a Python file that doesn't parse, a diff it can't read, a Verify-all
that is not one plain `python -m unittest discover` / `pytest` command. The caller still runs the full Verify-all
before a lane may finish; a pick is never the final word.
"""
import ast
import fnmatch
import os
import posixpath
import re
import shlex
import subprocess
from collections import namedtuple

Pick = namedtuple('Pick', 'kind cmd modules reason')

# Lane bookkeeping (goal and progress files): no test reads them.
IGNORED = ('.claude/plans/',)
# Documentation: tests that read it name it (path, file name, folder, suffix or a glob) as strings.
DOC_SUFFIXES = ('.md', '.rst', '.txt', '.adoc')
_GLOB = re.compile(r'[*?\[]')
# Files that configure the test run itself.
RUNNER_FILES = ('conftest.py', 'pytest.ini', 'tox.ini', 'setup.cfg', 'pyproject.toml', 'noxfile.py', '.coveragerc')
_SHELL = re.compile(r'[;&|<>`]|\$\(')
_PYTHON = re.compile(r'^python(?:\d+(?:\.\d+)?)?$')
_DOTTED = re.compile(r'^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+$')
_DASH_M = re.compile(r'(?:^|\s)-m\s+([A-Za-z_][\w.]*)')
_WALKS = ('walk', 'glob', 'iglob', 'rglob', 'listdir', 'scandir', 'iterdir')
_DYNAMIC = ('import_module', '__import__')
_PYTEST_FLAGS = re.compile(r'^-(?:[qvxsl]+|r\w+)$')
_PYTEST_LONG = ('--strict-markers', '--strict-config', '--no-header', '--disable-warnings', '--color=no',
                '--color=yes', '--exitfirst', '--verbose', '--quiet')


def full(cmd, reason):
    return Pick('full', cmd, [], reason)


def changed_files(repo, base, sha):
    """Repo-relative paths that differ between base and sha (renames as delete + add), or None if git can't tell."""
    try:
        p = subprocess.run(['git', 'diff', '--name-only', '--no-renames', base, sha], cwd=repo, capture_output=True,
                           text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode != 0:
        return None
    return [ln.strip() for ln in p.stdout.splitlines() if ln.strip()]


def pick(repo, base, sha, cmd, ignore=()):
    """`ignore`: more repo-relative paths no test reads (the lane's goal and progress files, wherever they live)."""
    changed = changed_files(repo, base, sha)
    if changed is None:
        return full(cmd, f'the diff {str(base)[:7]}..{str(sha)[:7]} could not be read')
    return pick_for(repo, [c for c in changed if c not in set(ignore)], cmd)


# --- the Verify-all command ---

def parse_cmd(cmd):
    """{'kind': 'unittest'|'pytest', ...} for a Verify-all testpick can narrow, or a str saying why not."""
    if not cmd or not cmd.strip():
        return 'there is no Verify-all command'
    if _SHELL.search(cmd):
        return 'Verify-all is more than one plain command'
    try:
        toks = shlex.split(cmd)
    except ValueError:
        return 'Verify-all could not be read'
    i = 0
    while i < len(toks) and re.match(r'^[A-Za-z_]\w*=', toks[i]):
        i += 1
    rest = toks[i:]
    if not rest:
        return 'Verify-all could not be read'
    if posixpath.basename(rest[0]) in ('pytest', 'py.test'):
        return _parse_pytest(toks, i + 1)
    if not _PYTHON.match(posixpath.basename(rest[0])):
        return 'Verify-all is not a python unittest or pytest command'
    j = 1
    while j < len(rest) and rest[j] in ('-B', '-u'):
        j += 1
    if j + 1 >= len(rest) or rest[j] != '-m':
        return 'Verify-all is not a python unittest or pytest command'
    if rest[j + 1] == 'pytest':
        return _parse_pytest(toks, i + j + 2)
    if rest[j + 1] == 'unittest':
        return _parse_unittest(rest[j + 2:])
    return 'Verify-all is not a python unittest or pytest command'


def _parse_unittest(args):
    if args and args[0] == 'discover':
        args = args[1:]
    elif args and not args[0].startswith('-'):
        return 'Verify-all already names the tests it runs'
    opts = {'start': '.', 'pattern': 'test*.py', 'top': None}
    keys = {'-s': 'start', '--start-directory': 'start', '-p': 'pattern', '--pattern': 'pattern',
            '-t': 'top', '--top-level-directory': 'top'}
    pos = []
    k = 0
    while k < len(args):
        a = args[k]
        if a in keys:
            if k + 1 >= len(args):
                return 'Verify-all could not be read'
            opts[keys[a]] = args[k + 1]
            k += 2
            continue
        if a in ('-v', '--verbose', '-q', '--quiet', '-f', '--failfast', '-c', '--catch', '-b', '--buffer',
                 '--locals', '--durations'):
            k += 1
            continue
        if a.startswith('-'):
            return f'Verify-all has an option testpick does not narrow ({a})'
        pos.append(a)
        k += 1
    for key, val in zip(('start', 'pattern', 'top'), pos):
        opts[key] = val
    if len(pos) > 3:
        return 'Verify-all could not be read'
    opts['start'] = _norm(opts['start'])
    opts['top'] = _norm(opts['top']) if opts['top'] else opts['start']
    opts['kind'] = 'unittest'
    return opts


def _parse_pytest(toks, first):
    paths = []
    for k in range(first, len(toks)):
        a = toks[k]
        if a.startswith('-'):
            if _PYTEST_FLAGS.match(a) or a in _PYTEST_LONG or re.match(r'^--tb=\w+$', a):
                continue
            return f'Verify-all has an option testpick does not narrow ({a})'
        if '::' in a:
            return 'Verify-all already names the tests it runs'
        paths.append(k)
    return {'kind': 'pytest', 'toks': toks, 'path_at': paths, 'paths': [_norm(toks[k]) for k in paths] or ['']}


def _norm(p):
    p = posixpath.normpath(p.replace(os.sep, '/'))
    return '' if p == '.' else p


def _under(path, folder):
    return not folder or path == folder or path.startswith(folder + '/')


# --- the repo's import graph ---

def _repo_py(repo):
    try:
        p = subprocess.run(['git', 'ls-files', '-z', '--cached', '--others', '--exclude-standard', '--', '*.py'],
                           cwd=repo, capture_output=True, text=True, timeout=60)
        if p.returncode == 0:
            return sorted({f for f in p.stdout.split('\0')
                           if f.endswith('.py') and os.path.isfile(os.path.join(repo, f))})
    except (OSError, subprocess.TimeoutExpired):
        pass
    out = []
    for d, dirs, files in os.walk(repo):
        dirs[:] = [x for x in dirs if not x.startswith('.') and x not in ('node_modules', '__pycache__')]
        out += [os.path.relpath(os.path.join(d, f), repo).replace(os.sep, '/') for f in files if f.endswith('.py')]
    return sorted(out)


def module_name(repo, rel):
    """'pkg.sub.mod' for pkg/sub/mod.py (walking up the folders that have an __init__.py); 'pkg' for its
    __init__.py. A file in a folder without __init__.py (like tests/) is a top-level module."""
    parts = rel[:-3].split('/')
    if parts[-1] == '__init__':
        parts = parts[:-1]
    dirs = rel.split('/')[:-1]
    keep = 0
    while keep < len(dirs) and os.path.exists(os.path.join(repo, *dirs[:len(dirs) - keep], '__init__.py')):
        keep += 1
    return '.'.join(parts[len(dirs) - keep:]) if parts else ''


def _prefixes(name):
    bits = name.split('.')
    return ['.'.join(bits[:i]) for i in range(1, len(bits) + 1)]


class _Scan(ast.NodeVisitor):
    def __init__(self, mod, is_pkg, top_only=False):
        self.mod, self.is_pkg, self.top_only = mod, is_pkg, top_only
        self.names, self.strings = set(), set()
        self.walks = self.dynamic = self.tests = False

    def visit_Import(self, node):
        for a in node.names:
            self.names.update(_prefixes(a.name))

    def _body(self, node):
        if getattr(node, 'name', '').startswith('test') or getattr(node, 'name', '') == 'load_tests':
            self.tests = True
        if not self.top_only:
            self.generic_visit(node)

    visit_FunctionDef = visit_AsyncFunctionDef = visit_Lambda = _body

    def visit_ImportFrom(self, node):
        base = node.module or ''
        if node.level:
            pkg = self.mod.split('.') if self.is_pkg else self.mod.split('.')[:-1]
            up = pkg[:len(pkg) - (node.level - 1)] if node.level > 1 else pkg
            base = '.'.join(up + ([node.module] if node.module else []))
        if base:
            self.names.update(_prefixes(base))
        for a in node.names:
            self.names.add(f'{base}.{a.name}' if base else a.name)
            if 'Test' in a.name or a.name == '*':  # an imported TestCase runs here too
                self.tests = True

    def visit_ClassDef(self, node):
        plain = {'TestCase', 'unittest.TestCase', 'object'}
        if node.name.startswith('Test') or any(ast.unparse(b) not in plain for b in node.bases):
            self.tests = True  # pytest collects Test* classes; a subclass may inherit test methods
        self.generic_visit(node)

    def visit_Call(self, node):
        f = node.func
        name = f.attr if isinstance(f, ast.Attribute) else getattr(f, 'id', '')
        if name in _WALKS:
            self.walks = True
        if name in _DYNAMIC and node.args and not (isinstance(node.args[0], ast.Constant)
                                                    and isinstance(node.args[0].value, str)):
            self.dynamic = True
        self.generic_visit(node)

    def _seq(self, node):
        vals = [e.value if isinstance(e, ast.Constant) else None for e in node.elts]
        for a, b in zip(vals, vals[1:]):
            if a == '-m' and isinstance(b, str):
                self.names.update(_prefixes(b) + [b + '.__main__'])
        self.generic_visit(node)

    visit_List = visit_Tuple = _seq

    def visit_Constant(self, node):
        v = node.value
        if not isinstance(v, str) or len(v) > 400:
            return
        self.strings.add(v)
        if _DOTTED.match(v):
            self.names.update(_prefixes(v))
        for m in _DASH_M.findall(v):
            self.names.update(_prefixes(m) + [m + '.__main__'])


def _scan(repo, rel, mod, top_only=False):
    try:
        with open(os.path.join(repo, rel), encoding='utf-8') as f:
            tree = ast.parse(f.read(), filename=rel)
    except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
        return None
    s = _Scan(mod, rel.endswith('__init__.py'), top_only)
    s.visit(tree)
    return s


# --- the pick ---

def _is_test(rel, runner):
    base = posixpath.basename(rel)
    if runner['kind'] == 'unittest':
        return _under(rel, runner['start']) and _glob_match(base, runner['pattern'])
    return (any(_under(rel, p) for p in runner['paths'])
            and (fnmatch.fnmatch(base, 'test_*.py') or fnmatch.fnmatch(base, '*_test.py')))


def pick_for(repo, changed, cmd):
    """The Pick for `changed` (repo-relative paths) in the checkout `repo` and the Verify-all `cmd`."""
    runner = parse_cmd(cmd)
    if isinstance(runner, str):
        return full(cmd, runner)
    changed = [c for c in changed if not any(c.startswith(i) for i in IGNORED)]
    if not changed:
        return Pick('none', cmd, [], 'the change touches no code or tests')
    files = _repo_py(repo)
    tests = [rel for rel in files if _is_test(rel, runner)]
    test_dirs = {posixpath.dirname(t) for t in tests}
    start = runner.get('start')
    for c in changed:
        base = posixpath.basename(c)
        if base in RUNNER_FILES:
            return full(cmd, f'{c} configures the test run')
        if not c.endswith('.py'):
            if _doc_outside_code(c, files, runner, test_dirs):
                continue
            return full(cmd, f'{c} is not Python (tests may read it)')
        if not _is_test(c, runner) and (posixpath.dirname(c) in test_dirs or (start and _under(c, start))):
            return full(cmd, f'{c} is a test helper')

    names = {}
    scans = {}
    for rel in files:
        mod = module_name(repo, rel)
        names[rel] = mod
        s = _scan(repo, rel, mod, top_only=not (_is_test(rel, runner) or posixpath.dirname(rel) in test_dirs))
        if s is None:
            if rel in changed:
                return full(cmd, f'{rel} does not parse')
            continue
        scans[rel] = s
    docs = [c for c in changed if not c.endswith('.py')]
    changed_mods = {module_name(repo, c) for c in changed if c.endswith('.py')}
    # dynamic imports in package code: that module may load any module of its top-level package
    for rel, s in scans.items():
        if s.dynamic and not _is_test(rel, runner):
            top = names[rel].split('.')[0]
            s.names.update(m for m in names.values() if m.split('.')[0] == top)

    users = {}
    for rel, s in scans.items():
        for n in s.names:
            users.setdefault(n, set()).add(rel)
    reached = set(changed_mods)
    todo = list(changed_mods)
    while todo:
        for rel in users.get(todo.pop(), ()):
            m = names[rel]
            if m not in reached:
                reached.add(m)
                todo.append(m)

    changed_dirs = {d for c in changed for d in c.split('/')[:-1]}
    # a test that names a changed file and its folder as strings likely reads or runs that file
    named = [(posixpath.basename(c), set(c.split('/')[:-1])) for c in changed]
    picked = []
    for rel in tests:
        s = scans.get(rel)
        if (names[rel] in reached or rel in changed or s is None or s.dynamic
                or (s.walks and s.strings & changed_dirs)
                or any(b in s.strings and (not d or s.strings & d) for b, d in named)
                or any(_reads_doc(s.strings, c) for c in docs)):
            picked.append(rel)
    if not picked:
        return Pick('none', cmd, [], 'no test imports or reads the changed files')
    # a module with no tests (shared data, helpers named test_*): narrowed to only those, unittest and pytest
    # exit 5 ("no tests ran"), which reads as a red run
    picked = [rel for rel in picked if scans.get(rel) is None or scans[rel].tests]
    if not picked:
        return Pick('none', cmd, [], 'the test modules the change reaches hold no tests')
    if len(picked) == len(tests):
        return full(cmd, 'the change reaches every test module')
    return _narrow(cmd, runner, picked)


def _doc_outside_code(rel, files, runner, test_dirs):
    """A documentation file no Python package or test folder holds (package code may read its own data files, and a
    test folder's files are fixtures): its readers are the tests that name it."""
    if not rel.lower().endswith(DOC_SUFFIXES):
        return False
    d = posixpath.dirname(rel)
    if d in test_dirs or (runner.get('start') and _under(rel, runner['start'])):
        return False
    code_dirs = {posixpath.dirname(f) for f in files}
    while d:
        if d in code_dirs:
            return False
        d = posixpath.dirname(d)
    return True


def _glob_match(name, pattern):
    """fnmatch that treats a string which is not a valid glob (a pytest id such as `test_p[a-1]`: Python < 3.12
    raises re.error on its bad range) as no match."""
    try:
        return fnmatch.fnmatch(name, pattern)
    except re.error:
        return False


def _reads_doc(strings, rel):
    base = posixpath.basename(rel)
    ext = posixpath.splitext(base)[1].lower()
    folders = set(rel.split('/')[:-1])
    for v in strings:
        if v in (rel, base, ext, ext[1:]) or v in folders or v.rstrip('/') in folders:
            return True
        if _GLOB.search(v) and _glob_match(base, posixpath.basename(v)):
            return True
    return False


def _narrow(cmd, runner, picked):
    n = len(picked)
    why = f'{n} test module{"" if n == 1 else "s"} import{"s" if n == 1 else ""} the change'
    if runner['kind'] == 'unittest':
        top = runner['top']
        mods = sorted(posixpath.relpath(rel, top or '.')[:-3].replace('/', '.') for rel in picked)
        return Pick('picked', cmd + ''.join(f" -k {shlex.quote(m + '.*')}" for m in mods), mods, why)
    toks = list(runner['toks'])
    at = runner['path_at']
    files = sorted(picked)
    if at:
        toks = toks[:at[0]] + files + [t for k, t in enumerate(toks) if k > at[0] and k not in at]
    else:
        toks = toks + files
    return Pick('picked', ' '.join(shlex.quote(t) for t in toks), files, why)
