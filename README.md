# nightlane

**Run coding agents overnight. Wake up to commits, not claims.**

nightlane (the command is `autopilot`) drives Claude Code through a goal file one unit at a time, with a fresh context every cycle, for as long as you allow. It survives the night (usage limits, stalls, a sleeping laptop, a lane stuck in a loop), and in the morning it tells you what **git can prove** got done, separately from what the agent only **claims** it did.

It works with the terminal you already use (**herdr, tmux, cmux**, or no terminal at all) and needs nothing but Python 3.9+. No runtime dependencies.

![autopilot demo: a fake agent works a 3-unit goal, hits a usage limit, and the morning report shows two units VERIFIED by git and one only CLAIMED](docs/assets/demo.gif)

```text
$ autopilot demo      # the morning report at the end of the run
☀️ autopilot morning report · Nov 28 03:20

⚠️ AUTOPILOT-demo.md — all units ticked, but 1 not proven by git
  VERIFIED (git): 2 commits · 2 files +9/-0 · units proven by sha: U1, U2 · 14k tokens
  CLAIMED (progress file): 3 units ticked this run (3/3) · unproven: U3 · last result: docs written, all tests pass (claimed: nothing was committed)
  → Next: nothing left
```

## Install

```sh
git clone https://github.com/Ayberkone/nightlane && cd nightlane
pipx install .                                                # or, without installing: uvx --from . autopilot --help
autopilot demo
```

Using Claude Code? The plugin wires the hooks and adds `/autopilot:start`, `/autopilot:status`, `/autopilot:report` and `/autopilot:verify` (the CLI above is still needed; the plugin calls it):

```text
/plugin install autopilot --marketplace Ayberkone/nightlane
```

That's the same as `/plugin marketplace add Ayberkone/nightlane`, then `/plugin install autopilot@autopilot`. See [Claude Code plugin](docs/reference/claude-plugin.md).

Using herdr? `herdr plugin install Ayberkone/nightlane/integrations/herdr` adds `autopilot.run`, `.status`, `.report` and `.verify` popups. See [herdr plugin](docs/reference/herdr-plugin.md).

Using an MCP client (Claude Code, Cursor, Codex, Gemini)? `claude mcp add autopilot -- autopilot mcp` gives any agent `status`, `report`, `verify`, `pause`, `resume` and `queue` tools. See [MCP server](docs/reference/mcp.md).

## 30-second demo (no API key)

```sh
autopilot demo
```

A deterministic fake agent works a 3-unit goal in a throwaway git repo in about 12 seconds (`--fast`: about 5). It makes two real commits, hits a usage limit and waits for the reset, then ticks the last unit with a sha that no commit has. The morning report shows the first two as **VERIFIED** and the third as **CLAIMED** only, and the dashboard opens (`--no-open` skips it). The demo uses its own temp state and never touches your lanes, config or notifier.

## A real lane in 5 minutes

