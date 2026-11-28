---
name: status
description: Show the nightlane lane of this session, or every lane with --all.
argument-hint: "[--all]"
allowed-tools: Bash(nightlane:*)
---

Run `nightlane status $ARGUMENTS` with the Bash tool and summarise the result in a few lines: the goal, the
cycle and deadline, units done/open, and anything that needs the user (owner questions, a stalled or quarantined
lane). If `nightlane` is not on PATH, tell the user to install it (`pipx install nightlane`).
