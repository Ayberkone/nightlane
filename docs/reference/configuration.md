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
| `NIGHTLANE_LANE_MAX_WEEKLY` | unset (off) | Stop a lane before a cycle once the 7-day usage window is at this percentage (`[lane] max_weekly`); `--max-weekly` wins. Needs the statusline tee. See [Safety → Weekly quota cap](safety.md#weekly-quota-cap) |
| `NIGHTLANE_PROTECTED_BRANCHES` | `main master` | Branches (fnmatch globs, space/comma-separated; `none` = off) where `run` refuses a lane without `--worktree` unless `--allow-protected` (`protected_branches = ["main", "release/*"]`). See [Sandbox](sandbox.md#protected-branches) |
| `NIGHTLANE_BASELINE` | on | When a lane starts (not when it continues), run the goal's `Verify-all:` once in the background on the starting commit, to learn which tests already fail and how long the run takes. `baseline = "off"` (or `--no-baseline` on `run`, `start`, `headless`) skips it |
| `NIGHTLANE_BASELINE_TIMEOUT` | `20` | Minutes (or a duration like `45m`, `1h`) that start-of-lane test run may take before it is stopped |
| `NIGHTLANE_LANE_CHECKS` | `picked` | Between cycles the rules gate runs only the test modules the cycle's change touches (changed tests, tests that import a changed module, tests that read a changed docs file); anything it cannot be sure of (a test helper, runner config, another non-Python file, a Verify-all that is not one plain `unittest discover` / `pytest` command) runs the whole Verify-all. The whole Verify-all also runs when no unit is left open and before a headless lane finishes DONE (when its last full run is older than its last commit). `[lane] checks = "full"` runs the whole Verify-all every time. See [CLI → the rules gate](cli.md#picked-tests) |
| `NIGHTLANE_LANE_FULL_CHECKS_EVERY` | `5` | Every Nth gate check runs the whole Verify-all even when picking (`[lane] full_checks_every = 3`; `1` = always) |
| `NIGHTLANE_SUITE_SLOTS` | cpu count / 6 (at least 1) | How many full test suites may run at once on this machine. Every whole Verify-all nightlane runs (the start baseline, the gate's full check, the final run, `land`'s check) and `nightlane verify <goal> --suite` waits for a free slot first and says `waiting for a test slot, N ahead`; first come, first served. The slots live in `~/.nightlane/slots/suite` for the whole machine, whatever the state folder (`NIGHTLANE_SUITE_SLOTS_DIR` moves it). `[suite] slots = 3`; `0` or `off` = no cap |
| `NIGHTLANE_LANE_REVIEW` | on | When every unit is ticked, one review in a fresh context reads the whole diff before the lane is done; must-fix findings become `R<n>` units, at most 2 rounds. `[lane] review = "off"` (or `--no-review` on `run`, `start`, `headless`) skips it |
| `NIGHTLANE_LANE_REVIEW_AGENT` / `_REVIEW_MODEL` | the lane's | Who reviews (`[lane] review_agent = "codex"`, `review_model`); `--review-agent` (headless only) / `--review-model` win |
| `NIGHTLANE_LAND_UNION` | `CHANGELOG.md` | Files (paths from the repo root, space/comma-separated) where `nightlane land` resolves a conflict in which both sides only added lines by keeping both, the base's lines first (`land_union = ["CHANGELOG.md", "NOTES.md"]`). See [CLI → Land a finished lane](cli.md#land-a-finished-lane) |
| `NIGHTLANE_LAND_ARCHIVE` | `<state dir>/landed/<repo name>/` | Folder where `nightlane land` copies a landed lane's goal and progress files, which it leaves out of the base (`land_archive = "docs/private/lanes"`; relative to the repo root, or absolute). See [CLI → Land a finished lane](cli.md#land-a-finished-lane) |
| `NIGHTLANE_HEADLESS_TIMEOUT` | `7200` | Headless: the longest one cycle's agent process may run, in seconds |
| `NIGHTLANE_HEADLESS_RETRY_WAIT` | `60` | Headless: seconds between retries of a failed agent run (multiplied by the attempt) |
| `NIGHTLANE_TMUX_SOCKET` / `NIGHTLANE_TMUX_SERVER` | tmux's default | The tmux server to talk to (`-S` path / `-L` name) when the lane didn't record one |
| `NIGHTLANE_GOAL_DIR` | `.claude/plans/active` | Goal folder named in the overnight nudge |
| `NIGHTLANE_TELEGRAM_ENV` | `~/.claude/secrets/telegram.env` | File with `TG_BOT_TOKEN` and `TG_CHAT_ID` (Telegram is on when it exists). See [Notifications](#notifications) |
| `NIGHTLANE_NO_NOTIFY` | unset | `1`: send nothing on any channel (tests) |
| `NIGHTLANE_CMUX_SIDEBAR` | on | `0`: no sidebar status pill, progress bar or log lines |
| `NIGHTLANE_CMUX_LAYOUT` | `tile` | The default is `tile`: every lane of a project opens as its own pane in that project's manager workspace, tiled as a grid; `stack` (the old `split`): a lane opens beside the tab it was started from, then new tabs in that pane. `workspace`: every lane gets its own sidebar item. See [Your tabs in cmux](../guides/tabs.md) |
| `NIGHTLANE_CMUX_MAX_PANES` | `6` | `tile`: lane panes per manager workspace; past it a new lane opens as a tab in the lane pane with the fewest tabs (`cmux_max_panes = 8`) |
| `NIGHTLANE_CMUX_HOME` | `auto` | `off`: the supervisor leaves the manager's workspace alone (no `<project> ★ talk here` name, live description, group order or pin) |
| `NIGHTLANE_CMUX_GROUP` | `auto` | `auto`: a lane with its own cmux workspace joins its project's workspace group. `off`: loose tabs, no group calls |
| `NIGHTLANE_NO_CAFFEINATE` | unset | `1`: don't keep the machine awake for a live lane (`caffeinate` on macOS, `systemd-inhibit` on Linux) |
| `NIGHTLANE_DRY_SPAWN` | unset | `1`: don't type into tabs or spawn processes (tests) |
| `NIGHTLANE_SUP_NO_DAEMON` | unset | `1`: `ensure` never starts the daemon (tests) |
| `NIGHTLANE_SUP_FOREVER` | unset | `1`: the `run` loop keeps going when no lane is live (launchd) |
| `NIGHTLANE_LAUNCHD_DIR` | `~/Library/LaunchAgents` | Target folder for `install-launchd` |
| `NIGHTLANE_SYSTEMD_DIR` | `$XDG_CONFIG_HOME/systemd/user` | Target folder for `install-systemd` |
| `NIGHTLANE_SUP_WATCHDOG` | `1` | `0`: the supervisor does not restart a live headless lane whose runner died |
| `NIGHTLANE_SUP_FALLBACK_AFTER` | `15` | Minutes a tab lane's terminal program (cmux, tmux, herdr) may stay unreachable before the supervisor moves the running lane to headless; `off` (or `0`) never moves it. In the config file: `[sup] fallback_after` |
| `NIGHTLANE_SUP_WATCHDOG_GRACE` | `120` | Seconds a dead runner's lane must be quiet before the watchdog restarts it; a live pid whose beat is older than 2 × this counts as dead when it isn't an nightlane runner (pid reuse) |
| `NIGHTLANE_SUP_KICK_GAP` | `5` | Seconds after a tick before an early one (a `supervisor kick`, or a herdr lane pane turning blocked/idle/done) may run |
| `NIGHTLANE_SUP_INTERVAL` | `60` | Tick seconds. A health check is `ok` within 3× this, `stale` within 10×, otherwise `down` |
| `NIGHTLANE_SUP_SILENT` / `_STALL_GRACE` | `3000` / `120` | A running lane silent this long gets its tab inspected; grace before resuming a stall |
| `NIGHTLANE_LONG_TURN_MIN` / `NIGHTLANE_LONG_TURN_REPEAT` | `30` / `7200` | Minutes a tab lane may stay inside one reply (the working footer, or Claude Code's `Waiting for background work`) before the supervisor marks it `stuck in one reply` (`long_turn_min = 45`): it is never typed into or given up on, you get one alert saying so (again at most every REPEAT seconds), and `nightlane status`, the dashboard and the morning report show it. The mark clears when the reply ends |
| `NIGHTLANE_API_DOWN_MIN` | `5` | Minutes a lane's reply may sit in Claude Code's API retry loop (requests with no answer) before the supervisor sends one alert for all lanes that cannot reach the API (`api_down_min = 10`). It names them and the link that is down, probed on the path the lane's agent uses: the proxy does not answer, the proxy answers but cannot reach the API host (its upstream or DNS), the API host does not resolve, or does not answer. One more note says when the API answers again. The proxy is taken from the agent's `HTTPS_PROXY` / `ALL_PROXY` (no user or password is kept) |
| `NIGHTLANE_LONG_TURN_SUITES` | `2` | A lane whose start baseline measured its Verify-all gets a long-turn limit of at least this many times that suite's length (a healthy cycle runs the suite, and a rerun, inside one reply); `long_turn_min` stays the floor. The hard cap is 3 × the lane's limit unless `long_turn_cap_min` is set |
| `NIGHTLANE_LONG_TURN_CAP_MIN` | 3 × `long_turn_min` | While a command inside that reply (tests, a build) keeps using CPU, the lane is not stuck: there is no alert, and `nightlane status`, `nightlane supervisor status`, the dashboard and the morning report say `running tests for N min` (or `running make for N min`). The alert comes as above once the command goes idle or ends while the reply still runs, and always after this many minutes (`long_turn_cap_min = 120`), so a hung test still surfaces. The lane's processes are read with `ps` for cmux tabs, `claude-bg` sessions and headless lanes; other backends alert as before |
| `NIGHTLANE_DEFER_CAP` | `1200` | Seconds a cycle end may wait for the cycle's background tasks before it goes ahead anyway (`defer_cap = 900`) |
| `NIGHTLANE_DEFER_STOPS` | `2` | How many Stops in a row may wait for background tasks; the next Stop ends the cycle even inside `NIGHTLANE_DEFER_CAP` (`defer_stops = 3`; `0` = never wait) |
| `NIGHTLANE_DEFER_STALL` | `600` | Seconds a background task's output file may stay unchanged before the task counts as hung; when every task still running is hung, the cycle ends at once (`defer_stall = 300`). A task with no output file waits for the two limits above. A wait cut short by any of the three is logged with the task ids and the reason, notified once, and each task that names a `pid` is sent SIGTERM |
| `NIGHTLANE_SUP_BACKOFF` / `_BACKOFF_CAP` | `180` / `3600` | Exponential full-jitter backoff between resumes |
| `NIGHTLANE_SUP_QUAR_WINDOW` / `_QUAR_MAX` | `7200` / `4` | More than MAX resumes or restarts in the window puts the lane in `quarantined` |
| `NIGHTLANE_SUP_JITTER_LO` / `_HI` | `60` / `180` | Extra wait after a usage-limit reset |
| `NIGHTLANE_SUP_SETTLE` / `_RECENT` | `240` / `21600` | Wait after a finish before acting on it; window for "recent" finishes (report) |
| `NIGHTLANE_SUP_START_WAIT`, `_SNAP_WAIT`, `_CLEAR_WAIT`, `_MGR_IDLE` | `300`, `8`, `6`, `900` | Waits when typing into tabs; manager-tab idle clear |
| `NIGHTLANE_SUP_DRAFT_ALERT` | `900` | Seconds unsent text may sit in a manager or lane tab's prompt while a wake (lane events, the idle nudge, an error alert, a lane's resume) waits behind it, before you get one alert naming the tab and what waits. The supervisor never types over it; one log line when it appears, one when it is gone, and `nightlane supervisor status` and `nightlane doctor` show it meanwhile |
| `NIGHTLANE_SUP_MGR_NUDGE` | `900` | Seconds no lane of a repo may be working (no reply running, no API retry, no busy command, no sign of life or resume in this window, no start pending) before that repo's manager is told to start the next lane. The manager tab is never typed into while it is working |
| `NIGHTLANE_SUP_MGR_NUDGE_CAP` | `7200` | A manager that is nudged and then does nothing is nudged again, with gaps doubling from `NIGHTLANE_SUP_MGR_NUDGE` up to this many seconds (15, 30, 60 min, then every 2 h). The backoff restarts once a lane of the repo works. In a git repo, 2 nudges in a row that changed nothing rest the manager instead (see `NIGHTLANE_SUP_MGR_REST`); a repo that is not a git repo keeps this plain backoff |
| `NIGHTLANE_SUP_MGR_REST` | `14400` | How long a resting manager waits before it is nudged again, when nothing real changes. A manager rests after 2 nudges in a row that changed nothing, whatever words it answered with: no lane of its repo started, worked or ended, no commit outside `.claude/` and the private docs folder landed (plan-only commits do not count), and the owner decided no suggestion for the project. A reply that says "nothing can start" still rests it after one nudge. The rest lifts, with the next nudge `NIGHTLANE_SUP_MGR_NUDGE` later, when a lane of the repo works or ends, a code commit lands, or the owner decides a suggestion for the project (`nightlane suggest approve\|skip`); the "nothing can start" rest also lifts when a file under the repo's `.claude/plans` changes (after the reply was read). Else this many seconds pass. `nightlane supervisor status` shows each manager's last nudge, the next one due, why it rests, and which lane keeps the repo busy |
| `NIGHTLANE_SUP_DOING_CAP` | `10800` | While nightlane itself works for a lane (tick checks, the final full Verify-all, a review round) the lane's repo counts busy for the idle-manager nudge, for at most this many seconds since that check began |
| `NIGHTLANE_SUP_STOPFAIL_CAP` | `600` | A reply that failed on an API or proxy error is resumed after `NIGHTLANE_SUP_STALL_GRACE` once the lane's network path answers, with a backoff capped at this many seconds; while the API stays unreachable this long you get one alert |
| `NIGHTLANE_SUP_FRESH` | `7200` | A lane end first seen older than this many seconds is history: marked handled, no hand-off block and no wake |
| `NIGHTLANE_SUP_ERR_WAKE_WAIT` | `900` | Seconds the manager tab has to take a supervisor error alert before the alert goes to you instead |
| `NIGHTLANE_SUP_SELFCHECK_EVERY` | `3600` | Seconds between checks of the lanes' turns against Claude Code's transcripts (wrong guesses go to the manager of an nightlane source checkout) |
| `NIGHTLANE_SUP_AUTO_RECOVER` / `_RECOVER_SETTLE` / `_RECOVER_CAP` | `1` / `30` / `180` | After the terminal app restarts, the supervisor gives each lane its agent back once no tab changed for SETTLE seconds, or CAP seconds after the restart was seen; `0` turns it off (`[sup] auto_recover`). See [Recovery](../guides/recovery.md) |
| `NIGHTLANE_CLOSE_FINISHED_TABS` | on | The supervisor closes a finished lane's tab by itself: only a tab `nightlane run` opened, once its hand-off is written, no question is open (structured, BLOCKED(owner), or an **Ask:** in the last progress block), nobody typed in it, and its "Safe to /clear" summary sat unchanged at an idle prompt for `NIGHTLANE_SUP_CLOSE_GRACE` (`600`) seconds. The last screen is kept in `<lane>.screen.txt` beside the lane state. `close_finished_tabs = false` keeps every finished tab open |

Since W148 the summary need not end "Safe to /clear": a finished tab closes once its summary sat unchanged for the grace, with no draft in the prompt and the rest as above. A lane that needs you stays open: its summary says "NOT safe to /clear", or it ended `needs you: …`. The supervisor log and `nightlane supervisor status` list each finished tab that stays open, with the reason.
`nightlane status` lists them too (at most 5, then "+N more"); in a lane's own tab it shows that tab's line only.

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
# cmux = "auto"                    # NIGHTLANE_NOTIFY_CMUX: auto (a lane in a cmux tab also gets its messages on that tab) | off
```

- **ntfy** posts the text to the topic URL with a `Title: nightlane` header ([ntfy publish docs](https://docs.ntfy.sh/publish/)). On the public server anyone who knows the topic can read it, so pick a long random one.
- **webhook** posts JSON. `{"text": …}` is what Slack incoming webhooks (and Mattermost, Google Chat, and most generic receivers) take; Discord webhooks take `{"content": …}` (max 2000 chars).
- **desktop** passes the text as an argument (never spliced into a script), clipped to 240 chars.
- **Telegram** keeps its env file with `TG_BOT_TOKEN` and `TG_CHAT_ID`.
- **cmux tab** (on by default, `cmux = "off"` turns it off): when a lane runs in a cmux tab and asks you a question, finishes, or stalls and gives up, the message is also posted on **that tab**: title `nightlane · <project folder>`, subtitle the lane name (`NIGHTLANE-checkout.md` → `checkout`), the message and every open question in full. cmux shows the banner, a badge in the sidebar and a ring around the pane; clicking the banner opens the tab. The desktop banner is then skipped, so you never get two. The same message is posted once. When cmux can't be reached (for example the supervisor was started outside cmux), the desktop banner is used as before. Telegram, ntfy and webhooks get every message either way.

Everything is stdlib (`urllib`) and failure-tolerant: a channel that is down costs one failed delivery, never a hook. HTTP deliveries run in a detached child process, so a slow server can't hold up a cycle. `nightlane notify [TEXT]` sends a test message now and prints how each channel went (exit 1 if none is configured or one fails). `nightlane doctor` lists the configured channels without their tokens, topics or webhook paths. `nightlane report --notify` (alias `--telegram`) sends the report to all of them.
