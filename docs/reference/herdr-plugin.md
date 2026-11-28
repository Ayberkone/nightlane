# herdr plugin

`integrations/herdr/` is a [herdr](https://github.com/herdrdev/herdr) plugin. From inside herdr you can start a lane in a new tab, check lane status, read the morning report, and check a goal's ticks against git. It's a thin launcher: everything goes through the `autopilot` CLI, so install that first (`pipx install …`, see the [README](../../README.md)).

## Install

```sh
herdr plugin install Ayberkone/nightlane/integrations/herdr      # once the repo is public
herdr plugin link /path/to/autopilot/integrations/herdr      # from a checkout, for development
herdr plugin action list --plugin autopilot
```

Requirements: herdr 0.9.5 or newer (the version it was tested on), `python3`, and `git`. It runs on macOS and Linux.

## What it adds

| Action (`herdr plugin action invoke …`) | Popup | Runs |
|---|---|---|
| `autopilot.run` | lists the goal files in the focused pane's repo, newest first, and asks for run flags | `autopilot run <goal> --backend herdr --cwd <repo> <flags>` |
| `autopilot.status` | lane status | `autopilot status --all` |
| `autopilot.report` | morning report | `autopilot report` |
| `autopilot.verify` | picks a goal file | `autopilot verify <goal> --repo <repo>` |

- Each action opens a popup (`plugin pane open`). The popup stays open until you press Enter, so you can read the output.
- The repo is the git top level of the **focused pane's directory**, taken from `focused_pane_cwd` in `HERDR_PLUGIN_CONTEXT_JSON` (with `workspace_cwd` as a fallback). It's never the plugin's own directory.
- The goal files it looks for are `.claude/plans/active/AUTOPILOT*.md` (what `autopilot init` writes), `docs/AUTOPILOT*.md`, `AUTOPILOT*.md` and `goals/*.md`. `*-PROGRESS.md` files are skipped. You can also type a path relative to the repo.
- The `run` popup starts the lane in a **new herdr tab**, through the same herdr backend `autopilot run --backend herdr` uses (see [Backends → herdr](backends.md#herdr)). The supervisor then reads herdr's working/blocked/idle state for that pane.

The plugin also has an **event hook**: `[[events]] on = "pane.agent_status_changed"` runs `launcher.py event`. When a pane turns `blocked`, `idle` or `done`, it runs `autopilot supervisor kick <pane> <status>`. That command ignores panes that aren't a live lane's, wakes the running supervisor at once (`<state>/supervisor/kick.json`), and starts the supervisor if a lane needs one and none is running. Other statuses, bad event JSON and a missing CLI do nothing, and the hook always exits 0. herdr runs it for every pane in the session, so it stays cheap: one CLI call per status change.

Bind an action to a key in herdr's `config.toml`:

```toml
[[keys.command]]
key = "prefix+a"
type = "plugin_action"
command = "autopilot.run"
description = "autopilot: run a goal"
```

## Configuration

- **Run flags:** the first non-comment line of `$(herdr plugin config-dir autopilot)/run-args` is the default answer to the "run flags" prompt. Without that file the default is `--for 8h --permission-mode acceptEdits`. Pick a permission mode you trust for the repo, because without one an unattended lane stops at every permission prompt.
- **Finding the CLI:** `AUTOPILOT_BIN` in herdr's environment wins (for example `python3 -m autopilot` from a checkout). Otherwise it uses `autopilot` on `PATH`, then `~/.local/bin/autopilot` (pipx), `/opt/homebrew/bin` and `/usr/local/bin`. herdr can start with a shorter `PATH` than your shell. If the CLI can't be found, the popup says how to install it and exits 127.

## How it's tested

`tests/test_herdr_plugin.py` checks the manifest shape and the launcher's goal picking, flags and argv with a fake runner. It also runs a real **isolated** herdr server (a temp `HOME`, `HERDR_HOME`, config and socket, never your session) and checks four things:

- the plugin links;
- its four actions and popup panes are listed;
- `autopilot.status` runs and succeeds;
- the `verify` pane, opened as a split so it can be read, picks the goal and runs a fake `autopilot` in the focused pane's repo.

`tests/test_herdr_events_u31.py` covers the event side. A real isolated server, with the plugin linked, gets a `pane.report_agent` status change: `HerdrBackend.watch` sees `blocked`, and the hook calls the fake `autopilot supervisor kick <pane> blocked` (but not for `working`). The event JSON herdr hands the hook is `{"event": "pane_agent_status_changed", "data": {"pane_id", "agent_status", …}}`, with underscores in the name, while the `events.subscribe` stream spells it `pane.agent_status_changed`. Both are accepted.

## Sources

The manifest format comes from herdr's [plugin docs](https://github.com/herdrdev/herdr/blob/v0.9.5/docs/next/website/src/content/docs/plugins.mdx) and [marketplace docs](https://github.com/herdrdev/herdr/blob/v0.9.5/docs/next/website/src/content/docs/marketplace.mdx) at v0.9.5, read on 2026-11-28. It was checked against herdr 0.9.5: `plugin link`, `plugin action list/invoke`, `plugin pane open` and the injected env/context were inspected with a probe plugin. The `[[events]]` table follows the plugin docs and herdr's `agent-telegram-notify` example (ogulcancelik/herdr-plugin-examples), and was checked with a probe hook on 0.9.5 (U31).

## Marketplace

[herdr.dev/plugins](https://herdr.dev/plugins/) indexes public GitHub repos that have the **`herdr-plugin`** topic and a parseable `herdr-plugin.toml` on the default branch (at the root or in subdirectories, so `integrations/herdr/` counts). It refreshes every 30 minutes. Adding the topic is part of publishing (U99). The draft entry for the awesome-herdr list is in [docs/launch/awesome-herdr.md](../launch/awesome-herdr.md).
