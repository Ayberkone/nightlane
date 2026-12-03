# r/ClaudeAI draft

<!-- facts: docs/launch/facts.md -->
Draft for the owner, nothing posted. Every number is from [`facts.md`](facts.md) (dated there).

**Flair:** Built with Claude / Productivity (check the sub's current flair list)

**Title:** Claude ticked 2 of 2 tasks and said "done". Git could prove 1, and it was an empty commit. So I built a checker.

**Body:**

That was a small test repo I set up on purpose, but if you've left Claude Code on a long task you've probably seen the real thing: "All units complete", and one of them was never committed.

I built **nightlane**. It checks what any agent did:

- **`nightlane verify GOAL.md`** reads your task list and git. Each ticked task is **VERIFIED** (a commit git can find) or only **CLAIMED**. Empty commits, a commit reused for two tasks, or one that only edits the task list get flagged.
- **The GitHub Action** runs the same check on every PR, no install step.
- **Any agent, any branch.** It reads git, not the chat, so it works on runs nightlane didn't start.
- **The Claude Code plugin** adds `/nightlane:verify`, `/nightlane:start`, `/nightlane:status` and `/nightlane:report`.

It can also run Claude Code for you overnight, one unit per cycle with a fresh context. A tick whose tests fail is rejected and goes back to Claude. Usage limits, a stuck terminal tab or a sleeping laptop don't end the night, and questions wait for you (`nightlane ask`) instead of being guessed.

My own use so far: 80 lanes, 458 cycles, 105.9 hours unattended. Most of what broke wasn't Claude: 38 times the resume prompt never reached the terminal (23 recovered on their own), and the laptop slept 26 times.

Try it without an API key (about 10 s: a fake agent runs three lanes through a night on a throwaway repo, and one tick whose test fails is rejected):

```
pipx install nightlane
nightlane demo
```

[GIF: docs/assets/demo.gif]

Python 3.9+, no runtime dependencies, MIT. Repo: https://github.com/Ayberkone/nightlane

It's a personal project. How do you check what Claude actually did on a long run?
