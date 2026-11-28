"""The never-push guard (v3 U19a): does a shell command line run `git push`?

`hook-bash` (a PreToolUse hook on Bash) asks `pushes(command)` and denies the call inside a live lane unless the
lane was started with `--allow-push`. It is a guard against an agent that forgot the rule, not a sandbox: an agent
that writes a script that pushes gets past it. `docs/reference/safety.md` lists the git-level backstops.

What counts: `git … push` in any segment of the line (split at `;`, `&&`, `||`, `|`, `&`, newlines, `(`, `)`,
`` ` `` and `$(`), after env assignments and wrappers (`env`, `sudo`, `command`, `exec`, `nohup`, `time`, `xargs`),
with git's global options (`-C dir`, `-c k=v`, `--git-dir=…`) skipped, and `git` spelt as any path ending in `git`.
`sh -c '…'` / `bash -c '…'` are looked into once. Anything that does not parse falls back to a plain regex, so a
quoting trick errs on the side of blocking.
"""
import os
import re
import shlex

SEPARATORS = re.compile(r'\$\(|`|&&|\|\||[;|&()\n]')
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


def pushes(command, depth=0):
    """True when the shell line runs `git push` (or might: unparseable lines use a loose regex)."""
    if not isinstance(command, str) or 'push' not in command:
        return False
    for seg in SEPARATORS.split(command):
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
