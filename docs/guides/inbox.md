# The inbox page

Lanes ask you things, and the manager proposes what to do next. With several lanes running, those questions end up in
the scrollback of different panes. `nightlane inbox` puts them all on one page, and you answer from that page without
opening a terminal tab.

```
nightlane inbox
```

The page opens in your browser. Run the command again and it just opens the page again; the server keeps running in
the background.

## What is on the page

1. **Needs you**: every open question from every lane. Each card shows the lane, the question, its options (the
   recommended one is marked), a box for your own answer, and how long the question has been waiting; a question 3
   days old or more says "asked N days ago — still open?" (`question_stale_days`). A question settled another way
   (you ticked its unit, turned it `BLOCKED(wait)` or removed the line from the goal) leaves on the next refresh, and
   so does every question of a finished lane whose worktree is gone. A question is tied to its unit by its exact
   text: one the lane asked in other words than the unit's `BLOCKED(owner)` line, or a different question that
   shares most of its words, stays until you answer it. Lanes that are
   stuck in some other way (stalled, at a usage limit, blocked, ticked but not proven) are listed here as well, each
   with the command that fixes it.
2. **Suggested next**: the manager's proposals, each with **Approve** and **Skip** and how long it has waited. One
   open longer than 7 days (`suggest_stale_days`) is marked stale and shows the command that closes it when its work
   is done or out of date: `nightlane suggest done <id> <sha|reason>`.
3. **Running**: one row per lane, with its units done out of all units, a progress bar and the last activity. Open a
   row to see its last log lines.
4. **Done**: closed by default. Each finished lane shows its hand-off summary and its units, and whether it has
   landed (with the commit) or is ready to land.

When a section has nothing in it, it says so in one line.

## How an answer reaches the lane

Click an option, or type an answer and press **Answer** (Cmd+Enter works too). The page does what
`nightlane answer <id> <answer>` does:

- an agent sitting idle at its prompt gets the answer typed in as "Owner answered q3 (…): …";
- a busy agent gets it with its next cycle. Nothing is ever typed into a bare shell or into an agent that is mid-turn;
- a finished lane gets the answer written into its progress file, and then it is resumed.

**Approve** runs the suggestion's `nightlane …` command. If the suggestion has no command, Approve tells the manager tab
"Owner approved: …". **Skip** drops the suggestion.

## Where it can be answered

The page sends answers only when it is served on this Mac (127.0.0.1), which is what `nightlane inbox` does. Each run
of the server puts a random write token in the page, and a request without that token, or from another origin, is
refused. A page served to your phone over the LAN or a tailnet (`nightlane dashboard --serve --host 0.0.0.0`) is
read-only: its cards say "Answer on the Mac" and show the command to run instead.

## Being told

When a lane asks a new question, you get one message on your notify channels (ntfy, a webhook, Telegram, desktop, or
whatever `[notify]` sets) with the page's link. A lane that asks again within 5 minutes does not send a second
message; the question is on the page anyway. `NIGHTLANE_NO_NOTIFY=1` turns this off along with the other messages.
`nightlane doctor` shows the page's link while it runs.

## For agents and managers

- A lane asks with `nightlane ask "<question>" --option "<a>" --option "<b>" --recommend 1`, then carries on with its
  other units ([CLI](../reference/cli.md)).
- A manager proposes with `nightlane suggest "<text>" [--cmd "nightlane …"]` instead of leaving it in its own pane.
- When a suggestion's work lands or goes out of date, the manager closes it with `nightlane suggest done <id> <sha|reason>`,
  or writes `CLOSED: s<n> — <sha>` in its hand-off file, which the supervisor reads to close it.
