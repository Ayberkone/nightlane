# Hooks

[Docs home](../index.md) · [CLI](cli.md) · [Backends](backends.md) · [Hooks](hooks.md) · [Configuration](configuration.md) · [Goal file](goal-file.md) · [Dashboard](dashboard.md)

All hooks read the Claude Code hook payload from stdin. They do nothing outside an nightlane tab and always exit 0. A missing or unknown cmux command degrades silently.

| Event | Command | Does |
|---|---|---|
| `UserPromptSubmit` | `hook-prompt` | Injects the cycle rules and counts the cycle. On a manual prompt it sends the overnight nudge. It ignores system or subagent turns (`<task-notification>`, `<system-reminder>`, `[SYSTEM NOTIFICATION`). It also clears `attention`. |
| `UserPromptSubmit` | `supervisor ensure` | Starts the supervisor daemon if a lane is live and no daemon is running. |
| `PreToolUse` `Agent\|Task\|Workflow` | `hook-agent` | Enforces the subagent cap per cycle and blocks Workflow fan-outs. |
| `PreToolUse` `Bash` | `hook-bash` | The never-push guard: denies `git push` in a live lane unless it was started with `--allow-push`. See [Safety](safety.md). |
| `PreToolUse` `SendMessage` | `hook-message` | Denies a cross-session message from a lane tab (it writes **Ask(manager):** in the progress file instead) and from a manager tab (it writes to the lane's goal file, or starts a new run). Such a message waits behind an accept dialog in the other tab, and a declined one is lost. A finished lane that receives a peer message is told to do nothing, and that message does not count as the owner typing, so the tab still closes. |
| `PostToolUse` `*` | `hook-tool` | Records the heartbeat and clears `attention`. |
| `Stop` | `hook-stop` | Reads `NIGHTLANE: CONTINUE` or `DONE`. Records cycle facts (sha, units, next) and tokens. Holds the cycle while background tasks still run. Applies the no-progress breaker. Schedules `/clear` and the resume prompt, or the summary, or finishes the lane. |
| `StopFailure` | `hook-stopfail` | `rate_limit` stores `limit.until`, parsed from the reset text (falls back to 45 min). Billing, auth or on-hold errors set the lane to `blocked` and send an alert. A server error is only logged. |
| `Notification` | `hook-notify` | Permission prompts, needs-input and elicitation set `attention` and send one notification line. Quota auto-resume stale or disabled becomes a `limit_*` attention. |

Every command is run as `nightlane <command>` (`nightlane init` writes the right absolute path, or `PYTHONPATH=… python3 -m nightlane` when the console script isn't on PATH). The older `python3 ~/nightlane/hooks/nightlane.py hook-*` form in `examples/claude-settings-hooks.json` still works.

`nightlane run` (and `examples/launch-lane.sh`) also exports `CLAUDE_CODE_RETRY_WATCHDOG=1` for the agent.

Hooks wired in the repo run for every Claude Code session there, not only lanes. Outside a lane they return at once, so they are safe to leave wired. They sit next to any hooks you already have (`nightlane init` appends, never reorders).

The [Claude Code plugin](claude-plugin.md) wires the same hooks through `nightlane plugin-hook <hook>`, which steps aside for any hook a settings file already wires, so `init` and the plugin can be used together without double-firing.
