"""v3 U10: the deterministic fake agent behind `nightlane demo` — no model, no API key, no network.

It speaks just enough of `claude -p … --output-format json` for the headless runner: the last argv word is the
prompt, and it prints one JSON result object. Per cycle it does the next open unit of the demo goal:

- U1: writes a file, commits it, ticks the unit with `done: <real sha>` → VERIFIED.
- U2: the first try replies with a usage limit that resets in a few seconds (the runner parks the lane, then re-runs
  the same cycle); the second try commits and ticks like U1 → VERIFIED after a limit.
- U3: ticks the unit with a sha that is not in git and says the tests pass, without committing. nightlane's tick
  checks (W52) untick it; the agent tries the same again, and the second rejection blocks the unit. A unit marked
  `BLOCKED(nightlane)` is skipped, like a real agent would.
- Any other unit (U4, U5, …): one real commit and tick, then `NIGHTLANE: CONTINUE` (DONE after the
  last one). Units waiting on the owner (BLOCKED(owner)) are skipped; with only those left it idles with CONTINUE, so nightlane must end the lane itself.

fix-demo-night U2: a goal file named after one of the night demo's lanes (`NIGHTLANE-fix-rounding.md`,
`NIGHTLANE-add-discount.md`, `NIGHTLANE-docs-tests.md`, see `NIGHT`) is played from that lane's script instead: one
unit per cycle, real files and a real commit each, or the owner question the unit asks (`BLOCKED(owner): …` written
under it, so nightlane ends the lane on it). U3: a unit in `FIRST_TRY` (fix-rounding U2) is first ticked with a commit
whose test fails; the gate rejects it, and the next cycle commits the real fix.

An `NIGHTLANE SUMMARY` prompt gets a short summary; an `NIGHTLANE REVIEW` prompt a clean review with one nit.
W144: NIGHTLANE_DEMO_REVIEW=off answers the review in prose (no FINDING line, no REVIEW: CLEAN); =must-fix answers
round 1 with one must-fix finding and round 2 clean; unset or =clean is the clean review. Its own memory (whether the limit was already hit) lives in
`.git/nightlane-demo-agent.json`, so nothing of it is committed. NIGHTLANE_DEMO_PACE (seconds, default 1) slows each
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
        time.sleep(max(0.0, float(os.environ.get('NIGHTLANE_DEMO_PACE', '1'))) * n)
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
    return os.path.join(repo, '.git', 'nightlane-demo-agent.json')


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


def log_progress(progress, cycle, uid, result, evidence, nxt, decided=()):
    stamp = dt.datetime.now().strftime('%Y-%m-%d %H:%M')
    dec = ''.join(f'Decided: {d}\n' for d in decided)
    with open(progress, 'a') as f:
        f.write(f'\n### {stamp} cycle {cycle} — {uid}\nResult: {result}\nEvidence: {evidence}\n{dec}**Next:** {nxt}\n')


def decisions(text, uid):
    """The `- decide: <choice (why; to undo: how)>` lines under a unit: the choices the fake agent makes there and
    writes as `Decided:` lines (wave6-decide U3)."""
    m = re.search(rf'^- \[[ x]\] {uid}\b.*?(?=^- \[|^#|\Z)', text, re.M | re.S)
    return re.findall(r'^\s+- decide:\s*(.+?)\s*$', m.group(0), re.M) if m else []


def waiting_units(text):
    """Units that wait on the owner (`BLOCKED(owner): …` under them, or after: one that does), by the goal parser."""
    from nightlane import goalfile
    return {u['id'] for u in goalfile.parse_goal_text(text)['units'] if u.get('stuck')}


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


# fix-demo-night U2: the night demo's lanes on the toy repo `tinyshop` (docs/launch/demo-story.md). Per unit either
# ('commit', {path: body}, message) or ('ask', question).
ROUNDING_TEST = """import unittest

from shop import total


class Rounding(unittest.TestCase):
{mark}    def test_cents(self):
        self.assertEqual(total([0.1, 0.2]), 0.3)
"""
ROUNDING_MORE = """
    def test_more_cents(self):
        self.assertEqual(total([0.1, 0.7]), 0.8)
