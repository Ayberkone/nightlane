"""The never-push guard (v3 U19a): does a shell command line run `git push`?

`hook-bash` (a PreToolUse hook on Bash) asks `pushes(command)` and denies the call inside a live lane unless the
lane was started with `--allow-push`. It is a guard against an agent that forgot the rule, not a sandbox: an agent
that writes a script that pushes gets past it. `docs/reference/safety.md` lists the git-level backstops.

What counts: `git … push` in any segment of the line (split at `;`, `&&`, `||`, `|`, `&`, newlines, `(`, `)`,
`` ` `` and `$(`), after env assignments and wrappers (`env`, `sudo`, `command`, `exec`, `nohup`, `time`, `xargs`),
with git's global options (`-C dir`, `-c k=v`, `--git-dir=…`) skipped, and `git` spelt as any path ending in `git`.
`sh -c '…'` / `bash -c '…'` are looked into once. Anything that does not parse falls back to a plain regex, so a
quoting trick errs on the side of blocking.

The line is split quote-aware (fix-finish U5): text inside '…' or "…" (a commit message, `-m` text) and a heredoc
body are words, not commands, so writing the words there is not a push. What runs inside them still counts:
`$(…)` and `` `…` `` in double quotes or in an unquoted heredoc body are looked into.
"""
import os
import re
import shlex

WRAPPERS = {'env', 'sudo', 'command', 'exec', 'nohup', 'time', 'xargs', 'nice', 'caffeinate', 'builtin'}
SHELLS = {'sh', 'bash', 'zsh', 'dash', 'ksh'}
GIT_OPTS_WITH_VALUE = {'-C', '-c', '--git-dir', '--work-tree', '--namespace', '--exec-path', '--config-env'}
FALLBACK = re.compile(r'(?:^|[\s;&|(`/])git\b[^;&|\n]*?\bpush\b')


def _words(segment):
    try:
        return shlex.split(segment, comments=True)
    except ValueError:
        return None


def _is_git(word):
    return os.path.basename(word) == 'git'


def _segment_pushes(words, depth):
    i = 0
    while i < len(words):  # leading env assignments and wrappers (with their own flags)
        w = words[i]
        if '=' in w and w.split('=', 1)[0].isidentifier():
            i += 1
        elif os.path.basename(w) in WRAPPERS:
            i += 1
            while i < len(words) and words[i].startswith('-'):
                i += 1
        else:
            break
    if i >= len(words):
        return False
    head = words[i]
    if os.path.basename(head) in SHELLS and depth == 0:
        for j in range(i + 1, len(words) - 1):
            if words[j].startswith('-') and 'c' in words[j][1:]:
                return pushes(words[j + 1], depth + 1)
        return False
    if not _is_git(head):
        return False
    i += 1
    while i < len(words):
        w = words[i]
        if w in GIT_OPTS_WITH_VALUE:
            i += 2
        elif w.startswith('-'):
            i += 1
        else:
            return w == 'push'
    return False


class _Unparsed(Exception):
    pass


SUBST = re.compile(r'\$\(([^()]*)\)|`([^`]*)`')
WORD_END = ' \t\n;&|()<>'


def _closing_tick(s, i):
    j = i
    while True:
        j = s.find('`', j)
        if j < 0:
            raise _Unparsed
        if s[j - 1] != '\\':
            return j
        j += 1


def _heredoc_word(s, i):
    """At `<<` (not `<<<`): (delimiter, expands, index after it)."""
    k = i + 2
    if s[k:k + 1] == '-':
        k += 1
    while k < len(s) and s[k] in ' \t':
        k += 1
    word, quoted = [], False
    while k < len(s) and s[k] not in WORD_END:
        c = s[k]
        if c in '\'"':
            j = s.find(c, k + 1)
            if j < 0:
                raise _Unparsed
            word.append(s[k + 1:j]); quoted = True; k = j + 1
        elif c == '\\':
            word.append(s[k + 1:k + 2]); quoted = True; k += 2
        else:
            word.append(c); k += 1
    if not word:
        raise _Unparsed
    return ''.join(word), not quoted, k


