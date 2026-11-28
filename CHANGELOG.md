# Changelog

## v3.0.1 — 2026-11-28

### Changed (breaking)
- **Renamed to nightlane everywhere.** The command is `nightlane` (the `autopilot` command is gone), the Python package is `nightlane`, and all output, the morning report, the dashboard, docs and the demo GIF say nightlane.
- Env vars are `NIGHTLANE_*` (was `AUTOPILOT_*`), state and config live in `~/.nightlane/` (was `~/.autopilot/`), and goal files are `NIGHTLANE-*.md` (was `AUTOPILOT-*.md`).
- The Claude Code plugin and the herdr plugin are now `nightlane` (`/nightlane:start`, `/nightlane:status`, `/nightlane:report`, `/nightlane:verify`). Reinstall them, and re-run `nightlane init` in repos set up with 3.0.0.

## v3.0.0 — 2026-11-28

v3 turns a personal overnight rig into a standalone tool: one package and one command, any terminal, any agent CLI, and proof (git) instead of claims. Tests went from 249 to 866.

### Added
- **Launch blog draft (U43):** `docs/launch/blog-nights.md` ("N nights of unattended agents: what broke", not posted) with aggregate numbers from `docs/launch/night_stats.py --state-dir DIR [--json]`, which reads a temp copy of a state dir and prints counts only (lanes, cycles, stalls recovered, limits, quarantines, claimed vs verified ticks).
- **Goal from a milestone:** `autopilot plan --from-milestone N|TITLE [--gh-repo OWNER/NAME]` writes one unit per open issue of a GitHub milestone (via `gh`), with `after:` from "depends on #m" lines and the same validation (U41).
- **MCP 2026-07-28:** `autopilot mcp` also speaks the stateless revision, with no handshake: `server/discover`, a per-request `_meta` protocol version and client capabilities, `resultType`/`serverInfo` on results, and `-32022` with `{supported, requested}` for an unsupported version. The 2025 `initialize` handshake works as before on the same process (U37).
- **PR hand-off:** `autopilot report --pr-body [--lane L] [--out F]` writes the morning report as a GitHub PR description (VERIFIED/CLAIMED table, what needs you, the lane's branch and commits), and `docs/reference/github-action.md` has a scheduled-lane recipe: a headless lane on `schedule:` in its own worktree, then `gh pr create --body-file` (U36).
- **Package and CLI:** an importable `autopilot` package (stdlib only, Python 3.9+) with one console script, `autopilot <cmd>`. `hooks/*.py` and `scripts/*.py` stay as back-compat shims (U4).
- **Config:** `~/.autopilot/config.toml` (or `$AUTOPILOT_CONFIG`); env vars still win. State lives in `~/.autopilot/` (XDG on Linux). English by default, Turkish as a locale via `AUTOPILOT_LANG` (U5a, U5b).
- **Terminal backends:** one small backend interface, with **cmux**, **tmux**, **herdr** (over its socket API, using herdr's own agent state) and **headless** (`claude -p`, no terminal; for Linux servers, CI, Docker and cron). Auto-detected or `--backend` (U6, U7, U7h, U8).
- **Agent adapters:** headless lanes run **Claude Code**, **Codex CLI** (`--agent codex`) or **Gemini CLI** (`--agent gemini`) (U16, U16b).
- **`autopilot init`:** merges the hooks into `.claude/settings.json` (project or `--global`) next to any existing hooks, with a backup, and writes a goal template and a progress file. `--dry-run` (U9a).
- **`autopilot run <goal.md>`:** launches a lane on any backend, with `--for`, `--model`, `--agent` and `--permission-mode` (U9b).
- **`autopilot doctor`:** checks python, git, agent CLIs, backend, hooks, notifiers, supervisor and lanes, each with a fix hint (U9c).
- **`autopilot demo`:** a 30-second lane with a deterministic fake agent and no API key. It makes real commits, hits a fake rate limit and resumes, and shows one claimed-but-unproven tick in the morning report (U10).
- **`autopilot verify <goal.md>`:** a standalone proof auditor for any repo and goal file, whatever ran the agent. Each ticked unit is VERIFIED or CLAIMED, suspicious ticks are flagged, and `--run-verify` re-runs the `verify:` commands. `--json` (U13).
- **Claude Code plugin** with `/autopilot:start|status|report|verify` and a marketplace manifest (U14).
- **herdr plugin** in `integrations/herdr/`, plus an awesome-herdr entry draft (U17).
- **Notifiers:** ntfy, generic webhooks (Slack/Discord-compatible) and desktop notifications next to Telegram, all in one `[notify]` section (U18).
- **Safety:** a never-push guard (`hook-bash`, unless `--allow-push`), a warning for lanes without a permission mode, `run --worktree` (the lane gets its own git worktree and branch) and `--worktree-copy GLOB…` for untracked build inputs. See `docs/reference/safety.md` (U19a, U19b, U28).
- **Linux parity:** `supervisor install-systemd`, `systemd-inhibit` in place of `caffeinate`, and a watchdog that restarts a dead headless runner (U20).
- **GitHub Action** (`action.yml`) that runs `autopilot verify` with a job summary and a PR-comment-ready output (U22).
- **`autopilot plan "<idea>"`** (or `--from-issue`): writes a goal-file skeleton with ids, deps and `verify:` lines, either from a template or via `--agent claude`, and validates it (U23).
- **`autopilot mcp`:** an MCP server over stdio with `status`, `report`, `verify`, `pause`, `resume` and `queue` (U24).
- **`autopilot dashboard --serve`:** a read-only local HTTP dashboard for your phone over LAN or Tailscale. A token is required on any non-loopback host (U25).
- **Launch kit drafts** in `docs/launch/` (nothing posted), a VHS tape and the demo GIF (U15).
- Open-source hygiene: MIT `LICENSE`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, issue/PR templates, and CI on ubuntu + macOS with Python 3.9/3.11/3.13 (U2).
- README rewritten pitch-first, with a factual comparison that leads with "works with herdr / tmux / cmux" (U11).
- **herdr, event-driven:** the supervisor subscribes to `pane.agent_status_changed` for herdr lanes and wakes at once on blocked/idle/done; the plugin's `[[events]]` hook runs `autopilot supervisor kick` (U31).
- **Fallback agent:** `--fallback-agent codex|gemini` (headless) runs the cycles on another agent while the main one waits out a usage limit, then switches back at the reset. Each cycle records its agent, and the report shows them. A `model:<name>` tag on a unit line overrides `--model` for that unit's cycle (U33).
- **Sandbox:** a `Dockerfile` (python slim + git + Node 22, agent CLIs via `AGENT_CLIS`, non-root `agent` user, the repo mounted at `/work`, state in a volume) and `.devcontainer/devcontainer.json`, with `docs/reference/sandbox.md` on when `bypassPermissions` is acceptable. `autopilot run` refuses a non-worktree lane on `main`/`master` (or `AUTOPILOT_PROTECTED_BRANCHES`) unless `--allow-protected` (U35).
- **`verify --at-commit` and `--unit-age`:** `--run-verify --at-commit` runs each `verify:` line in a temp git worktree at the unit's own commit (removed afterwards, also on a timeout), and `--unit-age` claims a tick older than the commit that added its unit line. Action inputs `at-commit` and `unit-age` (U34).
- **Spend caps:** `--max-tokens` / `--max-cost` (or `[lane] max_tokens`, `max_cost`) stop a lane between cycles once it has spent that much, with a `budget cap reached` reason and no extra summary run. The report and dashboard show spend against the caps (U32).

### Changed
- **Polish (U38):** `plan` names goal files with a short slug, cut at a word boundary with stop-words dropped (`Add a CLI that greets the user` → `AUTOPILOT-cli-greets-user.md`). The dashboard and morning-report words now live in `i18n.STRINGS` with the rest (`dash.*`, `report.*`), and the page renders the same as before. `doctor` warns when a live lane's goal file isn't tracked by git, and shows the commit that fixes it.
- Neutral defaults: no project-specific paths or repo names in code defaults. Old state dirs still work through `AUTOPILOT_STATE_DIR` (U5a).
- Every direct terminal call goes through the backend interface, and every backend call is failure-tolerant (U6).
- The headless runner writes a heartbeat file during agent runs, limit waits and pauses. The watchdog treats a stale heartbeat past 2 × grace as dead even when the pid is alive (pid reuse), and never doubles a hung runner (U27).

### Fixed
- **Wave-5 audit (U44):** `autopilot status` / `stop` outside the lane's tab (e.g. after a headless `run`) no longer says only "not running in this tab": it lists the live and held lanes with the `AUTOPILOT_LANE=<id> autopilot <cmd>` line that reaches each one, and stops nothing it wasn't pointed at.
- **Wave-4 audit (U39):** a usage-limit reset epoch that has already passed when the reply is read now means "retry now" instead of the 45-minute fallback (this also made one test take 45 min on a loaded machine). `autopilot start|status|stop|pause|unpause|resume|supervisor|dashboard|statusline --help` print their usage instead of a terminal-tab error, a `supervisor status` or a legacy docstring. With `--max-cost`, a codex/gemini cycle (no price) is marked `unpriced`, the start line says the cap can't see it, and the report reads `$0.40 / $0.50 (+2 unpriced cycles)`. English reports say `1 unit open`. The overnight-prompt hint is neutral and names `autopilot start` / `autopilot run`, and `--help` progs say `autopilot report`, not `autopilot.py report`.
- **Service files checked in CI (U42):** the ubuntu job runs `systemd-analyze verify --user` on the unit `supervisor install-systemd` writes, and the macOS job runs `plutil -lint` on the launchd plist (once per OS, written to the runner's temp dir, never enabled or loaded).
- **Suite speed guard (U40):** any test over 60 s fails with its name and prints its thread stacks while it overruns (`AUTOPILOT_TEST_TIME_LIMIT`, 0 = off). The fixed sleeps in the spawn-script, budget-restart and daemon tests now wait on a condition.
- Tests no longer depend on the wall clock (U1), and the suite runs with zero `ResourceWarning`s, which CI enforces (U26).
- Tests that copied `os.environ` inherited CI's `AUTOPILOT_DRY_SPAWN=1` and failed in CI (U3).

### Compatibility
- Existing env vars, v1/v2 state JSON and the `hooks/*.py` entry points keep working.
- The version is `3.0.0` in the Python package and every plugin manifest. One test keeps them in sync.

## v2 — 2026-11-27 (branch `improve/v2`)

Research digest: `docs/RESEARCH-2026-11-27.md`. Tests went from 65 to 249.

### Added
- **Pause and duration:** `start --for 6h|90m`. New `pause` / `unpause` commands; while paused, nothing is scheduled and nothing is resumed (U1).
- **Event timeline:** `<surface>.events.jsonl` (start/cycle_end/resume/stall/recover/finish/attention/limit/pause). The lane state also stores `repo`, `start_sha`, `head_sha` and a heartbeat, plus git helpers for commits and diffstat since start (U2).
- **New hooks:** `hook-notify` handles permission prompts, needs-input, elicitation and quota auto-resume. `hook-stopfail` handles rate limits (with reset-time parsing), billing/auth/on-hold (sets `blocked`) and server errors (U3).
- **Smarter cycle end:** waits while background tasks are running. A no-progress breaker stops the lane after 3 identical cycles. Per-cycle facts go to `cycles[]` (U4).
- **Token usage:** counted per cycle and per lane from the transcript (deduplicated, main and sidechain). New `scripts/statusline-tee.py` saves the rate limits (U5).
- **Supervisor, limits and readiness:** a limit-aware resume with jitter and a global limit breaker. Tabs with attention are never typed into. Mac sleep is detected. Readiness comes from cmux workspace status. Closed tabs are detected (U6).
- **Supervisor robustness:** restart-intensity quarantine, exponential full-jitter backoff, `supervisor/heartbeat.json` and `install-launchd` (U7).
- **cmux sidebar:** status pill, progress bar and transition log lines, cleared on finish (U8).
- **Goal conventions:** `hooks/goalfile.py` parses unit ids, `after:`, `[P]`, `verify:`, `BLOCKED(owner|dep)`, `done: <sha>`, unverified ticks, the ready set, and PROGRESS `**Ask:**` / `**Next:**`. Added `examples/goal-template.md` (U9).
- **Dashboard data:** `scripts/dashboard_data.py` builds the JSON model (supervisor health, meters, ranked attention inbox, lanes, 48 h timeline, today's counts). `status.json` and `status.js` are written next to `index.html` (U10).
- **Dashboard UI:** `scripts/dashboard_page.py`. Sticky filter chips, a needs-you inbox with copyable commands, the neon lane deck, a day-grouped timeline and a health footer. Updates in place every 15 s. Light/dark, TR/EN, mobile, offline, system fonts only (U11).
- **Morning report:** `autopilot.py report` and `hooks/report.py` separate VERIFIED (git) from CLAIMED. The supervisor sends the report once in Turkish when every lane has finished (U12).
- README rewrite, this changelog, and a swap-in guide for the original install (U13).

### Changed
- `hook-prompt` ignores system and subagent turns. Before this fix, a subagent result containing the word "overnight" triggered the nudge.
- `status --all` survives malformed state JSON.
- The supervisor does not restart a lane whose only open units are owner-blocked; it asks the owner instead.
- The dashboard no longer loads Google Fonts and no longer does a full `location.reload`.

### Compatibility
- State-file changes are additive. v1 lane JSON still loads, and v1 lanes simply show no git, timeline or health facts.
- The legacy `run-chain.sh` section only appears when `AUTOPILOT_CHAINS_ROOT` is set.

## v1 — 2026-11-27
- Extracted from the hooks and dashboard script of a private production monorepo.
