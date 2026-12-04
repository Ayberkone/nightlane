# Show HN draft

<!-- facts: docs/launch/facts.md -->
Draft for the owner, nothing posted. Every number is from [`facts.md`](facts.md) (dated there).

**Title** (≤ 80 chars):

> Show HN: Nightlane – checks what any agent did by reading git, not the chat

**URL:** https://github.com/Ayberkone/nightlane

**Text:**

I've been leaving Claude Code running overnight on goal files (a Markdown list of small units). What kept going wrong wasn't the model's coding. It was the gap between what the agent said and what git had: a ticked unit with no commit, an empty commit, the same commit given for two units.

nightlane checks what any agent did. `nightlane verify GOAL.md` reads the goal file and git and marks each ticked unit VERIFIED (a commit git can find) or only CLAIMED. It flags suspicious ticks without changing their status: an empty commit, a commit that only touches the goal or progress file, one sha on two units, a commit not on HEAD's history. `--run-verify` re-runs each unit's test command, `--json` and `--markdown` are there for scripts, and the exit code is non-zero when something is only claimed. The GitHub Action runs the same check on every PR, with no install step.

A small example, rebuilt by hand in a test repo: both units ticked; U1 has an empty commit, U2 has none. The output says "1/2 ticks proven by git, 1 only claimed, 1 suspicious".

`pipx install nightlane && nightlane demo` plays a night on a toy repo in about 10 s with a fake agent, no API key. One agent ticks a fix and says its test passes; nightlane runs the test, the tick is rejected, and the next cycle commits the real fix. The morning: 7 of 8 units proven by git, 1 waiting on a question for you.

The second half is a runner: nightlane can run Claude Code itself, one unit per cycle with a fresh context, each lane in its own git worktree. It resends the prompt to a lane whose prompt never landed, and asks you with `nightlane ask` instead of guessing. Each tick is checked in the lane's own repo; each cycle runs the tests the change touches, and all of them at the end.

Numbers from my own machine so far: 80 lanes, 458 cycles, 105.9 lane-hours unattended. The failures I counted were plumbing, not the model: 38 resume prompts never reached the terminal (23 recovered without me), and the laptop slept 26 times. I never hit a usage limit. In the cycles with a record, all 352 ticks had a commit in the same cycle. That says these lanes ran with the checks on, not that agents never over-claim.

It runs in herdr, tmux, cmux or headless. Python 3.9+, no runtime dependencies, MIT. A personal project, Claude Code first. I'd like to hear what an agent has claimed to you that this wouldn't catch.
