# Safety

[Docs home](../index.md) · [CLI](cli.md) · [Backends](backends.md) · [Hooks](hooks.md) · [Configuration](configuration.md) · [Goal file](goal-file.md) · [Safety](safety.md) · [Sandbox](sandbox.md) · [Dashboard](dashboard.md)

An unattended lane runs an agent with nobody watching. nightlane puts limits on how long it runs: a deadline, a cycle and subagent budget, a no-progress breaker and quarantine. This page covers the limits on what the agent may *do*: the permission mode you give it, the never-push guard, and the git-level backstops worth adding.

## Permission modes

The agent's own permission system is the first line. `nightlane run` and `nightlane headless` pass `--permission-mode` to the agent and record it in the lane.

| Claude Code mode | What the lane can do unattended | Use it for |
|---|---|---|
| *(none)* | Stops at the first permission prompt. In a tab, the lane waits for you (the supervisor marks it `attention` and notifies). Headless (`claude -p`), the tool call is refused and the cycle carries on without it. | Never, for an unattended lane |
| `auto` | Claude Code decides per action and asks only for risky ones. In the first real lane (29 Nov 2026) the cycles in auto mode ran with no prompts at all. | The recommended mode for a lane. Read its current behaviour in the Claude Code docs; it needs a Claude Code version and plan that offer it. |
| `acceptEdits` | Edits files without asking. Shell commands still need a rule in `permissions.allow` or they prompt: the same lane asked 4 times in its first cycle in this mode (nightlane's own `start`, a `sed -i`, grep loops). | When auto mode isn't available. `nightlane init` adds a narrow `permissions.allow` to `.claude/settings.local.json` (nightlane itself, local git without push, the repo's test command; `--no-allow` skips it). Add whatever else the goal's `verify:` lines need. |
| `dontAsk` | Refuses anything not already allowed instead of asking. | A locked-down lane with a complete allow list |
| `bypassPermissions` | Everything, with no prompts. | Only in a sandbox: a container, a VM or a throwaway checkout with no credentials you would mind losing. The repo's `Dockerfile` and dev container are one; see [Sandbox](sandbox.md) |
| `plan` | Read-only. | Not useful for a lane, which has to commit |

The choices come from `claude --help` (`acceptEdits`, `auto`, `bypassPermissions`, `manual`, `dontAsk`, `plan` in the version this was written against). For `--agent codex` the same flag maps to `codex exec --sandbox` (`acceptEdits` → `workspace-write`, `bypassPermissions` → `--dangerously-bypass-approvals-and-sandbox`; with no flag the lane uses `workspace-write`, because Codex's read-only default can't commit). For `--agent gemini` it maps to `--approval-mode` (`acceptEdits` → `auto_edit`, `bypassPermissions` → `yolo`). See `nightlane/agents.py` for the full table.

`nightlane run` prints a warning when a Claude Code lane starts without `--permission-mode`. `nightlane doctor` warns about any live lane that `run` or `headless` started without one. A tab you started by hand isn't flagged, because nightlane can't see the flags you gave `claude` there.

## The never-push guard

Publishing is the owner's call, so a lane may not `git push` by default. The `hook-bash` hook (`PreToolUse`, matcher `Bash`, wired by `nightlane init` and by the Claude Code plugin) looks at every shell command in a live lane. If the command runs `git push`, the hook denies the call, and the agent is told to commit locally and leave the push as an Ask in the progress file. Each block is logged (`PUSH BLOCKED: …` in the lane log, a `push_blocked` event on the timeline).

It catches `git push` anywhere in the line, including after `&&`, `;` or `|`, inside `$(…)`, behind `env`/`sudo`/`nohup`, with git's own options (`git -C dir push`, `git -c k=v push`), and inside `sh -c '…'`. A line it can't parse is checked with a loose pattern, so a quoting trick errs on the side of blocking. It leaves `git stash push`, `echo git push` and commit messages that mention pushing alone.

To let a lane push, start it with `--allow-push` (`nightlane run … --allow-push`, `nightlane start … --allow-push` or `nightlane headless … --allow-push`). The lane records it, and `nightlane doctor` lists lanes that may push. The guard is only active while a lane is live (running, stalled, paused, blocked or quarantined). Your own sessions in the same repo aren't affected.

What it is not:

- **Not a sandbox.** An agent that writes a script that pushes, or calls the GitHub API directly, gets past it. It stops the common slip (an agent that "helpfully" pushes after its last commit), not a determined one.
- **Claude Code only.** It is a Claude Code hook. Codex and Gemini lanes don't run it. For those, use the backstops below.
- **Hooks must be wired.** `nightlane doctor` reports `missing: hook-bash` for a settings file wired before this hook existed. A repo wired with `nightlane init` gets the missing hook by itself at the next prompt, lane start or `nightlane run` there ([Hooks added by a later version](hooks.md#hooks-added-by-a-later-version)). Hooks wired with `nightlane init --global` are not topped up: run `nightlane init --global` again, which adds only the missing ones.

### Weekly quota cap

A night of parallel lanes can use up a week of your Claude plan. `--max-weekly PCT` (`70` or `70%`) on `run`, `start` and `headless`, or `[lane] max_weekly = 70` (`NIGHTLANE_LANE_MAX_WEEKLY`) in `config.toml`, stops a lane before its next cycle once your 7-day usage window is at or over that share. It is off by default. The number is `seven_day.used_percentage` from the statusline tee (`scripts/statusline-tee.py` writes `<state>/ratelimits.json`). A snapshot older than 30 minutes, or none at all, never stops a lane. The lane finishes with `weekly cap reached: 70 % of your week used (cap 70 %)`, skips the closing summary run, and `nightlane report` shows `📅 stopped at 70 % of your week (cap 70 %)`.

## Git-level backstops

These work for any agent and don't depend on hooks. Pick what fits the repo:

- **No push URL for the lane's clone:** `git remote set-url --push origin no-push`. Fetch still works, and every push fails. Undo with `git remote set-url --push origin <url>`.
- **A `pre-push` hook** in `.git/hooks/pre-push` that exits 1 while `NIGHTLANE_LANE` is set or a lane file is live. Unlike the Claude Code hook, git runs it for every client.
- **Credentials:** run headless lanes as a user, container or CI job whose token can't write to the remote (a read-only deploy key, a fine-grained token without `contents: write`).
- **Protected branches** on the remote, so even an allowed push can't land on `main`. Locally, `nightlane run` refuses a non-worktree lane on `main`/`master` unless `--allow-protected` ([Sandbox → Protected branches](sandbox.md#protected-branches)).

## Worktrees

`nightlane run <goal.md> --worktree` keeps the lane out of your checkout. Before the lane starts, it creates a `git worktree` on its own branch, and the agent works and commits there:

```sh
nightlane run NIGHTLANE-auth.md --worktree --for 8h --permission-mode acceptEdits
# worktree: ~/.nightlane/worktrees/<repo>-auth on branch nightlane/auth (creating)
```

- **Branch:** `nightlane/<goal>`, where `<goal>` is the goal file's name without `.md` and without an `NIGHTLANE-` prefix. Change it with `--branch NAME`. **Directory:** `<state>/worktrees/<repo>-<goal>`, or `--worktree-dir DIR`.
- **Start point:** a new branch starts from your current `HEAD`. If the branch already exists, it's checked out into a new worktree. If a worktree already has it, that worktree is reused, so running the same command again continues the same lane. A worktree or kept branch is reused only for the same goal: when the goal there (or committed on the branch) has other units (ids and titles, or the titles alone in a goal without unit ids; ticks and `done:` notes don't count) and the lane that worked there ended, or its branch is already in the base, `run` refuses, exit 2, before it checks anything out. It names the old lane's end, its branch tip and the way out: `--branch nightlane/<goal>-2` (the first number whose branch and folder are both free; the line prints the folder its worktree will use, and says to leave out `--worktree-dir` when the folder you gave is taken), or `git worktree remove <path> && git branch -d nightlane/<goal>`, which deletes the branch only when the base has its work. Resuming, a restart line, a `run` after a crash and the goal the old lane started from (before it retitled or added units in its own copy) reuse it. See [CLI → Setup](cli.md#setup).
- **Goal file:** the lane uses the worktree's copy of the goal, at the same relative path. On a new branch, the goal and its `-PROGRESS.md` you ran are copied in when they aren't committed, and also when your copy differs from the one committed in your `HEAD` (an uncommitted edit, or an older ticked goal that a land brought in): the lane works the goal you ran, and the committed copy stays as it is in your branch. A reused worktree, or a kept branch checked out again, keeps its own copy. An uncommitted `.claude/settings.json` / `settings.local.json` is copied in too, so the hooks fire in the worktree. From then on, ticks and progress land on the lane branch, not in your checkout. A goal file outside the repo is used where it is.
- **Where it shows:** the lane records `branch` and `worktree`. The morning report prints `⎇ branch nightlane/auth · worktree <path>` under the lane, `nightlane verify <worktree>/<goal.md>` prints `branch: nightlane/auth (a git worktree)` (and `branch`/`worktree` in `--json`), and `nightlane doctor` lists every `nightlane/*` worktree of the repo. It FAILs for a live lane whose worktree directory is gone.
- **Untracked build inputs:** `--worktree-copy GLOB…` (off by default; repeat it or list several globs) brings matching untracked paths of your checkout into the worktree before the lane starts, e.g. `--worktree-copy .env node_modules 'config/*.local.json'`. Globs are relative to the repo root (`**` works; `..`, absolute paths and `.git` are refused). Files are **copied**, so the lane can't change yours. Directories are **symlinked** to your checkout's copy, not copied, so a lane's `npm install` changes your `node_modules` too. A path the worktree already has (tracked, or brought in on an earlier run) is kept as it is, so rerunning is safe. `run` prints what it copied and symlinked and which globs matched nothing. It warns when git doesn't ignore a brought-in path in the worktree, since the agent could commit it. A `node_modules/` pattern (trailing slash) doesn't match a symlink, so write `node_modules` in `.gitignore`.
- **In the morning:** review with `git log main..nightlane/auth` or `git diff main...nightlane/auth`, then merge or cherry-pick. Clean up with `git worktree remove <path>` and `git branch -d nightlane/auth`. nightlane never merges, deletes or pushes the branch for you.
- **Limits:** a worktree shares the repo's object store and config, so it isolates your working files, not the repo. The never-push guard and the backstops above still apply, and a push URL set with `git remote set-url --push` covers every worktree of the repo. Untracked files that the build needs (`.env`, `node_modules`) aren't brought in unless you ask with `--worktree-copy` (below).

## Budgets

Every lane has a deadline (`--for` / `--until`), a cycle cap (`--max-cycles`) and a subagent cap per cycle (`--max-agents`; Workflow fan-outs are blocked by `hook-agent`). The no-progress breaker stops a lane whose cycles stop changing git and the progress file, and quarantine holds a lane that keeps failing. See [How it works](../how-it-works.md).

### Spend caps

`--max-tokens N` (`2000000`, `500k`, `2M`) and `--max-cost USD` on `run`, `start` and `headless`, or a default for every lane in `config.toml`:

```toml
[lane]
max_tokens = "2M"   # NIGHTLANE_LANE_MAX_TOKENS
max_cost = 5        # NIGHTLANE_LANE_MAX_COST, US dollars
```

The lane adds up what it already measures: the agent's JSON (`usage`, and `total_cost_usd` where the agent reports a price) for headless lanes, and the session transcripts for tab lanes. Tokens are counted as in the report: input, output and cache writes (cache reads are cheap re-reads and don't count). The check runs **between cycles**, so one cycle can run past the cap. The lane then finishes before the next one with the reason `budget cap reached: 2.1M tokens of 2.0M`, sends the usual finish notification, and skips the closing summary run, so nothing more is spent. `nightlane report` shows `💸 spend cap reached` and `spend: 2.1M / 2.0M tokens · $1.23 / $5.00`, and the dashboard shows tokens and cost against the caps.

Tab lanes have no price (Claude Code transcripts don't carry one), so `--max-cost` is recorded but not enforced there, and `start` says so. Use `--max-tokens` for those, or run the lane headless.

Codex and Gemini don't report a price either, so on a headless lane with `--max-cost` their cycles (as the main agent or as `--fallback-agent`) are marked `unpriced`. The start line says so, and the report shows `spend: $0.40 / $0.50 (+2 unpriced cycles)`. Add `--max-tokens` to cap those cycles too.
