# CLI

[Docs home](../index.md) · [CLI](cli.md) · [Backends](backends.md) · [Hooks](hooks.md) · [Configuration](configuration.md) · [Goal file](goal-file.md) · [Dashboard](dashboard.md)

One command, `nightlane`. `nightlane --help` prints the same list. Install it with `pipx install nightlane` or run it with `uvx --from nightlane nightlane …`; `python3 -m nightlane …` works from a checkout. Every command takes `--help`.

## Try it

```sh
nightlane demo [--fast] [--no-open] [--dir D] [--clean]
```

A deterministic fake agent runs a 3-unit lane in a throwaway git repo (about 12 s, `--fast` about 5 s): two real commits, a usage limit waited out, one tick whose sha no commit has. Then it prints the morning report and opens the dashboard. No API key, its own temp state, never touches your lanes or notifier.

## Setup

```sh
nightlane init [dir] [--global] [--name N] [--dry-run]
nightlane plan "<idea>" | --from-issue FILE|N|URL | --from-milestone N|TITLE [--gh-repo OWNER/NAME] [--repo DIR] [--out F | --name N] [--verify CMD]
               [--agent claude|codex|gemini [--agent-cmd CMD] [--model M] [--timeout S]] [--stdout] [--force]
nightlane doctor [dir] [--json]
nightlane run <goal.md> [--for 8h | --until HH:MM] [--max-cycles N] [--max-agents N]
              [--backend cmux|tmux|herdr|headless] [--model M] [--permission-mode MODE]
              [--agent claude|codex|gemini] [--agent-cmd CMD] [--allow-push] [--allow-protected] [--cwd DIR] [--name TAB] [--foreground]
              [--max-tokens N|500k|2M] [--max-cost USD] [--fallback-agent codex|gemini [--fallback-model M] [--fallback-agent-cmd CMD]]
              [--worktree [--branch NAME] [--worktree-dir DIR] [--worktree-copy GLOB…]]
              [--dry-run]
```

