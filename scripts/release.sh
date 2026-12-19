#!/usr/bin/env bash
# release.sh — the whole release in one command: candidate, checks, publish, back to .dev0, integration branch synced.
#
#   scripts/release.sh <X.Y.Z>            prepare, then publish
#   scripts/release.sh prepare <X.Y.Z>    candidate only: nothing leaves this machine
#   scripts/release.sh publish <X.Y.Z>    publish a prepared candidate
#
# prepare  1. origin/main + the public files of the integration branch (the current branch; --from B) as one commit:
#             private folders ($RELEASE_EXCLUDE, default "docs/private .claude") never go. Taken from the COMMITTED
#             branch, never from the working folder.
#          2. X.Y.Z in nightlane/__init__.py and the three manifests; `## Unreleased` → `## vX.Y.Z — <today>`.
#          3. Private words ($NIGHTLANE_PRIVATE_WORDS, default ~/.nightlane/private-words.txt, one per line) must not
#             appear in anything the release adds.
#          4. The tests that read the CHANGELOG, on the cut (seconds); scripts/release_check.sh (build, twine, clean venv,
#             demo, init/verify, doctor, dry-run) and the full suite.
#          5. The follow-up commit: X.Y.(Z+1).dev0 and an empty `## Unreleased`.
#          Worktrees: ../nightlane-release-X.Y.Z (branch release/vX.Y.Z), ../nightlane-bump-X.Y.Z (chore/…dev0).
# publish  6. Build, twine check, twine upload — and only once PyPI took it: tag vX.Y.Z, push main + tag, move the
#             major tag (vX), GitHub release from the CHANGELOG section.
#          7. The integration branch gets the new .dev0 and the CHANGELOG cut (entries added since the candidate stay
#             under Unreleased); only those files are committed, whatever else is uncommitted there.
#
# Any failing step stops the script; publish refuses unless prepare's checks passed for this exact candidate.
# Tools: $RELEASE_PYTHON (default ~/.nightlane-release-venv/bin/python, needs `build` and `twine`), git, gh.
set -euo pipefail

die() { echo "release: $*" >&2; exit 1; }
say() { echo "== $*"; }

