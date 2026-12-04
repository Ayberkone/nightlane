# Security Policy

## Supported versions

Only the latest release gets security fixes.

## Reporting a vulnerability

Please **don't open a public issue**. Use GitHub's private vulnerability reporting: **Security → Report a vulnerability** on this repository. You should get a reply within 7 days.

Include what an attacker can do, the steps to reproduce, and the version or commit.

## Threat model, briefly

nightlane runs coding agents unattended, so its security-relevant surface is:

- **Text it types into terminals.** The supervisor and the Stop hook send keystrokes to agent panes. A bug that sends text to the wrong pane, or types into a pane with a draft, is a security bug.
- **State and dashboard files.** The state dir and the dashboard may contain repo paths, commit subjects and agent output. They are written for the local user only. The dashboard must stay readable offline and must never pull remote scripts.
- **Notifiers.** Telegram (and later webhook) credentials are read from local files or env vars and must never be logged, written to state, or shown on the dashboard.
- **`nightlane verify --run-verify` and the Action's `run-verify` input.** They run the `verify:` lines of the plan file as shell commands. Whoever can edit the plan can choose those commands. In CI, never turn `run-verify` on for pull requests from forks, and never use it in a `pull_request_target` workflow (that event runs untrusted code with your repo's secrets and a write token). The workflow `nightlane init --action` writes keeps it off for forks: `run-verify: ${{ github.event.pull_request.head.repo.fork != true }}`. Plain `nightlane verify` (without `--run-verify`) only reads git and runs nothing from the plan.
- **Agent permissions.** nightlane does not sandbox the agent. Whatever permission mode you give your agent CLI is what runs overnight. Use a dedicated branch or worktree, and never give a lane push rights it doesn't need.

Out of scope: what the agent itself chooses to do with the permissions you granted it.
