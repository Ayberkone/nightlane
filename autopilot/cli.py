"""`autopilot <command>` — one entry point over the lane hook, the supervisor, the report and the dashboard (v3 U4).

Every command forwards to the module that already implements it, so `autopilot start …` behaves exactly like the
old `python3 hooks/autopilot.py start …`, and `autopilot supervisor tick` like `hooks/autopilot_supervisor.py tick`.
"""
import sys

from autopilot import __version__

LANE = ('start', 'status', 'stop', 'pause', 'unpause', 'resume', 'report')
HOOKS = ('hook-stop', 'hook-prompt', 'hook-agent', 'hook-bash', 'hook-tool', 'hook-notify', 'hook-stopfail')
# called back by the lane's own spawn script; forwarded so a lane started from the console script still works
INTERNAL = ('current', 'acked', 'stalled', 'gaveup', 'clear-refused')

USAGE = f"""usage: autopilot <command> [args]

Run coding agents unattended through bounded cycles; keep only the progress git can prove.

try it:
  demo [--fast] [--no-open] [--dir D]
                       a whole night in ~30 s with a fake agent, no API key: real commits, a usage limit,
                       one claimed-but-unproven tick, then the morning report and the dashboard

setup:
  init [dir] [--global] [--name N] [--dry-run]
                       wire the hooks into .claude/settings.json (yours are kept, with a backup)
                       and write a goal template + PROGRESS file
  run <goal.md> [--for 8h | --until HH:MM] [--backend cmux|tmux|herdr|headless] [--model M]
      [--permission-mode MODE] [--allow-push] [--worktree] [--max-tokens N] [--max-cost USD]
      [--fallback-agent codex|gemini] [--dry-run]
                       open a new tab (or a detached headless runner) and launch the lane there
                       (all flags: autopilot run --help)
  plan "<idea>" | --from-issue FILE|N|URL | --from-milestone N|TITLE [--gh-repo O/R] [--agent claude|codex|gemini] [--out F] [--stdout]
                       write a goal file: units with ids, after: deps and verify: lines (a template, no
                       API call; --agent asks the agent to fill it in and validates the answer)
  doctor [dir] [--json]
                       check python, git, the agent, the backend, hooks, notifier, supervisor and
                       headless runners; prints a fix for each problem (exit 1 if something is broken)
  notify [TEXT]        send a test message to every configured notifier (Telegram, ntfy, webhook, desktop)
  verify <goal.md> [--repo DIR] [--json|--markdown] [--run-verify [--at-commit]]
                       audit any repo + goal file, whoever ran the agent: each tick VERIFIED by git or
                       only CLAIMED, plus suspicious ticks (exit 1 if something is only claimed)

lane (inside the agent's terminal tab):
  start <goal.md> [--until HH:MM | --for 6h] [--max-cycles N] [--max-agents N] [--max-tokens N] [--max-cost USD]
                       start a lane on a goal file
  status [--all]       this tab's lane, or every lane
  stop | pause | unpause | resume
                       stop the lane, hold it, release it, or re-send the prompt after a stall
  report [--since 12h] [--lang en|tr] [--json | --pr-body] [--lane L] [--out F] [--notify]
                       the morning report: what is proven, what is only claimed, what needs you
                       (--pr-body: as a GitHub PR description, for gh pr create --body-file)

  headless <goal.md> [--for 8h | --until HH:MM] [--model M] [--permission-mode MODE]
                       [--agent claude|codex|gemini] [--agent-cmd CMD] [--allow-push]
                       [--max-tokens N] [--max-cost USD] [--fallback-agent codex|gemini]
                       no terminal: run the lane here, one `claude -p` process per cycle (servers, CI, cron);
                       control it from any shell with AUTOPILOT_LANE=<lane> autopilot status|pause|stop

background:
  supervisor [status|tick|kick|run|ensure|queue|manager|install-launchd|install-systemd] ...
                       the zero-token watchdog that resumes stalled lanes and runs goal chains
  dashboard [--all]    write the offline HTML dashboard (prints its path)
  dashboard --serve [--host H] [--port P] [--token T]
                       serve it read-only over HTTP for a phone (token required off loopback)
  mcp                  an MCP server on stdio (status, report, verify, pause, resume, queue) for any agent
                       or IDE: claude mcp add autopilot -- autopilot mcp
  statusline           Claude Code statusLine command (stdin JSON → one line; tees rate limits)

agent hooks (wire these in .claude/settings.json; see examples/claude-settings-hooks.json):
  {' | '.join(HOOKS)}

  -h, --help           this help
  -V, --version        print the version

settings: AUTOPILOT_* env vars, or ~/.autopilot/config.toml (see examples/config.toml); env wins

Version {__version__}. Docs: README.md"""


