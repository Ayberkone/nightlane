# <Goal title>

Goal: <one paragraph — what "done" means and who checks it>.

Verify-all: `python3 -m unittest discover -s tests` (exit 0, and no test count lower than before)

<!-- Base: main   (optional: the branch this work lands on. Each cycle is told when it gets new commits touching files this lane changed. Remove the comment marks to use it.) -->

## HARD RULES
- Work only in `<repo>` on branch `<branch>`. Commit once per unit: `feat: U<n> <summary>`.
- Do ONE unit per cycle, then append a block to the PROGRESS file (format below).
- Decide, don't ask: when a choice stays inside this branch and is cheap to change (names, internal structure, using
  what the repo already uses, defaults), take the best-practice answer and write one line Decided: <choice> (why; to
  undo: <how>) in the progress block. Wait for the owner only on public API, CLI or file formats, data or schema
  migrations, deleting user data, new services, paid APIs or licences, security settings, or work beyond the task:
  write BLOCKED(owner): <question> — since <date> under the unit, add **Ask:** <question> (recommended: <your pick
  and why>) to the progress block, and move to another ready unit.
- Ask the owner with `nightlane ask "<question>" --option "<a>" --option "<b>" --recommend 1` (2-4 short
  options, recommend one; put the id it prints at the start of the **Ask:** line), then carry on.
- Check before you build: before starting a unit, look for its work already done (git log of this branch and its base,
  the files it names). If it is done, do not redo it: tick the unit with already done: <sha> (the existing commit) and
  write where you found it.
- Never wait on a deploy, CI run or other slow outside job inside a cycle (no polling loop, no `sleep`, no
  background wait): write `pending: <what> <id>` in the progress file, end the cycle with `NIGHTLANE: CONTINUE`,
  and check it ONCE next cycle.

<!-- several lanes: start (nightlane plan / init keep this block only when another lane of the repo is running, or
with --multi; they drop it otherwise) -->
### Several lanes at once
- Before you build, also read the other lanes' progress files. When your unit closes an item another progress file or
  the handoff file left open, append a line CLOSED: <item> — done in <sha> to that file in your branch and commit it
  with the unit, so nobody picks it up again.
- Questions about files you may not touch, or another lane's work, are for the manager: write
  `**Ask(manager):** <question>` instead of `**Ask:**`.
- Live checks: a throwaway terminal tab or workspace you open for a check gets a `nightlane-test-` name, sends no
  desktop notifications, and you close it right after the check.
<!-- several lanes: end -->

## Conventions (parsed by `nightlane/goalfile.py`)
- Each unit is a checkbox line starting with an id: `- [ ] U<n> Title`.
- `after:U1,U2` — dependencies; the unit is ready once those are ticked.
- `[P]` — may run in parallel with other `[P]` units.
- `verify: <command>` — per-unit check; run it before ticking.
- `BLOCKED(owner): <question> — since <date>` / `BLOCKED(dep:U<m>)` — not actionable; the supervisor does not
  restart a lane whose only open units are blocked, it asks the owner instead.
- `BLOCKED(wait): <until what date or event>` — the unit waits on a date or an outside event (a date gate, real
  traffic, a deploy window), not on the owner. A unit that comes after it gets `BLOCKED(dep:U<m>)`. When only waiting
  units are left, `NIGHTLANE: DONE` ends the lane as `parked: waiting on …`; never say DONE with a workable unit open.
- Tick with the commit: `- [x] U<n> Title. done: <sha>`. Always write `done: <sha>`, also for a unit that changes no code (cite that cycle's commit). A tick without it is flagged *unverified*.
- A unit titled `(fail today)` (its regression tests) is ticked with its own commit while its tests fail there (failing, not unable to run); they must pass once the fix is ticked.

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
Decided: <choice> (why; to undo: <how>), one line each, only when you decided something
Learned: <surprises, gotchas for the next cycle>
**Ask:** <owner question, only when there is one>
**Ask(manager):** <question about another lane's files or work, only when there is one>
**Next:** U<m> — <one line>
-->
