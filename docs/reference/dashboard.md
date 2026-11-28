# Dashboard

[Docs home](../index.md) · [CLI](cli.md) · [Backends](backends.md) · [Hooks](hooks.md) · [Configuration](configuration.md) · [Goal file](goal-file.md) · [Dashboard](dashboard.md)

Top to bottom, the page shows:

- **Summary strip** (sticky, tap to filter): need you, running, stalled, limit, done in the last 48 h, units and commits today.
- **Needs-you inbox:** permission prompts, owner questions, stalled lanes, quarantined lanes, limits, unverified ticks. Each item has a copyable command. When nothing is waiting, the inbox shows a calm empty state.
- **Lanes:** the neon card deck. Hover peeks at a card, click or Enter opens it, Esc closes it, and ←/→ moves between cards.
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
- **Token.** A token is required for any non-loopback host. It comes from `--token`, else `NIGHTLANE_DASHBOARD_TOKEN` (`[dashboard] token = "…"` in config.toml), else a random one is generated and printed for this run. Open the printed `?token=…` URL once. The server swaps the token for an `HttpOnly`, `SameSite=Strict` cookie and redirects to the clean URL, so the token doesn't stay in the address bar. Scripts can send `Authorization: Bearer <token>` instead. Tokens are compared in constant time.
- **Loopback without a token** answers only requests whose `Host` header is `localhost`, `127.x.x.x` or `[::1]`, as a guard against DNS rebinding.
- **Plain HTTP.** There is no TLS. On a LAN, anyone on the network can read the traffic, token included. Tailscale encrypts it, which is why it is the recommended way to reach the server from outside your desk. Don't port-forward it to the internet.
- `--port 0` picks a free port. `--quiet` turns off the request log. Ctrl-C stops the server.
