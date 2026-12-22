# How it works

[Docs home](index.md)

A **lane** is one agent working through one goal file, one unit per cycle, until the goal is done, the deadline passes or the cycle budget runs out. Each cycle starts from a clean context (`/clear` in a tab, a fresh `claude -p` process headless), reads the goal and PROGRESS files, does the next unit, commits, appends a progress block and ends with `NIGHTLANE: CONTINUE` or `NIGHTLANE: DONE`.

nightlane never trusts that last line on its own. After every cycle it asks git what actually happened: the new commits, the diffstat, and whether each `done: <sha>` tick names a commit that exists. That is the split you see everywhere: **VERIFIED (git)** vs **CLAIMED** (what the agent wrote).

```
 goal.md ──► cycle N ──► commit + tick + PROGRESS ──► Stop hook / runner
   ▲            (fresh context)                         │  git facts: commits, shas, diffstat
   │                                                    │  budget, deadline, no-progress breaker
   └──────────── /clear + RESUME prompt ◄───────────────┘
                     ▲
     supervisor (no model calls): stalls, usage limits, sleep, quarantine, chains, morning report
```

## The pieces

| Piece | File | Job |
|---|---|---|
| Lane runner | `nightlane/core.py` (`nightlane start…`) | One cycle does one unit of work in a fresh context. The Stop hook types `/clear` and then `NIGHTLANE RESUME …` back into the same cmux tab. It enforces a deadline, a cycle budget and a subagent cap per cycle. It also handles pause/unpause, the no-progress breaker (3 cycles with no commit, no tick and the same **Next:**), token accounting, the event timeline, attention and limit tracking, and the cmux sidebar pill. |
| Supervisor | `nightlane/supervisor.py` (`nightlane supervisor …`) | A background loop that makes no model calls. It resumes stalled lanes but never types into a tab that is busy or has a draft, and a lane whose run waits for a machine-wide test slot is never a stall or a long turn to it. It waits out usage limits (reset time + 60–180 s jitter) and pauses everything when two or more lanes hit a limit. It detects Mac sleep and quarantines a lane that restarts too often (>4 times in 2 h). It chains goals per tab, wakes a manager tab only when a decision is needed, writes a heartbeat, and sends the morning report once. Every 5 min it also ends the orphans (processes whose parent has exited) of a lane that ended over 10 min ago: SIGTERM, then SIGKILL. A process counts as the lane's only if its environment carries the lane's id, or the ended lane's tab id and it started before the lane ended. It never ends nightlane's own processes or a live tab's agent, and it tells the lane's manager what it ended. With `[sup] end_leftovers = off` it only reports them. |
| Goal parser | `nightlane/goalfile.py` | Unit ids, dependencies, blocked units, `done: <sha>` proof, the ready set, and the PROGRESS asks and next step. Used by the supervisor, the dashboard and the report. |
| Morning report | `nightlane/report.py` (`nightlane report`) | A verdict per lane. Commits, diffstat, units proven by git (by `done: <sha>` or by one commit whose subject starts with the unit id, like `feat: U4 …`) and tokens are labelled **VERIFIED (git)**. Ticks and the progress `Result:` are labelled **CLAIMED**. Also lists owner questions and the next step, in TR or EN, with a Telegram-sized version. |
| Dashboard | `nightlane/chain_status_page.py`, `dashboard_data.py`, `dashboard_page.py` (`nightlane dashboard`) | `index.html`, `status.json` and `status.js` in one folder. Works offline from `file://` and patches itself in place every 15 s. |
| Statusline tee | `nightlane/statusline.py` (`nightlane statusline`) | An optional statusLine command. It prints a short line and saves `rate_limits` to `<state>/ratelimits.json`, which the dashboard uses for its 5h/7d meters. The supervisor reads the same file: while the 7-day window is at or over `NIGHTLANE_SUP_WEEKLY_HOLD` (90 %) and its reset is still ahead, it holds the idle manager nudge until the reset, and the end and dated-wait wakes say that a restart now uses up the rest of the week. |


## What breaks overnight, and what nightlane does about it

