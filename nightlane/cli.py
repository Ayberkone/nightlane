"""`nightlane <command>` — one entry point over the lane hook, the supervisor, the report and the dashboard.

Every command forwards to the module that already implements it, so `nightlane start …` behaves exactly like the
old `python3 hooks/nightlane.py start …`, and `nightlane supervisor tick` like `hooks/nightlane_supervisor.py tick`.
"""
import difflib
import sys

from nightlane import __version__

LANE = ('start', 'status', 'stop', 'pause', 'unpause', 'resume', 'report')
HOOKS = ('hook-stop', 'hook-prompt', 'hook-agent', 'hook-bash', 'hook-message', 'hook-tool', 'hook-notify',
         'hook-stopfail', 'hook-subagent')
# called back by the lane's own spawn script; forwarded so a lane started from the console script still works
INTERNAL = ('current', 'acked', 'stalled', 'gaveup', 'clear-refused', 'type')

# `nightlane --help` is the seven commands a first-time user needs; `nightlane help all` has the rest.
# HOOKS, INTERNAL and plugin-hook appear in neither (they are wired by `init`, not typed) but still work.
EVERYDAY = ('demo', 'init', 'plan', 'run', 'status', 'report', 'verify')
PUBLIC = EVERYDAY + ('do', 'accept', 'reject', 'land', 'doctor', 'notify', 'start', 'stop', 'pause', 'unpause', 'resume', 'headless',
                     'supervisor', 'dashboard', 'mcp', 'statusline', 'tabs', 'go', 'recover', 'remind', 'selfcheck')
DISPATCHED = LANE + ('do', 'accept', 'reject', 'land', 'demo', 'init', 'plan', 'run', 'doctor', 'notify', 'verify', 'mcp', 'headless', 'supervisor',
                     'dashboard', 'statusline', 'tabs', 'go', 'recover', 'remind', 'selfcheck')

# Pointers a pip user can open (they have no docs/ folder)
DOCS_URL = 'https://github.com/Ayberkone/nightlane/blob/main/'

SHORT_USAGE = f"""usage: nightlane "<task>" [--yes] [--dry-run]    plan the task, show the plan, run it unattended
       nightlane <command> [args]

Run coding agents unattended through bounded cycles; keep only the progress git can prove.

  demo                 watch a whole night in about 12 s with a fake agent (no API key needed)
  init                 wire nightlane into this repo and write a goal file to fill in
  plan "<idea>"        turn an idea into a goal file: small units, each with a check
  run <goal.md>        start an agent on the goal in a new terminal tab (--for 8h | --until HH:MM)
  status               units proven by git / claimed / total for this lane (--all: every lane)
  report               the morning report: what git proves, what is only claimed
  verify <goal.md>     check every ticked unit against git, whoever ran the agent

more commands (doctor, stop, pause, dashboard, …): nightlane help all
the words (lane, unit, cycle, VERIFIED, …): nightlane help words
something wrong? nightlane doctor
one command in full: nightlane <command> --help

Version {__version__}. Docs: https://github.com/Ayberkone/nightlane#readme"""

