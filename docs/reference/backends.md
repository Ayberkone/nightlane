# Backends

[Docs home](../index.md) · [CLI](cli.md) · [Backends](backends.md) · [Hooks](hooks.md) · [Configuration](configuration.md) · [Goal file](goal-file.md) · [Dashboard](dashboard.md)

nightlane types into a terminal it doesn't own (cmux, tmux or herdr), or runs with no terminal at all (headless, or claude-bg: Claude Code's own background sessions, experimental). `nightlane run` picks one for you: `--backend`, then `NIGHTLANE_BACKEND`, then the terminal you are in, else headless. From a plain shell, `--backend tmux` starts a detached tmux session you can attach to.

## cmux

The original host. Run `claude` in a cmux tab and start the lane there (auto-detected from `$CMUX_SURFACE_ID`). The lane id is the surface id. The status pill, progress bar and log lines go to the cmux sidebar (`NIGHTLANE_CMUX_SIDEBAR=0` turns them off). The pill says `running`, or `checking` with what is checked (`checking · ticks`, `checking · final check`, `checking · review round 1`) while nightlane itself works on the lane and the agent's tab sits at an empty prompt. Typing is refused while your own draft sits in the prompt or the agent is busy. `cmux read-screen` is plain text, so Claude Code's dim placeholders in the empty prompt look like typed text: the `Try "…"` hint and the fixed hints ("Resend your message to try again", "Run /rewind to go back", "Press up to edit queued messages") are known by their words, and the suggested next prompt by the text `hook-subagent` recorded for the tab, or, without that hook, by finding it word for word in the tab's own last reply ([Hooks](hooks.md#hooks-added-by-a-later-version)).

**Where lane tabs open (`cmux_layout = "tile"`, the default).** Every lane opens as its own pane in its project's manager workspace (`<project> ★ talk here`), splitting the largest pane right when wide and down when tall; past `cmux_max_panes` (6) it opens as a tab in the lane pane with the fewest tabs. A project with no manager tab gives the lane its own workspace. See [Your tabs in cmux](../guides/tabs.md). The next paragraph is the `stack` layout.

**Where lane tabs open.** Started from a cmux tab, `nightlane run` opens the lane beside it: the first lane splits that tab to the right, later lanes open as new tabs in that right-hand pane ("split, then stack"). The pane is remembered per starting tab in `<state dir>/cmux_split.json`; if you close it, the next lane splits again. These lanes share the starting tab's workspace, so each gets its own sidebar pill (`nightlane:<tab name>`, no progress bar), its busy/idle state is read from its own screen, and closing it closes only its tab. When such a lane was later moved and its tab is the only one left in its workspace, closing it closes that workspace (cmux refuses to close a workspace's last tab); a workspace that holds any other tab, the manager or the lane's start tab is never closed.

Started from anywhere else (a plain shell, the supervisor), with `cmux_layout = "workspace"`, or when cmux refuses the split, the lane gets its own workspace in its project's group. The project is the main checkout of the lane's folder (worktrees of one repo count as one project; outside git, the folder itself), named by its folder name. The group is the one the starting tab is in, else the group with the project's name, else a new one (the starting tab becomes its header when it works in the same project) with a colour that stays the same for that project. An older cmux without these commands opens a loose tab, as before; `cmux_group = "off"` turns grouping off.

