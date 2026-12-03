#!/usr/bin/env bash
# release_check.sh — a stranger's first ten minutes, from a clean install, in one command.
#
# From the commit checked out here: build the sdist + wheel, twine check them, install the wheel into a fresh venv
# with a temporary HOME and NIGHTLANE_STATE_DIR, then run what a new user runs first: --version, help all, the demo,
# doctor, init + verify on a toy repo (one tick proven by git, one only claimed), and a one-command task with
# --dry-run and a fake agent. Prints PASS / FAIL / SKIP per step; exits 1 when any step fails.
#
# Never touches ~/.nightlane, ~/.claude or ~/.claude.json, never starts a real agent, never uploads, tags or pushes.
#
#   bash scripts/release_check.sh            the full check (needs `build`, or pip + network to fetch it)
#   bash scripts/release_check.sh --quick    skip build/twine/venv: run the steps from this source tree
#   options: --nightlane "CMD"  run the steps with CMD as `nightlane` (implies --quick)
#            --keep             keep the temp folder (its path is printed)
#            --python PY        the python to build and make the venv with (default: python3)
#
# Allowed doctor warnings (a fresh machine has no notifier and has never trusted the toy folder) are listed in
# ALLOWED_WARN; any other warning, or any failed doctor check, is a FAIL.
set -u

ALLOWED_WARN="trust notifier"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY=python3
QUICK=0
KEEP=0
NL_CMD=""