USAGE = f"""usage: nightlane "<task>" [--yes] [--dry-run] [--for 6h | --until HH:MM] [--pr] [--model M] [--backend B]
                        [--max-tokens N] [--max-cost USD]
       nightlane <command> [args]

Run coding agents unattended through bounded cycles; keep only the progress git can prove.

one command:
  do <task> | "<task>" | '#42' | <issue URL> | -f task.md
                       plan the task (units, each with a check), show the plan, run it unattended in its
                       own worktree (default: until done, at most 10h; budget and agent flags go to run)
                       (a single word is read as a command; to run it as a task: nightlane do <word>)

try it:
  demo [--fast] [--no-open] [--keep] [--dir D]
                       a whole night in about 12 s with a fake agent, no API key: real commits, a usage limit,
                       a claimed tick nightlane blocks, then the morning report and the dashboard

setup:
  init [dir] [--global] [--name N] [--multi] [--dry-run]
                       wire the hooks into .claude/settings.local.json (yours are kept, with a backup)
                       and write a goal template + PROGRESS file
  run <goal.md> [--for 8h | --until HH:MM] [--backend cmux|tmux|herdr|headless] [--model M]
      [--permission-mode MODE] [--allow-push] [--worktree] [--max-tokens N] [--max-cost USD]
      [--fallback-agent codex|gemini] [--dry-run]
                       open a new tab (or a detached headless runner) and launch the lane there
                       (default: until 08:00, at most 25 cycles; all flags: nightlane run --help)
  plan "<idea>" | --from-issue FILE|N|URL | --from-milestone N|TITLE [--gh-repo O/R] [--agent claude|codex|gemini] [--out F] [--stdout]
                       write a goal file: units with ids, after: deps and verify: lines (a template, no
                       API call; --agent asks the agent to fill it in and validates the answer)
  doctor [dir] [--json]
                       check python, git, the agent, the backend, hooks, notifier, supervisor and
                       headless runners; prints a fix for each problem (exit 1 if something is broken)
  notify [TEXT]        send a test message to every configured notifier (Telegram, ntfy, webhook, desktop)
  verify <goal.md>... [--repo DIR] [--json|--markdown] [--run-verify [--at-commit]]
                       audit any repo + goal file, whoever ran the agent: each tick VERIFIED by git or
                       only CLAIMED, plus suspicious ticks (exit 1 if something is only claimed)
  accept <goal.md> U<n> --sha SHA [--repo DIR]
                       you checked a claimed unit: tick it and point it at that commit (refused if git
                       does not have it)
  reject <goal.md> U<n> [--note TEXT]
                       a claimed unit is not done: untick it and note why, so the next run does it again
  land <lane> [<lane> …] [--into BRANCH] [--dry-run] [--keep]
                       merge a finished lane (goal file, lane id or branch) into its base branch in a temporary
                       worktree, run the goal's Verify-all there, and move the base only when it passes;
                       several lanes land in order, stopping at the first that fails; then removes the
                       lane's worktree and branch if nothing else is left in it (--keep: leave them)
  land --tidy [--into BRANCH] [--dry-run]
                       nothing to land: only move landed lanes' start copies to the archive and remove
                       older finished lanes' worktrees that would lose nothing (a land does both anyway)

lane (inside the agent's terminal tab):
  start <goal.md> [--until HH:MM | --for 6h] [--max-cycles N] [--max-agents N] [--max-tokens N] [--max-cost USD]
                       start a lane on a goal file
  status [--all|--json]
                       units proven / claimed / total for the lane of this tab; outside a lane's tab
                       (or with --all): every lane
  stop | pause | unpause | resume
                       stop the lane (and end its agent), hold it, release it, or re-send the prompt after a stall
  recover [--dry-run]  after a terminal (or Mac) crash: restart the agent in every live lane tab that came back as
                       a bare shell (its own session, same env and mode), then resume the lane; also the manager tab
  recover --chats [--dry-run]
                       your other tabs that came back as a shell: list them, ask once (y/N), restart each with the
                       command cmux recorded for it (never done by the supervisor)
  remind add <HH:MM|YYYY-MM-DD HH:MM> "<text>" [--tab T] | remind list | remind rm <id>
                       a reminder the supervisor types into the manager tab when due (survives crash + reboot)
  selfcheck [--days N] [--all] [--json] [--dry-run]
                       check nightlane's guesses about its tabs against Claude Code's transcripts, and list every nudge
                       ("continue", "why idle") you had to type, with why nothing moved (--dry-run: report only, record nothing)
  report [--since 12h] [--lang en|tr] [--json | --pr-body] [--lane L] [--out F] [--notify]
                       the morning report: what is proven, what is only claimed, what needs you
                       (--pr-body: as a GitHub PR description, for gh pr create --body-file)

  headless <goal.md> [--for 8h | --until HH:MM] [--model M] [--permission-mode MODE]
                       [--agent claude|codex|gemini] [--agent-cmd CMD] [--allow-push]
                       [--max-tokens N] [--max-cost USD] [--fallback-agent codex|gemini]
                       no terminal: run the lane here, one `claude -p` process per cycle (servers, CI, cron);
                       control it from any shell with NIGHTLANE_LANE=<lane> nightlane status|pause|stop

  tabs [--json] | tabs tidy [--dry-run] | tabs tile | tabs close [<number|tab>...]
                       which tab is what (cmux): the lane tabs by project (tab, goal, state, group), then every
                       tab with its role and one action (talk here / leave it / can close), ending with the ONE
                       tab to talk to; tidy puts loose lane tabs into their project's group (others never touched);
                       tile gives every stacked lane its own pane and moves a lane out of another project's workspace;
                       close lists the "can close" tabs with their reasons and asks once (y/N), or closes only
                       the ones you name (any other tab is refused and nothing closes)
  go [project]         bring the manager tab of this project (or the named one) to the front in cmux, from any shell:
                       that is the tab where you talk to nightlane

background:
  supervisor [status|tick|kick|run|ensure|queue|manager|install-launchd|install-systemd|install-shell|uninstall-shell] ...
                       the zero-token watchdog that resumes stalled lanes and runs goal chains
  dashboard [--all]    write the offline HTML dashboard (prints its path)
  dashboard --serve [--host H] [--port P] [--token T]
                       serve it read-only over HTTP for a phone (token required off loopback)
  mcp                  an MCP server on stdio (status, report, verify, pause, resume, queue) for any agent
                       or IDE: claude mcp add nightlane -- nightlane mcp
  statusline           Claude Code statusLine command (stdin JSON → one line; tees rate limits)

  -h, --help           the short list of everyday commands
  -V, --version        print the version

settings: NIGHTLANE_* env vars, or ~/.nightlane/config.toml (example: {DOCS_URL}examples/config.toml);
env wins

Version {__version__}. Docs: https://github.com/Ayberkone/nightlane#readme"""
# The demo is a night of three lanes now, measured at about 10 s
SHORT_USAGE = SHORT_USAGE.replace('watch a whole night in about 12 s with a fake agent (no API key needed)',
                                  'watch three lanes work a night in about 10 s, fake agent (no API key needed)')