mode=all
case "${1:-}" in prepare|publish) mode=$1; shift ;; esac
ver=${1:-}
[[ $ver =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "usage: scripts/release.sh [prepare|publish] X.Y.Z [--from BRANCH]"
shift
ROOT=$(git rev-parse --show-toplevel)
FROM=$(git -C "$ROOT" rev-parse --abbrev-ref HEAD)
while [ $# -gt 0 ]; do
  case "$1" in --from) FROM=$2; shift 2 ;; *) die "unknown option $1" ;; esac
done
PY=${RELEASE_PYTHON:-$HOME/.nightlane-release-venv/bin/python}
EXCLUDE=${RELEASE_EXCLUDE:-docs/private .claude}
WORDS=${NIGHTLANE_PRIVATE_WORDS:-$HOME/.nightlane/private-words.txt}
IFS=. read -r MA MI PA <<<"$ver"
NEXT="$MA.$MI.$((PA + 1))"
RC="$(dirname "$ROOT")/nightlane-release-$ver"
BUMP="$(dirname "$ROOT")/nightlane-bump-$ver"
RB="release/v$ver"
BB="chore/$NEXT.dev0"
MARK="$RC/.release-checked"   # untracked: the candidate commit prepare's checks passed on
VFILES="nightlane/__init__.py .claude-plugin/marketplace.json plugins/nightlane/.claude-plugin/plugin.json integrations/herdr/herdr-plugin.toml"

set_version() {  # dir, python version, manifest version
  sed -i.bak -E "s/^__version__ = '[^']*'/__version__ = '$2'/" "$1/nightlane/__init__.py"
  sed -i.bak -E "s/\"version\": \"[0-9][^\"]*\"/\"version\": \"$3\"/" "$1/.claude-plugin/marketplace.json" \
    "$1/plugins/nightlane/.claude-plugin/plugin.json"
  sed -i.bak -E "s/^version = \"[^\"]*\"/version = \"$3\"/" "$1/integrations/herdr/herdr-plugin.toml"
  for f in $VFILES; do rm -f "$1/$f.bak"; done
}

prepare() {
  [ -x "$PY" ] && "$PY" -c 'import build, twine' 2>/dev/null || die "$PY needs the build and twine packages"
  git -C "$ROOT" fetch -q origin --tags
  git -C "$ROOT" rev-parse -q --verify "refs/tags/v$ver" >/dev/null && die "tag v$ver already exists"
  if curl -fs "https://pypi.org/pypi/nightlane/$ver/json" >/dev/null 2>&1; then die "PyPI already has $ver"; fi
  local x  # everything prepare will create, checked before the 15-min checks rather than after them
  for x in "$RC" "$BUMP"; do [ ! -e "$x" ] || die "$x exists: remove it (git worktree remove --force $x) or publish it"; done
  for x in "$RB" "$BB"; do
    ! git -C "$ROOT" rev-parse -q --verify "refs/heads/$x" >/dev/null || die "branch $x exists: git branch -D $x"
  done
  local unrel
  unrel=$(git -C "$ROOT" show "$FROM:CHANGELOG.md" | awk '/^## Unreleased/{f=1;next} /^## /{f=0} f && /^- /' | wc -l | tr -d ' ')
  [ "$unrel" -gt 0 ] || die "$FROM's CHANGELOG has nothing under ## Unreleased: nothing to release"

  say "candidate $RB from origin/main + $FROM's public files ($unrel CHANGELOG entries)"
  git -C "$ROOT" worktree add -q -b "$RB" "$RC" origin/main
  local ex=() p
  for p in $EXCLUDE; do ex+=(":(exclude)$p"); done
  ( cd "$RC"
    git diff --name-only --diff-filter=D origin/main "$FROM" -- . "${ex[@]}" | while read -r f; do git rm -q -- "$f"; done
    git diff --name-only --diff-filter=d origin/main "$FROM" -- . "${ex[@]}" | while read -r f; do git checkout "$FROM" -- "$f"; done
    set_version "$RC" "$ver" "$ver"
    "$PY" - "$ver" <<'PYEOF'
import datetime, sys
p = 'CHANGELOG.md'
s = open(p).read()
assert s.count('## Unreleased\n') == 1, 'CHANGELOG needs exactly one ## Unreleased'
s = s.replace('## Unreleased\n', f'## v{sys.argv[1]} — {datetime.date.today():%Y-%m-%d}\n', 1)
open(p, 'w').write(s)
PYEOF
    git add -A
    if [ -s "$WORDS" ]; then
      hits=$(git diff --cached origin/main | grep '^+' | grep -i -F -f "$WORDS" || true)
      [ -z "$hits" ] || { echo "$hits" | head -5; die "private words in what the release adds (list: $WORDS)"; }
    else
      echo "release: no private-word list at $WORDS: privacy check skipped" >&2
    fi
    git commit -q -m "release: v$ver"
  )

  # seconds, not the 15-min suite: a test that wants `## Unreleased` on top fails here on the cut (3.5.0, 3.7.0)
  say "tests that read the CHANGELOG, on the cut"
  ( cd "$RC/tests" && python3 -m unittest $(grep -l 'CHANGELOG.md' test_*.py | sed 's/\.py$//') >"$RC.cl.log" 2>&1 ) \
    || { grep -A12 '^FAIL:\|^ERROR:' "$RC.cl.log" | head -40; die "a CHANGELOG test fails on the cut: $RC.cl.log"; }
  rm -f "$RC.cl.log"

  say "release_check.sh"
  ( cd "$RC" && bash scripts/release_check.sh --python "$PY" ) || die "release_check failed"
  # waits for a machine-wide test slot like every other full suite (s81); the wait lines show here, the suite in the log
  say "full test suite (takes ~15 min, after a free test slot)"
  ( cd "$RC" && python3 -m nightlane.slots --label "release $ver" --log "$RC.suite.log" -- python3 -m unittest discover -s tests ) || {
    grep -A12 '^FAIL:\|^ERROR:' "$RC.suite.log" | head -40; die "suite failed: $RC.suite.log"; }
  tail -3 "$RC.suite.log"

  say "follow-up $BB"
  git -C "$ROOT" worktree add -q -b "$BB" "$BUMP" "$RB"
  ( cd "$BUMP"
    set_version "$BUMP" "$NEXT.dev0" "$NEXT-dev0"
    "$PY" - <<'PYEOF'
p = 'CHANGELOG.md'
s = open(p).read()
s = s.replace('# Changelog\n\n', '# Changelog\n\n## Unreleased\n\n', 1)
open(p, 'w').write(s)
PYEOF
    git commit -q -am "chore: start $NEXT.dev0 after v$ver"
    python3 -m unittest tests.test_release_version >/dev/null 2>&1 || die "version files disagree on $BB"
  )
  git -C "$RC" rev-parse HEAD >"$MARK"
  say "prepared v$ver: $(git -C "$RC" log --oneline -1)"
}

publish() {
  [ -f "$MARK" ] && [ "$(cat "$MARK")" = "$(git -C "$RC" rev-parse HEAD)" ] \
    || die "no checked candidate for $ver: run scripts/release.sh prepare $ver first"
  git -C "$ROOT" rev-parse -q --verify "refs/heads/$BB" >/dev/null || die "no $BB branch"
  git -C "$ROOT" fetch -q origin
  [ "$(git -C "$ROOT" merge-base origin/main "$RB")" = "$(git -C "$ROOT" rev-parse origin/main)" ] \
    || die "origin/main moved since the candidate: prepare again"
  local sha; sha=$(git -C "$RC" rev-parse HEAD)

  say "build + upload to PyPI"
  ( cd "$RC" && rm -rf build dist && "$PY" -m build >/dev/null && "$PY" -m twine check --strict dist/* \
      && "$PY" -m twine upload dist/* ) || die "build/upload failed: nothing was tagged or pushed"

  say "tag, push, GitHub release"
  git -C "$ROOT" tag "v$ver" "$sha"
  git -C "$ROOT" tag -f "v$MA" "v$ver" >/dev/null
  git -C "$ROOT" push -q origin "$BB:main" "v$ver"
  git -C "$ROOT" push -q -f origin "v$MA"
  ( cd "$RC" && gh release create "v$ver" --title "v$ver" \
      --notes "$(awk -v h="## v$ver " 'index($0,h)==1{f=1;next} /^## v/{if(f)exit} f' CHANGELOG.md)" >/dev/null )

  say "sync $FROM"
  "$PY" - "$ROOT" "$RC" "$ver" <<'PYEOF'
import re, sys
root, rc, ver = sys.argv[1:]
head = next(l for l in open(f'{rc}/CHANGELOG.md') if l.startswith(f'## v{ver} '))
def section(text, start):
    m = re.search(r'^' + re.escape(start) + r'.*\n', text, re.M)
    rest = text[m.end():]
    n = re.search(r'^## ', rest, re.M)
    return m.start(), m.end(), m.end() + (n.start() if n else len(rest))
rel = open(f'{rc}/CHANGELOG.md').read()
_, a, b = section(rel, head.rstrip('\n'))
released = {l for l in rel[a:b].splitlines() if l.startswith('- ')}
p = f'{root}/CHANGELOG.md'
s = open(p).read()
st, a, b = section(s, '## Unreleased')
lines = [l for l in s[a:b].splitlines() if l.startswith('- ')]
keep = [l for l in lines if l not in released]
out = '## Unreleased\n\n' + ''.join(l + '\n' for l in keep) + ('\n' if keep else '') + head + '\n' + \
      ''.join(l + '\n' for l in lines if l in released) + '\n'
open(p, 'w').write(s[:st] + out + s[b:])
PYEOF
  set_version "$ROOT" "$NEXT.dev0" "$NEXT-dev0"
  # only these files: another session's uncommitted work in the checkout is not ours to commit
  git -C "$ROOT" commit -q -o -m "chore: sync $FROM with v$ver ($NEXT.dev0, CHANGELOG cut)" -- CHANGELOG.md $VFILES
  git -C "$ROOT" worktree remove --force "$BUMP"
  git -C "$ROOT" worktree remove --force "$RC"
  rm -f "$RC.suite.log"
  say "v$ver is out: PyPI, tag v$ver (v$MA moved), GitHub release; main = $NEXT.dev0; $FROM synced"
}

[ "$mode" = publish ] || prepare
[ "$mode" = prepare ] || publish