# v3 U39: these never had a --help of their own (a lane command checks for a terminal tab first, `supervisor` ran
# `status`, `dashboard` printed a legacy docstring), so `autopilot <cmd> --help` prints its block of USAGE
OWN_HELP_MISSING = ('start', 'status', 'stop', 'pause', 'unpause', 'resume', 'supervisor', 'dashboard', 'statusline')


def sub_help(cmd):
    """The lines of USAGE that describe `cmd` (its synopsis plus the indented lines under it)."""
    lines, out, on = USAGE.splitlines(), [], False
    for ln in lines:
        body = ln[2:] if ln.startswith('  ') and not ln.startswith('   ') else None
        if body is not None:
            names = [w.split()[0] for w in body.split(' | ') if w.split()]
            on = cmd in names
        elif not ln.startswith('   '):
            on = False
        if on:
            out.append(ln)
    head = f'usage: autopilot {cmd} …' if not out else 'usage: autopilot ' + out[0].strip()
    return '\n'.join([head] + [ln for ln in out[1:]] + ['', 'all commands: autopilot --help · docs: docs/reference/cli.md'])


def _run_file_main(module, argv, prog):
    """Modules whose main() reads sys.argv itself (dashboard, statusline)."""
    old = sys.argv
    sys.argv = [prog] + list(argv)
    try:
        return module.main() or 0
    finally:
        sys.argv = old


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ('-h', '--help', 'help'):
        print(USAGE)
        return 0
    cmd, rest = argv[0], argv[1:]
    if cmd in ('-V', '--version', 'version'):
        print(f'autopilot {__version__}')
        return 0
    if cmd in OWN_HELP_MISSING and rest[:1] and rest[0] in ('-h', '--help'):
        print(sub_help(cmd))
        return 0
    if cmd in LANE or cmd in INTERNAL:
        from autopilot import core
        return core.cli(argv)
    if cmd in HOOKS:
        try:
            from autopilot import core
            return core.cli(argv)
        except SystemExit:
            raise
        except Exception as e:  # a hook must never break the session
            print(f'autopilot hook error: {e}', file=sys.stderr)
            return 0
    if cmd == 'plugin-hook':  # the Claude Code plugin's hooks (plugins/autopilot/hooks/hooks.json)
        try:
            from autopilot import plugin
            return plugin.hook(rest)
        except Exception as e:
            print(f'autopilot hook error: {e}', file=sys.stderr)
            return 0
    if cmd == 'demo':
        from autopilot import demo
        return demo.cli(rest)
    if cmd == 'init':
        from autopilot import init
        return init.cli(rest)
    if cmd == 'plan':
        from autopilot import plan
        return plan.cli(rest)
    if cmd == 'run':
        from autopilot import run
        return run.cli(rest)
    if cmd == 'doctor':
        from autopilot import doctor
        return doctor.cli(rest)
    if cmd == 'notify':
        from autopilot import notify
        return notify.cli(rest)
    if cmd == 'verify':
        from autopilot import verify
        return verify.cli(rest)
    if cmd == 'mcp':
        from autopilot import mcp_server
        return mcp_server.cli(rest)
    if cmd == 'headless':
        from autopilot import headless
        return headless.cli(rest)
    if cmd == 'supervisor':
        from autopilot import supervisor
        try:
            return supervisor.cli(rest)
        except SystemExit:
            raise
        except Exception as e:  # `supervisor ensure` runs as a hook too
            print(f'autopilot supervisor error: {e}', file=sys.stderr)
            return 0
    if cmd == 'dashboard':
        if '--serve' in rest:  # v3 U25: over HTTP, re-rendered per request
            from autopilot import dashboard_serve
            return dashboard_serve.cli(rest)
        from autopilot import chain_status_page
        return _run_file_main(chain_status_page, rest or ['--all'], 'autopilot dashboard')
    if cmd == 'statusline':
        from autopilot import statusline
        try:
            return _run_file_main(statusline, rest, 'autopilot statusline')
        except Exception:  # a statusline must never break the UI
            print('claude')
            return 0
    print(f'autopilot: unknown command {cmd!r}\n', file=sys.stderr)
    print(USAGE, file=sys.stderr)
    return 2