USAGE = USAGE.replace('demo [--fast] [--no-open] [--keep] [--dir D]\n'
                      '                       a whole night in about 12 s with a fake agent, no API key: real commits, '
                      'a usage limit,\n'
                      '                       a claimed tick nightlane blocks, then the morning report and the dashboard',
                      'demo [--fast] [--no-open] [--keep] [--dir D] [--lanes 1]\n'
                      '                       three lanes work a night in about 10 s with a fake agent, no API key: real '
                      'commits,\n'
                      '                       a tick the rules gate rejects, then one morning report across the lanes '
                      'and the dashboard\n'
                      '                       (--lanes 1: the single-lane demo, about 14 s)')
# `nightlane ask` — a lane's question for the owner, as data
PUBLIC = PUBLIC + ('ask',)
DISPATCHED = DISPATCHED + ('ask',)
USAGE = USAGE.replace('  report [--since 12h]',
                      '  ask "<question>" [--option "<a>" --option "<b>" …] [--recommend N] [--lane L]\n'
                      '                       a question for the owner, kept in the lane\'s state with its options (2-4,\n'
                      '                       one recommended; none = free text); prints its id; the lane carries on\n'
                      '  report [--since 12h]', 1)
# `nightlane answer`
PUBLIC = PUBLIC + ('answer',)
DISPATCHED = DISPATCHED + ('answer',)
USAGE = USAGE.replace('  report [--since 12h]',
                      '  answer <id> "<text>" | <id> <n>\n'
                      '                       answer a lane\'s question (q3, or <lane>:U3 / <lane>:ask0): an idle agent has it\n'
                      '                       typed, a busy one gets it next cycle, a finished lane is resumed with it\n'
                      '  report [--since 12h]', 1)
