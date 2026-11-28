# Example goal — prose that mentions BLOCKED without being blocked

- [x] U1 Usage-limit handling. done: 0000000
  - `billing_error`, `authentication_failed` and `account_on_hold` → status `blocked` plus one alert.
- [ ] U2 Goal-file conventions.
  - Parse `U<n>` ids, `after:U<m>`, `[P]`, `verify:`, `BLOCKED(owner): <question>` / `BLOCKED(dep:U<m>)`, `done: <sha>`, and the PROGRESS `**Ask:**` / `Result:` / `**Next:**`. Old-style goal files keep parsing.
  - Put this in a shared module used by the supervisor (open units exclude BLOCKED ones when deciding a restart) and by the dashboard.
- [ ] U3 Dashboard inbox. after:U2
  - an `attention[]` inbox: permission prompts, owner questions (BLOCKED(owner) + **Ask:**), stalled, quarantined, limit-parked, unverified ticks.