- **`init`** appends the nightlane hooks to `.claude/settings.json` (`--global`: `~/.claude/settings.json`) next to the hooks you already have, never editing or reordering them, keeps your `statusLine`, and saves a backup (`settings.json.nightlane-bak-<time>`) first. Running it again changes nothing. It writes `.claude/plans/active/NIGHTLANE-<name>.md` from the goal template plus an empty PROGRESS file (never overwriting either) and adds gitignore lines. `--dry-run` prints the plan.
- **`plan`** writes a goal file (and an empty PROGRESS file next to it) at `.claude/plans/active/NIGHTLANE-<slug>.md`, never overwriting one without `--force`; `--stdout` only prints it.
  - The default is a deterministic template, no API call. A one-line idea gets five units: a failing test, the implementation, edge cases and docs (both `[P]`), then a final check. With `--from-issue`, the issue's open task-list items (`- [ ] …`) become the units in order plus a final check, and the issue text is quoted under `Goal:`. Every unit has an id, `after:` deps and a `verify:` line.
  - The test command (Verify-all and each `verify:`) is `--verify`, else guessed: `npm test` (a `test` script in package.json), `cargo test`, `go test ./...`, `python3 -m pytest` (pytest configured), `python3 -m unittest discover -s tests`, `make test`. With nothing to go on it writes a command that fails until you set one, and says so.
  - `--from-issue` takes a local file (Markdown/text: the first line is the title; or the JSON of `gh issue view N --json number,title,body,url`), or an issue number/URL, which is read with that same `gh` command (needs the [GitHub CLI](https://cli.github.com)).
  - `--from-milestone N|TITLE` plans a whole GitHub milestone (its number, `#N`, or its title, case-insensitive), read with `gh api repos/{owner}/{repo}/milestones` and `gh issue list --milestone`. Each open issue becomes one unit in issue-number order (`#n Title (link)`), and a "depends on #m" or "blocked by #m" line in an issue's body becomes `after:` when #m is another open issue of the milestone (a closed one counts as done). A final-check unit comes last, and the milestone description is quoted under `Goal:`. The GitHub repo is `--gh-repo OWNER/NAME` (or `--repo OWNER/NAME` when that isn't a local directory), else the one `gh repo view` sees. The default file is `NIGHTLANE-milestone-<n>.md`. Issues whose deps form a loop are refused with the cycle named, and nothing is written.
  - `--agent claude|codex|gemini` runs that agent once through its headless adapter in the repo, in its read-only/plan mode, with the template as the skeleton to follow. The answer (a fenced Markdown block, or the text from its first `# ` heading) is written only if it validates: at least one unit, every unit has a unique `U<n>` id, every `after:` id exists, no dependency cycle, a `verify:` line on every open unit. Otherwise it prints why and writes nothing (exit 1).
- **`doctor`** checks python, git, the agent CLI, the backend `run` would pick, the config file, the state dir, the hooks (including hooks whose program was moved or uninstalled), the notifier, the supervisor, headless lanes whose runner died, live lanes started without a permission mode or allowed to push, and live lanes whose goal file git does not track (commit it so `verify` and CI can audit the lane). It prints a fix for each problem, is read-only, and exits 1 when something is broken.
- **`run`** opens a new tab in your terminal (cmux, herdr or tmux) and starts `claude` there with the first prompt (`nightlane start <goal> …`, then cycle 1), or starts a detached headless runner. See [Backends](backends.md) for how the host is picked. `--dry-run` prints the exact command. Without `--permission-mode` a lane stops at every permission prompt; headless lanes can't answer prompts at all, so `run` warns. A lane may not `git push` unless you pass `--allow-push` (the never-push guard, see [Safety](safety.md)). `--max-tokens` / `--max-cost` stop the lane once it has spent that much; see [Safety → Spend caps](safety.md#spend-caps). `--fallback-agent codex|gemini` (headless only) keeps the lane working while the main agent waits out a usage limit; see [Backends → Fallback agent](backends.md#fallback-agent---fallback-agent). `--worktree` runs the lane in its own `git worktree` on branch `nightlane/<goal>` (created, or reused when it already exists), so your checkout isn't touched. `--worktree-copy GLOB…` brings untracked build inputs (`.env`, `node_modules`) into it; see [Safety → Worktrees](safety.md#worktrees). Without `--worktree`, `run` refuses to start on `main`/`master` (or `NIGHTLANE_PROTECTED_BRANCHES`) unless you pass `--allow-protected`; see [Sandbox → Protected branches](sandbox.md#protected-branches).

- **`notify [TEXT]`** sends a test message to every configured notifier (Telegram, ntfy, webhook, desktop) right now and prints how each went; exit 1 if none is configured or one fails. See [Notifications](configuration.md#notifications).

## Verify

```sh
nightlane verify <goal.md> [--repo DIR] [--json | --markdown] [--run-verify [--at-commit]] [--unit-age]
                 [--timeout SECONDS]
```

The standalone proof auditor. It needs only a git repo and a goal file in the [goal-file format](goal-file.md), so it works on lanes nightlane didn't run. The repo defaults to the one that holds the goal file, else the current directory.

| Status | When |
|---|---|
| `VERIFIED` | the tick's `done: <sha>` resolves to a commit in the repo, and that commit is not an ancestor of the commit that first added the goal file |
| `CLAIMED` | no `done: <sha>`; a sha git doesn't know; a sha older than the goal file; with `--unit-age`, a sha older than the commit that added that unit's line; or, with `--run-verify`, the unit's `verify:` command fails or times out |

Flags (shown as `! suspicious:`, they don't change the status or the exit code): the same commit on two units, an empty commit, a commit that only touches the goal file or a `*PROGRESS*` file, a commit not in `HEAD`'s history.

- When git doesn't track the goal file, the age check is skipped and the output says so. The same goes for a tick that was already in the goal file when the file was first committed (say you committed it after the lane ran, to verify it in CI): git can't tell when that tick was made, so the unit stays VERIFIED with a note (`undated` in `--json`'s summary). Commit the goal file before the lane starts, and every tick is dated. `plan` and `run` remind you.
- Checklists written by other tools often have no unit ids and no `done:`. When a ticked line has no `done: <sha>`, verify also reads `commit <sha>`, `sha: <sha>`, `fixed in` / `landed in` / `shipped in <sha>`, or a sha in `(…)`, `[…]` or backticks (7–40 hex characters with at least one digit, so `(facade)` is not a sha). A note at the end of the output counts these, and `--json` names the notation in `sha_from`.
- `--run-verify` runs each ticked unit's `verify:` line with the shell in the repo root, on the current checkout (not on the unit's commit), with a per-command timeout (default 300 s). These are shell commands taken from the goal file, so they never run without the flag.
- `--at-commit` (with `--run-verify`) runs each `verify:` line at the unit's own commit instead: verify checks that commit out in a temp detached `git worktree`, runs the command there, and removes the worktree afterwards, also after a timeout (the command's whole process group is killed). This proves the unit passed when it was ticked, not just that the code passes today. A tick without a resolvable commit is CLAIMED already, so nothing runs for it. It's slower (one checkout per unit), and a command that needs untracked inputs (`node_modules`, `.env`) won't find them there.
- `--unit-age` also dates each tick by its own unit line: the commit that added `- [ ] U<n> …` to the goal file (found with `git log -S`, then checked line by line, so prose that mentions the id doesn't count). A `done:` commit older than that is CLAIMED (`predates the line that added U<n>`). It only applies when git resolves the line to exactly one commit. A line that was added, dropped and added again, or a unit that came in already ticked, keeps the goal-file check only. `--json` gives the commit as `unit_added`.
- Exit codes: `0` every tick is proven, `1` at least one tick is only claimed, `2` usage error, unreadable goal file or not a git repo.
- `--markdown` prints a VERIFIED/CLAIMED table for a CI job summary or a PR comment. The [GitHub Action](github-action.md) uses it.
- A shallow clone (`git clone --depth 1`, or `actions/checkout`'s default) makes older shas look unknown. verify warns about it, and `--json` has `shallow: true`.
- `--json` prints `{goal, repo, goal_added, shallow, units: [{id, title, sha, sha_from, status, reason, flags, commit, verify, verify_result, unit_added}], summary}`. `verify_result.at` is the commit a `--at-commit` run used; `summary` has `verify_at_commit`, `unit_age` and `unit_dated`.

## Inside a lane

Run these in the agent's tab (the lane is found from the terminal's ids), or anywhere with `NIGHTLANE_LANE=<lane>`.

```sh
nightlane start <goal.md> [--until HH:MM | --for 6h] [--max-cycles 25] [--max-agents 3] [--backend B] [--max-tokens N] [--max-cost USD]
nightlane status [--all]            # one lane, or every lane (survives broken state files)
nightlane stop                      # finish now (the summary still runs)
nightlane pause | unpause           # no scheduling and no supervisor resumes while paused
nightlane resume                    # stalled / blocked / quarantined → running, re-send the resume prompt
nightlane report [--since 12h] [--lang en|tr] [--json | --pr-body] [--lane L] [--out F] [--notify]   # the morning report, read-only; --notify also sends it
nightlane headless <goal.md> [--for 8h | --until HH:MM] [--model M] [--permission-mode MODE] [--agent claude|codex|gemini] [--agent-cmd CMD] [--allow-push] [--max-tokens N] [--max-cost USD] [--fallback-agent A [--fallback-model M] [--fallback-agent-cmd CMD]]
```

`report --pr-body` prints the report as a GitHub PR description: per lane a headline with the branch, a VERIFIED/CLAIMED table of the units ticked in this run (with their commits), a "Needs you" list (questions, claimed units, a blocked lane) and the commits in a `<details>` block. `--lane` picks one lane by surface, goal file name or branch (exit 1 if none matches), and `--out` writes to a file for `gh pr create --body-file`. See the [scheduled lane](github-action.md#scheduled-lane-a-nightly-headless-run-that-opens-a-pr).

`headless` runs the lane in the foreground of this shell with one `claude -p` process per cycle; `run --backend headless` starts the same thing detached.

## Background

```sh
nightlane supervisor status                         # pid, manager tab, chains, last log lines
nightlane supervisor ensure | run | tick            # start-if-needed / foreground loop / one tick
nightlane supervisor kick [pane] [status]           # tick now (the herdr plugin's event hook); a pane that is no live lane's is ignored
nightlane supervisor queue <surface> <goal.md> [--hours 12] [--max-cycles 30]   # chain a goal after a tab's lane
nightlane supervisor manager <surface> [handoff.md] # the tab to wake when judgement is needed
nightlane supervisor install-launchd [--dir ~/Library/LaunchAgents]   # writes the plist, does not load it
nightlane supervisor install-systemd [--dir ~/.config/systemd/user]  # writes the user unit, does not enable it
nightlane dashboard [--all]                         # index.html + status.json + status.js, prints the path
nightlane dashboard --serve [--host 127.0.0.1] [--port 8765] [--token T]  # read-only HTTP, re-rendered per request
nightlane statusline                                # statusLine command; tees rate limits for the dashboard meters
nightlane mcp                                       # MCP server on stdio: status, report, verify, pause, resume, queue
```

`nightlane mcp` is started by your MCP client (`claude mcp add nightlane -- nightlane mcp`), not run by hand. See [MCP server](mcp.md).

The hook entry points (`hook-stop`, `hook-prompt`, `hook-agent`, `hook-bash`, `hook-tool`, `hook-notify`, `hook-stopfail`) are listed in [Hooks](hooks.md).

## Back-compat paths

The pre-package scripts still work as thin shims: `hooks/nightlane.py <cmd>` (= `nightlane <cmd>`), `hooks/nightlane_supervisor.py <cmd>` (= `nightlane supervisor <cmd>`), `scripts/chain-status-page.py`, `scripts/dashboard_data.py [--state-dir D] [--out D]` (just the JSON model) and `scripts/statusline-tee.py`.