| Failure | What nightlane does |
|---|---|
| The agent says "done" but nothing landed | Ticks only count with a `done: <sha>` that git confirms. The report and dashboard show unproven ticks separately. |
| The agent ticks a unit it did not really finish, or deletes a failing test | nightlane checks every tick itself: a real commit, a test with the code change, no test removed or skipped, the repo's linters, no secrets, the unit's `verify:` and Verify-all at that commit (a unit titled `(fail today)`, the regression tests written before the fix, must instead fail there by its tests failing, and pass by the time the last unit is ticked). A broken rule unticks the unit (`REJECTED(nightlane)`); twice blocks it (`BLOCKED(nightlane)`) and the lane goes on with the rest. |
| Nobody read the code before "done" | When every unit is ticked, a fresh agent with no memory of writing it reviews the whole diff. Every finding, a nit too, becomes an `R<n>` unit the lane must fix, and a round with only nits is not clean; at most 2 rounds, and a finding from the last round is still fixed before the lane can end. A lane is never DONE with a unit open: the agent saying DONE with work left is refused. A DONE whose reply or newest progress block mentions owner questions that were never asked is held once: one more cycle to `nightlane ask` them; the second DONE ends the lane and the hand-off quotes them as never asked, never `none`. |
| It loops on the same thing for hours | No-progress breaker: 3 cycles with no commit, no tick and the same **Next:** stops the lane. |
| Context fills up and quality drops | Every cycle starts from a clean context; the goal and PROGRESS files carry the state. |
| A usage limit hits at 3 am | The `StopFailure` hook (or the headless runner) records the reset time; the lane waits it out plus jitter, never past the deadline. Two lanes on a limit pause everything. |
| A reply dies on an API or proxy error (the internet dropped) | The failure is marked; the supervisor resumes the lane, or types "continue" into the manager tab (no `/clear`), 2 min after, once the tab's network path reaches the API again, with a backoff capped at 10 min. Billing, sign-in and usage-limit errors only alert. |
| Too many test suites at once (the reply waits for a test slot) | Every full Verify-all, `nightlane verify --suite` and a release's full suite (`scripts/release.sh`) takes one of a few machine-wide test slots (`[suite] slots`). A lane whose run waits for one says `waiting for a test slot, N ahead` in `status`, `status --all` and on the dashboard; the supervisor counts the wait as neither a stall nor a long turn and leaves it out of the reply's length. The start baseline runs apart from the reply, so the watchers go on while it waits. |
| The tab goes quiet (crash, dialog, lost prompt) | The supervisor checks quiet lanes, resumes with exponential backoff, never types over your draft or into a busy tab, and quarantines a lane that restarts more than 4 times in 2 h. |
| The laptop sleeps | Sleep is detected from the wall clock running ahead of the monotonic clock between ticks; timers shift by the time slept instead of counting as a stall. A reply that failed is tried again after its wait in awake time, on the first tick the Mac stays awake. `caffeinate` holds a live lane awake on macOS. |
| You type into a lane's tab | The lane pauses for you: nightlane types nothing into that tab until `nightlane unpause`, so your chat is not /cleared away. A nudge ("continue", "internet is back, continue": a nudge phrase with at most a short reason, 12 words in all) does not pause it: the lane carries on with its cycle, past its deadline with a fresh window. The same nudge typed into a lane your typing paused, with nothing else typed there since, unpauses it; a lane paused by `nightlane pause` stays paused. |
| It needs a decision from you | `BLOCKED(owner):` units and `**Ask:**` lines go to the needs-you inbox and the notifier; a lane with only blocked units is not restarted. Owner questions only written as prose ("two owner questions above", an "Owner inbox" table) get the lane one push to ask them, and the hand-off quotes any still unasked. |
| It burns through budget | Deadline, cycle cap and a subagent cap per cycle (Workflow fan-outs blocked); tokens and cost per cycle are recorded. |
| You wake up and don't know what happened | `nightlane report`: a verdict per lane, verified numbers, claimed results, owner questions, next step. A Telegram-sized version is sent once. |

## Landing a finished lane

A lane run with `--worktree` works on its own branch. When it is done, one command takes it into the branch it came from:

```sh
nightlane land fix-tabs             # or the goal file, or nightlane/fix-tabs
nightlane land a b c --dry-run       # what it would do, for three lanes, in that order
```

1. **It finds the base**: `--into`, else the goal's `Base:` line, else the branch the lane was made from. A lane that is still running is refused.
2. **It merges somewhere safe**: in a temporary worktree, never in your checkout. When the lane and the base both only added lines to `CHANGELOG.md` (or a file in config `land_union`), it keeps both; any other conflict stops and says `merge it by hand: git merge <branch>`.
3. **It leaves the lane's goal and progress files out** of the base and copies them to `~/.nightlane/state/landed/<repo>/` (config `land_archive`).
4. **It runs the goal's `Verify-all:`** on the merge. Only when that passes does the base move: a fast-forward of the checkout that has it (if that checkout has no uncommitted changes in files the merge touches; the supervisor's own uncommitted appends to the manager's hand-off file are set aside and appended again), or a guarded `git update-ref` when nothing has it checked out. Red tests: the base stays where it was, the failing lines are printed, and the merge is kept for you to look at.
5. **It moves the start copies out of your checkout**: the untracked goal and `-PROGRESS.md` that `run --worktree` copied from (in the main checkout, or the checkout that has the base) go to `start-copies/` in the archive folder, and so do those older landed lanes of the same repo left there, so `.claude/plans/active/` no longer shows landed work as open. A copy changed after its lane started still moves when it equals the archived copy or a committed version of that file; one that matches neither stays, and `land` names it. Nothing is deleted or overwritten, and nothing git tracks is moved. `--keep` skips this; config `land_tidy = 0` turns it off.
6. **It cleans up**: the lane's worktree and branch go (`git branch -d`) when nothing else would be lost; otherwise they stay and `land` names what is in them. `--keep` skips this, so the lane can be landed again later; its goal and progress files stay out of the base each time. `nightlane status --all` and the report then say `landed into <base> at <sha>`.
7. **It removes older landed worktrees**: the worktrees older lanes of the same repo left behind (merged by hand, landed before this step existed or with `--keep`) go too, but only when their branch is in the base (or the lane landed squashed and its branch has no commit since), no record of them is live or held (blocked, quarantined), no tab of them is open or unreadable, and nothing uncommitted is in them. A branch goes only with `git branch -d`, so a squash-landed lane's branch stays and `land` says so. `--keep` skips this; config `land_tidy = 0` turns it off. `nightlane land --tidy` runs steps 5 and 7 alone, for a repo with nothing to land.

`land` never pushes, never force-moves a branch, and never deletes a branch the base does not fully have. Every flag and exit code: [CLI → Land a finished lane](reference/cli.md#land-a-finished-lane).

See also: [CLI](reference/cli.md), [Backends](reference/backends.md), [Hooks](reference/hooks.md).
