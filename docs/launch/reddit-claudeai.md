# r/ClaudeAI draft

**Flair:** Built with Claude / Productivity (check the sub's current flair list)

**Title:** I made Claude Code prove its overnight work: ticks only count if git has the commit

**Body:**

If you've left Claude Code running on a long task overnight, you've probably woken up to "All units complete ✅" and found that one of them was never committed.

I built **nightlane** (the command is `autopilot`) to make unattended runs accountable:

- **Goal file → one unit per cycle.** Each cycle starts with a fresh context (`/clear`, or a fresh `claude -p` headless). The goal and progress files carry the state.
- **VERIFIED vs CLAIMED.** A tick counts only when its `done: <sha>` is a real commit. The morning report shows both columns side by side.
- **Survives the night.** It waits out usage limits (reset time parsed, plus jitter), resumes stalled tabs, stops loops, and handles laptop sleep.
- **Needs-you inbox.** `BLOCKED(owner): <question>` units are collected for you instead of being guessed.
- **Claude Code plugin.** It ships hooks plus `/autopilot:start`, `/autopilot:status`, `/autopilot:report` and `/autopilot:verify`. `autopilot init` keeps your existing hooks (it was tested next to a LifeOS/PAI-style setup).

Try it without an API key (about 12 s, fake agent, throwaway repo):

```
pipx install nightlane
autopilot demo
```

[GIF: docs/assets/demo.gif]

It runs in herdr, tmux, cmux, or headless. It's Python stdlib only and MIT licensed. Repo: https://github.com/Ayberkone/nightlane

It's a personal project (v3.0.0, MIT), and I'm especially interested in how you structure goal files for overnight runs.