# `nightlane suggest`
PUBLIC = PUBLIC + ('suggest',)
DISPATCHED = DISPATCHED + ('suggest',)
USAGE = USAGE.replace('  report [--since 12h]',
                      '  suggest "<text>" [--cmd "<nightlane command>"] [--project P] | --list | approve|skip <id>\n'
                      '                       the manager\'s proposal, waiting for the owner\'s yes: approve runs its nightlane\n'
                      '                       command, or tells the manager tab "Owner approved: <text>"\n'
                      '  report [--since 12h]', 1)
# `nightlane inbox`
PUBLIC = PUBLIC + ('inbox',)
DISPATCHED = DISPATCHED + ('inbox',)
USAGE = USAGE.replace('  report [--since 12h]',
                      '  inbox [--no-open]    the page where you answer the lanes\' questions and approve suggestions:\n'
                      '                       served on this Mac only, in the background, and opened in the browser\n'
                      '  report [--since 12h]', 1)

# Every word a newcomer meets, one line each (README "## Words" lists the same terms)
WORDS = """the words nightlane uses

  lane            one agent working through one goal file on its own branch, until done, the deadline or the cycle cap
  goal file       the Markdown plan a lane follows: a checklist of units (.claude/plans/active/NIGHTLANE-<name>.md)
  unit            one checklist item (- [ ] U3 …), small enough for one cycle; ticked with done: <sha> of its commit
  [P]             on a unit: may run in parallel with other [P] units (after:U1 names the units it waits for)
  cycle           one turn of the agent: fresh context, read goal + progress, do the next unit, commit, stop
  progress file   the lane's notebook next to the goal file (…-PROGRESS.md): what each cycle did, what is next
  VERIFIED        a tick git proves: its done: <sha> is a real commit and nightlane's checks passed
  CLAIMED         what the agent says it did (ticks, progress lines) that git does not prove
  rules gate      the checks nightlane runs on every tick itself; a failing tick is unticked, twice and it is blocked
  Verify-all      the goal file's whole-suite command; a tick counts only when it adds no new test failure
  supervisor      a background loop, no model calls: resumes stalled lanes, waits out usage limits, sends the report
  manager         optional: a tab you pick (nightlane supervisor manager <tab>) where finished lanes report
  BLOCKED(owner)  a unit waiting for your answer; the lane works on the others

more: """ + DOCS_URL + "docs/how-it-works.md"
HELP_TOPICS = ('all', 'words')


