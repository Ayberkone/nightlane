# MCP server

`nightlane mcp` is a [Model Context Protocol](https://modelcontextprotocol.io/) server on stdio. Any MCP client, such as Claude Code, Claude Desktop, Cursor, Codex or Gemini CLI, can use it to check your lanes, read the morning report, audit a goal file against git, and pause, resume or chain lanes. It has no dependencies (stdlib Python), no network listener and no API key.

## Add it

Claude Code:

```sh
claude mcp add nightlane -- nightlane mcp                 # this project only (scope: local)
claude mcp add --scope user nightlane -- nightlane mcp    # every project
```

Gemini CLI:

```sh
gemini mcp add nightlane nightlane mcp
```

Clients that use an `mcpServers` JSON file (Claude Desktop's `claude_desktop_config.json`, Cursor's `.cursor/mcp.json`, Gemini's `settings.json`):

```json
{
  "mcpServers": {
    "nightlane": { "command": "nightlane", "args": ["mcp"] }
  }
}
```

Codex (`~/.codex/config.toml`, see the [Codex MCP docs](https://developers.openai.com/codex/mcp)):

```toml
[mcp_servers.nightlane]
command = "nightlane"
args = ["mcp"]
```

If `nightlane` isn't on the client's `PATH`, use the absolute path from `command -v nightlane`. From a checkout you can also use `python3 -m nightlane mcp` with `PYTHONPATH` set to the checkout. The server reads the same settings as the CLI (`NIGHTLANE_STATE_DIR`, `~/.nightlane/config.toml`), so set any of those with `-e KEY=value` or an `"env"` block.

## Tools

| Tool | Arguments | What it does |
|---|---|---|
| `status` | `lane?` | Lists every lane (id, status, cycle, goal, deadline, why it finished, how long its log has been idle). With `lane`, returns that lane's full state. Read-only. |
| `report` | `since?` (`12h`), `lang?` (`en`/`tr`) | The [morning report](cli.md#inside-a-lane): what git proves, what's only claimed, what needs you. Read-only, and it never sends a notification. |
| `verify` | `goal`, `repo?`, `run_verify?` (false), `timeout?` (300) | `nightlane verify` on any repo and goal file: each tick is VERIFIED or CLAIMED, plus suspicious flags. `run_verify` also runs each unit's `verify:` command in the repo, which is why the tool isn't marked read-only. |
| `pause` | `lane?` | Holds a running or stalled lane, the same as `NIGHTLANE_LANE=<lane> nightlane pause`. |
| `resume` | `lane?` | Unpauses a paused lane, or sends the resume prompt again to a stalled, blocked or quarantined one (`nightlane resume`). A headless lane's runner starts its own next cycle. |
| `queue` | `lane?`, `goal?`, `hours?` (12), `max_cycles?` (30) | With no `goal`, lists the supervisor's goal chains. With `lane` and `goal`, queues the goal to start in that lane's tab once its current goal ends (`nightlane supervisor queue`). |

You can leave out `lane` when exactly one lane is in a state the tool applies to. Otherwise the tool returns an error that lists the candidates. Pass absolute paths: the server's working directory is whatever the client chose.

Each result has a human-readable `text` content block and the same data as `structuredContent`. A bad argument, an unknown lane or a failed action comes back as a result with `isError: true`, so the model can fix the call and try again. Protocol problems use JSON-RPC errors: `-32601` for an unknown method, `-32602` for an unknown tool or bad params, `-32700` for a parse error, `-32600` for an invalid message or a batch, and `-32022` for an unsupported stateless protocol version.

## Protocol

- **Transport:** stdio, newline-delimited JSON-RPC 2.0, one message per line, no batches. Logs go to stderr. Only protocol messages are ever written to stdout: the server points file descriptor 1 at stderr, so a stray print or a child process (a resume that types into a tab, a `verify:` command) can't corrupt the stream.
- **Two eras on one process.** The server speaks both the stateless `2026-07-28` revision and the older handshake revisions, and it picks per request, as the [versioning page](https://modelcontextprotocol.io/specification/2026-07-28/basic/versioning) allows a dual-era server to do.
- **Stateless (`2026-07-28`):** there is no handshake. Every request carries `_meta["io.modelcontextprotocol/protocolVersion"]` and `_meta["io.modelcontextprotocol/clientCapabilities"]`.
  - `server/discover` returns `supportedVersions`, `capabilities`, `instructions`, `ttlMs`, `cacheScope` and `resultType: "complete"`.
  - Every result has `resultType: "complete"` and `_meta["io.modelcontextprotocol/serverInfo"]`, and `tools/list` adds `ttlMs`/`cacheScope`.
  - A version the server doesn't speak the stateless way gets `-32022` "Unsupported protocol version" with `data: {"supported": [...], "requested": "..."}`. That includes `2025-11-25` sent in `_meta`, because those versions need `initialize`.
  - A missing or malformed version or client capabilities gets `-32602`.
  - A client probing on stdio sends `server/discover` first, gets a `DiscoverResult` back, and never falls back to `initialize`.
- **Handshake (`2025-11-25` and older):** `initialize` → `notifications/initialized`. The versions are `2025-11-25`, `2025-06-18`, `2025-03-26` and `2024-11-05`. If the client asks for a version the server supports, it gets that version back; otherwise it gets `2025-11-25`, as the spec's negotiation rule says. Results keep their 2025 shape, with no `resultType`. Requests without a `_meta` version are served this way, which is what Claude Code and other current clients send.
- Notifications are never answered. `ping` returns `{}` (in the stateless era too, though 2026-07-28 drops it).
- **Capabilities:** `tools` with `listChanged: false`. No resources, prompts, subscriptions or sampling.

Spec pages used: 2025-11-25 [lifecycle](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle), [transports](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports), [tools](https://modelcontextprotocol.io/specification/2025-11-25/server/tools), [ping](https://modelcontextprotocol.io/specification/2025-11-25/basic/utilities/ping); 2026-07-28 [basic](https://modelcontextprotocol.io/specification/2026-07-28/basic), [versioning](https://modelcontextprotocol.io/specification/2026-07-28/basic/versioning), [stdio](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/stdio), [server/discover](https://modelcontextprotocol.io/specification/2026-07-28/server/discover) and the [schema](https://github.com/modelcontextprotocol/modelcontextprotocol/tree/main/schema/2026-07-28).

## Try it by hand

```sh
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"sh","version":"0"}}}' \
  '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"status","arguments":{}}}' \
  | nightlane mcp
```

The same call the stateless `2026-07-28` way, with no handshake:

```sh
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"server/discover","params":{"_meta":{"io.modelcontextprotocol/protocolVersion":"2026-07-28","io.modelcontextprotocol/clientCapabilities":{}}}}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"status","arguments":{},"_meta":{"io.modelcontextprotocol/protocolVersion":"2026-07-28","io.modelcontextprotocol/clientCapabilities":{}}}}' \
  | nightlane mcp
```