usage() { sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --quick) QUICK=1 ;;
    --keep) KEEP=1 ;;
    --python) [ $# -ge 2 ] || { echo "release_check: --python needs a value" >&2; exit 2; }; PY="$2"; shift ;;
    --nightlane) [ $# -ge 2 ] || { echo "release_check: --nightlane needs a value" >&2; exit 2; }
                 NL_CMD="$2"; QUICK=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "release_check: unknown option: $1 (see --help)" >&2; exit 2 ;;
  esac
  shift
done

T="$(mktemp -d "${TMPDIR:-/tmp}/nightlane-release-check.XXXXXX")" || exit 2
T="$(cd "$T" && pwd -P)"
cleanup() { if [ "$KEEP" = 1 ]; then echo "kept: $T"; else rm -rf "$T"; fi; }
trap cleanup EXIT
mkdir -p "$T/home" "$T/state" "$T/fakebin" "$T/logs" "$T/work"

RESULTS=()
FAILED=0
record() {  # record STATUS NAME NOTE
  RESULTS+=("$1|$2|$3")
  [ "$1" = FAIL ] && FAILED=1
  printf '%-4s  %-12s %s\n' "$1" "$2" "$3"
}
tail_log() { [ -f "$1" ] && tail -n 15 "$1" | sed 's/^/      | /'; }

# --- 1. build, twine check, fresh venv ----------------------------------------------------------------------------
VERSION="$(cd "$ROOT" && "$PY" -c 'import re;print(re.search(r"__version__ = .(.+?).$",open("nightlane/__init__.py").read(),re.M).group(1))' 2>/dev/null)"
VENV_BIN=""
if [ "$QUICK" = 1 ]; then
  record SKIP build "--quick: running from the source tree, nothing built"
  record SKIP twine "--quick"
  record SKIP venv "--quick"
else
  BUILD_PY="$PY"
  if ! "$PY" -m build --version >/dev/null 2>&1; then  # no `build` here: fetch it into a throwaway venv
    "$PY" -m venv "$T/buildenv" >"$T/logs/build.log" 2>&1 \
      && "$T/buildenv/bin/python" -m pip install -q build twine >>"$T/logs/build.log" 2>&1 \
      && BUILD_PY="$T/buildenv/bin/python"
  fi
  if (cd "$ROOT" && "$BUILD_PY" -m build --outdir "$T/dist" .) >>"$T/logs/build.log" 2>&1 \
     && ls "$T/dist"/*.whl >/dev/null 2>&1 && ls "$T/dist"/*.tar.gz >/dev/null 2>&1; then
    record PASS build "$(cd "$T/dist" && ls | tr '\n' ' ')"
  else
    record FAIL build "python -m build failed (needs the build package, or pip + network)"; tail_log "$T/logs/build.log"
  fi
  if ls "$T/dist"/*.whl >/dev/null 2>&1; then
    if "$BUILD_PY" -m twine --version >/dev/null 2>&1; then
      if "$BUILD_PY" -m twine check --strict "$T/dist"/* >"$T/logs/twine.log" 2>&1; then
        record PASS twine "twine check --strict"
      else
        record FAIL twine "twine check"; tail_log "$T/logs/twine.log"
      fi
    else
      record SKIP twine "twine is not installed (pip install twine to check the long description)"
    fi
    # nightlane has no dependencies: the wheel installs offline
    if "$PY" -m venv "$T/venv" >"$T/logs/venv.log" 2>&1 \
       && "$T/venv/bin/python" -m pip install -q --no-index "$T/dist"/*.whl >>"$T/logs/venv.log" 2>&1 \
       && [ -x "$T/venv/bin/nightlane" ]; then
      VENV_BIN="$T/venv/bin"
      record PASS venv "wheel installed in a fresh venv"
    else
      record FAIL venv "the wheel did not install in a fresh venv"; tail_log "$T/logs/venv.log"
    fi
  else
    record SKIP twine "no wheel"
    record FAIL venv "no wheel to install"
  fi
fi

# --- the PyPI page: README.md is the long description, and PyPI cannot follow a link into the repo ------------------
# a relative link ([text](docs/x.md)) is a dead link on pypi.org; a relative image shows as a broken picture there.
README_FILE="${RELEASE_CHECK_README:-$ROOT/README.md}"
PYPI_NOTE="$("$PY" - "$README_FILE" <<'PYEOF' 2>&1
import re, sys
s = open(sys.argv[1], encoding='utf-8').read()
s = re.sub(r'(?ms)^```.*?^```', '', s)  # code blocks are not links
rel = r'\((?!https?://|#|mailto:)([^)\s]+)\)'
links = re.findall(r'(?<!!)\[[^\]]*\]' + rel, s)
imgs = re.findall(r'!\[[^\]]*\]' + rel, s) + re.findall(r'<img[^>]*src="(?!https?://)([^"]+)"', s)
if links:
    print('%d relative link(s), dead on pypi.org: %s' % (len(links), ' '.join(links[:3])))
    sys.exit(1)
if imgs:
    print('%d relative image(s), broken on pypi.org: %s' % (len(imgs), ' '.join(imgs[:3])))
    sys.exit(1)
print('no relative links or images')
PYEOF
)"
if [ $? -eq 0 ]; then record PASS pypi-page "$PYPI_NOTE"; else record FAIL pypi-page "$PYPI_NOTE"; fi

# --- the clean environment every step runs in ---------------------------------------------------------------------
# env -i: nothing from this shell leaks in (no lane, no cmux/tmux tab, no API key, no real HOME)
BASE_PATH="$T/fakebin:/usr/local/bin:/usr/bin:/bin"
[ -d /opt/homebrew/bin ] && BASE_PATH="$BASE_PATH:/opt/homebrew/bin"
if [ -n "$NL_CMD" ]; then
  NL=($NL_CMD); EXTRA=()
elif [ "$QUICK" = 1 ]; then
  NL=("$PY" -m nightlane); EXTRA=("PYTHONPATH=$ROOT")
elif [ -n "$VENV_BIN" ]; then
  NL=("$VENV_BIN/nightlane"); EXTRA=(); BASE_PATH="$VENV_BIN:$BASE_PATH"
else
  NL=(); EXTRA=()
fi
clean() {  # clean <cmd...>: run with a temp HOME and state dir, in the current directory
  env -i HOME="$T/home" NIGHTLANE_STATE_DIR="$T/state" PATH="$BASE_PATH" LANG=en_US.UTF-8 LC_ALL=en_US.UTF-8 \
    TMPDIR="$T/work" TERM=dumb GIT_CONFIG_NOSYSTEM=1 ${EXTRA[@]+"${EXTRA[@]}"} "$@"
}

# a fake claude: answers --version and returns a fixed plan; never calls a model
cat >"$T/fakebin/claude" <<'EOF'
#!/bin/sh
case "$1" in --version) echo "0.0.0 (release-check fake)"; exit 0 ;; esac
cat <<'JSON'
{"type": "result", "is_error": false, "result": "# Add a hello function\n\nVerify-all: `python3 -c \"import app\"`\n\n## Units\n\n- [ ] U1 add hello() to app.py that returns \"hi\"\n  - verify: `python3 -c \"import app; assert app.hello() == 'hi'\"`\n"}
JSON
EOF
chmod +x "$T/fakebin/claude"

step() {  # step NAME CHECK-FUNCTION: runs it in $T/work, PASS/FAIL with its note
  local name="$1" fn="$2" note
  if [ ${#NL[@]} -eq 0 ]; then record FAIL "$name" "not run: nightlane did not install"; return; fi
  note="$(cd "$T/work" && "$fn" 2>&1 >"$T/logs/$name.log")"; local rc=$?
  note="${note##*$'\n'}"
  if [ $rc -eq 0 ]; then record PASS "$name" "$note"; else record FAIL "$name" "$note"; tail_log "$T/logs/$name.log"; fi
}
# each check: its stdout goes to the log, its last stderr line is the note; exit 0 = PASS
has() { grep -qF -- "$1" "$2" || { echo "missing in output: $1" >&2; return 1; }; }

c_version() {
  clean "${NL[@]}" --version >"$T/logs/v.out" 2>&1 || { echo "exit $?" >&2; return 1; }
  cat "$T/logs/v.out"
  if [ -n "$VERSION" ]; then has "nightlane $VERSION" "$T/logs/v.out" || return 1; fi
  head -n1 "$T/logs/v.out" >&2
}
c_help() {
  clean "${NL[@]}" help all >"$T/logs/h.out" 2>&1 || { echo "exit $?" >&2; return 1; }
  cat "$T/logs/h.out"
  for w in demo init doctor verify run report; do has "  $w" "$T/logs/h.out" || return 1; done
  echo "$(wc -l <"$T/logs/h.out" | tr -d ' ') lines" >&2
}
c_demo() {
  clean "${NL[@]}" demo --fast --no-open >"$T/logs/d.out" 2>&1 || { echo "exit $?" >&2; cat "$T/logs/d.out"; return 1; }
  cat "$T/logs/d.out"
  has "Done in" "$T/logs/d.out" || return 1
  grep -o 'Done in [^.]*' "$T/logs/d.out" | head -n1 >&2
}
make_toy() {
  rm -rf "$T/toy"; mkdir -p "$T/toy" && cd "$T/toy" || return 1
  clean git init -q -b main . && clean git config user.email release-check@example.invalid \
    && clean git config user.name "release check" && echo "print('hi')" >app.py && clean git add -A \
    && clean git commit -qm "first commit"
}
c_init_verify() {
  make_toy || { echo "could not make the toy repo" >&2; return 1; }
  clean "${NL[@]}" init --name toy || { echo "init exit $?" >&2; return 1; }
  [ -f .claude/plans/active/NIGHTLANE-toy.md ] || { echo "init wrote no goal file" >&2; return 1; }
  echo "def add(a, b): return a + b" >calc.py && clean git add calc.py && clean git commit -qm "feat: U1 add calc"
  local sha; sha="$(clean git rev-parse --short HEAD)"
  printf '# Toy goal\n\nVerify-all: `python3 -c "import calc"`\n\n## Units\n\n- [x] U1 add calc.py with add() — done: %s\n  - verify: `python3 -c "import calc"`\n- [x] U2 add a README\n  - verify: `test -f README.md`\n' "$sha" >goal.md
  clean git add goal.md && clean git commit -qm "goal"
  clean "${NL[@]}" verify goal.md >"$T/logs/vf.out" 2>&1; local rc=$?
  cat "$T/logs/vf.out"
  [ $rc -eq 1 ] || { echo "verify exit $rc, want 1 (one tick only claimed)" >&2; return 1; }
  has "VERIFIED U1" "$T/logs/vf.out" && has "CLAIMED  U2" "$T/logs/vf.out" && has "1/2 ticks proven" "$T/logs/vf.out" \
    || return 1
  echo "init wrote the goal; verify: U1 proven, U2 only claimed (exit 1)" >&2
}
c_doctor() {
  [ -d "$T/toy/.git" ] || make_toy || return 1
  cd "$T/toy" || return 1
  # a set API key stands in for a login (the fake claude is never asked anything here)
  clean ANTHROPIC_API_KEY=release-check-not-a-key "${NL[@]}" doctor --json >"$T/logs/dr.json" 2>"$T/logs/dr.err"
  cat "$T/logs/dr.json" "$T/logs/dr.err"
  ALLOWED_WARN="$ALLOWED_WARN" "$PY" - "$T/logs/dr.json" <<'PY'
import json, os, sys
try:
    with open(sys.argv[1]) as f:
        checks = json.load(f)
except ValueError as e:
    sys.exit(f'doctor --json is not JSON: {e}')
allowed = os.environ['ALLOWED_WARN'].split()
fails = [c['name'] for c in checks if c.get('status') == 'fail']
warns = [c['name'] for c in checks if c.get('status') == 'warn']
other = [w for w in warns if w not in allowed]
if fails or other:
    sys.exit('doctor: ' + ', '.join([f'{n} failed' for n in fails] + [f'{n} warned (not allowed)' for n in other]))
print(f"{len(checks)} checks, no failure" + (f"; allowed warnings: {', '.join(warns)}" if warns else ''),
      file=sys.stderr)
PY
}
c_dry_run() {
  make_toy || { echo "could not make the toy repo" >&2; return 1; }
  local before; before="$(clean git status --porcelain; clean git worktree list)"
  clean ANTHROPIC_API_KEY=release-check-not-a-key "${NL[@]}" "add a hello function" --dry-run </dev/null \
    >"$T/logs/dry.out" 2>&1; local rc=$?
  cat "$T/logs/dry.out"
  [ $rc -eq 0 ] || { echo "exit $rc" >&2; return 1; }
  has "planned by claude" "$T/logs/dry.out" && has "U1 add hello()" "$T/logs/dry.out" \
    && has "would run: nightlane run" "$T/logs/dry.out" && has "dry run: nothing written, nothing started" "$T/logs/dry.out" \
    || return 1
  [ "$before" = "$(clean git status --porcelain; clean git worktree list)" ] \
    || { echo "the dry run changed the repo" >&2; return 1; }
  echo "planned with the fake agent; nothing written" >&2
}

step version c_version
step help c_help
step demo c_demo
step init-verify c_init_verify
step doctor c_doctor
step dry-run c_dry_run

echo
echo "| step | result | note |"
echo "|---|---|---|"
for r in "${RESULTS[@]}"; do
  IFS='|' read -r s n m <<<"$r"
  echo "| $n | $s | $m |"
done
if [ "$FAILED" = 1 ]; then echo "release check: FAIL"; exit 1; fi
echo "release check: PASS"
