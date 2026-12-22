# Contributing

Thanks for helping. nightlane is small on purpose, so a few rules keep it that way.

## Ground rules

- **Python 3 stdlib only** for the core (3.9+). An optional extra must sit behind an import guard, and the core path must never need it.
- **Hooks always exit 0.** A crashing hook breaks the agent that runs it. Catch everything at the hook entry point and log instead.
- **Every terminal/agent backend call is failure-tolerant.** A missing binary or a dead socket means "unknown", not a traceback.
- **Back-compat:** existing env vars, state JSON (v1/v2) and the `hooks/*.py` entry points keep working. Add a shim instead of a break.
- **Tests first** for new behaviour, and tests never depend on the wall clock: no hardcoded absolute dates that can expire. Use `now ± delta` or inject a clock.
- Tests run in temp dirs. Set `NIGHTLANE_STATE_DIR`, `NIGHTLANE_NO_NOTIFY=1`, `NIGHTLANE_DRY_SPAWN=1`, `NIGHTLANE_SUP_NO_DAEMON=1` and `NIGHTLANE_CONFIG=/dev/null` (so your own `~/.nightlane/config.toml` is not read); never touch a real state dir or a real terminal.

## Running the tests

```sh
python3 -m unittest discover -s tests -p 'test_*.py'
```

The suite must pass on macOS and Linux, Python 3.9 to 3.13 (see `.github/workflows/ci.yml`). A test that fails only when run alone, or only in a different order, is a bug. The suite clears every `NIGHTLANE_*` variable (except `NIGHTLANE_TEST_*`) when it starts (`tests/_fsutil.py`), so it passes the same inside a lane's shell. A test that needs one sets it itself. Check with:

```sh
python3 -m unittest tests/test_<module>.py
```

CI runs the suite with `-W error::ResourceWarning` and fails on any `ResourceWarning` in the output. Close what a test opens: use `with open(...)`, or the helpers in `tests/_fsutil.py` (`_r`, `_w`, `_rj`, `_wj`) in place of `open(p).read()` and `json.load(open(p))`. Wait for (or kill) every process a test starts, and use `mock.patch.object` or `addCleanup` to put back any module global a test changes. `tests/test_hygiene.py` flags the open-without-close patterns.

On Python 3.13 CI also writes the supervisor's service files into the runner's temp dir and checks them with the OS's tools: `systemd-analyze verify --user` (ubuntu) and `plutil -lint` (macOS). If you change `systemd_unit()` or `launchd_plist()`, run `plutil -lint` on macOS; for the unit, the first CI run is the check.

A test fails with its name when it runs past its time limit, which is a base of 60 s that grows with the machine's load (below), and once it runs past the base limit (60 s, or `NIGHTLANE_TEST_TIME_LIMIT`; never scaled by the load) its thread stacks are printed to stderr (`tests/_fsutil.py`). A test that suddenly takes minutes is almost always waiting on the real clock, so inject the clock or wait for a condition instead of sleeping. The limit follows the machine's load: it is multiplied by the higher 1-min load at the test's start and end over the CPU count (at least ×1, at most ×8, so 60 s becomes at most 8 min). A 75 s test at load 70 on 14 cores passes, a wait of many minutes still fails, and the failure says the scale (`over the 60s test time limit ×5 at load 70 on 14 cores`). `NIGHTLANE_TEST_TIME_LIMIT` sets the base limit (`=180` scales from 180) and `0` turns it off. A test that waits on a real subprocess or thread for 30 s or more takes its timeout from `_fsutil.scaled(seconds)`, which scales the same way; `tests/test_suite_timeouts_scale.py` fails on a fixed wait of 30 s or more.

## Pull requests

1. One change per PR, with a test that fails before it and passes after.
2. Keep the diff focused; no drive-by reformatting.
3. Describe what you verified (commands and their output), not only what you changed. That is the whole point of this project.
4. No private data in docs, fixtures or screenshots: no names, tokens, phone numbers or `/Users/<name>` paths.

## Reporting bugs

Open an issue with the bug template. Include `python3 --version`, your OS, the terminal backend (cmux, tmux, herdr or none), the agent CLI and version, and the relevant lines from the lane's event log.

Security problems: see [SECURITY.md](SECURITY.md); please don't open a public issue.
