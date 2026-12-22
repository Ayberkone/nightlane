# Hooks

[Docs home](../index.md) · [CLI](cli.md) · [Backends](backends.md) · [Hooks](hooks.md) · [Configuration](configuration.md) · [Goal file](goal-file.md) · [Dashboard](dashboard.md)

All hooks read the Claude Code hook payload from stdin. They do nothing outside an nightlane tab and always exit 0. A missing or unknown cmux command degrades silently.

| Event | Command | Does |
|---|---|---|
| `UserPromptSubmit` | `hook-prompt` | Injects the cycle rules and counts the cycle. On a manual prompt it sends the overnight nudge. It ignores system or subagent turns (`<task-notification>`, `<system-reminder>`, `[SYSTEM NOTIFICATION`). It also clears `attention`. |
| `UserPromptSubmit` | `supervisor ensure` | Starts the supervisor daemon if a lane is live and no daemon is running. |
| `PreToolUse` `Agent\|Task\|Workflow` | `hook-agent` | Enforces the subagent cap per cycle and blocks Workflow fan-outs. |
| `PreToolUse` `Bash` | `hook-bash` | The never-push guard: denies `git push` in a live lane unless it was started with `--allow-push`. See [Safety](safety.md). |
| `PreToolUse` `SendMessage` | `hook-message` | Denies a cross-session message from a lane tab (it writes **Ask(manager):** in the progress file instead) and from a manager tab to a lane's session (it writes to the lane's goal file, or starts a new run). A lane's session is one named after a lane's folder (a lane worktree, or the repo of a lane that is live or finished in the last 48 h), or a `uds:` address whose process works in one, or whose folder cannot be read. A manager may answer any other session: the owner's home session, another project's manager, its own subagents. Such a message waits behind an accept dialog in the other tab, and a declined one is lost. A finished lane that receives a peer message is told to do nothing, and that message does not count as the owner typing, so the tab still closes. |
| `PostToolUse` `*` | `hook-tool` | Records the heartbeat and clears `attention`. |
| `SubagentStop` | `hook-subagent` | Keeps the tab's prompt suggestion: the dim next prompt Claude Code shows in an empty input box after a reply. It comes from an untyped fork whose last message is one line (≤ 300 chars); a typed subagent is ignored. Other untyped forks look the same (the "while you were away" recap about 3 minutes after a reply, memory and summary passes) and nothing in the hook tells them apart, so every such line since the last sent prompt is kept (the newest 20), and the recap never pushes out the suggestion that is still on screen. The supervisor reads a prompt holding exactly one of those lines as empty, so the suggestion never holds a wake as your unsent text. `hook-prompt` forgets them once a prompt is sent. |
| `Stop` | `hook-stop` | Reads `NIGHTLANE: CONTINUE` or `DONE`. Records cycle facts (sha, units, next) and tokens. Holds the cycle while background tasks still run. Applies the no-progress breaker. Schedules `/clear` and the resume prompt, or the summary, or finishes the lane. |
| `StopFailure` | `hook-stopfail` | `rate_limit` stores `limit.until`, parsed from the reset text (falls back to 45 min). Billing, auth or on-hold errors set the lane to `blocked` and send an alert. A server or proxy error marks the failure (`stopfail` in the lane record; for a registered manager tab, `<state>/supervisor/mgrfail-<tab>.json`), and the supervisor resumes the tab once the API answers, counting only the time the Mac was awake (the mark stores the monotonic clock as `mono`). A tool use (`hook-tool`, `hook-agent`, `hook-bash`) clears the mark. |
| `Notification` | `hook-notify` | Permission prompts, needs-input and elicitation set `attention` and send one notification line. Quota auto-resume stale or disabled becomes a `limit_*` attention. |

Every command is run as `nightlane <command>` (`nightlane init` writes the right absolute path, or `PYTHONPATH=… python3 -m nightlane` when the console script isn't on PATH). The older `python3 ~/nightlane/hooks/nightlane.py hook-*` form in `examples/claude-settings-hooks.json` still works.

`nightlane run` (and `examples/launch-lane.sh`) also exports `CLAUDE_CODE_RETRY_WATCHDOG=1` for the agent.

Hooks wired in the repo run for every Claude Code session there, not only lanes. Outside a lane they return at once, so they are safe to leave wired. They sit next to any hooks you already have (`nightlane init` appends, never reorders).

## Hooks added by a later version

You run `nightlane init` once. When a later nightlane adds a hook (as `hook-subagent` was), a repo that is already wired gets it by itself: the `supervisor ensure` prompt hook, a lane start, `nightlane run` and `nightlane supervisor manager <tab>` each look at the repo's settings and add every hook of the table above that no settings file runs yet.

- **Where:** the project file that already holds nightlane's hooks, `.claude/settings.local.json` before `.claude/settings.json`. The new command is written the way that file calls the others (the same `nightlane` path).
- **How:** the same merge as `init`: your hooks and keys are kept in place, and one backup (`<file>.nightlane-bak-<time>`) is written first and kept out of git. A settings file git tracks is not topped up in your own checkout, so nothing there shows as modified or gets committed by a `git add -A` (`nightlane doctor` names the `nightlane init` that adds the hooks); in a worktree `nightlane run --worktree` made, it is marked skip-worktree first and then topped up, so the lane cannot commit it.
- **Said once:** `hooks: added hook-subagent to <path>` in the supervisor log (and the lane log on a lane start); `nightlane run` prints it as a `fixed:` line, and `run --dry-run` says `would add` and writes nothing.
- **Left alone:** a repo with no nightlane hooks; a repo where the plugin is enabled (it runs every hook); `~/.claude/settings.json`, also when `init --global` wired the hooks there (run `nightlane init --global` again); a hook that another settings file already runs (it would fire twice); a settings file that is not valid JSON. When nothing is missing nothing is written.

**Open sessions:** Claude Code watches its settings files and normally loads an edited hook without a restart. If `nightlane doctor` says the hook is wired but a tab's suggestion still holds wakes, restart that session. Until then the reply check below covers it.

**The reply check (no hook needed):** the hooks also record which session and transcript a tab runs (`<state>/suggestions/<tab>.session.json`; the supervisor removes a closed tab's files within the hour, and any no hook touched for two weeks). Text in a prompt that is found word for word in that tab's own last reply, with no prompt sent since, is read as the prompt suggestion, not as your draft: whole words at both ends, three words or more, same letters and case, spacing and line breaks aside. Anything else stays a draft: one changed word, a prompt sent after the reply, a reply whose last message is a tool call, or a reply of another session. The supervisor log says which rule cleared a text, once per text: `… is Claude Code's prompt suggestion, not unsent text (rule: found word for word in the tab's last reply, no prompt sent since)`.

The [Claude Code plugin](claude-plugin.md) wires the same hooks through `nightlane plugin-hook <hook>`, which steps aside for any hook a settings file already wires, so `init` and the plugin can be used together without double-firing.