A cmux lane tab is named after its goal (`NIGHTLANE-fix-tabs.md` → "fix-tabs"; the branch is added when two lanes have the same goal name), with "<branch> · <goal file>" as the workspace description. `nightlane tabs` lists the open lane tabs by project and `nightlane tabs tidy` groups the loose ones (see [CLI](cli.md#lane-tabs-in-cmux)).
### cmux notifications (what cmux does, checked on build 113)

- `cmux notify --surface <tab> --title … --subtitle … --body … --json` posts on that tab (macOS banner, sidebar badge, ring around the pane; clicking the banner opens the tab) and prints `{"id": …, "surface_id": …, "workspace_id": …}`. `--desktop false` skips the macOS banner.
- `cmux list-notifications --json` prints a list of `{"id", "title", "subtitle", "body", "is_read", "created_at", "surface_id", "workspace_id", "tab_title"}`.
- A reply typed into a `--reply` banner is **not stored anywhere**: cmux pastes it into that tab and presses Return, then marks the notification read. No command gives the reply back, so nightlane does not use `--reply`.
- A line break in `--body` cuts the text at the first line, so nightlane joins lines with ` · `. A tab keeps one notification: a new one on the same tab replaces the one before.
- Only programs started inside a cmux tab can talk to cmux. From anywhere else (launchd, a plain Terminal) every call fails with `Access denied - only processes started inside cmux can connect`, and nightlane uses the usual desktop notification instead.
- What nightlane posts there, and how to turn it off: [configuration](configuration.md) (`[notify] cmux`).

## tmux

Run `claude` in a tmux pane and start the lane from there. The backend is auto-detected (`$CMUX_SURFACE_ID` → cmux, `$HERDR_ENV`+`$HERDR_PANE_ID` → herdr, `$TMUX` → tmux), or you can force it with `nightlane start <goal> --backend tmux`. The lane id is the pane id (`%3`). The lane records its tmux socket, so the supervisor (which runs outside tmux) reaches the same server. Typing is refused while your own draft sits in the prompt, the same as cmux. Busy and idle are read from `capture-pane`. tmux has no sidebar, so the pill is the pane option `@nightlane_status`. To show it, add this to `~/.tmux.conf`:

```tmux
set -g status-right '#{@nightlane_status}'
```

## herdr

[herdr](https://herdr.dev) keeps agents alive; nightlane makes them finish a goal and checks the proof. Run `claude` in a herdr pane and start the lane there (auto-detected, or `--backend herdr`). nightlane talks to herdr's socket API directly (`$HERDR_SOCKET_PATH`, which herdr sets in its panes, else `NIGHTLANE_HERDR_SOCKET`, else the socket of `$HERDR_SESSION`, else `~/.config/herdr/herdr.sock`). The lane id is the herdr pane id (`w1:p1`), and the lane records its socket so the supervisor reaches the same server.

From inside herdr, the [herdr plugin](herdr-plugin.md) starts the same lane from a popup (`nightlane.run`) and shows the status, report and verify output.

- **Busy, idle and attention come from herdr's own agent state** (`working` → busy, `blocked` → waiting for you, `idle`/`done` → ready), not from scraping the screen. Only when herdr can't classify a pane (`unknown`) does nightlane fall back to reading it.
- Prompts go through `agent.prompt`, which pastes with bracketed-paste and Enter as one submission. Typing is refused while your draft sits in the prompt, or while herdr reports `blocked` (an approval dialog is up).
- The pill is the pane title plus an `nightlane` token, set with `pane.report_metadata`.
- **The supervisor reacts at once.** Between ticks it keeps one `events.subscribe` connection open for `pane.agent_status_changed` on its live herdr lanes. When a lane pane turns `blocked`, `idle` or `done`, the next tick runs now (no sooner than `NIGHTLANE_SUP_KICK_GAP`, 5 s, after the last one) instead of up to a minute later. A `blocked` herdr lane is reported to you on that tick, without waiting for the quiet timer the other backends need, once per cycle and never typed into. An `idle` or `done` pane only brings the tick forward: the stall and chain rules are unchanged. If the server can't be reached, the supervisor just polls. Only the first herdr server with live lanes is watched; lanes on another one are polled.
- **A herdr that stops answering is named, like cmux and tmux.** When herdr's socket refuses connections or is gone mid-run, the lane log, `status` and the needs-you list say "herdr is not answering (Connection refused) — the lane waits; restart herdr or move the lane to --backend headless", not "draft or dialog". The lane waits for herdr without using up its stall retries, and goes on once herdr answers again.
- Note: a herdr pane id changes if you move the pane to another workspace. Keep a running lane's pane where it is.

## claude-bg (experimental)

Each cycle is a Claude Code background session (`claude --bg`, Claude Code 2.1 or newer) instead of a terminal tab. Nothing is ever typed into a terminal: the cycle prompt is an argument, so there is no paste wrapper, line cut or busy-tab refusal to get wrong.

```sh
nightlane run .claude/plans/active/NIGHTLANE-mygoal.md --backend claude-bg --worktree --for 8h
```

- **It is a headless lane underneath.** The runner, cycle rules, tick checks, review, deadline, budget, no-progress breaker, usage-limit wait, runner watchdog and morning report are the headless ones; the lane state says `via: claude-bg`. Only how a cycle runs differs.
- **One fresh session per cycle**, named `nl-<lane>-c<N>`, started with `claude --bg --name … --append-system-prompt <lane rules> --settings <json> -- "<prompt>"`. The settings pass `NIGHTLANE_LANE`, auto permission mode and no extra worktree isolation. A missing progress entry gets one nudge in the same session (`claude --resume <id> --bg`).
- **State comes from `claude agents --json`** every few seconds: working → wait; done → read the `NIGHTLANE:` line (on a line of its own) from `claude logs <id>`; failed → usage limit? wait for the reset : retry as a fresh session (3 times, then stalled); waiting for input → an alert with `claude attach <id>`, and after `NIGHTLANE_BG_WAIT_GRACE` (600 s) the session is stopped and the cycle retried fresh; stopped or gone → retried fresh.
- **Watching it:** `nightlane status`, `status --all` and the dashboard show `claude attach <id>` for the current session; Claude Code's agent view lists every cycle.
- **Stopping it:** `nightlane stop` also runs `claude stop <id>`.
- **Refused at start** (exit 2, nothing written) when `--agent` is not claude, `claude agents` is missing, or the folder is not trusted in Claude Code (`--worktree` trusts the new checkout for you).
- `NIGHTLANE_CLAUDE_BIN` points at another `claude` executable (tests and `nightlane demo --backend claude-bg` use a fake one).

## Headless (no terminal)

For a Linux server, CI, Docker or cron, skip the terminal entirely:

```sh
nightlane headless docs/NIGHTLANE-mygoal.md --for 8h --model sonnet --permission-mode acceptEdits
```

The runner stays in the foreground and starts a fresh `claude -p --output-format json` process for every cycle, so each cycle begins with a clean context just like `/clear`. The goal file, PROGRESS file, `NIGHTLANE: CONTINUE|DONE` marker, git-verified cycle facts, no-progress breaker, deadline and cycle budget all work the same as in a tab lane. `status --all`, `report` and the dashboard show the lane too.

- **Tokens and cost** come from the JSON result (`usage`, `total_cost_usd`).
- **Missing progress entry:** if a cycle ends without updating the progress file, the runner asks for it once in the same session (`--resume <session_id>`).
- **Usage limit:** the lane waits until the reset time (plus some jitter, never past the deadline) and then runs the same cycle again. A reset time that has already passed when the reply is read means "retry now".
- **Hard stops:** a spend, billing or auth error marks the lane blocked.
- **Crashes:** after 3 failed agent runs in a row the lane is marked stalled. Running the same command again continues it from where it stopped.
- **Runner watchdog:** if the runner process dies while the lane is live (a reboot, the OOM killer, a closed SSH session), the supervisor starts `nightlane headless <goal>` again after 2 quiet minutes, and the lane continues at the same cycle and deadline. A ctrl-c is respected: an interrupted lane is never restarted. Restarts count toward quarantine (more than 4 in 2 h), each one is logged as a `restart` event, and `NIGHTLANE_SUP_WATCHDOG=0` turns it off. The runner touches `<state>/<lane>.runner.hb` every few seconds, while an agent runs and also while it waits out a usage limit, sits paused or retries. A live pid therefore only counts with a fresh beat. A beat older than 2 × the grace on a pid that isn't an nightlane runner means the pid was reused after a reboot, so the lane is restarted. If the pid is still an nightlane runner, it is reported as *hung* (in the supervisor log and in `nightlane doctor`) and never restarted, so one lane can't end up with two agents. To have a supervisor after a reboot, install it as a service (below).
- **Keeping the machine awake:** `caffeinate -i` on macOS, `systemd-inhibit --what=idle:sleep` on Linux when systemd is there, until the lane's deadline.
- **When a tab's terminal is gone:** if the terminal program of a running tab lane (cmux, tmux or herdr) refuses connections or has no socket for 15 minutes, the supervisor stops that lane and starts the same goal headless in the same checkout, so that one checkout never has two agents. Closing the tab would need the terminal program that is down, so it finds the tab's agent by the tab id in its environment (for tmux and herdr also by the lane's server socket, as pane ids repeat across servers): when the agent is mid-turn, the move waits for the turn to end, at most until the lane's long-turn limit (`long_turn_min`) from the cycle's start; then it ends the tab's agent first (SIGTERM, SIGKILL on a later try) and moves only once that agent is gone. When no agent carries the tab id the lane moves at once. Only that tab's agent is ever ended, never another tab, the manager or a headless agent. The new lane goes on from the same cycle, with the same deadline, cycle and agent limits, token cap and permission mode (and model, when the lane recorded one). You get one message: "cmux stopped answering at HH:MM; <goal> carries on headless (pid N)", which says whether the tab's agent was ended or was already gone. Once the terminal answers again, the supervisor logs "cmux answers again" and clears its down record, and the finished-tab closer closes the moved tab (a tab you typed in stays open); `nightlane recover` leaves the moved lane alone. Once the terminal has answered for 10 minutes in a row, the moved lane comes back into a tab of its project's workspace (tiled under cmux): the headless runner leaves at its next cycle boundary (never mid-cycle), and only when no process of the lane is alive does the tab open with a fresh `claude` (same env and permission mode) and the usual resume prompt, so the checkout still never has two agents. You get one message: "cmux has answered since HH:MM; <goal> is back in a tab". If the tab does not open or its prompt does not come within 3 minutes, the tab's agent is ended, the lane goes on headless and that outage gets no second try. A lane that `nightlane run` started headless because the terminal did not answer (next item) comes into a tab the same way; one you started headless while the terminal answered is never moved into a tab. `[sup] move_back = off` keeps both kinds headless. The move to headless happens once per outage, never for a paused lane, and not when the terminal answers again before the 15 minutes are up. `[sup] fallback_after` (minutes, or `off`) changes the wait. cmux saying "Access denied" is different: cmux only talks to programs started inside one of its tabs, so a supervisor started elsewhere (launchd, a plain shell) cannot reach it. That never moves a lane; `supervisor status` and `doctor` say so and ask you to start the supervisor from a cmux tab.
- **When a tab does not open:** when `nightlane run` picks a tab backend (cmux, tmux or herdr) and it opens no tab because it does not answer ("Connection refused", no socket), `run` does not fail: it starts the lane headless with the same arguments in the same checkout and says so in one line ("cmux did not answer (…), so this lane runs headless and moves into a cmux tab once cmux answers again."). The lane records the tab it wants (backend, socket, workspace), and once that terminal has answered for 10 minutes in a row the supervisor brings it into a tab exactly as it brings back a moved lane. `--backend headless` typed in a tab of a terminal that does not answer gets the same record. A terminal that answers but opens no tab is a real error: `run` stops with `could not open a cmux tab: cmux answers but opened none`. A lane you start with `--backend headless` while the terminal answers, from a plain shell, or through `NIGHTLANE_BACKEND = headless` stays headless.
- **Control from any shell:** `NIGHTLANE_LANE=<lane> nightlane status|pause|unpause|stop`. The lane id (`headless-<goal>-<hash>`) is printed at start. `stop` also ends the running agent process.
- **Hooks still apply:** the agent runs with `NIGHTLANE_LANE` set, so hooks wired in the repo still enforce the subagent cap. The Stop hook leaves the lane to the runner.
- **Permissions:** `claude -p` can't answer permission prompts, so pick a `--permission-mode` you trust for that repo. `bypassPermissions` only belongs in a sandbox.
- **Another agent command:** `--agent-cmd` (or `NIGHTLANE_AGENT_CMD`) swaps `claude` for a wrapper. The command must accept `-p`, `--output-format json`, `--model`, `--resume` and `--append-system-prompt`.

### The supervisor as a service

The `ensure` hook starts the supervisor while lanes are live. A server, or a laptop that reboots overnight, should keep one running:

```sh
nightlane supervisor install-systemd     # Linux: writes ~/.config/systemd/user/nightlane-supervisor.service
systemctl --user daemon-reload && systemctl --user enable --now nightlane-supervisor.service
loginctl enable-linger "$USER"           # keep user services running while you are logged out
nightlane supervisor install-launchd     # macOS: writes ~/Library/LaunchAgents/dev.nightlane.supervisor.plist
```

Both only write the file and print the commands; nothing is enabled for you. The unit carries `PATH`, `NIGHTLANE_STATE_DIR` and `NIGHTLANE_CONFIG` from the shell you ran it in, so run it from the environment the lanes use. Sources: `systemd.service(5)`, `systemd.exec(5)` (`StandardOutput=append:`, systemd 240+), `systemd-inhibit(1)`, `loginctl(1)`.

Under cmux, don't use a launchd or systemd supervisor: cmux refuses programs started outside its tabs, so it could not watch or recover tab lanes. Use `nightlane supervisor install-shell` instead: it starts the supervisor from the first cmux tab that opens.

### Codex CLI (`--agent codex`)

```sh
nightlane run docs/NIGHTLANE-mygoal.md --backend headless --agent codex --for 8h --model gpt-5-codex
```

With `--agent codex`, each cycle runs `codex exec --json [--model M] --sandbox <mode> <rules + prompt>` instead of `claude -p`. Everything else works the same way: the goal and PROGRESS contract, the git-verified accounting, the breaker and budgets, the report and `verify`. The differences:

- **Rules:** Codex has no system-prompt flag, so the lane rules go in front of the cycle prompt.
- **Sandbox:** `codex exec` defaults to a read-only sandbox, where a lane can't commit, so nightlane passes `--sandbox workspace-write` unless you choose otherwise. `--permission-mode` maps as follows: `plan` → `read-only`, `acceptEdits`/`auto` → `workspace-write`, `bypassPermissions` → `--dangerously-bypass-approvals-and-sandbox` (sandbox only). A Codex sandbox name (`read-only`, `workspace-write`, `danger-full-access`) passes through unchanged.
- **Output:** the JSONL events give the session (`thread.started.thread_id`), the reply (the `agent_message` items) and tokens (`turn.completed.usage`: input, cached input, output). Codex reports no cost, so the lane's `$` stays empty.
- **Missing progress entry:** the follow-up turn uses `codex exec … resume <thread_id>`.
- **Usage limit:** a failed turn that says `hit your usage limit` parks the lane until `try again in …` / `try again at …` (else the 45-minute fallback), then runs the same cycle again. A limit is only detected in an error event, so an agent message that just mentions a limit doesn't count.
- **Command:** `--agent-cmd` or `NIGHTLANE_CODEX_CMD` (default `codex`). `NIGHTLANE_AGENT_CMD` stays Claude-only, so a Claude wrapper doesn't leak into a Codex lane.
- **Headless only:** tab lanes (cmux, tmux, herdr) are driven by Claude Code hooks, so `run --agent codex` asks for `--backend headless`.

Sources: the Codex non-interactive mode and CLI reference docs (developers.openai.com/codex/noninteractive, which now redirects to learn.chatgpt.com/docs/non-interactive-mode), read 2026-11-28. The adapter is tested against a fake `codex` that emits the documented events. It hasn't run against a real Codex account yet.

### Gemini CLI (`--agent gemini`)

```sh
nightlane run docs/NIGHTLANE-mygoal.md --backend headless --agent gemini --for 8h --permission-mode bypassPermissions
```

With `--agent gemini`, each cycle runs `gemini --output-format json --skip-trust [--model M] [--approval-mode <mode>] --prompt <rules + prompt>`. The contract, the git-verified accounting and the report are the same as for Claude Code. The differences:

- **Rules:** Gemini CLI has no append-system-prompt flag (`GEMINI_SYSTEM_MD` replaces the whole system prompt), so the lane rules go in front of the cycle prompt.
- **Trust:** in headless mode, Gemini CLI exits on a folder it doesn't trust. nightlane passes `--skip-trust`, which trusts the lane's repo for that one session.
- **Approvals:** `--permission-mode` maps to `--approval-mode`: `acceptEdits`/`auto` → `auto_edit`, `plan` → `plan`, `bypassPermissions` → `yolo`. A Gemini mode name (`default`, `auto_edit`, `yolo`, `plan`) passes through. With no `--permission-mode`, nightlane passes nothing and your Gemini settings and policies decide. A lane has to run `git commit`, so `auto_edit` alone isn't enough unless a policy allows the shell commands it needs. `yolo` belongs in a sandbox (Gemini's own `--sandbox`, a container, or a VM).
- **Output:** a successful run prints one JSON object on stdout: `session_id`, `response`, and `stats.models.<model>.tokens` (`input` = prompt − cached, `cached`, and `candidates` + `thoughts` as output). Gemini reports no cost.
- **Errors:** they arrive on **stderr** as `{session_id, error: {type, message, code}}`, with the code as the exit status. nightlane reads stderr for this agent and still copies it into `<lane>.agent.log`. Exit 41 (auth) parks the lane as blocked. Exit 53 (turn limit) and other errors count toward the stall breaker.
- **Quota:** a `TerminalQuotaError`/`RetryableQuotaError`, a 429, or "exhausted your capacity / daily quota" parks the lane until `quota will reset after 1h2m3s` (else the 45-minute fallback), then runs the same cycle again. Only error output counts, so a reply that merely mentions a quota doesn't trip it.
- **Missing progress entry:** the follow-up turn uses `--resume <session_id>`.
- **Command:** `--agent-cmd` or `NIGHTLANE_GEMINI_CMD` (default `gemini`). Like Codex, it is headless only.

Sources: Gemini CLI 0.71.1 (Homebrew): `gemini --help`, its bundled `docs/cli/headless.md`, `docs/cli/trusted-folders.md` and `docs/cli/cli-reference.md`, and the JSON formatter and quota-error classes in its bundle, read 2026-11-28. Tested against a fake `gemini` that prints the same shapes. One test runs the real `gemini` in an empty temp `HOME` and checks that its auth error parses as blocked. It hasn't run a real lane with credentials yet.

### Fallback agent (`--fallback-agent`)

```sh
nightlane run docs/NIGHTLANE-mygoal.md --backend headless --for 8h --permission-mode acceptEdits \
  --fallback-agent codex --fallback-model gpt-5-codex
```

When the main agent replies with a usage limit, a headless lane with a fallback doesn't park. It runs the **same cycle** again on the fallback adapter, with the same goal and PROGRESS files and the same rules, and it keeps using the fallback until the main agent's reset time (never past the deadline). Then the next cycle runs on the main agent again. Ticks still need `done: <sha>` that git confirms, so the proof doesn't depend on which agent did the work.

- **The fallback is limited too:** the lane waits until the sooner of the two resets.
- **The fallback is blocked** (auth, billing): it is switched off for this run (`fallback_off` in the state, with the reason), and the lane waits out the main limit as it would without one. Running the command again with `--fallback-agent` gives it another chance.
- **Models:** `--model` and a unit's `model:` tag are for the main agent. The fallback gets `--fallback-model`, or its own default.
- **What you see:** every cycle records the agent (and model) that ran it in the state's `cycles[]`. The report prints `agents: claude ×5 · codex ×2 (fallback)` when more than one agent ran, the dashboard says `on fallback codex until 03:00`, and the events log has the switch both ways.
- The supervisor's restart of a dead runner carries the fallback flags. Tab lanes keep their one agent, so `run --fallback-agent` asks for `--backend headless`.

