<!-- DRAFT for the owner. Nothing posted. Numbers: `python3 docs/launch/night_stats.py --state-dir <your state dir>`
     (it reads a temp copy and prints counts only). Re-run it right before posting and update facts.md, then this table. -->
<!-- facts: docs/launch/facts.md -->

# 3 nights of unattended agents: what broke

*Draft, nothing posted. All numbers are aggregates from the nightlane state dirs on one machine, taken on the date in [`facts.md`](facts.md). No goal names, repos or paths.*

nightlane checks what any agent did: a ticked unit counts only when git can see the commit. It also runs Claude Code sessions through goal files on their own, mostly at night, and that is where these numbers come from: a work project and nightlane itself, each lane with a goal file of small units, a deadline and a cycle budget.

| What | Count |
|---|---:|
| Nights with a lane running between 00:00 and 06:00 (at least) | 3 |
| Calendar days from first start to last finish (at least) | 5 |
| Lanes (one goal file each) | 80 |
| Lane-hours of unattended run | 105.9 |
| Cycles (one /clear + resume each) | 458 |
| Cycles with a per-cycle record | 452 |
| …of which git HEAD moved | 447 |
| Unit ticks the agent claimed (recorded cycles) | 352 |
| …of which landed in a cycle with a new commit | 352 |
| Usage limits hit and waited out | 0 |
| Stalls (resume prompt never reached the session) | 38 |
| …recovered without the owner | 23 |
| Quarantines | 0 |
| Resumes by command (owner or supervisor) | 30 |
| Supervisor hand-offs to a manager lane | 65 |
| Machine sleeps detected | 26 |
| Output tokens (recorded cycles) | 7,119,268 |
| How lanes ended | done 64, stopped by command 3, cycle budget 2, deadline 2, blocked on owner 1, other 3 (5 still running) |

Counts are summed across two state dirs. Nights and days overlap between them, so those two rows are a lower bound.

## What broke

**The prompt that never arrived (38 stalls, 23 recovered on their own).** The most common failure wasn't the model at all. nightlane clears the session and types the resume prompt into the terminal tab. Sometimes the prompt didn't land: the tab was asleep, a half-typed draft sat in the input, or a dialog had focus. The session just sat there. nightlane now checks that a new cycle actually started after it sends the prompt and retries if not; a supervisor with no model calls resumes a quiet lane and never types into a busy tab. The rest needed a resume by hand or by the supervisor (30 resumes by command in all). Before that check existed, a stuck tab meant a lost night.

**Sleep (26 times).** Laptops sleep. The supervisor notices a long gap between its ticks, shifts its quiet timers to now and sends no resumes that tick, so a wake-up doesn't look like a row of stalled lanes. A live lane also keeps the machine awake.

**Double endings that looked like stalls.** Another Stop hook blocked a reply, so the old session ended its cycle a second time, after the next resume prompt was already queued. nightlane started the next cycle twice, and the second start looked like a resume that never arrived. The fix was boring: a session that already ended its cycle can't end it again.

**The terminal backend is not reliable.** "Socket closed before reply", "Command timed out". The multiplexer's API fails now and then, at night too. Every backend call is failure-tolerant and hooks always exit cleanly, so a failed call doesn't kill the lane.

**Some things need a human (1 lane blocked on the owner).** When a lane can't go on without a decision, it says so and waits instead of guessing. A common case is an agent CLI that is not logged in: typing into that session does nothing useful. nightlane now checks the login before a lane starts and stops with one fix line (`nightlane doctor` shows the same check).

**Tests that expired inside their own run.** A test had a hardcoded deadline of the same morning the lane was running. It passed in the evening and failed the next morning. Rule since then: no absolute dates in tests, only an injected clock.

## What didn't break (this time)

- **Usage limits: 0 in this window.** nightlane waits out a usage limit and resumes after the reset. No lane hit one here, so this table can't show that part working, and I won't claim it from these numbers.
- **Quarantines: 0.** The supervisor quarantines a lane that keeps restarting. Nothing came close.

## CLAIMED vs VERIFIED

This is the part I care about. In the 452 cycles with a per-cycle record, the agent claimed 352 unit ticks, and all 352 landed in a cycle where git HEAD moved.

That number looks too clean, so two caveats:

1. These lanes ran with nightlane's own checks on: a tick whose tests fail is rejected and goes back to the agent. So the number says the checks held, not that agents never over-claim.
2. "HEAD moved in the same cycle" is the weak check. The strong one is `nightlane verify <goal.md>`: every ticked unit needs a commit git can find, and it flags an empty commit, one sha on two units, or a commit not on the branch.

What an over-claim looks like, in a small test repo anyone can rebuild: both units ticked; U1 has only an empty commit, U2 none.

```
✗ 1/2 ticks proven by git, 1 only claimed
✓ VERIFIED U1  c1b5db2 feat: U1 add a --dry-run flag  (matched by commit subject)
    ! suspicious: empty commit (touches no files)
✗ CLAIMED  U2  (no sha on the line; add `done: <sha>`)
```

The morning report says VERIFIED or CLAIMED next to each unit, and the GitHub Action does the same on every PR, so you don't have to trust the agent or me.

## Reproduce the numbers

```sh
python3 docs/launch/night_stats.py --state-dir ~/.nightlane/state        # a markdown table
python3 docs/launch/night_stats.py --state-dir ~/.nightlane/state --json # the raw counts
```

It copies the state dir to a temp dir and reads only the copy, so you can point it at a live run. It prints counts only.

---

*nightlane is a personal project, on PyPI, Claude Code first. Python 3.9+, MIT. It works with herdr, tmux, cmux or no terminal at all. Link: https://github.com/Ayberkone/nightlane*
