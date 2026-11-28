# X / Bluesky thread draft

1/
Run coding agents overnight. Wake up to commits, not claims.

autopilot drives Claude Code through a goal file while you sleep, and in the morning tells you what git can prove got done, separately from what the agent only claims.

[GIF: docs/assets/demo.gif]

2/
The problem isn't the model's coding. It's that "✅ all done" sometimes has no commit behind it, and that a long run dies at 2 am to a usage limit, a stalled tab or a sleeping laptop.

3/
So a tick only counts with a `done: <sha>` that git confirms.
VERIFIED (git) vs CLAIMED (progress file), in the morning report, on the dashboard, and in `autopilot verify` for agents you ran some other way (exit 1 = something is only claimed, so it works in CI).

4/
Overnight it:
• waits out usage limits (parses the reset time, adds jitter)
• resumes stalled lanes, quarantines flappers
• stops no-progress loops
• handles sleep
• collects BLOCKED(owner) questions in a needs-you inbox

5/
Works with herdr, tmux, cmux, or headless (`claude -p` per cycle: Linux, CI, cron). Claude Code plugin included. Python 3.9+ stdlib, no deps, MIT.

30-second demo, no API key:
pipx install git+https://github.com/Ayberkone/nightlane && autopilot demo

https://github.com/Ayberkone/nightlane
