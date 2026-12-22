# Your first night

A worked first night on a toy repo: start a lane, read the morning report, land the work. Every command here is
copy-pasteable (a test checks that each `nightlane …` line parses). It takes about 5 minutes of your time; the agent
works while you sleep. Words you don't know yet: `nightlane help words`.

You need `git`, Python 3.9+, nightlane (`pipx install nightlane`) and the [`claude`](https://code.claude.com/docs)
CLI, logged in (run `claude` once).

## 1. A toy repo with one failing test

```sh
mkdir toy && cd toy && git init -b main
printf 'def divide(a, b):\n    return a / b\n' > calc.py
printf 'import unittest\nfrom calc import divide\n\n\nclass Divide(unittest.TestCase):\n    def test_by_zero_is_none(self):\n        self.assertIsNone(divide(1, 0))\n' > test_calc.py
git add . && git commit -m "calc with a failing test"
python3 -m unittest test_calc    # fails: ZeroDivisionError
```

## 2. Check your setup

```sh
nightlane doctor
```

One line per thing a lane needs, each `✓`, `!` (a warning) or `✗` with the command that fixes it. Before your first
lane it says `no lanes yet` instead of the supervisor lines. Here you will see `✗ hooks no nightlane hooks wired`:
fine for now (doctor counts it as a problem until then), the start in step 4 wires them itself (one `fixed:` line). `✗ login claude is installed but not logged in` is
not fine: run `claude` once and log in.

## 3. Look before you start

```sh
nightlane "fix the failing test in test_calc.py" --for 8h --dry-run
```

`claude` plans the task into units (here about three: reproduce it with a test, fix it, a final check), each with a
`verify:` command. You see the plan in about 10 lines and the exact `nightlane run …` it would start. Nothing runs.

## 4. Start it and go to sleep

```sh
nightlane "fix the failing test in test_calc.py" --for 8h
```

Enter starts it. What happens:

- the lane gets its own branch `nightlane/<name>` (the name comes from the plan's title, for example
  `nightlane/fix-divide-by-zero`) in its own `git worktree` under `~/.nightlane/state/worktrees/`; your checkout on
  `main` is not touched;
- in a terminal tab (herdr, tmux, cmux) it prints one line before it marks that worktree trusted in Claude Code:
  `trusting ~/.nightlane/state/worktrees/toy-… in Claude Code: editing ~/.claude.json (one key; backup: ~/.claude.json.nightlane-bak)`;
- `claude` works one unit per cycle in permission mode `auto`, commits each unit, and never pushes;
- it stops when the goal is done or after 8 hours.

Close the laptop if you like: a usage limit, a stall or a sleep is waited out and the lane resumes.

## 5. Look in while it runs (optional)

```sh
nightlane status
nightlane status --all
```

Units proven by git / claimed / total, per lane.

## 6. In the morning

```sh
nightlane report
```

For each lane: **VERIFIED (git)** — the commits and the units git proves (`✓ U1 VERIFIED 4df0ec9 …`) — and
**CLAIMED** — what the agent says it did that git does not prove. `rules:` lines show nightlane's own checks on each
tick (the commit exists, the unit's `verify:` and the goal's Verify-all pass, no test was deleted). A lane that is
ready to merge ends with a `Land it:` line; copy it.

A unit is wrong? Untick it with why, and the next run redoes it (the report prints this line with the real path):

```sh
nightlane reject ~/.nightlane/state/worktrees/toy-fix-divide-by-zero/.claude/plans/active/NIGHTLANE-fix-divide-by-zero.md U2 --note "the test still divides by zero"
```

## 7. Land it

From your toy repo, with the name the report printed:

```sh
nightlane land fix-divide-by-zero --dry-run
nightlane land fix-divide-by-zero
python3 -m unittest test_calc    # passes now, on main
```

`land` merges the lane's branch into `main`, runs the checks there, and only then moves `main`; then it removes the
lane's branch and worktree and moves the goal copy you started it from into the archive (`--keep` keeps
all three).

## By hand, without the agent planning

Instead of steps 3–4, write the goal file yourself:

```sh
nightlane init
nightlane plan "fix the failing test in test_calc.py" --template --verify "python3 -m unittest test_calc"
git add .claude/plans/active && git commit -m "goal"
nightlane run .claude/plans/active/NIGHTLANE-fix-failing-test-test-calc.md --worktree --for 8h --permission-mode auto --dry-run
nightlane run .claude/plans/active/NIGHTLANE-fix-failing-test-test-calc.md --worktree --for 8h --permission-mode auto
```

`init` wires the hooks into `.claude/settings.local.json` and writes an empty goal file,
`.claude/plans/active/NIGHTLANE-main.md`, if you would rather write every unit yourself. `plan --template` writes
`NIGHTLANE-fix-failing-test-test-calc.md` from your idea without the agent (reproduce → fix → final check); read and
edit its units before you commit it. The lane's branch is `nightlane/fix-failing-test-test-calc`, so in the morning:

```sh
nightlane land fix-failing-test-test-calc
```

## More

- `nightlane help words` — every word in one line
- [How it works](../how-it-works.md) · [CLI reference](../reference/cli.md) · [Goal file](../reference/goal-file.md) ·
  [Safety](../reference/safety.md)
