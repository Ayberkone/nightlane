#!/usr/bin/env python3
"""Run the whole test suite in N parallel shards and report one exit code.

    python3 scripts/test_parallel.py [--jobs N] [--times FILE] [--logs DIR]

The modules under tests/ are split into N shards of about equal expected time
(longest first onto the least loaded shard). Expected times come from earlier
runs of this script (kept in --times, default ~/.cache/nightlane/test-times.json);
a module with no recorded time is weighed by its file size. Each shard runs
scripts/test_times.py in its own process, so each gets its own sandbox
(tests/_fsutil.py makes one temp state dir per process) and its own log.
Exit 0 only when every shard passed. Verify-all itself stays the plain
`python3 -m unittest discover -s tests -p 'test_*.py'`; this is a faster local run.

Jobs default: $NIGHTLANE_TEST_JOBS, else max(2, min(4, ncpu // 4)).
"""

import argparse
import glob
import json
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS = os.path.join(ROOT, "tests")
DEFAULT_TIMES = os.path.join(os.path.expanduser("~"), ".cache", "nightlane", "test-times.json")


def default_jobs(env=None, ncpu=None):
    env = os.environ if env is None else env
    try:
        n = int(env.get("NIGHTLANE_TEST_JOBS", ""))
        if n >= 1:
            return n
    except ValueError:
        pass
    ncpu = ncpu if ncpu is not None else (os.cpu_count() or 4)
    return max(2, min(4, ncpu // 4))


def modules(tests_dir=TESTS):
    """{module name: file size} for every tests/test_*.py, as discovery finds them."""
    out = {}
    for path in glob.glob(os.path.join(tests_dir, "test_*.py")):
        out[os.path.basename(path)[:-3]] = os.path.getsize(path)
    return out


def weights(mods, known):
    """Expected seconds per module: a recorded time, else its size scaled by the recorded seconds per byte."""
    rec = {m: known[m] for m in mods if isinstance(known.get(m), (int, float))}
    rec_bytes = sum(mods[m] for m in rec)
    per_byte = (sum(rec.values()) / rec_bytes) if rec and rec_bytes else 1e-3
    return {m: rec.get(m, mods[m] * per_byte) for m in mods}


def split(w, jobs):
    """Longest first onto the least loaded shard. Returns a list of module lists (no empty shards)."""
    jobs = max(1, min(jobs, len(w))) if w else 1
    shards = [[] for _ in range(jobs)]
    load = [0.0] * jobs
    for m in sorted(w, key=lambda k: (-w[k], k)):
        i = load.index(min(load))
        shards[i].append(m)
        load[i] += w[m]
    return [sorted(s) for s in shards if s]


def shard_cmd(mods, json_path):
    return [sys.executable, os.path.join(ROOT, "scripts", "test_times.py"), "--top", "0", "--json", json_path] + mods


def run(shards, logs, cmd=shard_cmd, out=sys.stdout):
    """Start every shard at once, wait for all. Returns [(rc, json data or None, log path)]."""
    procs = []
    for i, mods in enumerate(shards, 1):
        log = os.path.join(logs, "shard-%d.log" % i)
        jpath = os.path.join(logs, "shard-%d.json" % i)
        fh = open(log, "w")
        procs.append((subprocess.Popen(cmd(mods, jpath), cwd=ROOT, stdout=fh, stderr=subprocess.STDOUT), fh, log, jpath))
    out.write("%d shards started (logs in %s)\n" % (len(procs), logs))
    out.flush()
    res = []
    for p, fh, log, jpath in procs:
        rc = p.wait()
        fh.close()
        data = None
        try:
            with open(jpath) as f:
                data = json.load(f)
        except (OSError, ValueError):
            pass
        res.append((rc, data, log))
    return res


def module_times(data):
    per = {}
    for tid, charged, _inside in (data or {}).get("times", []):
        mod = tid.split(".", 1)[0]
        per[mod] = per.get(mod, 0.0) + charged
    return per


def load_times(path):
    try:
        with open(path) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_times(path, known):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(known, f, indent=0, sort_keys=True)
    os.replace(tmp, path)


def failure_lines(log, limit=20):
    try:
        with open(log, errors="replace") as f:
            lines = [ln.rstrip("\n") for ln in f if ln.startswith(("FAIL:", "ERROR:"))]
    except OSError:
        return []
    return lines[:limit]


def main(argv=None, cmd=shard_cmd, out=sys.stdout):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--jobs", type=int, default=None)
    ap.add_argument("--times", default=DEFAULT_TIMES, help="recorded module times (read and updated)")
    ap.add_argument("--logs", default=None, help="folder for shard logs (default: a new temp folder)")
    ap.add_argument("--tests", default=TESTS, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    mods = modules(args.tests)
    if not mods:
        out.write("no test modules found in %s\n" % args.tests)
        return 1
    known = load_times(args.times)
    shards = split(weights(mods, known), args.jobs or default_jobs())
    logs = args.logs or tempfile.mkdtemp(prefix="nightlane-shards-")
    os.makedirs(logs, exist_ok=True)

    t0 = time.monotonic()
    res = run(shards, logs, cmd=cmd, out=out)
    wall = time.monotonic() - t0

    total, ok = 0, True
    for i, (rc, data, log) in enumerate(res, 1):
        n = (data or {}).get("tests", 0)
        total += n
        passed = rc == 0 and data is not None
        ok = ok and passed
        out.write("shard %d: %d modules, %d tests, %.0f s, %s\n"
                  % (i, len(shards[i - 1]), n, (data or {}).get("total", 0.0), "OK" if passed else "FAILED (exit %d)" % rc))
        if not passed:
            for ln in failure_lines(log) or ["  (no FAIL/ERROR lines; see %s)" % log]:
                out.write("  %s\n" % ln)
        known.update(module_times(data))
    try:
        save_times(args.times, known)
    except OSError:
        pass
    out.write("%d tests in %d shards, %.0f s wall: %s\n" % (total, len(res), wall, "OK" if ok else "FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
