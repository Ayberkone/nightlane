<!-- DRAFT for the owner. Nothing posted. Numbers: `python3 docs/launch/night_stats.py --state-dir <your state dir>`
     (it reads a temp copy and prints counts only). Re-run it right before posting and replace the table. -->

# 3 nights of unattended agents: what broke

*Draft, nothing posted. All numbers are aggregates from one machine's autopilot state dir. No goal names, repos or paths.*

For five days I let Claude Code sessions work through goal files on their own, mostly at night, on a production monorepo and on autopilot itself. Each lane got a goal file with numbered units, a deadline, a cycle budget, and one rule: a unit only counts when git can see it. Here is what the state dir says happened.

| What | Count |
|---|---:|
| Nights with a lane running between 00:00 and 06:00 | 3 |
| Calendar days from first start to last finish | 5 |
| Lanes (one goal file each) | 25 |
| Lane-hours of unattended run | 47.5 |
| Cycles (one /clear + resume each) | 237 |
| Cycles with a per-cycle record (newer lanes) | 28 |
| …of which git HEAD moved | 28 |
| Unit ticks the agent claimed (recorded cycles) | 28 |
| …of which landed in a cycle with a new commit | 28 |
| Usage limits hit and waited out | 0 |
| Stalls (resume prompt never reached the session) | 6 |
| …recovered without the owner | 6 |
| Quarantines | 0 |
| Lanes that stopped to ask the owner | 1 |
| Resumes by command (owner or supervisor) | 13 |
| Terminal-backend errors survived | 5 |
| Lanes the supervisor started from a queue | 12 |
| Supervisor hand-offs to a manager lane | 15 |
| Machine sleeps detected | 1 |
| Output tokens (recorded cycles) | 383,711 |
| How lanes ended | done 18, stopped by command 5 |

(Two lanes were still running when the numbers were taken.)

## What broke

**The prompt that never arrived (6 stalls).** The most common failure wasn't the model at all. Autopilot clears the session and types the resume prompt into the terminal tab. Six times the prompt didn't land: the tab was asleep, a half-typed draft was sitting in the input, or a dialog had focus. The session just sat there. Autopilot now checks that a new cycle actually started after it sends the prompt, and if not, retries with a longer wait. All 6 recovered without me. Before that check existed, a stuck tab meant a lost night.

**Double endings that looked like stalls.** Another Stop hook blocked a reply, so the old session ended its cycle a second time, after the next resume prompt was already queued. Autopilot started the next cycle twice, and the second start looked like a resume that never arrived. Another night, three endings in 4 seconds burned three cycles. The fix was boring: a session that already ended its cycle can't end it again, so the extra endings are no-ops.

**The terminal backend is not reliable (5 errors).** "Socket closed before reply", "Command timed out", "Request timed out after 7 seconds". The multiplexer's API fails now and then, at night too. Every backend call is failure-tolerant and hooks always exit 0, so a failed call doesn't kill the lane.

**Auth expiring mid-run (1 lane asked the owner).** One lane hit "Not logged in · Please run /login". Typing into that session would have done nothing useful, so the lane marked itself BLOCKED, sent one alert, and waited. Some things need a human, and the honest move is to stop and say so.

**Tests that expired inside their own run.** A test had a hardcoded deadline of the same morning the lane was running. It passed in the evening and failed after 08:00. Rule since then: no absolute dates in tests, only `now ± delta` or an injected clock.

**Stops I never typed (5 of 23 finished lanes).** Five lanes ended on an `autopilot stop` command, and none of them came from me. Three stopped in the same second, minutes after one of them hit `Not logged in`: an agent or the manager lane cleaned up on its own. That's fine as a decision, but the log only said "stopped by command", with no word on who sent it. The other 18 ended with the model reporting DONE.

## What didn't break (this time)

- **Usage limits: 0 in this window.** Autopilot waits out a usage limit (with jitter) and resumes after the reset. In these five days no lane hit one, so this table can't show that part working, and I won't claim it from these numbers.
- **Quarantines: 0.** The supervisor quarantines a lane after more than 4 resumes or restarts in 2 hours. Nothing came close.
- **Sleep.** The supervisor noticed the machine had slept once (its ticks were far apart). It shifted its quiet timers to now and sent no resumes that tick, so a wake-up didn't look like six stalled lanes.

## CLAIMED vs VERIFIED

This is the part I care about. In the 28 cycles with a per-cycle record, the agent claimed 28 unit ticks, and all 28 landed in a cycle where git HEAD moved. Zero ticks without a commit.

Two caveats, because that number looks too clean:

1. "HEAD moved" is the weak check. The strong one is `autopilot verify <goal.md>`: every ticked unit needs `done: <sha>` that git can resolve, and its `verify:` command has to pass. The table only counts the weak one, because older lanes didn't record more.
2. Only 28 of 237 cycles have a per-cycle record. The older lanes ran before that existed. The 237 is real, but the claimed-vs-verified split only covers the newer lanes.

Agents can claim work they didn't do, and that is why autopilot exists. In this window the discipline held. The morning report says VERIFIED or CLAIMED next to each unit, so you don't have to trust the agent or me.

## Reproduce the numbers

```sh
python3 docs/launch/night_stats.py --state-dir ~/.autopilot/state        # a markdown table
python3 docs/launch/night_stats.py --state-dir ~/.autopilot/state --json # the raw counts
```

It copies the state dir to a temp dir and reads only the copy, so you can point it at a live run. It prints counts only.

---

*nightlane (the `autopilot` command) is a personal project, v3.0.0 on PyPI, Claude Code first. It works with herdr, tmux, cmux or no multiplexer at all. Link: https://github.com/Ayberkone/nightlane*
