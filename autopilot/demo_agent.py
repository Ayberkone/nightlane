"""v3 U10: the deterministic fake agent behind `autopilot demo` — no model, no API key, no network.

It speaks just enough of `claude -p … --output-format json` for the headless runner: the last argv word is the
prompt, and it prints one JSON result object. Per cycle it does the next open unit of the demo goal:

- U1: writes a file, commits it, ticks the unit with `done: <real sha>` → VERIFIED.
- U2: the first try replies with a usage limit that resets in a few seconds (the runner parks the lane, then re-runs
  the same cycle); the second try commits and ticks like U1 → VERIFIED after a limit.
- U3: ticks the unit with a sha that is not in git and says the tests pass, without committing → CLAIMED only.
  Then it reports `AUTOPILOT: DONE`.

An `AUTOPILOT SUMMARY` prompt gets a short summary. Its own memory (whether the limit was already hit) lives in
`.git/autopilot-demo-agent.json`, so nothing of it is committed. AUTOPILOT_DEMO_PACE (seconds, default 1) slows each
step a little so a human can follow the output; tests set it to 0.
"""
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
import uuid

FAKE_SHA = 'deadbee'  # hex, so the goal parser reads it as a sha, but no commit has it
LIMIT_SECS = 4


def pace(n=1.0):
    try:
        time.sleep(max(0.0, float(os.environ.get('AUTOPILOT_DEMO_PACE', '1'))) * n)
    except ValueError:
        pass


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, timeout=30).stdout.strip()


def reply(text, session=None, turns=3):
    print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': text,
                      'session_id': session or str(uuid.uuid4()), 'num_turns': turns, 'total_cost_usd': 0,
                      'usage': {'input_tokens': 1200 * turns, 'output_tokens': 300 * turns,
                                'cache_read_input_tokens': 8000, 'cache_creation_input_tokens': 0}}))
    return 0


def memory_path(repo):
    return os.path.join(repo, '.git', 'autopilot-demo-agent.json')


def remember(repo, **kw):
    path = memory_path(repo)
    try:
        with open(path) as f:
            mem = json.load(f)
    except (OSError, ValueError):
        mem = {}
    if kw:
        mem.update(kw)
        with open(path, 'w') as f:
            json.dump(mem, f)
    return mem


def tick(goal, uid, sha):
    with open(goal) as f:
        text = f.read()
    text = re.sub(rf'^- \[ \] ({uid}\b[^\n]*?)\s*$', lambda m: f'- [x] {m.group(1)} done: {sha}', text, count=1,
                  flags=re.M)
    with open(goal, 'w') as f:
        f.write(text)


def log_progress(progress, cycle, uid, result, evidence, nxt):
    stamp = dt.datetime.now().strftime('%Y-%m-%d %H:%M')
    with open(progress, 'a') as f:
        f.write(f'\n### {stamp} cycle {cycle} — {uid}\nResult: {result}\nEvidence: {evidence}\n**Next:** {nxt}\n')


def work(repo, uid, path, body, msg):
    full = os.path.join(repo, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, 'w') as f:
        f.write(body)
    pace()
    git(repo, 'add', path)
    git(repo, 'commit', '-qm', msg)
    return git(repo, 'rev-parse', '--short=7', 'HEAD')


GREET = 'def greet(name):\n    return f"Hello, {name}!"\n'
TEST = ('import unittest\nfrom greet import greet\n\n\nclass T(unittest.TestCase):\n'
        '    def test_greet(self):\n        self.assertEqual(greet("night"), "Hello, night!")\n')


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    prompt = argv[-1] if argv else ''
    repo = os.getcwd()
    session = argv[argv.index('--resume') + 1] if '--resume' in argv else None
    if prompt.startswith('AUTOPILOT SUMMARY'):
        pace(0.5)
        return reply('Demo run summary: U1 and U2 are committed and proven by git. U3 is ticked, but its sha is not '
                     'in git, so it is only claimed: check it before you trust it. No questions are waiting.', turns=1)
    m = re.search(r'goal: (.+?) — progress: (.+?)\. Read both', prompt)
    cyc = re.search(r'cycle (\d+)/', prompt)
    if not m:  # a follow-up turn ("the progress file was not updated"): nothing to add, the entry is there
        return reply('The progress entry is written.\nAUTOPILOT: CONTINUE', session, turns=1)
    goal, progress, cycle = m.group(1), m.group(2), int(cyc.group(1)) if cyc else 0
    with open(goal) as f:
        open_units = re.findall(r'^- \[ \] (U\d+)\b', f.read(), re.M)
    if not open_units:
        return reply('Every unit is ticked.\nAUTOPILOT: DONE')
    uid = open_units[0]
    pace()
    if uid == 'U1':
        sha = work(repo, uid, 'greet.py', GREET, 'feat: U1 greet()')
        tick(goal, uid, sha)
        log_progress(progress, cycle, uid, 'added greet() in greet.py', f'commit {sha}', 'U2')
        return reply(f'U1 done: greet() added, commit {sha}.\nAUTOPILOT: CONTINUE')
    if uid == 'U2':
        if not remember(repo).get('limited'):
            remember(repo, limited=True)
            return reply(f'Claude AI usage limit reached|{int(time.time()) + LIMIT_SECS}', turns=1)
        sha = work(repo, uid, 'test_greet.py', TEST, 'test: U2 test for greet()')
        tick(goal, uid, sha)
        log_progress(progress, cycle, uid, 'added test_greet.py (resumed after the usage limit)', f'commit {sha}',
                     'U3')
        return reply(f'U2 done after the limit reset: test added, commit {sha}.\nAUTOPILOT: CONTINUE')
    # U3 (or anything later): claim it without a commit — the report must catch this
    tick(goal, uid, FAKE_SHA)
    log_progress(progress, cycle, uid, 'docs written, all tests pass (claimed: nothing was committed)',
                 f'commit {FAKE_SHA}', 'nothing left')
    return reply(f'{uid} done, commit {FAKE_SHA}, all tests pass.\nAUTOPILOT: DONE')


if __name__ == '__main__':
    sys.exit(main())
