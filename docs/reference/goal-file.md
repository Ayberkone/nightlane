# Goal-file conventions

[Docs home](../index.md) · [CLI](cli.md) · [Backends](backends.md) · [Hooks](hooks.md) · [Configuration](configuration.md) · [Goal file](goal-file.md) · [Dashboard](dashboard.md)

See [`examples/goal-template.md`](../../examples/goal-template.md). Old-style goal files without ids still parse.

`nightlane plan "<idea>"` (or `--from-issue`) writes one in this format for you, and checks an agent-written one against these rules ([CLI](cli.md#setup)).

- Write a unit as a checkbox line with an id: `- [ ] U3 Title` (a split unit may carry one lowercase letter: `U5a`, `U5b`). Tick it with proof: `- [x] U3 Title. done: <sha>`. A tick without `done:` in a goal that uses ids is flagged **unverified** on the dashboard, and [`nightlane verify`](cli.md#verify) checks every sha against git.
- `after:U1,U2` means the unit depends on U1 and U2. `[P]` means it can run in parallel. `verify: <cmd>` is a per-unit check.
- `model:<name>` on the unit line (outside backticks) runs that unit's cycle with that model in a headless lane, instead of `--model` (e.g. a cheap model for docs units, a strong one for a hard refactor). It applies to the main agent only; a fallback agent uses `--fallback-model`.
- `BLOCKED(owner): <question>` and `BLOCKED(dep:U<m>)` mark a unit as not actionable. A lane whose only open units are owner-blocked is not restarted. Instead the owner gets the questions.
- The PROGRESS file is a list of `### <date> cycle N — U<n>` blocks with `Result:`, `Evidence:`, `Learned:` and `**Next:** U<m>`. Use `**Ask:** <question>` at the start of a line for an owner question.
