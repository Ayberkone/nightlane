# Sandbox

[Docs home](../index.md) · [CLI](cli.md) · [Backends](backends.md) · [Hooks](hooks.md) · [Configuration](configuration.md) · [Goal file](goal-file.md) · [Safety](safety.md) · [Sandbox](sandbox.md) · [Dashboard](dashboard.md)

An unattended lane is only as safe as what the agent can reach. `--permission-mode acceptEdits` plus allow-rules keeps it inside your repo's rules, but an overnight lane with `bypassPermissions` (Claude Code), `--dangerously-bypass-approvals-and-sandbox` (Codex) or `yolo` (Gemini) can run any command as you. The repo ships a `Dockerfile` and a `.devcontainer/` so that kind of lane runs in a box that sees one repo and nothing else.

## When `bypassPermissions` is acceptable

Only **inside the box**, and only when all of these hold:

- **The box sees one repo.** Only the repo is mounted (at `/work`), plus a volume for nightlane's state. Your home directory, `~/.ssh`, `~/.aws`, `~/.config/gh`, the Docker socket and other checkouts are not mounted.
- **No credential you'd mind losing.** The agent needs its own key (`ANTHROPIC_API_KEY`, or a `CLAUDE_CODE_OAUTH_TOKEN` from `claude setup-token`), and a capped key is better. Don't pass a git token with write access. With no git credentials in the box, the lane can't push, whatever the never-push guard thinks.
- **A work branch, not `main`.** The lane commits into the mounted repo, so start it on a branch you'll review (`git switch -c nightlane/night`) or use `--worktree` (see below). `nightlane run` refuses a non-worktree lane on `main`/`master` unless you pass `--allow-protected` ([Protected branches](#protected-branches)).
- **Network is the open door.** The box still has network access, so the agent can download things and could send repo contents anywhere. For code you can't let out, add an egress firewall (Docker `--network none` breaks the agent's API calls, so use a proxy allow-list) or a VM.

Outside a box (your laptop, a shared server, CI with secrets), use `acceptEdits` plus `permissions.allow` rules instead. See [Safety → Permission modes](safety.md#permission-modes).

## Docker

```sh
docker build -t nightlane --build-arg UID=$(id -u) --build-arg GID=$(id -g) .
cd ~/code/myrepo && git switch -c nightlane/night
docker run --rm -it \
  -v "$PWD":/work -v nightlane-state:/home/agent/.nightlane \
  -e ANTHROPIC_API_KEY \
  nightlane run docs/NIGHTLANE-mygoal.md --backend headless --foreground --for 8h \
    --permission-mode bypassPermissions
```

- **Image:** `python:3.12-slim-bookworm`, plus git and Node 22 (copied from `node:22-bookworm-slim`; Gemini CLI needs Node 20+). nightlane is installed from the source tree, stdlib only.
- **Agent CLIs:** `AGENT_CLIS` is a list of npm packages, `@anthropic-ai/claude-code` by default. Add `@openai/codex` or `@google/gemini-cli`, or pass `""` for none.
- **User:** a non-root `agent` user (uid/gid from `UID`/`GID`, 1000 by default), so files the lane writes into `/work` stay yours. Claude Code won't skip permission checks as root anyway. `safe.directory` is set for `/work`, so git works when the uids differ.
- **State:** `/home/agent/.nightlane` is a volume, so lanes, logs and the morning report outlive the container. Read them with `docker run --rm -v nightlane-state:/home/agent/.nightlane nightlane report`.
- **Foreground:** run headless lanes with `--foreground`. A detached runner would exit with the container. `docker run -d` keeps it running after you close the terminal.
- **Worktrees** live under the state volume (`<state>/worktrees`), not in your checkout, so `git worktree` entries point at paths that only exist in the container. Prefer a work branch in the mounted repo. If you do use `--worktree`, also mount the repo's parent or merge the branch from inside the box.
- `NIGHTLANE_NO_CAFFEINATE=1` is set: there is no `caffeinate`/`systemd-inhibit` in the box. Keep the host awake yourself.
- **Not built in CI here.** The `Dockerfile`'s shape is tested statically (`tests/test_sandbox_u35.py`). Build it once on your machine before an overnight run.

## Dev container

`.devcontainer/devcontainer.json` builds the same `Dockerfile` for VS Code, Cursor, GitHub Codespaces or the `devcontainer` CLI. It mounts the workspace at `/work`, runs as `agent`, keeps state in the `nightlane-state` volume and passes `ANTHROPIC_API_KEY` / `CLAUDE_CODE_OAUTH_TOKEN` from your local environment. Open the repo in the container, then:

```sh
nightlane run docs/NIGHTLANE-mygoal.md --backend headless --for 8h --permission-mode bypassPermissions
```

A dev container is a box for the agent, not for you. Your editor's extensions and forwarded credentials (Codespaces forwards a GitHub token, and VS Code can forward your SSH agent and git credentials) are visible inside it. For a `bypassPermissions` lane, turn credential forwarding off or use plain `docker run`.

## Protected branches

`nightlane run` refuses to start a lane **without `--worktree`** in a checkout whose branch is `main` or `master`, because the lane's per-unit commits would land straight on it:

```
refusing to start a lane on the protected branch 'main': it would commit straight onto it.
  use --worktree (a separate checkout on branch nightlane/<goal>), switch to a work branch (git switch -c nightlane/work),
  or pass --allow-protected. The list: NIGHTLANE_PROTECTED_BRANCHES (config protected_branches).
```

- **The list** is `NIGHTLANE_PROTECTED_BRANCHES` (space- or comma-separated) or `protected_branches = ["main", "release/*"]` in `config.toml`. Entries are `fnmatch` globs, and setting the list replaces the default. `none` turns the check off.
- **`--allow-protected`** starts the lane anyway, for a scratch repo or a goal that really belongs on `main`.
- **`--worktree`** is never refused: the lane gets its own `nightlane/<goal>` branch.
- A detached `HEAD`, or a directory that isn't a git repo, is not checked. `nightlane start` and `nightlane headless` (the lower-level commands `run` calls) don't check either, so existing scripts keep working.
- This is a local check. Protect the branch on your remote as well, so even an allowed push can't land on it.
