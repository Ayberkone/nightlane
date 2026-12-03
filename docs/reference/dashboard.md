# Dashboard

[Docs home](../index.md) · [CLI](cli.md) · [Backends](backends.md) · [Hooks](hooks.md) · [Configuration](configuration.md) · [Goal file](goal-file.md) · [Dashboard](dashboard.md)

Top to bottom, the page shows:

- **Summary strip** (sticky, tap to filter): need you, running, stalled, limit, done in the last 48 h, units and commits today.
- **Needs-you inbox:** permission prompts, owner questions, stalled lanes, quarantined lanes, limits, unverified ticks. Each item has a copyable command. When nothing is waiting, the inbox shows a calm empty state.
- **Lanes:** one card per lane in a grid: its state, the units git proves (a striped segment for units that are only claimed) and why it ended. Click a card or press Enter for its details, Esc closes it, and ←/→ moves between cards. Light and dark follow the system; the ◐ button overrides it.
- **Timeline:** grouped by day.
- **Footer:** supervisor health and the 5h/7d meters.

The page also has a freshness ticker, a stale banner, and a needs-you count in the title and favicon. It supports light, dark and auto themes and EN/TR (the default follows `NIGHTLANE_LANG`; the toggle remembers your pick), and on a phone it collapses to one column with tap targets of at least 48 px. Health, timeline and git numbers fill in only for lanes started by the v2+ hooks.

## Serving it to your phone

`nightlane dashboard` writes a static page you open from `file://`. To check on lanes from a phone, serve it instead:

```sh
nightlane dashboard --serve                                  # http://127.0.0.1:8765/ on this machine only
nightlane dashboard --serve --host 0.0.0.0                   # every interface; prints a URL with ?token=…
nightlane dashboard --serve --host 100.x.y.z --token "$T"    # just the Tailscale address, a fixed token
```

- **Re-rendered per request.** Each request builds a fresh model from the state dir, so there is no writer loop to keep alive. The page still polls `status.js` every 15 s.
- **Read-only.** Only `GET` and `HEAD` are served (`/`, `/index.html`, `/status.js`, `/status.json`); every other method gets 405. Nothing on the server can pause, resume or change a lane.
- **Health check** (since fix-inbox-server U1). A loopback server also answers `GET /ping` with `{"nightlane": "dashboard", "pid", "state_dir"}` and reads no lane, so it answers at once on any state. The supervisor and `nightlane inbox` check the server with it (they used to fetch `/status.json`, which can take seconds on a big state, and then started a second server).
- **One server per state dir** (since fix-inbox-server U2). A loopback `dashboard --serve` that finds a live server of its state dir prints one line (that server's pid and link) and exits without serving. While the recorded server lives, the supervisor's tick stops (SIGTERM) the extra servers of the same state dir that it or `nightlane inbox` started (command line ending `--quiet --state-dir <dir>`); a server you started by hand, a LAN one and another state dir's servers are never touched.
- **Fast on a big state** (since fix-inbox-server U3). Each request builds a fresh model while a build is quick. Once one build takes 1 s or more, a request gets the last built model at once and one rebuild starts in the background (never two at a time, at least 5 s after the last one ended; an answer or approval from the page starts the next one without waiting). So `/status.json` and the page can lag a few seconds behind the state on a big state dir, and never make you wait for a rebuild.
- **Doctor counts them** (since fix-inbox-server U4). `nightlane doctor` warns when more than one `dashboard --serve` of this state dir runs (any host, started by hand or not), with the count and a `kill <pids>` line that keeps the recorded server.
- **Answers from this Mac only** (since fix-inbox U5). On a loopback bind (the default `127.0.0.1`) the page answers questions and approves or skips suggestions itself: `POST /answer` (`{"id", "text"}`, text = an option number or your words), `POST /suggest/approve` and `POST /suggest/skip` (`{"id"}`), JSON in and out. A write needs the page's own write token (random per server run, in the page, compared in constant time), a loopback `Host`, an `Origin` equal to the page's (no CSRF, no DNS rebinding) and a JSON body; the access token too when one is set. A LAN or tailnet server (`--host 0.0.0.0`) stays read-only — every `POST` is 405 — and its cards say "answer on the Mac". The static file (`nightlane dashboard`) still copies the `nightlane answer …` command.
- **Token.** A token is required for any non-loopback host. It comes from `--token`, else `NIGHTLANE_DASHBOARD_TOKEN` (`[dashboard] token = "…"` in config.toml), else a random one is generated and printed for this run. Open the printed `?token=…` URL once. The server swaps the token for an `HttpOnly`, `SameSite=Strict` cookie and redirects to the clean URL, so the token doesn't stay in the address bar. Scripts can send `Authorization: Bearer <token>` instead. Tokens are compared in constant time.
- **Loopback without a token** answers only requests whose `Host` header is `localhost`, `127.x.x.x` or `[::1]`, as a guard against DNS rebinding.
- **Plain HTTP.** There is no TLS. On a LAN, anyone on the network can read the traffic, token included. Tailscale encrypts it, which is why it is the recommended way to reach the server from outside your desk. Don't port-forward it to the internet.
- `--port 0` picks a free port. `--quiet` turns off the request log. Ctrl-C stops the server.
