# Configuration

[Docs home](../index.md) · [CLI](cli.md) · [Backends](backends.md) · [Hooks](hooks.md) · [Configuration](configuration.md) · [Goal file](goal-file.md) · [Dashboard](dashboard.md)

Every setting is an environment variable. The same settings can live in `~/.nightlane/config.toml`, written lower-case without the `NIGHTLANE_` prefix; a `[section]` adds its name to the key (`[sup] silent = 3000` is `NIGHTLANE_SUP_SILENT`). A set environment variable always wins. `NIGHTLANE_CONFIG` points at another file. See [`examples/config.toml`](../../examples/config.toml). The test switches (`NIGHTLANE_NO_NOTIFY`, `_DRY_SPAWN`, `_SUP_NO_DAEMON`, `_SUP_FOREVER`, `_NO_CAFFEINATE`) are read from the environment only.

| Variable | Default | Meaning |
|---|---|---|
| `NIGHTLANE_STATE_DIR` | `~/.nightlane/state` (`$XDG_STATE_HOME/nightlane` on Linux when set) | Lane state `<surface>.json`, `.log`, `.events.jsonl`, `ratelimits.json`, `supervisor/` |
| `NIGHTLANE_DASHBOARD_DIR` | `~/.nightlane/dashboard` | Where `index.html`, `status.json` and `status.js` are written |
| `NIGHTLANE_DASHBOARD_TOKEN` | empty | Token for `nightlane dashboard --serve` (`[dashboard] token = "…"`); a non-loopback host without one gets a random token per run |
| `NIGHTLANE_CHAINS_ROOT` | empty (off) | Repo whose legacy `.claude/scripts/*/run-chain.sh` chains are shown under "Legacy chains" |
| `NIGHTLANE_WORKTREE_REPOS` | empty (off) | Sub-repos checked for legacy chain worktree commits |
| `NIGHTLANE_LANG` | `en` | `tr`: Turkish notifications, morning report and dashboard default (the dashboard toggle still switches) |
| `NIGHTLANE_CONFIG` | `~/.nightlane/config.toml` | The optional settings file |
| `NIGHTLANE_BACKEND` | auto-detect | `cmux`, `herdr` or `tmux`: the terminal hosting the tab lanes (headless lanes need none) |
| `NIGHTLANE_HERDR_SOCKET` | herdr's default | The herdr API socket when neither `$HERDR_SOCKET_PATH` nor the lane names one |
| `NIGHTLANE_AGENT_CMD` | `claude` | Headless: the agent command (shell words) run once per cycle |
| `NIGHTLANE_CODEX_CMD` | `codex` | Headless with `--agent codex`: the Codex command (shell words) |
| `NIGHTLANE_LANE_MAX_TOKENS` / `_MAX_COST` | unset | Default spend caps for every lane (`[lane] max_tokens`, `max_cost`); `--max-tokens` / `--max-cost` win. See [Safety → Spend caps](safety.md#spend-caps) |
| `NIGHTLANE_PROTECTED_BRANCHES` | `main master` | Branches (fnmatch globs, space/comma-separated; `none` = off) where `run` refuses a lane without `--worktree` unless `--allow-protected` (`protected_branches = ["main", "release/*"]`). See [Sandbox](sandbox.md#protected-branches) |
| `NIGHTLANE_HEADLESS_TIMEOUT` | `7200` | Headless: the longest one cycle's agent process may run, in seconds |
| `NIGHTLANE_HEADLESS_RETRY_WAIT` | `60` | Headless: seconds between retries of a failed agent run (multiplied by the attempt) |
| `NIGHTLANE_TMUX_SOCKET` / `NIGHTLANE_TMUX_SERVER` | tmux's default | The tmux server to talk to (`-S` path / `-L` name) when the lane didn't record one |
| `NIGHTLANE_GOAL_DIR` | `.claude/plans/active` | Goal folder named in the overnight nudge |
| `NIGHTLANE_TELEGRAM_ENV` | `~/.claude/secrets/telegram.env` | File with `TG_BOT_TOKEN` and `TG_CHAT_ID` (Telegram is on when it exists). See [Notifications](#notifications) |
| `NIGHTLANE_NO_NOTIFY` | unset | `1`: send nothing on any channel (tests) |
| `NIGHTLANE_CMUX_SIDEBAR` | on | `0`: no sidebar status pill, progress bar or log lines |
| `NIGHTLANE_NO_CAFFEINATE` | unset | `1`: don't keep the machine awake for a live lane (`caffeinate` on macOS, `systemd-inhibit` on Linux) |
| `NIGHTLANE_DRY_SPAWN` | unset | `1`: don't type into tabs or spawn processes (tests) |
| `NIGHTLANE_SUP_NO_DAEMON` | unset | `1`: `ensure` never starts the daemon (tests) |
| `NIGHTLANE_SUP_FOREVER` | unset | `1`: the `run` loop keeps going when no lane is live (launchd) |
| `NIGHTLANE_LAUNCHD_DIR` | `~/Library/LaunchAgents` | Target folder for `install-launchd` |
| `NIGHTLANE_SYSTEMD_DIR` | `$XDG_CONFIG_HOME/systemd/user` | Target folder for `install-systemd` |
| `NIGHTLANE_SUP_WATCHDOG` | `1` | `0`: the supervisor does not restart a live headless lane whose runner died |
| `NIGHTLANE_SUP_WATCHDOG_GRACE` | `120` | Seconds a dead runner's lane must be quiet before the watchdog restarts it; a live pid whose beat is older than 2 × this counts as dead when it isn't an nightlane runner (pid reuse) |
| `NIGHTLANE_SUP_KICK_GAP` | `5` | Seconds after a tick before an early one (a `supervisor kick`, or a herdr lane pane turning blocked/idle/done) may run |
| `NIGHTLANE_SUP_INTERVAL` | `60` | Tick seconds. A health check is `ok` within 3× this, `stale` within 10×, otherwise `down` |
| `NIGHTLANE_SUP_SILENT` / `_STALL_GRACE` | `3000` / `120` | A running lane silent this long gets its tab inspected; grace before resuming a stall |
| `NIGHTLANE_SUP_BACKOFF` / `_BACKOFF_CAP` | `180` / `3600` | Exponential full-jitter backoff between resumes |
| `NIGHTLANE_SUP_QUAR_WINDOW` / `_QUAR_MAX` | `7200` / `4` | More than MAX resumes or restarts in the window puts the lane in `quarantined` |
| `NIGHTLANE_SUP_JITTER_LO` / `_HI` | `60` / `180` | Extra wait after a usage-limit reset |
| `NIGHTLANE_SUP_SETTLE` / `_RECENT` | `240` / `21600` | Wait after a finish before acting on it; window for "recent" finishes (report) |
| `NIGHTLANE_SUP_START_WAIT`, `_SNAP_WAIT`, `_CLEAR_WAIT`, `_MGR_IDLE` | `300`, `8`, `6`, `900` | Waits when typing into tabs; manager-tab idle clear |

## Notifications

Lane finished, stalled, blocked, waiting on a usage limit, needing you, and the morning report: every message goes to every configured channel. Nothing is configured by default. One `[notify]` section in `~/.nightlane/config.toml` (or the `NIGHTLANE_NOTIFY_*` env vars):

```toml
[notify]
ntfy = "a-long-random-topic"        # NIGHTLANE_NOTIFY_NTFY: a topic on ntfy.sh, or a full URL for a self-hosted server
# ntfy_token = "tk_..."             # NIGHTLANE_NOTIFY_NTFY_TOKEN: bearer token for a protected topic
# webhook = "https://hooks.slack.com/services/..."   # NIGHTLANE_NOTIFY_WEBHOOK: one URL, or a list
# webhook_format = "auto"           # auto: a discord.com URL gets {"content": …}, anything else {"text": …}; or slack | discord
# desktop = true                    # NIGHTLANE_NOTIFY_DESKTOP: osascript on macOS, notify-send on Linux
# telegram_env = "~/.secrets/tg.env"   # NIGHTLANE_NOTIFY_TELEGRAM_ENV (NIGHTLANE_TELEGRAM_ENV still works)
# timeout = 10                      # NIGHTLANE_NOTIFY_TIMEOUT: seconds per HTTP call
```

- **ntfy** posts the text to the topic URL with a `Title: nightlane` header ([ntfy publish docs](https://docs.ntfy.sh/publish/)). On the public server anyone who knows the topic can read it, so pick a long random one.
- **webhook** posts JSON. `{"text": …}` is what Slack incoming webhooks (and Mattermost, Google Chat, and most generic receivers) take; Discord webhooks take `{"content": …}` (max 2000 chars).
- **desktop** passes the text as an argument (never spliced into a script), clipped to 240 chars.
- **Telegram** keeps its env file with `TG_BOT_TOKEN` and `TG_CHAT_ID`.

Everything is stdlib (`urllib`) and failure-tolerant: a channel that is down costs one failed delivery, never a hook. HTTP deliveries run in a detached child process, so a slow server can't hold up a cycle. `nightlane notify [TEXT]` sends a test message now and prints how each channel went (exit 1 if none is configured or one fails). `nightlane doctor` lists the configured channels without their tokens, topics or webhook paths. `nightlane report --notify` (alias `--telegram`) sends the report to all of them.
