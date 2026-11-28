---
name: report
description: The autopilot morning report - what git proves, what is only claimed, and what needs the user.
argument-hint: "[--since 12h] [--lang en|tr]"
allowed-tools: Bash(autopilot:*)
---

Run `autopilot report $ARGUMENTS` with the Bash tool and show its output as is (it is already short). Then point
out, in one or two lines, any unit that is only CLAIMED (ticked without a commit git can find) and any owner
question waiting for the user. Don't send it anywhere (no `--telegram`) unless the user asked for that.
