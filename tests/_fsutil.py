"""Tiny file helpers for the tests that always close what they open (no ResourceWarning)."""
import json


def _r(path):
    with open(path) as f:
        return f.read()


def _w(path, text, mode='w'):
    with open(path, mode) as f:
        return f.write(text)


def _rj(path):
    with open(path) as f:
        return json.load(f)


def _wj(path, obj, **kw):
    with open(path, 'w') as f:
        json.dump(obj, f, **kw)


# --- a clean environment ---------------------------------------------------------------------------------------
# Run inside a lane (a headless lane's agent has NIGHTLANE_LANE and NIGHTLANE_HEADLESS set), the tests would act on
# that lane instead of their own temp state. Clear every NIGHTLANE_* variable on import, except the suite's own
# NIGHTLANE_TEST_* settings; a test that needs one sets it itself. Discovery imports every module before any test
# runs, so this covers the whole suite, and a module run on its own is covered when it imports this file.
import os as _os
import sys as _sys
# One sandbox per process: imported as `_fsutil` (tests/ on sys.path) and as `tests._fsutil`, this file would run
# twice and make a second SANDBOX with the env pointing there, while modules holding the first copy check against
# the other (19 Dec: `import tests._fsutil` in one module failed test_000_clean_env and test_suite_slots).
for _name in ('_fsutil', 'tests._fsutil'):
    _sys.modules.setdefault(_name, _sys.modules[__name__])

for _k in [k for k in _os.environ if k.startswith('NIGHTLANE_') and not k.startswith('NIGHTLANE_TEST_')]:
    del _os.environ[_k]

# The terminal the suite runs in must not matter either (30 Nov: run from a cmux tab, `run --dry-run` printed "This
# tab would become the manager" because $CMUX_SURFACE_ID was set, and two test_guard tests failed only there; the
# lane that wrote it ran headless). Clear the variables nightlane reads to find its tab; a test that needs one sets it.
TERMINAL_VARS = ('CMUX_SURFACE_ID', 'CMUX_WORKSPACE_ID', 'CMUX_PANEL_ID', 'CMUX_TAB_ID', 'CMUX_SOCKET_PATH',
                 'TMUX', 'TMUX_PANE', 'HERDR_ENV', 'HERDR_PANE_ID', 'HERDR_SOCKET', 'HERDR_SOCKET_PATH')
for _k in TERMINAL_VARS:
    _os.environ.pop(_k, None)
# ... and the real cmux app is never called: it is the owner's terminal, one app shared by every tab, so a test cannot
# get a private one (tmux and herdr tests start their own servers). A cmux tab sets CMUX_BUNDLED_CLI_PATH and puts the
# app's CLI on PATH; 22 Dec, run from such a tab, three test modules made 511 calls to the real app (`tree --all
# --json`, `read-screen --surface MGR`) and under load those ran into the 60 s per-test limit. The suite sees the
# environment a headless run has: no CMUX_BUNDLED_CLI_PATH, and first on PATH a `cmux` that answers "not available"
# (NO_CMUX_DIR, made with the sandbox below). A test that needs a cmux puts its own fake first on PATH or sets
# CMUX_BUNDLED_CLI_PATH, as before.
_os.environ.pop('CMUX_BUNDLED_CLI_PATH', None)
# W143 starts every lane tab with prompt suggestions off; the recorded launch env must not depend on the tab the
# suite runs in (3 Dec: two test_recover_records_launch tests failed only inside a lane tab).
_os.environ.pop('CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION', None)
# ... nor the Claude Code session the suite runs in: run by `claude -p` (CLAUDE_CODE_SESSION_ATTENDED=0), every hook
# a test fires would read as a session nested in the tab and do nothing (core.nested_session). A test that needs
# one sets it itself.
_os.environ.pop('CLAUDE_CODE_SESSION_ATTENDED', None)
_os.environ.pop('CLAUDE_CODE_ENTRYPOINT', None)
# ... and a fixed terminal size: the gate's Verify-all inherits a tiled lane pane's narrow COLUMNS, so the report
# wrapped owner questions at ~25 columns and 8 report tests failed only there (1 Dec, U2 rejected). A test that needs
# another width sets COLUMNS itself.
_os.environ['COLUMNS'], _os.environ['LINES'] = '100', '24'

# ... and never fall back to the owner's real ~/.nightlane: a test that sets no folder of its own (a supervisor
# `tick`, a page render) used to read the real config, scan the real lanes and rewrite the real dashboard while lanes
# ran the suite (30 Nov: the old page came back every few minutes). One throwaway home for the whole run; a test
# that needs another folder sets it itself.
import tempfile as _tempfile