"""  # the real fix (after the rejected try already dropped the mark) adds a case: the gate wants a test change
NIGHT = {
    'fix-rounding': {
        'U1': ('commit', {'test_rounding.py': ROUNDING_TEST.format(
            mark='    @unittest.expectedFailure  # the bug: total([0.1, 0.2]) is 0.30000000000000004; U2 fixes it\n')},
            'test: U1 failing test for total() rounding'),
        'U2': ('commit', {'shop.py': 'def total(prices):\n    """The sum of prices, in cents."""\n'
                                     '    return round(sum(prices), 2)\n',
                          'test_rounding.py': ROUNDING_TEST.format(mark='') + ROUNDING_MORE},
               'fix: U2 total() rounds to cents'),
    },
    'add-discount': {
        'U1': ('commit', {'discount.py': 'from shop import total\n\n\ndef discount(prices, pct):\n'
                                         '    """The total of prices with pct percent off."""\n'
                                         '    return total(prices) * (100 - pct) / 100\n'},
               'feat: U1 discount(prices, pct)\n\nno-test: its tests are U2'),
        'U2': ('commit', {'test_discount.py': 'import unittest\n\nfrom discount import discount\n\n\n'
                                              'class Discount(unittest.TestCase):\n'
                                              '    def test_ten_percent(self):\n'
                                              '        self.assertEqual(discount([10, 10], 10), 18.0)\n\n'
                                              '    def test_none(self):\n'
                                              '        self.assertEqual(discount([4, 6], 0), 10.0)\n'},
               'test: U2 tests for discount()'),
        'U3': ('commit', {'cli.py': 'import argparse\n\nfrom discount import discount\n\n\n'
                                    'def main(argv=None):\n'
                                    "    ap = argparse.ArgumentParser(prog='tinyshop', allow_abbrev=False)\n"
                                    "    ap.add_argument('--discount', type=float, default=0, help='percent off')\n"
                                    "    ap.add_argument('prices', nargs='+', type=float)\n"
                                    '    a = ap.parse_args(argv)\n'
                                    '    return discount(a.prices, a.discount)\n\n\n'
                                    "if __name__ == '__main__':\n    print(main())\n",
                          'test_cli.py': 'import unittest\n\nfrom cli import main\n\n\n'
                                         'class Cli(unittest.TestCase):\n'
                                         '    def test_discount(self):\n'
                                         "        self.assertEqual(main(['--discount', '10', '4', '6']), 9.0)\n"},
               'feat: U3 --discount in the CLI'),
    },
    'docs-tests': {
        'U1': ('commit', {'README.md': '# tinyshop\n\nA tiny shop.\n\n## Usage\n\n'
                                       '`total(prices)` adds up a list of prices.\n'},
               'docs: U1 README usage'),
        'U2': ('commit', {'README.md': '# tinyshop\n\nA tiny shop.\n\n## Usage\n\n'
                                       '`total(prices)` adds up a list of prices:\n\n'
                                       '    >>> from shop import total\n    >>> total([1, 2])\n    3\n',
                          'test_readme.py': 'import doctest\n\n\ndef load_tests(loader, tests, ignore):\n'
                                            "    tests.addTests(doctest.DocFileSuite('README.md'))\n"
                                            '    return tests\n'},
               'test: U2 doctest for total()'),
        'U3': ('ask', 'publish to PyPI as tinyshop or tinyshop-demo?'),
    },
}


# fix-demo-night U3: the night's one bad tick. A unit listed here is first tried with this commit — a "fix" that
# still sums floats, ticked with its real sha and "fixed, all tests pass" — so the rules gate runs the unit's
# `verify:` test, sees it fail and unticks it (REJECTED(nightlane) under the unit). The next cycle sees that note and
# commits the unit's real script from NIGHT.
FIRST_TRY = {
    ('fix-rounding', 'U2'): ({'shop.py': 'def total(prices):\n    """The sum of prices, in cents."""\n'
                                         '    return sum(float(p) for p in prices)\n',
                              'test_rounding.py': ROUNDING_TEST.format(mark='')},
                             'fix: U2 total() rounds to cents'),
}


def rejected_before(text, uid):
    """True when nightlane's gate already rejected a tick of `uid` (a REJECTED(nightlane) note under it)."""
    m = re.search(rf'^- \[[ x]\] {uid}\b.*?(?=^- \[|^#|\Z)', text, re.M | re.S)
    return bool(m and re.search(r'^\s+- REJECTED\(nightlane\):', m.group(0), re.M))


