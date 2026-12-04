# Launch check: the posts against the 3.1.0 a stranger installs

Draft for the owner, nothing posted. Every claim in the posts is checked here against `nightlane==3.1.0` from PyPI
(what `pip install nightlane` gives a stranger on 2026-12-03), not against the development branch.

## Posting checklist (LinkedIn, an evening after the easy-verify release)

1. The release and the Action tag: post only after the release with easy-verify (`nightlane verify` with no argument, plain checklists) is on PyPI, and `git ls-remote --tags https://github.com/Ayberkone/nightlane 'v3*'` shows `v3` on that release's commit (since 4 Dec `v3` = `v3.1.1`, `6f172e8…`); the post asks people to try verify on their own agent's last run, which 3.1.1 reads only when the items have `U<n>` ids.
2. The numbers: if you have newer data, re-run `night_stats.py`, update [`facts.md`](facts.md), then both halves of [`linkedin.md`](linkedin.md); else post them as they are (dated 2026-12-03).
3. Attach `docs/assets/demo.gif` (1.29 MB, 1200×900) as the post's media; `docs/assets/dashboard.png` if the upload refuses it.
4. Paste the English post from [`linkedin.md`](linkedin.md) as is (plain text, no link in it); the Turkish half is the same post if you put that up too.
5. Right after posting, add the first comment from linkedin.md (the GitHub link + `pipx install nightlane && nightlane demo`), then stay an hour to answer.

## U1 Stranger install (2026-12-03)

How: a new venv and an empty temp `HOME`, `pip install nightlane==3.1.0`, `NIGHTLANE_CONFIG=/dev/null`, a clean
environment (`env -i`, so no terminal multiplexer or personal settings leak in), no `claude` on `PATH`. The toy repo
is the one in [`facts.md`](facts.md): two ticked units, U1 with only an empty commit `feat: U1 add a --dry-run flag`,
U2 with no commit. A second toy repo has the other suspicious ticks (one sha on two units, a commit that only edits
the goal file, a commit on another branch). Installed with `pip` into the venv instead of `pipx`, so nothing of the
machine's own install is touched; `pipx install nightlane` installs the same wheel.

