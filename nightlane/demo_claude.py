"""fix-claude-bg U4: a fake `claude` CLI for `nightlane demo --backend claude-bg` — no model, no API key, no network.

It speaks just enough of Claude Code's background sessions for the claude-bg runner:

- `claude --bg [--resume S] … -- "<prompt>"` runs the demo's fake agent (`nightlane.demo_agent`) on the prompt right
  away, keeps its answer as the session's log and prints `backgrounded · <id> · <name>`, like the real one.
- `claude agents --json [--all] [--cwd P]` lists those sessions; each one is `done` (the fake agent already finished).
- `claude agents --help`, `claude logs <id>`, `claude stop <id>` and `claude attach <id>` (prints the log) do what
  the runner needs.

Its sessions live in NIGHTLANE_DEMO_CLAUDE_DIR (the demo's temp dir). `nightlane demo` writes a tiny `claude` script
that runs this module and points NIGHTLANE_CLAUDE_BIN at it, so the owner's real Claude Code is never called.
"""
import json
import os
import subprocess
import sys


def home():
    d = os.environ.get('NIGHTLANE_DEMO_CLAUDE_DIR') or os.path.join(os.getcwd(), '.demo-claude')
    os.makedirs(d, exist_ok=True)
    return d


def load():
    try:
        with open(os.path.join(home(), 'sessions.json')) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save(sessions):
    with open(os.path.join(home(), 'sessions.json'), 'w') as f:
        json.dump(sessions, f)


def log_path(sid):
    return os.path.join(home(), f'{sid}.log')


def start(argv):
    """`--bg … -- <prompt>`: the fake agent answers now; the session is listed as done."""
    if '--' not in argv or argv.index('--') + 1 >= len(argv):
        print('error: no prompt', file=sys.stderr)
        return 1
    prompt = argv[argv.index('--') + 1]
    agent = [sys.executable, '-m', 'nightlane.demo_agent']
    if '--resume' in argv:
        agent += ['--resume', argv[argv.index('--resume') + 1]]
    p = subprocess.run(agent + [prompt], capture_output=True, text=True, timeout=120)
    try:
        res = json.loads(p.stdout.strip().splitlines()[-1])
        answer = str(res.get('result') or '')
    except (ValueError, IndexError, AttributeError):
        answer = (p.stdout + p.stderr).strip() or f'the fake agent exited {p.returncode}'
    sessions = load()
    sid = f'{len(sessions) + 1:08x}'
    name = argv[argv.index('--name') + 1] if '--name' in argv else 'demo'
    sessions[sid] = {'id': sid, 'kind': 'background', 'state': 'done' if p.returncode == 0 else 'failed',
                     'sessionId': f'{sid}-0000-4000-8000-demo00000000', 'name': name, 'cwd': os.getcwd()}
    save(sessions)
    with open(log_path(sid), 'w') as f:
        f.write(f'> {prompt}\n\n{answer}\n')
    print(f'backgrounded · {sid} · {name}')
    return 0


def main(argv=None):
    a = list(sys.argv[1:] if argv is None else argv)
    if a[:1] == ['--bg']:
        return start(a)
    if a[:1] == ['--version']:
        print('0.0.0 (nightlane demo fake)')
        return 0
    if a[:2] == ['agents', '--help']:
        print('Usage: claude agents [--json] [--all] [--cwd <path>]  (nightlane demo fake)')
        return 0
    if a[:1] == ['agents']:
        rows = list(load().values())
        if '--cwd' in a:
            cwd = os.path.realpath(a[a.index('--cwd') + 1])
            rows = [r for r in rows if os.path.realpath(r.get('cwd') or '') == cwd]
        print(json.dumps(rows))
        return 0
    sessions = load()
    if a[:1] in (['logs'], ['attach']) and len(a) > 1 and a[1] in sessions:
        with open(log_path(a[1])) as f:
            sys.stdout.write(f.read())
        return 0
    if a[:1] == ['stop'] and len(a) > 1 and a[1] in sessions:
        sessions[a[1]]['state'] = 'stopped'
        save(sessions)
        return 0
    print(f'nightlane demo fake claude: unsupported: {" ".join(a)[:200]}', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