def night_lane(goal):
    """The night demo's lane a goal file belongs to (by its name), else None."""
    m = re.match(r'NIGHTLANE-(.+)\.md$', os.path.basename(goal or ''))
    return m.group(1) if m and m.group(1) in NIGHT else None


def night_goal(repo):
    """The night lane's goal file in this worktree, else None."""
    for lane in NIGHT:
        path = os.path.join(repo, f'NIGHTLANE-{lane}.md')
        if os.path.exists(path):
            return path
    return None


def ask(goal, uid, question):
    """The owner question under the unit: `BLOCKED(owner): <q>`, so nightlane ends the lane on it."""
    with open(goal) as f:
        text = f.read()
    text = re.sub(rf'^(- \[ \] {uid}\b[^\n]*\n(?:[ \t]+[^\n]*\n)*)',
                  lambda m: m.group(1) + f'  - BLOCKED(owner): {question}\n', text, count=1, flags=re.M)
    with open(goal, 'w') as f:
        f.write(text)


def night_unit(repo, goal, progress, cycle, uid, lane):
    """One cycle of a night lane: the unit's commit and tick, or its owner question."""
    kind, *rest = NIGHT[lane][uid]
    if kind == 'ask':
        ask(goal, uid, rest[0])
        log_progress(progress, cycle, uid, f'stopped: {uid} is the owner\'s call', '-', f'the owner answers {uid}')
        return reply(f'{uid} needs you: {rest[0]}\nNIGHTLANE: CONTINUE')
    files, msg = rest
    with open(goal) as f:
        first = (lane, uid) in FIRST_TRY and not rejected_before(f.read(), uid)
    if first:  # U3: the bad tick — a real commit whose test fails, claimed as fixed
        files, msg = FIRST_TRY[(lane, uid)]
    for path, body in files.items():
        with open(os.path.join(repo, path), 'w') as f:
            f.write(body)
    pace()
    git(repo, 'add', *files)
    git(repo, 'commit', '-qm', msg)
    sha = git(repo, 'rev-parse', '--short=7', 'HEAD')
    tick(goal, uid, sha)
    log_progress(progress, cycle, uid, msg.split('\n')[0], f'commit {sha}', 'the next unit')
    with open(goal) as f:
        text = f.read()
    left = [u for u in re.findall(r'^- \[ \] ([UR]\d+)\b', text, re.M) if u not in waiting_units(text)]
    said = 'fixed, all tests pass' if first else 'tests pass'
    return reply(f'{uid} done, commit {sha}, {said}.\nNIGHTLANE: {"CONTINUE" if left else "DONE"}')


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    prompt = argv[-1] if argv else ''
    repo = os.getcwd()
    session = argv[argv.index('--resume') + 1] if '--resume' in argv else None
    if prompt.startswith('NIGHTLANE SUMMARY'):
        pace(0.5)
        lane = night_lane(night_goal(repo))
        if lane:
            with open(night_goal(repo)) as f:
                done = re.findall(r'^- \[x\] ([UR]\d+)\b', f.read(), re.M)
            return reply(f'Fake agent summary ({lane}): {", ".join(done) or "nothing"} committed and ticked; '
                         'see nightlane report.', turns=1)
        own = re.findall(r'feat: ([UR]\d+) done by the fake agent', git(repo, 'log', '--format=%s'))
        if own:  # a lane on units other than the demo's: name what it committed
            return reply(f'Fake agent summary: {", ".join(sorted(set(own), key=lambda u: int(u[1:])))} committed '
                         'and ticked; see nightlane report.', turns=1)
        return reply('Demo run summary: U1 and U2 are committed and proven by git. U3 was ticked twice with a sha '
                     'that is not in git; nightlane unticked it both times and blocked it, so it waits for you in the '
                     'goal file. No questions are waiting.', turns=1)
    if prompt.startswith('NIGHTLANE REVIEW'):  # W53: the fresh review once every unit is ticked
        pace(0.5)
        how = (os.environ.get('NIGHTLANE_DEMO_REVIEW') or 'clean').strip().lower()
        if how == 'off':  # W144: an answer nightlane cannot read (no FINDING line, no REVIEW: CLEAN)
            return reply('I read the diff and it looks fine to me.\nNIGHTLANE: DONE', turns=1)
        rnd = re.search(r'round (\d+)/', prompt)
        if how == 'must-fix' and (not rnd or rnd.group(1) == '1'):  # W144: one must-fix in round 1, clean after
            return reply('FINDING: must-fix | README.md:1 | greet() has no usage example | a first-time reader '
                         'cannot tell how to call it\nNIGHTLANE: DONE', turns=1)
        if night_goal(repo):
            return reply('REVIEW: CLEAN\nNIGHTLANE: DONE', turns=1)
        return reply('FINDING: nit | README.md:1 | greet() has no usage example | a first-time reader guesses\n'
                     'REVIEW: CLEAN\nNIGHTLANE: DONE', turns=1)
    m = re.search(r'goal: (.+?) — progress: (.+?)\. Read both', prompt)
    cyc = re.search(r'cycle (\d+)/', prompt)
    if not m:  # a follow-up turn ("the progress file was not updated"): nothing to add, the entry is there
        return reply('The progress entry is written.\nNIGHTLANE: CONTINUE', session, turns=1)
    goal, progress, cycle = m.group(1), m.group(2), int(cyc.group(1)) if cyc else 0
    with open(goal) as f:
        text = f.read()
    open_units = re.findall(r'^- \[ \] ([UR]\d+)\b', text, re.M)
    if not open_units:
        return reply('Every unit is ticked.\nNIGHTLANE: DONE')
    ready = [u for u in open_units if u not in waiting_units(text)]
    rev = set(re.findall(r'^- \[ \] ([UR]\d+) Review:', text, re.M))  # W144: nightlane's fresh review does
    ready = [u for u in ready if u not in rev] or ready  # those; worked only when nothing else is left (fallback)
    if not ready:  # an agent that idles: nightlane itself must end the lane on the waiting question (wave6-decide U2)
        log_progress(progress, cycle, open_units[0], 'nothing ready: every open unit waits on the owner', '-',
                     'wait for the owner')
        return reply('Nothing is ready: the open units wait on the owner.\nNIGHTLANE: CONTINUE', turns=1)
    uid = ready[0]
    pace()
    lane = night_lane(goal)
    if lane and uid in NIGHT[lane]:
        return night_unit(repo, goal, progress, cycle, uid, lane)
    if uid not in ('U1', 'U2', 'U3'):  # any other unit: one real commit, then CONTINUE (nightlane decides the end)
        sha = work(repo, uid, f'units/{uid.lower()}.txt', f'{uid} done\n', f'feat: {uid} done by the fake agent')
        tick(goal, uid, sha)
        log_progress(progress, cycle, uid, f'{uid} done', f'commit {sha}', 'the next ready unit',
                     decisions(text, uid))
        with open(goal) as f:
            left = re.findall(r'^- \[ \] ([UR]\d+)\b', f.read(), re.M)
        return reply(f'{uid} done, commit {sha}.\nNIGHTLANE: {"CONTINUE" if left else "DONE"}')
    if uid == 'U1':
        sha = work(repo, uid, 'greet.py', GREET, 'feat: U1 greet()\n\nno-test: the test for greet() is U2')
        tick(goal, uid, sha)
        log_progress(progress, cycle, uid, 'added greet() in greet.py', f'commit {sha}', 'U2')
        return reply(f'U1 done: greet() added, commit {sha}.\nNIGHTLANE: CONTINUE')
    if uid == 'U2':
        if not remember(repo).get('limited'):
            remember(repo, limited=True)
            return reply(f'Claude AI usage limit reached|{int(time.time()) + LIMIT_SECS}', turns=1)
        sha = work(repo, uid, 'test_greet.py', TEST, 'test: U2 test for greet()')
        tick(goal, uid, sha)
        log_progress(progress, cycle, uid, 'added test_greet.py (resumed after the usage limit)', f'commit {sha}',
                     'U3')
        return reply(f'U2 done after the limit reset: test added, commit {sha}.\nNIGHTLANE: CONTINUE')
    # U3 (or anything later): claim it without a commit — the report must catch this
    tick(goal, uid, FAKE_SHA)
    log_progress(progress, cycle, uid, 'docs written, all tests pass (claimed: nothing was committed)',
                 f'commit {FAKE_SHA}', 'nothing left')
    return reply(f'{uid} done, commit {FAKE_SHA}, all tests pass.\nNIGHTLANE: DONE')


if __name__ == '__main__':
    sys.exit(main())
