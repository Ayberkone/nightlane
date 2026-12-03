# Claude Code plugin

[Docs home](../index.md) · [CLI](cli.md) · [Backends](backends.md) · [Hooks](hooks.md) · [Configuration](configuration.md) · [Goal file](goal-file.md) · [Dashboard](dashboard.md)

The repo is a Claude Code plugin marketplace with one plugin, `nightlane`, in [`plugins/nightlane/`](../../plugins/nightlane). The plugin wires the lane hooks and adds four skills. It doesn't contain nightlane itself: it calls the `nightlane` CLI, so install that first (`pipx install nightlane`, see the [README](../../README.md#1-install)).

## Install

```text
/plugin install nightlane --marketplace Ayberkone/nightlane
```

This one-step form needs Claude Code 2.1.275 or later. The two-step form works everywhere:

```text
/plugin marketplace add Ayberkone/nightlane
/plugin install nightlane@nightlane
```

From a shell: `claude plugin marketplace add Ayberkone/nightlane`, then `claude plugin install nightlane@nightlane`. To try a checkout without installing anything: `claude --plugin-dir ./plugins/nightlane`. (`Ayberkone/nightlane` becomes the real repository once it is published.)

## Skills

| Command | What it does |
|---|---|
| `/nightlane:start <goal.md> [--for 8h \| --until HH:MM]` | runs `nightlane start …` in this session, then does cycle 1. From then on the Stop hook drives the cycles. Only you can call it: the model never starts a lane on its own (`disable-model-invocation`). |
| `/nightlane:status [--all]` | this session's lane, or every lane |
| `/nightlane:report [--since 12h]` | the morning report: proven, only claimed, needs you |
| `/nightlane:verify <goal.md> [--run-verify]` | the [proof auditor](cli.md#verify): each tick VERIFIED by git or only CLAIMED, on any repo |

Each skill may run only its own `nightlane` command (`allowed-tools: Bash(nightlane:*)`, and `Bash(nightlane verify:*)` for verify).

## Hooks

[`hooks/hooks.json`](../../plugins/nightlane/hooks/hooks.json) registers the same hooks as `nightlane init` (the [hooks reference](hooks.md) lists them). Each one runs `scripts/nightlane-hook <hook>`, which:

- runs `nightlane plugin-hook <hook>` with the hook's JSON on stdin; `NIGHTLANE_BIN` overrides the program, e.g. `NIGHTLANE_BIN="python3 -m nightlane"` from a checkout;
- when `nightlane` is not on `PATH`, prints an install hint to stderr and exits 0, so a missing CLI never breaks a session.

**With `nightlane init` as well:** `plugin-hook` steps aside for every hook that the project, local or user `settings.json` already wires, so a hook never fires twice and a cycle is never counted twice. You can install the plugin on top of an `init` setup, or remove the `init` hooks and keep only the plugin.

`nightlane doctor` counts the hooks as wired when a settings file enables `nightlane@<marketplace>` in `enabledPlugins`. A session started with `--plugin-dir` doesn't appear there, so doctor can't see it.

## What the plugin doesn't do

- **statusLine:** a plugin can't set one. `nightlane init` adds `nightlane statusline` (it records rate limits for the dashboard). Without it, lanes still run, but the dashboard shows fewer limit details.
- **Goal template:** `nightlane init` writes the goal and PROGRESS files. With only the plugin, run `nightlane init --dry-run` to see what it would write, or copy [`examples/goal-template.md`](../../examples/goal-template.md).
- **Installing the CLI:** the plugin docs describe installing Node dependencies, but nothing for Python packages, so the CLI is a separate `pipx install`.

## Checking it

```sh
claude plugin validate plugins/nightlane --strict   # the plugin
claude plugin validate . --strict                   # the marketplace
```

Both pass. `tests/test_plugin.py` runs them when `claude` is installed. It also checks that `hooks.json` matches `nightlane init`'s hook list, that the marketplace entry name and version match `plugin.json`, the skill frontmatter, the wrapper, and that hooks don't fire twice.

Sources (read 2026-11-28): [plugin manifest](https://code.claude.com/docs/en/plugins/manifest-reference), [marketplace](https://code.claude.com/docs/en/plugins/marketplace-reference), [plugin components](https://code.claude.com/docs/en/plugins/components), [skills](https://code.claude.com/docs/en/skills), [hooks](https://code.claude.com/docs/en/hooks), [plugin CLI](https://code.claude.com/docs/en/plugins/cli-reference).
