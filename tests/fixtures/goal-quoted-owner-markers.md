# Wave 6, notify: owner questions show up on the lane's own cmux tab

Goal: when a lane needs the owner, the owner sees it where the lane is and can answer from there. This is W46
(`docs/private/NIGHTLANE-batch.md` in the owner's checkout). Today owner questions (BLOCKED(owner) / **Ask:**) and
lane ends reach the owner as a plain macOS banner (`notify.py`, osascript) that does not say or open which tab, and
with two projects open in cmux the owner can't tell which lane asked.

Verify-all: `python3 -m unittest discover -s tests -p 'test_*.py'` (exit 0, and no test count lower than 1190)
Base: batch

## HARD RULES
- Work only in this worktree on branch `nightlane/batch-notify` (based on `batch`). Commit once per unit:
  `feat: U<n> <summary>`. Never push. Other commits (progress, docs) must NOT start with a unit id.
- Do ONE unit per cycle, then append a block to the PROGRESS file (format below). When you tick a unit, write
  `done: <sha>` with the sha of the commit that did it.
- Lanes run in parallel: `batch-handoff` (W39: core.py, supervisor.py, doctor.py, run.py, new handoff.py) and
  `batch-tabs` (W40: backends/cmux.py, new backends/cmux_group.py, run.py tab name, a `tabs` command in cli.py).
  Don't edit those files beyond what is written in your units; CHANGELOG.md, docs/reference/cli.md and cli.py
  dispatch get new lines only (merges keep both sides).
- No new dependencies (stdlib only), Python 3.9 compatible.
- Check every unit the way a user would: run the real command (`python3 -m nightlane …`) on temp dirs/repos and
  paste the before/after lines into Evidence. Never write to `~/.nightlane`, `~/.claude.json`, `~/.claude/` or the
  owner's checkouts (~/nightlane, ~/nightlane-*) from a test or a check: use temp dirs and set `HOME`,
  `NIGHTLANE_STATE_DIR` and `NIGHTLANE_DASHBOARD_DIR` to them.
- Tests first for new behaviour; no wall-clock-dependent tests (CONTRIBUTING.md).
- Words: plain English a first-time user understands. No internal terms. Keep the Turkish strings in i18n.py in step.
  Update docs/reference and CHANGELOG.md (add lines) for what users can see.
- Decide, don't ask: when a choice has an obvious best-practice or clearly better answer, take it and write one
  `Decided: <what and why>` line in the progress block. Only a real product or taste decision becomes
  `BLOCKED(owner): <question> — since <date>` plus an `**Ask:** <question, with your recommendation>` line.
- cmux facts (build 113, 30 Nov): `cmux notify --title T --subtitle S --body B [--reply] [--desktop true|false]
  [--workspace W] [--surface S] [--json]` posts a notification on a workspace/surface (sidebar badge, pane ring,
  macOS banner; clicking it goes to that tab) and prints its id; `--reply` allows a free-text inline reply;
  `cmux list-notifications`, `dismiss-notification --id`, `clear-notifications --workspace W`. How a reply is read
  back is not documented in `--help`: find out in U1 (try `list-notifications` / `--json` output on a throwaway
  notification you post to a throwaway workspace you create, then remove both). Never post to, clear or dismiss
  notifications on workspaces you did not create in a check.
- Put the cmux calls in a new `nightlane/backends/cmux_notify.py` (or `notify.py`), not in backends/cmux.py
  (the tabs lane edits it); hook into the existing notify path in notify.py / where alerts are sent.

## Units

- [ ] U1 Find out and write down (in Learned and in docs/reference/backends.md) exactly how cmux returns an inline
  reply: the command, its JSON, and whether it works for a notification posted from a process outside cmux (the
  supervisor runs outside any tab). Commit a small probe function with tests that parse the shape you saw.
  If replies can't be read back, say so; U3 then drops the reply part and keeps "click goes to the tab".
  - verify: `python3 -m unittest discover -s tests -p 'test_*cmux_notify*.py'`
  - AC: Evidence has the real commands and output; a test parses that output.
- [ ] U2 A lane on cmux gets its owner messages on its own tab. When a lane on the cmux backend (state has its
  surface/workspace) asks the owner (a new BLOCKED(owner) or **Ask:**), finishes, or stalls and gives up, nightlane
  posts a cmux notification on that lane's surface: title "nightlane · <project>", subtitle the lane's short name,
  body the question whole (never cut, W34) or the end line. Same message is sent once (keyed like the supervisor's
  alerts). The other channels (ntfy, Telegram, webhook) still get it; the macOS osascript banner is skipped when the
  cmux one was posted (cmux already shows a banner), so the owner never gets two. Not on cmux / cmux down → today's
  behaviour. Config `notify_cmux = auto|off`.
  - verify: `python3 -m unittest discover -s tests -p 'test_*cmux_notify*.py'`
  - AC: tests (mocked cmux): cmux lane question → one `cmux notify --surface <lane>` with the whole question and no
    osascript; headless lane → osascript as today; cmux fails → osascript fallback; the same Ask twice → one post.
- [ ] U3 Answer from the notification (only if U1 found replies readable). Owner questions are posted with
  `--reply`. When a reply is read, nightlane appends it to the lane's progress file as an `Answer:` line under the
  open Ask (the format `goalfile.py` already reads for answered asks, or add one with a test), clears that
  BLOCKED(owner) on the unit to `BLOCKED(owner) answered: <text>`, and the lane picks it up next cycle. Dismiss the
  notification once read. A reply is used once.
  - verify: `python3 -m unittest discover -s tests -p 'test_*cmux_notify*.py'`
  - AC: tests: a reply → one Answer line + the unit is workable again; the same reply read twice → one line.
- [ ] U4 Final check: Verify-all; one live check with a throwaway workspace (create it, point a fake lane state in a
  temp state dir at it, post a question through the real code path, show `list-notifications` has it on that
  surface, then remove exactly what you created) with output in Evidence; docs (notify config, backends) and
  CHANGELOG; a short owner summary (only real product decisions as **Ask:** lines). after:U1,U2,U3
  - verify: run Verify-all

<!-- PROGRESS block format (append to the progress file, newest last):

### <YYYY-MM-DD HH:MM> cycle N — U<n>
Result: <what was done>
Evidence: <test output line + sha>
Decided: <obvious choices you made, one line each>
Learned: <surprises, gotchas for the next cycle>
**Ask:** <real product decision only, with your recommendation>
**Next:** U<m> — <one line>
-->