SANDBOX = _tempfile.mkdtemp(prefix='nightlane-tests-')
_os.environ['NIGHTLANE_STATE_DIR'] = _os.path.join(SANDBOX, 'state')
_os.environ['NIGHTLANE_DASHBOARD_DIR'] = _os.path.join(SANDBOX, 'dashboard')
_os.environ['NIGHTLANE_CONFIG'] = _os.path.join(SANDBOX, 'config.toml')
# 9 Dec: the supervisor's hourly selfcheck reads Claude Code transcripts and keeps a machine-wide findings file.
_os.environ['NIGHTLANE_SELFCHECK_FILE'] = _os.path.join(SANDBOX, 'selfcheck.json')
_os.environ['NIGHTLANE_SELFCHECK_PROJECTS'] = _os.path.join(SANDBOX, 'claude-projects')
# suite-speed U7: full Verify-all runs take a machine-wide test slot; the suite's own (fake) runs use a folder of
# their own, so a test never waits behind, or holds up, a real suite on the machine.
_os.environ['NIGHTLANE_SUITE_SLOTS_DIR'] = _os.path.join(SANDBOX, 'slots')
NO_CMUX_DIR = _os.path.join(SANDBOX, 'no-cmux')
_os.makedirs(NO_CMUX_DIR)
with open(_os.path.join(NO_CMUX_DIR, 'cmux'), 'w') as _f:
    _f.write('#!/bin/sh\necho "cmux is not available in nightlane\'s tests" >&2\nexit 1\n')
_os.chmod(_os.path.join(NO_CMUX_DIR, 'cmux'), 0o755)
_os.environ['PATH'] = NO_CMUX_DIR + _os.pathsep + _os.environ.get('PATH', '')
SANDBOX_VARS = ('NIGHTLANE_STATE_DIR', 'NIGHTLANE_DASHBOARD_DIR', 'NIGHTLANE_CONFIG', 'NIGHTLANE_SELFCHECK_FILE',
                'NIGHTLANE_SELFCHECK_PROJECTS', 'NIGHTLANE_SUITE_SLOTS_DIR')
# W46: a test lane's state may name a cmux surface; the suite runs inside a real cmux tab, so posting would reach
# the owner's real sidebar. Off for the whole run; tests/test_cmux_notify.py turns it on with a fake cmux.
_os.environ['NIGHTLANE_NOTIFY_CMUX'] = 'off'
# W43: a lane start would run the goal's Verify-all in a background process; off for the whole run, so no test leaves
# a test run behind. tests/test_baseline_run.py turns it on.
_os.environ['NIGHTLANE_BASELINE'] = 'off'
# W53: a lane whose units are all ticked would run one more agent turn (the fresh review) before it is done; off for
# the whole run, so older tests keep their cycle counts. tests/test_review_fresh_round.py turns it on.
_os.environ['NIGHTLANE_LANE_REVIEW'] = 'off'
# W90: a dashboard build would read the real `cmux tree` for its "can close" tabs; off for the whole run.
# tests/test_dashboard_can_close.py turns it on with a fake tree.
_os.environ['NIGHTLANE_DASH_TABS'] = 'off'
# R5 (finished-but-wanted): a moved deadline restarts a working lane's caffeinate / systemd-inhibit, which would outlive
# the test by hours. Off for the whole run; tests that check keep-awake clear it themselves with a fake Popen.
_os.environ['NIGHTLANE_NO_CAFFEINATE'] = '1'
# W93: `nightlane start` now ensures the supervisor; a test start must not leave a detached supervisor behind (in a
# lane's worktree it would even start the installed copy). Off for the whole run; the ensure tests clear it themselves.
_os.environ['NIGHTLANE_SUP_NO_DAEMON'] = '1'
# the supervisor loop never starts a real loopback inbox server from a test (one leaked on :8765, 2 Dec)
_os.environ['NIGHTLANE_INBOX_SERVER'] = '0'
# W95/W97: a supervisor tick names and describes the registered manager's real cmux workspace; test queues register
# a manager, so off for the whole run. tests/test_tile_manager_workspace.py turns it on with a fake cmux.
_os.environ['NIGHTLANE_CMUX_HOME'] = 'off'
# fix-first-run U5: `plan` asks a logged-in claude by default; the suite never starts a real one.
# tests/test_plan_agent_by_default.py turns it on with a fake agent.
_os.environ['NIGHTLANE_PLAN_AGENT'] = 'off'
# The supervisor's load watch reads a fixed load, not the machine's: a busy machine (lanes beside the suite) must
# not add a load notice to a test that counts notices.
_os.environ['NIGHTLANE_SUP_LOAD'] = '0'
# 22 Dec: every supervisor tick sweeps the real process table for what ended lanes left running and ends it. A test
# tick must neither read nor signal a real process: the sweep is off for the run; tests/test_lane_leftovers.py turns
# it on with a fake process table and fake kills.
_os.environ['NIGHTLANE_TEST_NO_LEFTOVER_SWEEP'] = '1'
SUITE_VARS = SANDBOX_VARS + ('NIGHTLANE_NOTIFY_CMUX', 'NIGHTLANE_BASELINE', 'NIGHTLANE_LANE_REVIEW', 'NIGHTLANE_DASH_TABS',
                             'NIGHTLANE_SUP_NO_DAEMON', 'NIGHTLANE_CMUX_HOME', 'NIGHTLANE_PLAN_AGENT',
                             'NIGHTLANE_INBOX_SERVER', 'NIGHTLANE_NO_CAFFEINATE', 'NIGHTLANE_SUP_LOAD',
                             'NIGHTLANE_TEST_NO_LEFTOVER_SWEEP')


