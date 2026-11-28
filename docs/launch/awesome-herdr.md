# awesome-herdr entry (draft, not submitted)

Target list: [yigitkonur/awesome-herdr](https://github.com/yigitkonur/awesome-herdr), read 2026-11-28.

Its rules (from `CONTRIBUTING.md` and `AGENTS.md`):

- Entries go into a subcategory table in `catalog/`, not into the README, which is generated.
- After adding one, run `python3 scripts/sync-counts.py` and `npx markdownlint-cli2 "**/*.md"`.
- An entry is 1–2 plain sentences that start with a verb. No hype.
- Tables are ordered by stars.
- The project must be Herdr-specific and public.

## Where it goes

The primary place is `catalog/01-run-and-orchestrate.md` → **Autonomous coding loops that end in pull requests**: *"Bounded implement, review and fix loops that run unattended and finish with a reviewed commit or pull request."*

An alternative is **Usage-limit auto-resume and retry** in the same file. It fits less well, because waiting out a limit is only one part of what autopilot does.

## The row

Fill in the real repo path and star count at publish time, and put the row in star order.

```markdown
| [**Ayberkone/nightlane · herdr plugin**](https://github.com/Ayberkone/nightlane/tree/main/integrations/herdr) | 0 | Runs Claude Code on a goal file overnight in a Herdr tab, reads the pane's working/blocked/idle state, waits out usage limits, and counts a ticked unit only when git has its commit. A popup shows the morning report of VERIFIED vs CLAIMED units, and `autopilot verify` audits goal files from any other tool. |
```

## Before submitting (owner)

- [ ] The repo is public, has the `herdr-plugin` topic, and the plugin installs with `herdr plugin install Ayberkone/nightlane/integrations/herdr`.
- [ ] Replace `OWNER` and the star count, and move the row to its place in star order.
- [ ] Run `python3 scripts/sync-counts.py` and markdownlint in the awesome-herdr checkout.
- [ ] PR title in the list's style, e.g. `Add Ayberkone/nightlane herdr plugin`.
