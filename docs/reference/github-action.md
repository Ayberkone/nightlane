# GitHub Action: `nightlane verify` in CI

The repo root is a composite GitHub Action. It runs [`nightlane verify`](cli.md#verify) on a goal file and
answers one question on every push or PR: **which ticked units are proven by git, and which are only claimed?**

- No install step and no dependencies: it runs the action's own checkout with the runner's `python3` (3.9+, stdlib only).
- Linux and macOS runners. Windows runners aren't supported yet.
- It writes a VERIFIED/CLAIMED table to the job summary, adds a `::warning` annotation on the goal file for each claimed or suspicious tick, and gives you the same Markdown as an output you can post as a PR comment.

## Quick start

In your repo, run:

```sh
nightlane init --action
git add .github/workflows/nightlane-verify.yml
git commit -m "Add the nightlane verify workflow"
```

`nightlane init --action` writes `.github/workflows/nightlane-verify.yml` and nothing else (no hooks, no goal file).
Its `goal:` is the plan `nightlane verify` finds on its own (`PLAN.md`, `TODO.md`, … in the root or `docs/`); with
no plan yet it stays empty, and the action then looks for one on every run. It never overwrites a workflow that is
already there (it says so and exits 1); `--dry-run` prints the file instead. Re-running each item's `verify:`
command is off; the file has the two commented lines that turn it on. The file it writes is close to this one:

```yaml
# .github/workflows/verify.yml
name: verify
on: [push, pull_request]
permissions:
  contents: read
jobs:
  verify:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with:
          fetch-depth: 0          # required: see below
      - uses: Ayberkone/nightlane@v3  # replace Ayberkone/nightlane with the published repo
        with:
          goal: docs/GOAL.md
          # re-run each unit's `verify:` at its own commit; off for PRs from forks (their commands are untrusted)
          run-verify: ${{ github.event.pull_request.head.repo.fork != true }}
          at-commit: ${{ github.event.pull_request.head.repo.fork != true }}
```

**What this proves.** Without `run-verify`, VERIFIED only means the tick points at a real commit that is not older
than the goal file; it does not prove the code is right. With `run-verify` and `at-commit`, each unit's `verify:`
command is run again at that unit's own commit, and a unit whose command fails there is CLAIMED. Drop those two
lines if your `verify:` commands need secrets or a long build.

**`fetch-depth: 0` is required.** `actions/checkout` fetches one commit by default. In that shallow clone,
every older `done: <sha>` looks unknown and is reported CLAIMED. The action detects a shallow clone, says so in
the summary and as a warning, and sets the `shallow` output to `true`.

**Commit the goal file before the lane starts.** A tick counts as new when its commit is not older than the
commit that first added the goal file. If the goal file only reaches git after the work (with its ticks already in
it), those ticks can't be dated, and the report notes that next to each one.

## Inputs

| Input | Default | Meaning |
|---|---|---|
| `goal` | `''` | The goal file, relative to the workspace. Empty: the plan is found the way a goal-less `nightlane verify` finds it (exactly one, or the step fails with exit 2 and names what it found). Any Markdown checklist works (ids and `done:` optional; see [verify](cli.md#verify)). |
| `repo` | the repo that holds the goal | The git repo to audit, if it's a different one. |
| `run-verify` | `'false'` | `'true'` also runs each ticked unit's `verify:` line with bash in the repo root, on this checkout. These are shell commands from the goal file, so turn this on only for goal files you trust. That excludes PRs from forks. |
| `at-commit` | `'false'` | With `run-verify: 'true'`, run each `verify:` line at the unit's own commit in a temp git worktree, not on this checkout (see [`--at-commit`](cli.md#verify)). Needs `fetch-depth: 0`. `'true'` without `run-verify` is an input error. |
| `unit-age` | `'false'` | `'true'` also claims a tick whose commit is older than the commit that added its `- [ ] U<n>` line (see [`--unit-age`](cli.md#verify)). |
| `fail-on-claimed` | `'true'` | Fail the step when any tick is only claimed. With `'false'` the step only reports. |
| `strict` | `'false'` | `'true'` also fails the step when any tick is flagged suspicious (the same commit on two units, an empty commit, a commit that only touches the goal or progress file, a commit not in `HEAD`'s history), and on any claimed tick whatever `fail-on-claimed` says. Same as [`nightlane verify --strict`](cli.md#verify). |
| `timeout` | `'300'` | Seconds per `verify:` command. |

Inputs reach the script as environment variables. They're never pasted into the shell line, so a goal path
can't inject commands.

## Outputs

| Output | Value |
|---|---|
| `ok` | `true` when every tick is proven |
| `verified`, `claimed`, `open`, `suspicious` | counts |
| `shallow` | `true` when the checkout is shallow, which makes the results unreliable |
| `comment` | the Markdown report, ready for a PR comment |
| `comment-file` | the same Markdown as a file in `$RUNNER_TEMP` |
| `json-file` | the `nightlane verify --json` result as a file in `$RUNNER_TEMP` |

Exit code: 0 when every tick is proven (or when `fail-on-claimed` is `'false'`), 1 when something is only
claimed (with `strict: 'true'`, also when a tick is suspicious), 2 for a bad input or an unreadable goal file.
Without `strict`, a suspicious tick only warns, so existing workflows keep passing.

## Post the report as a PR comment

This uses the `gh` CLI that GitHub-hosted runners already have, so no third-party action is needed:

```yaml
jobs:
  verify:
    runs-on: ubuntu-latest
    permissions:
      contents: read
      pull-requests: write
    steps:
      - uses: actions/checkout@v7
        with:
          fetch-depth: 0
      - id: verify
        uses: Ayberkone/nightlane@v3
        with:
          goal: docs/GOAL.md
          fail-on-claimed: 'false'   # comment first, then fail below
      - if: github.event_name == 'pull_request'
        env:
          GH_TOKEN: ${{ github.token }}
        run: gh pr comment "${{ github.event.pull_request.number }}" --body-file "${{ steps.verify.outputs.comment-file }}" --edit-last --create-if-none
      - if: steps.verify.outputs.ok != 'true'
        run: exit 1
```

`--edit-last --create-if-none` updates the bot's previous comment instead of adding a new one on every push.
Older `gh` versions don't have `--create-if-none`; drop both flags there.

## Scheduled lane: a nightly headless run that opens a PR

> This is a recipe, not something this repo runs. It spends API credit on every run and lets an agent edit code
> unattended, so read [sandbox](sandbox.md) and [safety](safety.md) first and start with a small `--for`.

A GitHub-hosted runner is already a throwaway box: a fresh VM per job, your repo only, and secrets you choose. That
makes it a reasonable place for an unattended headless lane. The job below runs on a `schedule:`, works in its own
git worktree on a new branch, then pushes that branch and opens a PR whose description is the morning report
(`nightlane report --pr-body`): the VERIFIED/CLAIMED table, what needs you, and the commits.

```yaml
# .github/workflows/nightly-lane.yml
name: nightly lane
on:
  schedule:
    - cron: '0 1 * * 1-5'      # 01:00 UTC on weekdays
  workflow_dispatch: {}         # and by hand
permissions:
  contents: write               # push the lane's branch
  pull-requests: write          # open the PR
concurrency:
  group: nightly-lane
  cancel-in-progress: false
jobs:
  lane:
    runs-on: ubuntu-latest
    timeout-minutes: 330        # under the 6 h job limit, above --for
    env:
      NIGHTLANE_STATE_DIR: ${{ runner.temp }}/nightlane-state
      NIGHTLANE_NO_CAFFEINATE: '1'
      BRANCH: nightlane/nightly-${{ github.run_id }}
    steps:
      - uses: actions/checkout@v7
        with:
          fetch-depth: 0
      - uses: actions/setup-node@v4
        with:
          node-version: 22
      - run: npm install -g @anthropic-ai/claude-code
      - run: pipx install "nightlane>=3,<4"
      - run: |
          git config user.name  "nightlane[bot]"
          git config user.email "nightlane@users.noreply.github.com"
      - name: Run the lane
        env:
          ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
        run: |
          nightlane run docs/GOAL.md --backend headless --worktree --branch "$BRANCH" \
            --worktree-dir "$RUNNER_TEMP/lane" --foreground --for 5h --max-cost 5 \
            --permission-mode bypassPermissions
      - name: Open the PR
        if: always()
        env:
          GH_TOKEN: ${{ github.token }}
        run: |
          nightlane report --pr-body --since 6h --out "$RUNNER_TEMP/pr-body.md"
          if [ -z "$(git log --oneline "HEAD..$BRANCH" 2>/dev/null)" ]; then
            echo "The lane made no commits; no PR." >> "$GITHUB_STEP_SUMMARY"; exit 0
          fi
          git push origin "$BRANCH"
          gh pr create --head "$BRANCH" --title "nightlane: nightly lane $(date -u +%F)" \
            --body-file "$RUNNER_TEMP/pr-body.md" --draft
```

Notes:

- **`--foreground`** keeps the runner in the job's process. A detached runner would be killed when the step ends.
- **`--worktree --branch`** keeps the lane off the default branch. Without them, `run` refuses to start on
  `main`/`master` (see [protected branches](sandbox.md)). The lane itself never pushes (`--allow-push` is off); the
  workflow pushes the branch after the lane has stopped.
- **`bypassPermissions`** is acceptable here only because the runner is disposable and the token can do no more
  than push a branch and open a PR. Drop it to `acceptEdits` if your goal's `verify:` commands or build need
  secrets you would mind leaking, and never use it on a self-hosted runner.
- **Budget:** `--for` and `--max-cost` (or `--max-tokens`) bound the spend. Keep `timeout-minutes` above `--for` so
  the lane ends on its own deadline and still writes its progress entry.
- **`--draft`** makes a human mark it ready. Pair it with the [verify job](#quick-start) on `pull_request`, so the
  PR's checks re-audit the ticks independently of the report.
- **`if: always()`** on the PR step means a lane that hit its deadline or budget still hands over what it proved.
- `nightlane report --pr-body` reads the lane state from `NIGHTLANE_STATE_DIR`. Add `--lane <goal name or branch>`
  when one state dir holds several lanes.

GitHub's docs: [`schedule`](https://docs.github.com/en/actions/writing-workflows/choosing-when-your-workflow-runs/events-that-trigger-workflows#schedule)
(scheduled runs can be delayed at busy times and are turned off in public repos after 60 days without activity),
[job limits](https://docs.github.com/en/actions/administering-github-actions/usage-limits-billing-and-administration#usage-limits)
and [`gh pr create`](https://cli.github.com/manual/gh_pr_create).

## Without the action

The action is a thin wrapper, and the same check works in any CI:

```sh
pipx install nightlane      # or from a checkout: pipx install . (or uninstalled: python3 -m nightlane …)
nightlane verify docs/GOAL.md --run-verify --at-commit --markdown >> "$GITHUB_STEP_SUMMARY"   # exit 1 if anything is only claimed
nightlane verify docs/GOAL.md --json > verify.json
```

## This repo runs it in CI

The `verify` job in `.github/workflows/ci.yml` runs the action (`uses: ./`) on `examples/goal-template.md`
as a smoke test of the action itself.

Source: `action.yml` and `nightlane/gha.py`. GitHub's docs on [composite actions](https://docs.github.com/en/actions/sharing-automations/creating-actions/creating-a-composite-action),
[metadata syntax](https://docs.github.com/en/actions/sharing-automations/creating-actions/metadata-syntax-for-github-actions),
[`GITHUB_OUTPUT` / `GITHUB_STEP_SUMMARY`](https://docs.github.com/en/actions/writing-workflows/choosing-what-your-workflow-does/workflow-commands-for-github-actions)
and [`fetch-depth`](https://github.com/actions/checkout#usage).
