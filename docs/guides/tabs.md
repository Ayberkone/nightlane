# Your tabs in cmux: one screen per project

nightlane puts every running lane of a project on one screen next to the tab you talk to. It only does this in [cmux](../reference/backends.md#cmux). In tmux, herdr or headless, lanes open the way those backends always did.

```
 sidebar                       the workspace "nightlane ★ talk here"
 ┌─────────────────────┐       ┌──────────────────┬──────────────────┬──────────────────┐
 │ nightlane ★         │       │                  │ fix-tabs · 5/8   │ docs-pass · 2/6  │
 │  nightlane ★ talk … │       │   the manager    │                  │                  │
 │  2 lanes running ·  │       │   (you talk      ├──────────────────┴──────────────────┤
 │  1 question for you │       │    here)         │ api-gate · 1/4                      │
 │  ▰▰▰▱▱ 8/18 units   │       │                  │                                     │
 └─────────────────────┘       └──────────────────┴─────────────────────────────────────┘
```

## What you see

- **One workspace per project, named `<project> ★ talk here`.** The manager tab sits in the left pane. That is the Claude tab finished lanes report to and the one you talk to. The workspace is the first in a pinned sidebar group called `<project> ★`.
- **Its second line in the sidebar is live:** `2 lanes running · 1 question for you`, or `all quiet`. You can see which project needs you even with the group folded.
- **Its progress bar adds up every running lane:** `3 lanes · 14/25 units`, or one lane's `5/8 units`. It is cleared when no lane runs.
- **Each lane gets its own pane** to the right of the manager. Each new lane splits the largest pane: a wide pane splits to the right, a tall one splits down, so the panes stay a grid instead of getting thinner and thinner. A lane's tab title is `<short name> · 5/8`. When Claude retitles the tab after its topic, nightlane puts that title back. The lane's sidebar pill shows a text bar: `▰▰▰▱▱ U 5/8 · c 8/20`. While nightlane itself checks the lane (the tick checks after a cycle, the final check, a review round) the agent's prompt is empty on purpose: the pill turns blue and says `checking · final check · …`, and the tab title reads `<short name> · 5/8 · checking`. Both go back when the agent's next cycle starts or the lane finishes.
- **Past `cmux_max_panes` (default 6) lane panes**, a new lane opens as a tab in the lane pane that has the fewest tabs.
- **A lane goes to its own project's screen**, even when you start it from another project's manager tab. If that project has no manager yet, the lane gets a workspace of its own.

## Commands

```sh
nightlane go                  # bring this project's manager tab to the front, from any shell
nightlane go shopapp          # the same for a named project
nightlane tabs                # which tab is what: role and one action per tab (talk here / leave it / can close)
nightlane tabs tile           # give every stacked lane its own pane now (the supervisor also does this each minute)
nightlane tabs tile --dry-run # only say what it would move
nightlane tabs tidy           # put loose lane tabs into their project's group
nightlane tabs close          # list the finished lane tabs, ask once (y/N), close them
nightlane tabs close 2 4      # close only the tabs you name (by list number, title or surface)
nightlane tabs close --dry-run  # only say what it would close
nightlane supervisor manager surface:12 --yes   # make tab surface:12 the manager without asking
```

The start's last line and every notification end with ``talk here: `nightlane go` ``.

**One manager per project.** If you start a lane from a second Claude tab of the same project, nightlane names the current manager. At a terminal it asks once whether this tab should take over (`[y/N]`). On a yes, the old workspace loses the `★ talk here` name and the new one gets it.

**For the manager: suggest, don't leave it in your pane.** A next step that waits for your yes (land a
lane, start the next goal, change a plan) goes out as `nightlane suggest "<text>" [--cmd "nightlane …"]`, one per
decision. You approve or skip it on the page (`nightlane inbox`) without opening this tab. Approved with
`--cmd`, nightlane runs that command; without it, this tab gets "Owner approved: <text>". When a suggestion's work
lands, or it is out of date, close it with `nightlane suggest done <id> <sha|reason>`. A `CLOSED: s<n> — <sha>` line
in your hand-off file closes it too: the supervisor reads that file and closes your project's suggestions named
there. See [`nightlane suggest`](../reference/cli.md).

## Layouts

Set `cmux_layout` in `~/.nightlane/config.toml` (or `NIGHTLANE_CMUX_LAYOUT`):

| Value | What happens |
|---|---|
| `"tile"` (default) | The one-screen layout above. |
| `"stack"` | The old way: the first lane splits the starting tab to the right; later lanes open as tabs in that one pane. |
| `"workspace"` | Every lane gets its own sidebar item, with a real progress bar each. |

`cmux_max_panes = 8` raises the pane cap. `cmux_home = "off"` leaves the manager's workspace name, description and group alone. All keys are in [Configuration](../reference/configuration.md).

## What nightlane will and won't touch

nightlane moves, renames and closes **only its own tabs**: lane tabs it opened (recorded in `cmux_split.json`) and the registered manager's workspace name, description, progress bar and group.

It never moves, renames or closes anything else: your own chats and shells, helper Claude sessions, other projects' tabs and their workspaces. Those stay where you put them.

It closes a lane tab only when that lane is finished. The supervisor closes it after the tab has been idle with an empty prompt, and `nightlane tabs close` closes one after you say yes. A running lane is never closed. Every move the supervisor makes is written once to its log (`nightlane supervisor status`).

More: [CLI → Lane tabs in cmux](../reference/cli.md#lane-tabs-in-cmux) · [Backends → cmux](../reference/backends.md#cmux)