def _heredoc_body(s, i, delim, expands, segs):
    """Skip a heredoc body from i; an unquoted one still runs its `$(…)` / `` `…` ``."""
    while i < len(s):
        j = s.find('\n', i)
        line = s[i:] if j < 0 else s[i:j]
        i = len(s) if j < 0 else j + 1
        if line.strip() == delim:
            return i
        if expands:
            for m in SUBST.finditer(line):
                segs.extend(_scan(m.group(1) if m.group(1) is not None else m.group(2), 0, False)[0])
    return i


def _dquote(s, i, cur, segs):
    """Inside "…" from i: words for the segment, `$(…)` / `` `…` `` scanned as commands; index after the quote."""
    cur.append('"')
    while i < len(s):
        c = s[i]
        if c == '\\':
            cur.append(s[i:i + 2]); i += 2
        elif c == '"':
            cur.append('"')
            return i + 1
        elif s.startswith('$(', i):
            sub, i = _scan(s, i + 2, True)
            segs.extend(sub)
        elif c == '`':
            j = _closing_tick(s, i + 1)
            segs.extend(_scan(s[i + 1:j], 0, False)[0])
            i = j + 1
        else:
            cur.append(c); i += 1
    raise _Unparsed


def _scan(s, i, nested):
    """Split a shell line into command segments, outside quotes and heredoc bodies. nested: inside `$(`, stop at its
    `)`. Returns (segments, index after the end)."""
    segs, cur, pending, depth = [], [], [], 0

    def cut():
        segs.append(''.join(cur))
        del cur[:]
    while i < len(s):
        c = s[i]
        if c == '\\':
            cur.append(s[i:i + 2]); i += 2
        elif c == "'":
            j = s.find("'", i + 1)
            if j < 0:
                raise _Unparsed
            cur.append(s[i:j + 1]); i = j + 1
        elif c == '"':
            i = _dquote(s, i + 1, cur, segs)
        elif c == '#' and (i == 0 or s[i - 1] in WORD_END):
            j = s.find('\n', i)
            i = len(s) if j < 0 else j
        elif s.startswith('$(', i):
            sub, i = _scan(s, i + 2, True)
            segs.extend(sub)
        elif c == '`':
            j = _closing_tick(s, i + 1)
            cut()
            segs.extend(_scan(s[i + 1:j], 0, False)[0])
            i = j + 1
        elif s.startswith('<<', i) and not s.startswith('<<<', i):
            delim, expands, k = _heredoc_word(s, i)
            pending.append((delim, expands))
            cur.append(s[i:k]); i = k
        elif c == '\n':
            cut(); i += 1
            for delim, expands in pending:
                i = _heredoc_body(s, i, delim, expands, segs)
            pending = []
        elif c == '(':
            depth += 1; cut(); i += 1
        elif c == ')':
            cut(); i += 1
            if nested and depth == 0:
                return segs, i
            depth -= 1
        elif c in ';&|':
            cut(); i += 1
        else:
            cur.append(c); i += 1
    if nested:
        raise _Unparsed
    cut()
    return segs, i


def pushes(command, depth=0):
    """True when the shell line runs `git push` (or might: unparseable lines use a loose regex). Words inside quotes
    or a heredoc body are not a push (U5)."""
    if not isinstance(command, str) or 'push' not in command:
        return False
    try:
        segs = _scan(command, 0, False)[0]
    except _Unparsed:
        return bool(FALLBACK.search(command))
    for seg in segs:
        if not seg.strip():
            continue
        words = _words(seg)
        if words is None:
            if FALLBACK.search(seg):
                return True
            continue
        if _segment_pushes(words, depth):
            return True
    return False