# These never had a --help of their own (a lane command checks for a terminal tab first, `supervisor` ran
# `status`, `dashboard` printed a legacy docstring), so `nightlane <cmd> --help` prints its block of USAGE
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
    head = f'usage: nightlane {cmd} …' if not out else 'usage: nightlane ' + out[0].strip()
    return '\n'.join([head] + [ln for ln in out[1:]] + ['', f'all commands: nightlane help all · docs: {DOCS_URL}docs/reference/cli.md'])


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
    if argv[:2] in (['help', 'all'], ['help', '--all']):
        print(USAGE)
        return 0
    if argv[:2] == ['help', 'words']:
        print(WORDS)
        return 0
    if argv[:1] == ['help'] and argv[1:2] and argv[1] in PUBLIC:  # `help status` = `status --help`
        return main([argv[1], '--help'])
    if argv[:1] == ['help'] and argv[1:2] and not argv[1].startswith('-'):
        near = difflib.get_close_matches(argv[1], HELP_TOPICS + PUBLIC, n=1)
        print(f"nightlane help: no topic {argv[1]!r}{f', did you mean {near[0]!r}?' if near else ''} "
              f"(topics: nightlane help words · nightlane help all · nightlane help <command>)", file=sys.stderr)
        return 2
    if not argv or argv[0] in ('-h', '--help', 'help'):
        print(SHORT_USAGE)
        return 0
    cmd, rest = argv[0], argv[1:]
    if cmd in ('-V', '--version', 'version'):
        print(f'nightlane {__version__}')
        return 0
    if cmd in OWN_HELP_MISSING and rest[:1] and rest[0] in ('-h', '--help'):
        print(sub_help(cmd))
        return 0
    if cmd in LANE or cmd in INTERNAL:
        from nightlane import core
        return core.cli(argv)
    if cmd in HOOKS:
        try:
            from nightlane import core
            return core.cli(argv)
        except SystemExit:
            raise
        except Exception as e:  # a hook must never break the session
            print(f'nightlane hook error: {e}', file=sys.stderr)
            return 0
    if cmd == 'plugin-hook':  # the Claude Code plugin's hooks (plugins/nightlane/hooks/hooks.json)
        try:
            from nightlane import plugin
            return plugin.hook(rest)
        except Exception as e:
            print(f'nightlane hook error: {e}', file=sys.stderr)
            return 0
    if cmd == 'demo':
        from nightlane import demo
        return demo.cli(rest)
    if cmd == 'init':
        from nightlane import init
        return init.cli(rest)
    if cmd == 'plan':
        from nightlane import plan
        return plan.cli(rest)
    if cmd == 'run':
        from nightlane import run
        return run.cli(rest)
    if cmd == 'doctor':
        from nightlane import doctor
        return doctor.cli(rest)
    if cmd == 'notify':
        from nightlane import notify
        return notify.cli(rest)
    if cmd in ('accept', 'reject'):
        from nightlane import settle
        return settle.cli(cmd, rest)
    if cmd == 'land':
        from nightlane import land
        return land.cli(rest)
    if cmd == 'verify':
        from nightlane import verify
        return verify.cli(rest)
    if cmd == 'mcp':
        from nightlane import mcp_server
        return mcp_server.cli(rest)
    if cmd == 'tabs':
        from nightlane import tabs
        return tabs.cli(rest)
    if cmd == 'go':
        from nightlane.backends import cmux_home
        return cmux_home.go(rest)
    if cmd == 'recover':
        from nightlane import recover
        return recover.cli(rest)
    if cmd == 'selfcheck':
        from nightlane import selfcheck
        return selfcheck.cli(rest)
    if cmd == 'remind':
        from nightlane import remind
        return remind.cli(rest)
    if cmd == 'ask':
        from nightlane import ask
        return ask.cli(rest)
    if cmd == 'answer':
        from nightlane import ask
        return ask.answer_cli(rest)
    if cmd == 'suggest':
        from nightlane import ask
        return ask.suggest_cli(rest)
    if cmd == 'inbox':
        from nightlane import dashboard_serve
        return dashboard_serve.inbox_cli(rest)
    if cmd == 'headless':
        from nightlane import headless
        return headless.cli(rest)
    if cmd == 'supervisor':
        from nightlane import supervisor
        try:
            return supervisor.cli(rest)
        except SystemExit:
            raise
        except Exception as e:  # `supervisor ensure` runs as a hook too
            print(f'nightlane supervisor error: {e}', file=sys.stderr)
            return 0
    if cmd == 'dashboard':
        if '--serve' in rest:  # over HTTP, re-rendered per request
            from nightlane import dashboard_serve
            return dashboard_serve.cli(rest)
        from nightlane import chain_status_page
        return _run_file_main(chain_status_page, rest or ['--all'], 'nightlane dashboard')
    if cmd == 'statusline':
        from nightlane import statusline
        try:
            return _run_file_main(statusline, rest, 'nightlane statusline')
        except Exception:  # a statusline must never break the UI
            print('claude')
            return 0
    from nightlane import oneshot
    if oneshot.is_task(argv):
        return oneshot.cli(argv)
    return unknown(argv)


def unknown(argv):
    """A word that is no command is a typo far more often than a task, so it never runs; the
    closest command and the task form are both one copy-paste away."""
    cmd = argv[0]
    close = difflib.get_close_matches(cmd, DISPATCHED + ('help',), n=1, cutoff=0.6)
    hint = f', did you mean {close[0]}?' if close else ''
    print(f"nightlane: unknown command {cmd!r}{hint} (to run it as a task: nightlane do {' '.join(argv)})",
          file=sys.stderr)
    print('all commands: nightlane --help', file=sys.stderr)
    return 2
