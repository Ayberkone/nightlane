# Show HN draft

**Title** (≤ 80 chars):

> Show HN: Nightlane – run coding agents overnight, wake up to commits, not claims

**URL:** https://github.com/Ayberkone/nightlane

**Text:**

I've been leaving Claude Code running overnight on goal files. The two things that kept going wrong weren't the model's coding ability. They were:

1. The agent says "done" and ticks the box, but nothing was committed (or the commit is something else entirely).
2. The night dies at 2 am: a usage limit, a stalled tab, the laptop going to sleep, or a loop on the same unit for hours.

nightlane (the command is `autopilot`) is the layer I built around that. You give it a Markdown goal file (units with ids, `after:` deps, `verify:` commands). It drives the agent one unit per cycle with a fresh context each time, and in the morning it prints a report that separates **VERIFIED** progress (a `done: <sha>` that git confirms) from **CLAIMED** progress (a tick with no commit behind it).

What it handles overnight:

- usage limits: parses the reset time and waits it out with jitter, never past your deadline
- stalls: a zero-token supervisor resumes a quiet lane with backoff and quarantines one that keeps restarting
- loops: 3 cycles with no commit, no tick and the same "Next:" stop the lane
- sleep: detected, timers shift instead of counting as a stall
- questions: `BLOCKED(owner)` units go to a needs-you inbox (and optionally Telegram)

It runs inside herdr, tmux or cmux, or headless (`claude -p` per cycle) for a Linux box, CI or cron. Python 3.9+ stdlib only, no runtime deps. MIT.

There's a 30-second demo with a fake agent, no API key needed: `pipx install nightlane && autopilot demo`. It makes two real commits, hits a fake usage limit, and ticks a third unit with a sha that doesn't exist, which the report flags.

If you already run agents some other way, `autopilot verify GOAL.md` just audits the ticks in a goal file against git (exit 1 if anything is only claimed), so it also works as a CI check.

It's a personal project, Claude Code first; Codex CLI and Gemini CLI run headless (`--agent codex`, `--agent gemini`). I'd love to hear what breaks for you overnight that this doesn't cover.
