# nightlane docs

nightlane checks what any agent did: a ticked unit counts only when its commit is in git and nightlane has run that unit's tests itself, so a tick whose test fails is rejected. It can run the agent overnight too, and the morning report separates what git can prove from what the agent only claims. `nightlane verify` checks any branch, also in CI with the [GitHub Action](reference/github-action.md). Start with the [README](../README.md) for the pitch, the install and the demo (about 10 s).

## Start here

- [README](../README.md): install, `nightlane demo`, a real lane in 5 minutes
- [Your first night](guides/first-night.md): a worked first night on a toy repo, from the start to the morning report to `land`; the words: `nightlane help words`
- [How it works](how-it-works.md): lanes and cycles, the supervisor, VERIFIED vs CLAIMED, what breaks overnight, landing a finished lane

## Guides

- [Your tabs in cmux](guides/tabs.md): one screen per project (the manager left, lanes tiled), `nightlane go`, `nightlane tabs tile`, what nightlane will and won't touch
- [The inbox page](guides/inbox.md): one page for every open question and suggestion, answered without opening a terminal tab — `nightlane inbox`
- [When cmux or the Mac crashes](guides/recovery.md): what survives, what nightlane brings back by itself, `nightlane recover`, `recover --chats`, `nightlane remind`

## Reference

| Page | What's in it |
|---|---|
| [CLI](reference/cli.md) | Every `nightlane` command and flag, including [`verify`](reference/cli.md#verify), the proof auditor for any repo |
| [Backends](reference/backends.md) | herdr, tmux, cmux and headless: detection, lane ids, busy/draft checks, the status pill |
| [Hooks](reference/hooks.md) | The Claude Code hooks nightlane wires and what each one does |
| [Configuration](reference/configuration.md) | `~/.nightlane/config.toml` and every `NIGHTLANE_*` variable |
| [Goal file](reference/goal-file.md) | Unit ids, `after:` deps, `verify:`, `BLOCKED(owner)`, `done: <sha>`, the PROGRESS format |
| [Claude Code plugin](reference/claude-plugin.md) | Install from the marketplace, the four `/nightlane:*` skills, how its hooks and `nightlane init`'s live together |
| [herdr plugin](reference/herdr-plugin.md) | `herdr plugin install`, the run/status/report/verify popups, key bindings, the awesome-herdr draft |
| [GitHub Action](reference/github-action.md) | `nightlane verify` in CI: inputs, outputs, the job-summary table, posting a PR comment, `fetch-depth: 0` |
| [MCP server](reference/mcp.md) | `nightlane mcp`: status, report, verify, pause, resume and queue tools for Claude Code, Cursor, Codex, Gemini and any MCP client |
| [Safety](reference/safety.md) | Permission modes per agent, the never-push guard (`--allow-push`), git-level backstops |
| [Sandbox](reference/sandbox.md) | The `Dockerfile` and dev container, when `bypassPermissions` is acceptable, protected branches (`--allow-protected`) |
| [Dashboard](reference/dashboard.md) | The offline HTML page: inbox, lanes, timeline, meters |

## Project

- [Contributing](../CONTRIBUTING.md) (running the tests: `python3 -m unittest discover -s tests -p 'test_*.py'`)
- [Changelog](../CHANGELOG.md) · [Security](../SECURITY.md) · [Code of conduct](../CODE_OF_CONDUCT.md)
- [Launch kit](launch/README.md): the VHS tape behind the README GIF, how to re-record it, and post drafts
- [Research notes, 2026-11-27](RESEARCH-2026-11-27.md): the failure modes and patterns behind v2
