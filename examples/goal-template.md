# <Goal title>

Goal: <one paragraph — what "done" means and who checks it>.

Verify-all: `python3 -m unittest discover -s tests` (exit 0, and no test count lower than before)

## HARD RULES
- Work only in `<repo>` on branch `<branch>`. Commit once per unit: `feat: U<n> <summary>`.
- Do ONE unit per cycle, then append a block to the PROGRESS file (format below).
- When a unit needs an owner decision, do not guess: write `BLOCKED(owner): <question> — since <date>` under it,
  add `**Ask:** <question>` to the progress block, and move to another ready unit (or end with `NIGHTLANE: DONE`).

## Conventions (parsed by `nightlane/goalfile.py`)
- Each unit is a checkbox line starting with an id: `- [ ] U<n> Title`.
- `after:U1,U2` — dependencies; the unit is ready once those are ticked.
- `[P]` — may run in parallel with other `[P]` units.
- `verify: <command>` — per-unit check; run it before ticking.
- `BLOCKED(owner): <question> — since <date>` / `BLOCKED(dep:U<m>)` — not actionable; the supervisor does not
  restart a lane whose only open units are blocked, it asks the owner instead.
- Tick with the commit: `- [x] U<n> Title. done: <sha>`. A tick without `done: <sha>` is flagged *unverified*.

## Units

- [ ] U1 First unit.
  - verify: `python3 -m unittest tests.test_first`
  - AC: <acceptance criteria>
- [ ] U2 [P] Independent unit after:U1
  - verify: `python3 -m unittest tests.test_second`
- [ ] U3 [P] Another independent unit after:U1
- [ ] U4 Unit that needs a decision after:U2
  - BLOCKED(owner): <which option, A or B?> — since <YYYY-MM-DD>
- [ ] U5 Docs and final verification after:U2,U3,U4
  - verify: run Verify-all

<!-- PROGRESS block format (append to the progress file, newest last):

### <YYYY-MM-DD HH:MM> cycle N — U<n>
Result: <what was done>
Evidence: <test output line + sha>
Learned: <surprises, gotchas for the next cycle>
**Ask:** <owner question, only when there is one>
**Next:** U<m> — <one line>
-->
