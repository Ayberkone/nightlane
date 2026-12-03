# Facts sheet for the launch posts (draft, nothing posted)

Every number a post uses must be on this page (`tests/test_launch_copy_u1.py` checks each post that carries the
`<!-- facts: docs/launch/facts.md -->` marker). If a number changes, change it here first, then in the posts.

Taken on **2026-12-03** (before the 16:00 code freeze). Re-run before posting.

## Numbers from real use (`night_stats.py`)

How they were made: `python3 docs/launch/night_stats.py --state-dir DIR --json` on each nightlane state dir on the
owner's machine (the default one and one per-project one). The script copies the dir to a temp dir and reads only
the copy; it prints counts, no names or paths. Counts are summed across the two dirs. Nights and days overlap
between dirs, so they are not summed: the larger of the two is used, which makes them a lower bound.

| What | Count |
|---|---:|
| Nights with a lane running between 00:00 and 06:00 (at least) | 3 |
| Calendar days from first start to last finish (at least) | 5 |
| Lanes (one goal file each) | 80 |
| Lane-hours of unattended run | 105.9 |
| Cycles (one /clear + resume each) | 458 |
| Cycles with a per-cycle record | 452 |
| …of which git HEAD moved | 447 |
| Unit ticks the agent claimed (recorded cycles) | 352 |
| …of which landed in a cycle with a new commit | 352 |
| Usage limits hit and waited out | 0 |
| Stalls (resume prompt never reached the session) | 38 |
| …recovered without the owner | 23 |
| Quarantines | 0 |
| Resumes by command (owner or supervisor) | 30 |
| Supervisor hand-offs to a manager lane | 65 |
| Machine sleeps detected | 26 |
| Output tokens (recorded cycles) | 7,119,268 |
| How lanes ended | done 64, stopped by command 3, cycle budget 2, deadline 2, blocked on owner 1, other 3 (5 still running) |

Read with care: 352 of 352 claimed ticks had a commit in the same cycle. That is a property of these lanes (they
run with nightlane's own checks on), not proof that agents never over-claim; the toy run below shows what
happens when one does.

## Numbers from the 1-minute try

| What | Value | How it was made |
|---|---|---|
| `nightlane demo` run time | 11 s | `nightlane demo --no-open --dir <tmp>` in a temp `HOME`, `NIGHTLANE_CONFIG=/dev/null`; it prints `Done in 11 s. 3 lanes ran through one night.` |
| Lanes in the demo night | 3 | same run |
| Demo result | 7 of 8 units proven by git, 1 open because it needs the owner (a PyPI name) | `nightlane status` / `nightlane verify` on the three demo goal files (3/3, 2/2, 2/3) |

## "The agent said X, nightlane caught Y" (toy run, reproducible)

A temp git repo with a goal file where both units are ticked `[x]`. U1 has only an empty commit
`feat: U1 add a --dry-run flag`; U2 has no commit at all. `nightlane verify GOAL.md` printed (exit code 1):

```
✗ 1/2 ticks proven by git, 1 only claimed
✓ VERIFIED U1  c1b5db2 feat: U1 add a --dry-run flag  (matched by commit subject)
    ! suspicious: empty commit (touches no files)
✗ CLAIMED  U2  (no sha on the line; add `done: <sha>`)
1/2 ticks proven by git, 1 only claimed, 1 suspicious; 0 units still open
```

So the story: the agent ticked 2 of 2 units; git proves 1, and that 1 is an empty commit.

## What a user can do today (from CHANGELOG `## Unreleased` and `nightlane help all`)

Checking what any agent did (lead):
- `nightlane verify <goal.md>`: each ticked unit is VERIFIED (a real commit) or only CLAIMED; flags suspicious
  ticks without changing their status (an empty commit, one that only touches the goal/progress files, the same
  sha on two units, a commit not on HEAD's history); `--run-verify` re-runs each unit's verify command,
  `--at-commit` at the unit's own commit; `--json` / `--markdown`; a non-zero exit code when something is only claimed.
- The GitHub Action (`action.yml`, `uses: Ayberkone/nightlane@…`): the same check on every PR, no dependencies,
  no install step, Linux and macOS runners.
- `nightlane demo`: a three-lane night on a toy repo in about 10 s (the README's figure; 11 s measured on 2026-12-03), no agent and no account needed; ends with
  commands to paste.
- `nightlane accept` / `nightlane reject`: you settle a CLAIMED unit by hand.

Running agents overnight (second):
- `nightlane "<task>"`: plans the task, shows the plan, then runs it unattended in its own git worktree.
- Lanes check every tick themselves: a unit counts only when git can see it; the proof is read in the lane's own
  repo (W133), and the checks run the picked tests each cycle and all tests at the end (W134, faster checks).
- Agents ask with `nightlane ask`; you answer with `nightlane answer <id>` or on one local inbox page (W126–W129).
- A terminal or Mac crash costs minutes, not the night: `nightlane recover` (W115–W123, W132).
- Every lane of a project on one screen with its progress (cmux), finished tabs close themselves (W94–W103, W130,
  W143).
- `nightlane land <lane>` takes a finished lane into its base branch; `nightlane report` the next morning.
- Backends: cmux, tmux, herdr, headless; experimental `--backend claude-bg`.

## Other numbers the posts may use

Plain figures that are not measurements: Python 3.9 (minimum version), 1 command, 1 minute (the try), 0 install
steps (the Action). Platform limits the drafts note for the owner (not claims): 280 characters per X post, 80 per
Show HN title, 1300 per LinkedIn post.