You need `python3`, `git` and the [`claude`](https://code.claude.com/docs) CLI. In your project:

```sh
autopilot init                    # wires the hooks into .claude/settings.json (yours are kept, with a backup)
                                  # and writes .claude/plans/active/AUTOPILOT-main.md + its PROGRESS file
$EDITOR .claude/plans/active/AUTOPILOT-main.md   # your units: ids, after: deps, verify: commands
# or let autopilot write one: autopilot plan "add a --json flag to export"   (or --from-issue 42, --from-milestone v1.0)
git add .claude/plans/active && git commit -m "goal"   # so `autopilot verify` can date every tick
autopilot doctor                  # read-only check of everything a lane needs, with a fix per problem
autopilot run .claude/plans/active/AUTOPILOT-main.md --for 8h --permission-mode acceptEdits
```

`autopilot plan` writes a goal file for you: from a one-line idea or a GitHub issue (its task list becomes the units), with ids, `after:` deps and a `verify:` line using your repo's test command. It's a template by default, so no API call; `--agent claude` asks the agent to fill it in from the code and keeps the answer only if it validates.

`run` opens a new tab in the terminal you're in (herdr, tmux or cmux) and starts `claude` there. With no terminal, or with `--backend headless`, it starts a detached runner that uses one `claude -p` process per cycle, which works on a Linux server, in CI or from cron. Pick a `--permission-mode` you trust for the repo: without one, the lane stops at every permission prompt. A lane can't `git push` unless you pass `--allow-push`, and with `--worktree` it works on its own `autopilot/<goal>` branch in a separate `git worktree`, so your checkout isn't touched ([Safety](docs/reference/safety.md)). Without `--worktree` it won't start on `main`/`master` unless you pass `--allow-protected`. For `bypassPermissions`, use the bundled `Dockerfile` or dev container ([Sandbox](docs/reference/sandbox.md)).

In the morning:

```sh
autopilot report                  # per lane: verdict, VERIFIED numbers, CLAIMED results, questions for you
autopilot report --pr-body --out body.md && gh pr create --body-file body.md   # the same, as the lane's PR description
autopilot dashboard               # offline HTML page (works from file://, fine on a phone)
autopilot dashboard --serve --host 0.0.0.0   # the same page over HTTP for your phone (LAN/Tailscale, token printed)
```

A goal file is plain Markdown:

```markdown
- [x] U1 Parse the config file. done: 3fb69ae
- [ ] U2 [P] Add the --json flag after:U1
  - verify: `python3 -m unittest tests.test_cli`
- [ ] U3 Pick the default output format after:U2
  - BLOCKED(owner): JSON or YAML? — since 2026-11-28
```

A tick only counts as proven when its `done: <sha>` is a real commit. `BLOCKED(owner)` units go to your inbox, and a lane never restarts just to stare at them. See the [goal-file reference](docs/reference/goal-file.md) and [`examples/goal-template.md`](examples/goal-template.md).

## Why not just a while-loop?

`while :; do cat PROMPT.md | claude -p; done` gets surprisingly far. These are the things that go wrong around 3 am, and what autopilot does about each:

| What breaks | What autopilot does |
|---|---|
| The agent says "done", but nothing landed | A tick counts only with a `done: <sha>` that git confirms. Unproven ticks are flagged in the report and on the dashboard. |
| It loops on the same thing for hours | A no-progress breaker: 3 cycles with no commit, no tick and the same **Next:** stops the lane. |
| The context fills up and quality drifts | Every cycle starts clean (`/clear`, or a fresh process headless). The goal and PROGRESS files carry the state. |
| A usage limit hits mid-night | The reset time is parsed and the lane waits it out with jitter, never past your deadline. If two lanes hit a limit, everything pauses. A headless lane with `--fallback-agent codex` keeps working on Codex until the reset. |
| The tab goes quiet (crash, a dialog, a lost prompt) | A zero-token supervisor resumes the lane with backoff. It never types over your draft or into a busy tab, and it quarantines a lane that keeps restarting. |
| The laptop sleeps | Sleep is detected and timers shift instead of counting as a stall. `caffeinate` (macOS) or `systemd-inhibit` (Linux) keeps a live lane awake. |
| It needs a decision from you | Owner questions go to a needs-you inbox and, optionally, to your phone or desktop: ntfy, a Slack/Discord webhook, Telegram or a desktop notification. |
| It runs away with the budget | A deadline, a cycle cap and a subagent cap per cycle, plus spend caps (`--max-tokens 2M`, `--max-cost 5`). Tokens and cost are recorded per cycle. |

More in [How it works](docs/how-it-works.md).

## Already running agents another way?

`autopilot verify` audits any repo and goal file, whoever ran the agent (firstmate, herdr, a hand-run session, a script). No lane, no state, nothing to install in the repo:

```sh
autopilot verify docs/GOAL.md            # ✓ VERIFIED U1  5bf5b25 … / ✗ CLAIMED U3 (sha deadbee is not a commit in this repo)
autopilot verify docs/GOAL.md --run-verify --json   # also re-run each unit's `verify:` command
autopilot verify docs/GOAL.md --run-verify --at-commit --unit-age   # …at the unit's own commit; date each tick by its line
```

Each `[x]` unit is **VERIFIED** when its `done: <sha>` is a real commit no older than the goal file, and **CLAIMED** otherwise. A plain checklist works too: ids are optional, and a tick like `- [x] Add the parser (commit 3fb69ae)` is read as well. Ticks that share one sha, point at an empty commit, only touch the goal/progress files or are off `HEAD` are flagged as suspicious. Exit code 0 means every tick is proven, so it works as a CI check. There's a [GitHub Action](docs/reference/github-action.md) for that, with a job-summary table and a PR-comment output. Details in the [CLI reference](docs/reference/cli.md#verify).

## How it fits with other tools

**autopilot works with herdr, tmux and cmux; it doesn't replace them.** A terminal or multiplexer keeps your agents *alive*. autopilot is the layer that makes an agent *finish a goal and prove it*. Run autopilot inside the terminal you like, or headless without one.

| | What it is (in its own words) | Where autopilot differs |
|---|---|---|
| [herdr](https://github.com/herdrdev/herdr) | "the runtime your coding agents live on": persistent sessions with working/blocked/idle state per pane | A first-class autopilot [backend](docs/reference/backends.md#herdr). autopilot reads herdr's agent state and adds the goal contract, git proof and the morning report. |
| [herdr-auto-pilot](https://github.com/0xGosu/herdr-auto-pilot) | a herdr plugin that supplies the next prompt or answer when an agent needs input, and can hand out checklist items | autopilot checks every tick against git and waits out usage limits. |
| [Ralph loop](https://ghuntley.com/ralph/) / [ralph-loop plugin](https://github.com/anthropics/claude-plugins-official/tree/main/plugins/ralph-loop) | a bash loop (or Stop hook) that feeds the same prompt back until a completion phrase or an iteration cap | The same core idea, plus fresh context per cycle, git-verified ticks, limit handling, stall recovery and a report. |
| [firstmate](https://github.com/kunchenguid/firstmate) | "an agent distro for running a crew of agents" in worktrees, returning PRs, with an away mode and status reports | firstmate orchestrates a crew. autopilot runs one bounded lane per goal and audits it against git. |
| [claude-squad](https://github.com/smtg-ai/claude-squad) / [Conductor](https://conductor.build) | run several agents in parallel, each in its own worktree, and review the diffs | Built for parallel, supervised sessions. autopilot is for unattended runs you review in the morning. |
| Claude Code [`/loop`, `/goal`, scheduled tasks](https://code.claude.com/docs/en/scheduled-tasks) | re-run a prompt in a session, judge a goal condition from the transcript, or run on a schedule in the cloud | autopilot runs on your machine against your repo and judges progress by git, not by the transcript. |
| [Codex cloud / `codex exec`](https://learn.chatgpt.com/docs/cloud) | cloud tasks that keep working while your computer sleeps, plus a non-interactive CLI | `--agent codex` runs a headless lane on `codex exec` ([details](docs/reference/backends.md#codex-cli---agent-codex)). `--agent gemini` does the same on Gemini CLI ([details](docs/reference/backends.md#gemini-cli---agent-gemini)). Git-verified progress doesn't depend on the agent. |
| [LifeOS](https://github.com/danielmiessler/LifeOS) | "The AI-Powered Life Operating System" (formerly PAI) | LifeOS / PAI-style setups steer how an agent thinks; autopilot checks what it actually finished, and they can run together. `autopilot init` keeps existing hooks intact. |

Descriptions are taken from each project's README or docs, as of 2026-11-28.

## Docs

- [Docs home](docs/index.md)
- [How it works](docs/how-it-works.md): cycles, the supervisor, VERIFIED vs CLAIMED
- Reference: [CLI](docs/reference/cli.md) · [Backends](docs/reference/backends.md) (herdr, tmux, cmux, headless) · [Hooks](docs/reference/hooks.md) · [Configuration](docs/reference/configuration.md) · [Goal file](docs/reference/goal-file.md) · [Dashboard](docs/reference/dashboard.md) · [Claude Code plugin](docs/reference/claude-plugin.md) · [herdr plugin](docs/reference/herdr-plugin.md)
- [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) · [Security](SECURITY.md)

## Status

v3 is pre-release: macOS and Linux, Python 3.9+, Claude Code first, Codex CLI and Gemini CLI headless (`--agent codex`, `--agent gemini`). Notifications via ntfy, Slack/Discord webhooks, Telegram or the desktop. The supervisor can run as a launchd agent (macOS) or a systemd user unit (Linux), and it restarts a headless runner that died.

MIT licensed.
