# How it works

[Docs home](index.md)

A **lane** is one agent working through one goal file, one unit per cycle, until the goal is done, the deadline passes or the cycle budget runs out. Each cycle starts from a clean context (`/clear` in a tab, a fresh `claude -p` process headless), reads the goal and PROGRESS files, does the next unit, commits, appends a progress block and ends with `AUTOPILOT: CONTINUE` or `AUTOPILOT: DONE`.

autopilot never trusts that last line on its own. After every cycle it asks git what actually happened: the new commits, the diffstat, and whether each `done: <sha>` tick names a commit that exists. That is the split you see everywhere: **VERIFIED (git)** vs **CLAIMED** (what the agent wrote).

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
| Lane runner | `autopilot/core.py` (`autopilot start…`) | One cycle does one unit of work in a fresh context. The Stop hook types `/clear` and then `AUTOPILOT RESUME …` back into the same cmux tab. It enforces a deadline, a cycle budget and a subagent cap per cycle. It also handles pause/unpause, the no-progress breaker (3 cycles with no commit, no tick and the same **Next:**), token accounting, the event timeline, attention and limit tracking, and the cmux sidebar pill. |
| Supervisor | `autopilot/supervisor.py` (`autopilot supervisor …`) | A background loop that makes no model calls. It resumes stalled lanes but never types into a tab that is busy or has a draft. It waits out usage limits (reset time + 60–180 s jitter) and pauses everything when two or more lanes hit a limit. It detects Mac sleep and quarantines a lane that restarts too often (>4 times in 2 h). It chains goals per tab, wakes a manager tab only when a decision is needed, writes a heartbeat, and sends the morning report once. |
| Goal parser | `autopilot/goalfile.py` | Unit ids, dependencies, blocked units, `done: <sha>` proof, the ready set, and the PROGRESS asks and next step. Used by the supervisor, the dashboard and the report. |
| Morning report | `autopilot/report.py` (`autopilot report`) | A verdict per lane. Commits, diffstat, units proven by sha and tokens are labelled **VERIFIED (git)**. Ticks and the progress `Result:` are labelled **CLAIMED**. Also lists owner questions and the next step, in TR or EN, with a Telegram-sized version. |
| Dashboard | `autopilot/chain_status_page.py`, `dashboard_data.py`, `dashboard_page.py` (`autopilot dashboard`) | `index.html`, `status.json` and `status.js` in one folder. Works offline from `file://` and patches itself in place every 15 s. |
| Statusline tee | `autopilot/statusline.py` (`autopilot statusline`) | An optional statusLine command. It prints a short line and saves `rate_limits` to `<state>/ratelimits.json`, which the dashboard uses for its 5h/7d meters. |


## What breaks overnight, and what autopilot does about it

| Failure | What autopilot does |
|---|---|
| The agent says "done" but nothing landed | Ticks only count with a `done: <sha>` that git confirms. The report and dashboard show unproven ticks separately. |
| It loops on the same thing for hours | No-progress breaker: 3 cycles with no commit, no tick and the same **Next:** stops the lane. |
| Context fills up and quality drops | Every cycle starts from a clean context; the goal and PROGRESS files carry the state. |
| A usage limit hits at 3 am | The `StopFailure` hook (or the headless runner) records the reset time; the lane waits it out plus jitter, never past the deadline. Two lanes on a limit pause everything. |
| The tab goes quiet (crash, dialog, lost prompt) | The supervisor checks quiet lanes, resumes with exponential backoff, never types over your draft or into a busy tab, and quarantines a lane that restarts more than 4 times in 2 h. |
| The laptop sleeps | Sleep is detected from tick gaps; timers shift instead of counting as a stall. `caffeinate` holds a live lane awake on macOS. |
| It needs a decision from you | `BLOCKED(owner):` units and `**Ask:**` lines go to the needs-you inbox and the notifier; a lane with only blocked units is not restarted. |
| It burns through budget | Deadline, cycle cap and a subagent cap per cycle (Workflow fan-outs blocked); tokens and cost per cycle are recorded. |
| You wake up and don't know what happened | `autopilot report`: a verdict per lane, verified numbers, claimed results, owner questions, next step. A Telegram-sized version is sent once. |

See also: [CLI](reference/cli.md), [Backends](reference/backends.md), [Hooks](reference/hooks.md).