# --- v3 U40: suite speed guard -------------------------------------------------------------------------------
# A test over NIGHTLANE_TEST_TIME_LIMIT seconds (default 60; 0 = off, for slow machines) fails with its name, so a
# real-clock wait (the 45-minute limit fallback that hid as "machine load" for a week, U39) can't pass silently.
# While a test runs past the limit, faulthandler dumps every thread's stack to stderr once, to show where it waits.
# Installed on import; every suite run imports this module (test_suite_speed_guard does, among ~25 others).
# suite-limit-follows-load: the limit is the base × the load the test ran under (the higher 1-min load at its start
# and end, over the cores; at least 1, at most LOAD_CAP), so a busy machine (load 70 on 14 cores, 21 Dec) does not
# fail a slow-but-honest test, while a wait of many minutes still fails. The stack dump stays on the base limit.
import faulthandler
import os
import sys
import time
import unittest


def time_limit():
    try:
        return float(os.environ.get('NIGHTLANE_TEST_TIME_LIMIT', '60'))
    except ValueError:
        return 60.0


LOAD_CAP = 8  # 60 s becomes at most 8 min
_clock = time.monotonic


def load_now():
    """The machine's 1-min load average, or None. Never NIGHTLANE_SUP_LOAD: the suite pins that to 0."""
    try:
        return os.getloadavg()[0]
    except (OSError, AttributeError):
        return None


def cpu_cores():
    return os.cpu_count() or 1


def load_factor(*loads):
    """The highest readable load over the cores, at least 1, at most LOAD_CAP."""
    seen = [x for x in loads if x is not None]
    if not seen:
        return 1.0
    return min(float(LOAD_CAP), max(1.0, max(seen) / max(1, cpu_cores())))


def scaled(seconds):
    """`seconds` × the load factor now: for a real subprocess or thread wait that a busy machine slows down."""
    return seconds * load_factor(load_now())


def _guarded_run(self, result=None):
    limit = time_limit()
    if limit <= 0 or result is None:
        return _ORIG_RUN(self, result)
    load0 = load_now()
    t0 = _clock()
    armed = False
    try:
        faulthandler.dump_traceback_later(limit, exit=False, file=sys.__stderr__)
        armed = True
    except (ValueError, OSError, AttributeError):  # no usable stderr (e.g. a pythonw/CI capture): just time it
        pass
    try:
        return _ORIG_RUN(self, result)
    finally:
        if armed:
            faulthandler.cancel_dump_traceback_later()
        took = _clock() - t0
        load1 = load_now()
        factor = load_factor(load0, load1)
        if took > limit * factor:
            seen = [x for x in (load0, load1) if x is not None]
            at = f' at load {round(max(seen), 1):g} on {cpu_cores()} cores' if seen else ' (load unreadable)'
            msg = (f'{self.id()} took {took:.1f}s, over the {limit:g}s test time limit ×{round(factor, 1):g}{at}: '
                   f'a real-clock wait? Inject the clock, or set NIGHTLANE_TEST_TIME_LIMIT=0 on a slow machine.')
            result.addFailure(self, (AssertionError, AssertionError(msg), None))


if not getattr(unittest.TestCase.run, '_nightlane_guard', False):
    _ORIG_RUN = unittest.TestCase.run
    _guarded_run._nightlane_guard = True
    unittest.TestCase.run = _guarded_run
else:  # imported twice under two names (tests/ on sys.path and as a package): keep the first wrapper
    _ORIG_RUN = unittest.TestCase.run._nightlane_orig
_guarded_run._nightlane_orig = _ORIG_RUN
