# X / Bluesky thread draft

<!-- facts: docs/launch/facts.md -->
Draft for the owner, nothing posted. Every number is from [`facts.md`](facts.md). One post per block below, each under 280 characters (`tests/test_launch_copy_u3.py`). Attach `docs/assets/demo.gif` to the first post. No post numbers: a reply chain reads as a thread on its own.

## Posts

The agent ticked 2 of 2 tasks and said "done".

Git could prove 1, and that 1 was an empty commit.

nightlane checks what any agent did. Small test repo, real output.

[GIF: docs/assets/demo.gif]

---

`nightlane verify GOAL.md` reads the task list and git. Each ticked task is VERIFIED (a real commit) or only CLAIMED. It flags empty commits, a commit reused for two tasks, and a sha that is not on your branch.

---

The GitHub Action runs the same check on every PR. No dependencies, no install step, Linux and macOS runners.

Works on agents nightlane didn't run.

---

It can also run Claude Code overnight, one small task per cycle. A tick whose tests fail is rejected and goes back to the agent. Usage limits, a stuck tab or a sleeping laptop don't end the night.

---

My own use so far: 80 lanes, 458 cycles, 105.9 hours unattended. Most of what broke wasn't the model: 38 times the resume prompt never reached the terminal (23 recovered on their own), and the laptop slept 26 times.

---

Try it in about 10 s, no API key: a fake agent runs a night on a toy repo.

pipx install nightlane && nightlane demo

Python 3.9+, MIT, a personal project.
https://github.com/Ayberkone/nightlane
