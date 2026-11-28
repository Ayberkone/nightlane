---
name: status
description: Show the autopilot lane of this session, or every lane with --all.
argument-hint: "[--all]"
allowed-tools: Bash(autopilot:*)
---

Run `autopilot status $ARGUMENTS` with the Bash tool and summarise the result in a few lines: the goal, the
cycle and deadline, units done/open, and anything that needs the user (owner questions, a stalled or quarantined
lane). If `autopilot` is not on PATH, tell the user to install it (`pipx install <autopilot repo>`).