| Command | Expected (the posts' words) | What 3.1.0 printed | OK/FIX |
|---|---|---|---|
| `pip install nightlane==3.1.0` | "Python 3.9+, no dependencies, MIT licensed" | installs on Python 3.15 and on the Mac's own Python 3.9.6; metadata `Requires-Python: >=3.9`, `License-Expression: MIT`, no `Requires-Dist` | OK |
| `nightlane --version` | the release the posts describe | `nightlane 3.1.0` | OK |
| `nightlane --help` | the short command list, `verify` in it | usage + 7 commands (`demo`, `init`, `plan`, `run`, `status`, `report`, `verify`), pointers to `help all`, `help words`, `doctor` | OK |
| `nightlane demo --no-open` | "plays a whole night on a toy repo in about 10 s. No agent, no account"; "one bad tick rejected"; "7 of 8 units proven by git, 1 waiting on a question" | `fix-rounding  U2 rejected by nightlane — verify: U2's verify command fails …`, then `3 lanes, 1 needs you … 7 of 8 units VERIFIED by git · 2 ready to land`, `Done in 11 s.` (12 s wall clock); no API key, no `claude` | OK |
| `nightlane verify GOAL.md` (toy repo) | "The agent ticked 2 of 2 tasks … Git could prove 1, and that 1 was an empty commit" | `✓ VERIFIED U1 … feat: U1 add a --dry-run flag`, `! suspicious: empty commit (touches no files)`, `✗ CLAIMED U2 (no sha on the line; add done: <sha>)`, `1/2 ticks proven by git, 1 only claimed, 1 suspicious`; exit code 1 | OK |
| `nightlane verify GOAL.md` (second toy repo) | "Empty commits and a commit reused for two tasks get flagged"; "one that only edits the task list"; "a sha that is not on your branch"; flags "without changing their status" | `! suspicious: same sha as U2` (and U1), `! suspicious: only touches the goal/progress files`, `! suspicious: not in HEAD's history`; all four stay VERIFIED, headline `4/4 ticks proven by git; every unit is done`, exit code 0 | OK (copy is right; see the note below) |
| `nightlane verify GOAL.md --run-verify --at-commit` | "`--run-verify` re-runs each unit's test command", "`--at-commit` at the unit's own commit" | same table plus `no verify: line, so nothing was run for this unit` on U1 | OK |
| `nightlane verify GOAL.md --json` / `--markdown` | "`--json` and `--markdown` are there for scripts", "the exit code is non-zero when something is only claimed" | a JSON object with `units[]`, `status`, `flags`; a Markdown table `### nightlane verify: 1/2 ticks proven by git`; both exit code 1 | OK |
| The GitHub Action's command, `python3 -m nightlane.gha` with the inputs `action.yml` passes (`AP_GOAL=GOAL.md`) | "The GitHub Action runs the same check on every PR, with no install step" | the same verify output, `::warning file=GOAL.md,title=CLAIMED U2::…`, outputs `ok=false verified=1 claimed=1 suspicious=1`, a `comment-file` and a `json-file`; exit code 1. The action runs the repo at its tag (`uses: Ayberkone/nightlane@v3`), not the PyPI wheel: that the tag resolves is checked in U2 | OK |
| `nightlane init` (README "By hand") | "wires the hooks into .claude/settings.local.json … and writes .claude/plans/active/NIGHTLANE-main.md + its PROGRESS file" | `nightlane is set up: hooks in .claude/settings.local.json, goal file .claude/plans/active/NIGHTLANE-main.md`, 8 hooks + the status line + permission rules listed; both files written | OK |
| `nightlane doctor` (README) | "read-only check of everything a lane needs, with a fix for each problem" | `1 problem(s), 2 warning(s)`: `✗ agent claude not found` with a `fix:` line; warnings for folder trust and no notifier, each with a `fix:`; exit code 1 (expected: no `claude` here) | OK |
| `nightlane help words` | README: "The same list in your terminal" | the word list (lane, goal file, unit, [P], cycle, progress file, VERIFIED, CLAIMED, rules gate, Verify-all, …) | OK |
| `nightlane status` / `nightlane report` (README "In the morning") | the morning report | `nothing running: no lane runs in this tab` / `no lanes ran in this window; start one: nightlane "<task>"` | OK |
| `nightlane accept GOAL.md U2 --sha deadbee` | README: "`accept` is refused when git does not have the commit" | `deadbee is not a commit in this repo; nothing changed.`; exit code 1 | OK |
| `nightlane accept GOAL.md U2 --sha <goal commit>` | "you checked a claimed unit: point it at its commit" | `U2 accepted … git proves it: VERIFIED.` (no word that this commit only edits the goal file; see the note below) | OK |
| `nightlane reject GOAL.md U1 --note "empty commit"` | "unticks the unit and writes why under it" | `U1 rejected: unticked, note added: "rejected 2026-12-03: empty commit".` | OK |
| `nightlane "add a --json flag" --dry-run` | README: "`--dry-run` shows the plan" (needs the `claude` CLI, the README says so) | `not started: claude not found — fix: install Claude Code …`; exit code 1. Not run with a real `claude` (lane rule) | OK |
| `nightlane ask --help` | show-hn/reddit: questions wait for you (`nightlane ask`) | usage `nightlane ask "<question>" [--option …] [--recommend N]` | OK |

Nothing in the posts disagrees with what 3.1.0 printed, so no copy changed in U1.

Notes for the skeptic's read (U4), code behaviour, not copy:
- A tick whose commit is not in HEAD's history, or only edits the goal file, is flagged but still counted:
  the second toy repo's headline says `4/4 ticks proven by git; every unit is done` with 4 suspicious ticks and
  exit code 0. The posts say "flagged", which is true; they must not say "proven" about a flagged tick.
- `nightlane accept` to a commit that only edits the goal file answers `git proves it: VERIFIED` without the
  suspicious note `verify` would print for the same commit.

## U2 Links and numbers (2026-12-03)

### Links

How: `curl -sL -o /dev/null -w '%{http_code}'` on every link in README.md and the four posts, plus the PyPI page
and the Action's tag. GitHub answers 200 for any `#anchor`, so each anchor was checked against the headings of the
file on `main` (`raw.githubusercontent.com`). Every link answers 200 and every anchor has its heading.

| Link | Where | What curl got (2026-12-03) | OK/FIX |
|---|---|---|---|
| https://code.claude.com/docs | README.md | 200 | OK |
| https://code.claude.com/docs/en/scheduled-tasks | README.md | 200 | OK |
| https://conductor.build | README.md | 200 | OK |
| https://ghuntley.com/ralph/ | README.md | 200 | OK |
| https://github.com/Ayberkone/nightlane | linkedin.md, reddit-claudeai.md, show-hn.md, x-thread.md | 200 | OK |
| https://github.com/Ayberkone/nightlane/blob/main/CHANGELOG.md | README.md | 200 | OK |
| https://github.com/Ayberkone/nightlane/blob/main/CONTRIBUTING.md | README.md | 200 | OK |
| https://github.com/Ayberkone/nightlane/blob/main/docs/guides/first-night.md | README.md | 200 | OK |
| https://github.com/Ayberkone/nightlane/blob/main/docs/guides/inbox.md | README.md | 200 | OK |
| https://github.com/Ayberkone/nightlane/blob/main/docs/guides/recovery.md | README.md | 200 | OK |
| https://github.com/Ayberkone/nightlane/blob/main/docs/guides/tabs.md | README.md | 200 | OK |
| https://github.com/Ayberkone/nightlane/blob/main/docs/how-it-works.md | README.md | 200 | OK |
| https://github.com/Ayberkone/nightlane/blob/main/docs/index.md | README.md | 200 | OK |
| https://github.com/Ayberkone/nightlane/blob/main/docs/reference/backends.md | README.md | 200 | OK |
| https://github.com/Ayberkone/nightlane/blob/main/docs/reference/backends.md#codex-cli---agent-codex | README.md | 200; main has the heading `### Codex CLI (--agent codex)` | OK |
| https://github.com/Ayberkone/nightlane/blob/main/docs/reference/claude-plugin.md | README.md | 200 | OK |
| https://github.com/Ayberkone/nightlane/blob/main/docs/reference/cli.md | README.md | 200 | OK |
| https://github.com/Ayberkone/nightlane/blob/main/docs/reference/cli.md#verify | README.md | 200; main has the heading `## Verify` | OK |
| https://github.com/Ayberkone/nightlane/blob/main/docs/reference/configuration.md | README.md | 200 | OK |
| https://github.com/Ayberkone/nightlane/blob/main/docs/reference/configuration.md#notifications | README.md | 200; main has the heading `## Notifications` | OK |
| https://github.com/Ayberkone/nightlane/blob/main/docs/reference/dashboard.md | README.md | 200 | OK |
| https://github.com/Ayberkone/nightlane/blob/main/docs/reference/github-action.md | README.md | 200 | OK |
| https://github.com/Ayberkone/nightlane/blob/main/docs/reference/goal-file.md | README.md | 200 | OK |
| https://github.com/Ayberkone/nightlane/blob/main/docs/reference/herdr-plugin.md | README.md | 200 | OK |
| https://github.com/Ayberkone/nightlane/blob/main/docs/reference/hooks.md | README.md | 200 | OK |
| https://github.com/Ayberkone/nightlane/blob/main/docs/reference/mcp.md | README.md | 200 | OK |
| https://github.com/Ayberkone/nightlane/blob/main/docs/reference/safety.md | README.md | 200 | OK |
| https://github.com/Ayberkone/nightlane/blob/main/docs/reference/sandbox.md | README.md | 200 | OK |
| https://github.com/Ayberkone/nightlane/blob/main/SECURITY.md | README.md | 200 | OK |
| https://github.com/herdrdev/herdr | README.md | 200 | OK |
| https://github.com/kunchenguid/firstmate | README.md | 200 | OK |
| https://github.com/smtg-ai/claude-squad | README.md | 200 | OK |
| https://raw.githubusercontent.com/Ayberkone/nightlane/main/docs/assets/demo.gif | README.md | 200, a GIF 1200×900, 1.29 MB | OK |
| https://pypi.org/project/nightlane/ | what `pipx install nightlane` reads | 200; the JSON API says latest 3.1.0, requires_python >=3.9, license MIT | OK |
| https://pypi.org/project/nightlane/3.1.0/ | the release the posts describe | 200 | OK |
| https://github.com/Ayberkone/nightlane/tree/v3 | `uses: Ayberkone/nightlane@v3` (docs/reference/github-action.md) | 200, but the tag `v3` is the v3.0.1 commit, not v3.1.0 (see below) | FIX (tag, Ask(manager)) |
| https://raw.githubusercontent.com/Ayberkone/nightlane/v3/action.yml | the same `uses:` line | 200; the action that `uses: Ayberkone/nightlane@v3` runs | OK |

**The Action's tag is behind the release.** `uses: Ayberkone/nightlane@v3` (docs/reference/github-action.md)
runs the code at the tag `v3`, and on 2026-12-03 `v3` is the v3.0.1 commit; `v3.1.0` is a different commit. On the
posts' own toy repo (facts.md: U1 has only an empty commit, U2 none) the two differ:

| Run on the facts.md toy repo | Headline | U1 |
|---|---|---|
| `python3 -m nightlane.gha` at the tag `v3` (v3.0.1) | `0/2 ticks proven by git, 2 only claimed` | `CLAIMED U1 (no sha on the line …)`: no match by commit subject, no empty-commit flag |
| `python3 -m nightlane.gha` at `v3.1.0` (= `nightlane verify` from PyPI) | `1/2 ticks proven by git, 1 only claimed, 1 suspicious` | `VERIFIED U1 … (matched by commit subject)`, `! suspicious: empty commit` |

On the second toy repo (one sha on two units, a goal-only commit, a commit on another branch) both give the same
four flags. So "The GitHub Action runs the same check on every PR" is not yet true for the posts' own example.
The copy stays: the fix is moving the tag (`v3` → the v3.1.0 commit), which this lane may not do (no tags). It is
on the Ask(manager) list in the progress file and is a must-do before posting.

### Numbers

How: every number in the four posts is read by `tests/test_launch_check_u2.py` and must be on facts.md; each
real-use number must sit next to its own word in the post ("80 lanes", "458 cycles", …) and match that row of
facts.md's table. facts.md's real-use table is the output of `night_stats.py` on 2026-12-03; this lane does not
read the owner's state dirs, so the numbers were not re-run here (the posting checklist in U3 says when to).

| Number | Posts | facts.md row | OK/FIX |
|---|---|---|---|
| 2 of 2 ticked, git proves 1, an empty commit | all four | toy run: `1/2 ticks proven by git, 1 only claimed, 1 suspicious` (U1 printed the same from 3.1.0) | OK |
| 80 lanes | all four | Lanes (one goal file each) 80 | OK |
| 458 cycles | all four | Cycles 458 | OK |
| 105.9 hours / lane-hours unattended | all four | Lane-hours of unattended run 105.9 | OK |
| 38 resume prompts never reached the terminal | all four | Stalls 38 | OK |
| 23 recovered on their own | all four | …recovered without the owner 23 | OK |
| the laptop slept 26 times | all four | Machine sleeps detected 26 | OK |
| 352 ticks with a commit in the same cycle | show-hn | Unit ticks claimed 352, …landed with a new commit 352 | OK |
| about 10 s (the demo) | all four | README's figure; 11 s measured (U1: `Done in 11 s.`) | OK |
| 7 of 8 units proven, 1 waiting on a question | show-hn | Demo result 7 of 8 (U1: `7 of 8 units VERIFIED by git`) | OK |
| three lanes | reddit | Lanes in the demo night 3 | OK |
| Python 3.9+ | all four | Other numbers: Python 3.9 (U1: `Requires-Python: >=3.9`, ran on 3.9.6) | OK |

No number in the posts is off, so no copy changed in U2.

## U4 A skeptic's read (2026-12-04)

How: each sentence of the English LinkedIn post, read as a stranger who has just run `pip install nightlane==3.1.0`
and asks "show me". A sentence stays when a U1 row (or the demo re-run on 2026-12-04 from the same 3.1.0 wheel, or a
facts.md row for the owner's own numbers) shows it; an opinion stays when it reads as one; anything else is cut or
rewritten. The Turkish half follows the English one sentence for sentence.

| Sentence (English post) | What shows it | Verdict |
|---|---|---|
| The agent ticked 2 of 2 tasks and said "done". | U1 row `nightlane verify GOAL.md` (toy repo): both units ticked | shown |
| Git could prove 1, and that 1 was an empty commit. | same row: `1/2 ticks proven by git`, `! suspicious: empty commit` | shown |
| That was a small test repo, but it is the problem in one line. | the toy repo of facts.md; says it is a test repo | shown |
| So I built nightlane, an open-source tool that checks what any agent did. | U1: the toy repo was made by hand, no nightlane lane ran on it, and verify still read it; PyPI says MIT | shown |
| nightlane verify reads the task list and git: each ticked task is VERIFIED (a real commit) or only CLAIMED. | U1 verify rows: `✓ VERIFIED U1 …`, `✗ CLAIMED U2 …` | shown |
| Empty commits and a commit reused for two tasks get flagged. | U1 second toy repo: `! suspicious: empty commit`, `! suspicious: same sha as U2` | shown (flagged, not "rejected": a flagged tick still counts, see Ask 2) |
| The GitHub Action runs the same check on every PR, with no install step. | U1 row `python3 -m nightlane.gha`; true at v3.1.0, not yet at the tag `v3` (U2, Ask 1) | shown once the tag moves: posting checklist line 1 |
| nightlane demo plays a whole night on a toy repo in about 10 s. | U1 demo row `Done in 11 s.`; re-run 2026-12-04: `Done in 11 s. 3 lanes ran through one night.` | shown |
| No agent, no account. | demo run with no `claude` on `PATH`, empty `HOME`, no key | shown |
| It can also run Claude Code for you overnight, one small task per cycle. | `nightlane --help` lists `run`; the demo plays it with a fake agent; facts.md: 80 lanes, 458 cycles on the owner's machine (no real `claude` in this lane, by rule) | shown (facts.md + demo) |
| A tick whose tests fail is rejected and goes back to the agent. | demo: `fix-rounding U2 rejected by nightlane — verify: U2's verify command fails at bc99948`, then `rules: U2 passed` at the next commit `dd359ea` | shown |
| My own use so far: 80 lanes, 458 cycles, 105.9 hours unattended. | facts.md real-use rows (U2 numbers table) | shown |
| The failures I counted weren't the AI: 38 times the resume prompt never reached the terminal (23 recovered on their own), and the laptop slept 26 times. | facts.md: stalls 38, recovered 23, sleeps 26; these are the failures night_stats.py counts | rewritten (was "Most of what broke wasn't the AI": nothing counts what the AI broke, so "most" was not shown) |
| I never hit a usage limit. | facts.md: usage limits hit and waited out 0 | new, shown |
| With autonomous agents, the hard part isn't intelligence. | opinion, reads as one | kept |
| It's accountability. | opinion, reads as one | kept |
| Try nightlane verify on your agent's last run and tell me what it caught, or what it got wrong. | a request, not a claim; added 4 Dec for the month's goal (outside users and their reports). Post after easy-verify lands, so a plain checklist without U ids is read too | new, shown |
| Python 3.9+, no dependencies, MIT licensed. | U1 install row: `Requires-Python: >=3.9`, no `Requires-Dist`, `License-Expression: MIT`; ran on 3.9.6 | shown |
| Link in the first comment. | linkedin.md first comment (U3) | shown |

Cut: "Usage limits, a stuck terminal tab or a sleeping laptop don't end the night." Nothing shows it: the 3.1.0 demo
has no usage limit, stall or sleep in it; facts.md has 0 usage limits hit, and 15 of the 38 stalls needed the
owner. The numbers sentence after it already says what happened, so the post loses no fact. The Turkish half lost
"Ne kullanım limiti, ne takılan bir terminal sekmesi ne de uyuyan laptop geceyi bitiriyor." the same way and says
"Hiç kullanım limitine takılmadım." where the English says "I never hit a usage limit."

### The other posts agree with linkedin.md

| Claim | linkedin.md | x-thread.md | show-hn.md | reddit-claudeai.md |
|---|---|---|---|---|
| the catch: 2 of 2 ticked, git proves 1, an empty commit | yes | yes | yes ("1/2 ticks proven by git, 1 only claimed, 1 suspicious") | yes |
| tagline "checks what any agent did" | yes | yes | yes | yes |
| verify: VERIFIED or only CLAIMED, flags not verdicts | yes | yes | yes | yes |
| the Action, same check, no install step | yes | yes | yes | yes |
| a failing tick is rejected and goes back | yes | yes | yes (demo paragraph) | yes |
| "don't end the night" | cut | cut | had "It waits out usage limits": rewritten to "It resends the prompt to a lane whose prompt never landed" (23 of 38 recovered) | cut |
| failures counted: 38 / 23 / 26, not the model | "The failures I counted weren't the AI" | "…weren't the model" | "The failures I counted were plumbing, not the model" | "…weren't Claude" |
| no usage limit hit | yes | yes | yes | yes |
| 80 lanes, 458 cycles, 105.9 hours | yes | yes | yes (lane-hours) | yes |
| demo in about 10 s, no API key | yes | yes | yes | yes |
| Python 3.9+, MIT | yes | yes | yes | yes |

### Ask(manager): code bugs a stranger can hit on 3.1.0

1. **The Action's tag `v3` is the v3.0.1 commit, not v3.1.0** (from U2). On the posts' own toy repo the Action says
   `0/2 ticks proven by git, 2 only claimed` with no empty-commit flag. Shown by:
   `git ls-remote --tags https://github.com/Ayberkone/nightlane 'v3*'` (`v3` ≠ `v3.1.0`). Fix: move `v3` to the
   v3.1.0 commit and push the tag. Blocks posting (checklist line 1).
2. **verify counts a flagged tick as proven and exits 0.** Three ticks, each flagged (one sha on two units, a
   commit not in HEAD's history): the headline is `✓ 3/3 ticks proven by git; every unit is done` and the exit code is 0, so a CI step on `nightlane verify` passes. Shown by (temp dir):
   ```
   git init -q -b main r && cd r && echo a>a && git add a && git commit -qm init
   echo b>b && git add b && git commit -qm "feat: U1 b" && S1=$(git rev-parse --short HEAD)
   git checkout -qb side && echo c>c && git add c && git commit -qm "feat: U3 c" && S3=$(git rev-parse --short HEAD) && git checkout -q main
   printf '# G\n\n- [x] U1 one\n  - done: %s\n- [x] U2 two\n  - done: %s\n- [x] U3 three\n  - done: %s\n' $S1 $S1 $S3 > GOAL.md
   git add GOAL.md && git commit -qm "chore: goal"; nightlane verify GOAL.md; echo "exit code $?"
   ```
   Fix (suggested): the headline says "N suspicious" before "every unit is done" (e.g. `3/3 ticks found in git,
   3 suspicious`), and a `--strict` flag (or the Action's default) makes a suspicious tick a non-zero exit code.
   The posts only say "flagged", which stays true either way.
3. **`nightlane accept` to a commit that only edits the goal file says `git proves it: VERIFIED`** with no word of
   the flag `verify` prints for the same commit. Shown by, in the repo above:
   `printf -- '- [ ] U4 four\n' >> GOAL.md && git commit -qam "chore: goal 2" && nightlane accept GOAL.md U4 --sha $(git rev-parse --short HEAD)`
   → `U4 accepted: its tick now points at … chore: goal 2 … git proves it: VERIFIED.`, and verify then says `4/4 ticks proven by git; every unit is done` with 4 suspicious. Fix: accept runs the same
   suspicious checks as verify and prints them (or refuses a goal-only commit without `--force`).

No other code bug turned up; the copy now claims nothing 3.1.0 or facts.md doesn't show.
