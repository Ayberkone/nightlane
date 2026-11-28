---
name: verify
description: Audit a goal file against git - each ticked unit VERIFIED by a real commit or only CLAIMED, plus suspicious ticks. Works on any repo, whoever ran the agent.
argument-hint: <goal.md> [--repo DIR] [--run-verify]
allowed-tools: Bash(autopilot verify:*)
---

Run `autopilot verify $ARGUMENTS` with the Bash tool. If no goal file was given, look for one (`AUTOPILOT-*.md`
under `.claude/plans/`, or a goal/plan file with `- [x] U<n>` checkboxes) and ask the user before picking.

Show the per-unit lines and the summary line. For every CLAIMED unit, say why in a few words (no sha, a sha git
doesn't know, a sha older than the goal file, or a failing verify command). Mention suspicious flags but don't
treat them as failures. `--run-verify` runs shell commands from the goal file; only pass it when the user asked.
