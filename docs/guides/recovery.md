# When cmux or the Mac crashes

A crash of the terminal (or a reboot) costs minutes, not the night. nightlane brings the lanes back by itself; you only decide about your own chats.

## What survives a crash

- **Survives:** lane state (`~/.nightlane/state/<tab>.json`), the worktrees and their uncommitted files, the tab ids, the supervisor (it is not a child of cmux), your reminders.
- **Dies:** every `claude` process in every tab. The tabs come back as a bare shell (`zsh`); a tab can also be gone.
- **Recorded beforehand, so it can be undone:** each lane's last Claude session id and how it was started (folder, nightlane's env, permission mode), and each project's manager tab's session id.

## What nightlane does by itself

1. **It notices.** cmux answers again after being down, the cmux app has a new process id, a lane tab is a shell, or the computer booted since a lane last spoke.
2. **It waits for the tabs to settle:** no change for 30 s, at most 3 min.
3. **It relaunches each lane's agent:** it types `cd <worktree> && <env> claude --resume <that lane's session>` into the shell. With no session id recorded it uses `--continue` and says so. A gone tab gets a new tab in the lane's layout and the lane's files follow it. Each project's manager tab gets `claude --resume <its own session>` (with several managers, after `cd <its repo>`).
4. **It waits for an idle Claude prompt (up to 2 min), then resumes the lane as usual.** If the crash cut a cycle mid-way, the resume prompt tells the agent the crash time and its `git status --short`, and that background jobs (tests, Verify-all) were killed and must run again before a unit is ticked.
5. **It sends one notify:** `cmux restarted at 22:58 — 4 lanes back, manager back; 6 other chats are shells: nightlane recover --chats`.

It types only the relaunch line into a shell, and never into a tab nightlane did not open. Each lane counts against the quarantine gate like any other action. Paused lanes get their agent back but stay paused. Lanes past their deadline are left alone. Turn it off with `NIGHTLANE_SUP_AUTO_RECOVER=0` (config `[sup] auto_recover`); then you get an "agent gone" message per lane instead.

**After a reboot**, a supervisor that starts by itself does the same. How it starts depends on where your lanes run:

- **cmux:** `nightlane supervisor install-shell`. cmux only talks to programs started inside its tabs, so a supervisor started by launchd is refused ("Access denied"). Instead, one marked block in your shell startup file (picked from `$SHELL`: `~/.zshrc`, `~/.bashrc`, or a fish `conf.d` file; `--rc FILE` picks another, e.g. `~/.bash_profile` when your bash login shell does not read `~/.bashrc`) runs `nightlane supervisor ensure` quietly in the background whenever a cmux tab opens a shell; outside cmux it does nothing, and with a supervisor already running it is a no-op. It prints the block and the file before it writes; `--dry-run` writes nothing; `nightlane supervisor uninstall-shell` removes exactly the block. Opening cmux after the reboot is enough: the first tab starts the supervisor and the lanes come back in their tabs.
- **tmux or headless:** `nightlane supervisor install-launchd` (macOS) or `install-systemd` (Linux) writes a job that starts the supervisor at login. If a lane runs in cmux and cmux is not open yet, it tells you once: open cmux and the lanes come back in their tabs, or else they carry on headless at the usual fallback time. Under cmux, `install-launchd` writes nothing, says why and points to `install-shell`; `--force` writes it anyway.

## By hand

```sh
nightlane recover --dry-run   # what it would do, per tab; types nothing
nightlane recover             # do it now (one line per tab: "fix-tabs: agent restarted, cycle 9 resumed")
nightlane recover --chats     # your own chats left as shells: lists them with titles, asks once (y/N), then types
                              # each tab's own cmux resume command; never run by the supervisor
nightlane doctor              # "recovery: ready", or what is missing
```

`doctor` says what is missing: under cmux no shell block (`nightlane supervisor install-shell`), elsewhere no launchd plist / systemd unit (`nightlane supervisor install-launchd` or `install-systemd`), live lanes without a recorded session id, auto recovery switched off, or a supervisor that cmux refuses. A supervisor cmux refuses cannot type into lane tabs; when a `dev.nightlane.supervisor` plist is in `~/Library/LaunchAgents`, `doctor` names it as the cause and prints the line that unloads and removes it. Then run `nightlane supervisor ensure` once in a cmux tab (and `install-shell` so it comes back after the next reboot).

## Reminders that outlive the session

A timer inside a Claude session dies with it. For anything past tonight, use:

```sh
nightlane remind add 08:00 "check the overnight merge"   # or "2026-12-03 09:30"; --tab <surface> for another tab
nightlane remind list
nightlane remind rm 3
```

Reminders live in the state folder and survive crashes and reboots. The supervisor types each due one into the manager tab of the project it was set in, but only when Claude is idle at its prompt (never into a shell). If it cannot do that within 15 min, or the tab is gone, the reminder goes to your notify channel instead.
