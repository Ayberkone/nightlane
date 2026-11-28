---
name: start
description: Start an autopilot lane in this session on a goal file, then do cycle 1. Use only when the user runs /autopilot:start.
argument-hint: <goal.md> [--for 8h | --until HH:MM] [--max-cycles N]
allowed-tools: Bash(autopilot:*)
disable-model-invocation: true
---

Start an autopilot lane in this session.

1. Run `autopilot start $ARGUMENTS` with the Bash tool from the project directory. If no goal file was given, ask
   the user for one (or suggest `autopilot init` to write a template) instead of guessing.
2. If the command is not found, stop and tell the user to install the CLI (`pipx install <autopilot repo>`), then
   run `autopilot doctor`.
3. On success, read the goal file it names and do cycle 1: ONE unit (the first unticked one that is ready),
   following the goal file's HARD RULES. Append the cycle's entry to the progress file, and end the reply with
   exactly one line `AUTOPILOT: CONTINUE` or `AUTOPILOT: DONE`.

The plugin's Stop hook takes over from there: it clears the context and starts the next cycle by itself.
