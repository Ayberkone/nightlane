"""Machine-wide test slots: at most a few full test suites run at once on this machine.

13 Dec 00:03: seven full suites ran at the same time (four lanes' agents plus nightlane's own baselines and gates),
load average 463 on 14 cores; every run took 35+ minutes and timing tests failed from load alone. Every full
Verify-all that nightlane runs (the start baseline, the tick gate's whole-suite check, the final run, `land`'s
check) and `nightlane verify --suite` (what the lane prompt tells the agent to use) takes a slot first.

A slot is an flock on one of N files in one folder for the whole machine, ~/.nightlane/slots/suite (not under a
state dir: lanes with different state dirs still share the CPU). The OS drops the lock when its holder dies, so a
killed run never keeps a slot. Waiters queue first come, first served: each writes a ticket file and takes a free
slot only when no older live ticket is left. While it waits it says so once per change:
"waiting for a test slot, 2 ahead (2 of 2 running)".

A ticket also says whose run it is, so `nightlane status`, `status --all` and the dashboard can say "waiting for a test
slot" on that lane (lane_wait): `lane` (the tab's lane id, as core.surface() reads it: the start baseline and the tick
gate run in a temporary checkout from the lane's tab), `cwd` (the run folder, which places a run that names no tab:
`nightlane verify --suite` from a plain shell in the lane's worktree) and, for `nightlane land`'s check, `branch` (the
landed lane's branch). `kind: 'baseline'` marks the start baseline: a detached background run, no part of the agent's
reply, so the supervisor's watchers ignore its wait
(lane_wait(reply=True)) while status still says it.

`python3 -m nightlane.slots --label 'release 1.2.3' [--kind release] [--log FILE] -- <cmd>` runs a command inside a
slot and exits with its exit code (main): scripts/release.sh runs the release's full suite this way, so a release cut
during a night of lanes queues like the lanes' suites. Its ticket names no lane (`lane: ''`, kind `release`): run
from a manager's tab, it is no wait of that tab, and its folder (the release worktree, beside the repo) is in no
lane's worktree. --log sends the command's output to FILE, so the wait lines still reach the terminal.

Knobs: `[suite] slots` / NIGHTLANE_SUITE_SLOTS = how many at once (default max(1, cpu count // 6); 0 or off = no
cap); NIGHTLANE_SUITE_SLOTS_DIR = the folder (the test suite points it into its sandbox)."""
import argparse
import fcntl
import json
import os
import signal
import subprocess
import sys
import time

from nightlane import config

POLL_SECS = 5
DETACHED = ('baseline',)  # ticket kinds that run apart from the agent's reply: their wait keeps nothing of it busy


def limit():
    """How many full suites may run at once; None = no cap."""
    v = str(config.get('NIGHTLANE_SUITE_SLOTS') or '').strip().lower()
    if v in ('0', 'off', 'no', 'false', 'none', 'unlimited'):
        return None
    try:
        n = int(v)
        if n >= 1:
            return n
    except ValueError:
        pass
    return max(1, (os.cpu_count() or 1) // 6)


def slot_dir():
    return os.path.expanduser(config.get('NIGHTLANE_SUITE_SLOTS_DIR') or os.path.join(config.home(), 'slots', 'suite'))


def _alive(pid):
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OSError, ValueError, TypeError):
        return False
    return True


def _read(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def waiters(d):
    """[(ticket file name, its record)] of live waiters, oldest first. A dead waiter's ticket is removed."""
    out = []
    try:
        names = sorted(n for n in os.listdir(d) if n.startswith('wait-') and n.endswith('.json'))
    except OSError:
        return out
    for n in names:
        rec = _read(os.path.join(d, n))
        if rec is None:  # being written; it counts once it is there
            continue
        if not _alive(rec.get('pid')):
            try:
                os.remove(os.path.join(d, n))
            except OSError:
                pass
            continue
        out.append((n, rec))
    return out


def running(d, n):
    """How many of the n slots a live process holds now (from what each holder wrote into its slot file)."""
    busy = 0
    for i in range(n):
        rec = _read(os.path.join(d, f'slot-{i}.lock'))
        if rec and _alive(rec.get('pid')):
            busy += 1
    return busy


def holds(pid, d=None):
    """True when live process `pid` holds one of the test slots in folder `d` now (whatever the count is set to)."""
    d = d or slot_dir()
    try:
        names = [n for n in os.listdir(d) if n.startswith('slot-') and n.endswith('.lock')]
    except OSError:
        return False
    for n in names:
        rec = _read(os.path.join(d, n))
        if isinstance(rec, dict) and rec.get('pid') == pid and _alive(pid):
            return True
    return False


def pids(d=None):
    """{pid (str): (label, 'waiting' | 'running')} of the live processes waiting for or holding a test slot in
    folder `d` (the supervisor's manager-command sign: a release waiting for a slot gains no CPU but is busy)."""
    d = d or slot_dir()
    out = {str(rec.get('pid')): (rec.get('label') or '', 'waiting') for _n, rec in waiters(d)}
    try:
        names = sorted(n for n in os.listdir(d) if n.startswith('slot-') and n.endswith('.lock'))
    except OSError:
        return out
    for n in names:
        rec = _read(os.path.join(d, n))
        if isinstance(rec, dict) and _alive(rec.get('pid')):
            out[str(rec.get('pid'))] = (rec.get('label') or '', 'running')
    return out


def _stderr(msg):
    print(f'nightlane: {msg}', file=sys.stderr, flush=True)


def _this_lane():
    try:
        from nightlane import core
        return core.surface()
    except Exception:  # a ticket without a lane id still queues
        return ''


def owns(s, st, rec):
    """True when waiter ticket `rec` is a run of lane `s` (state `st`): a land check of that lane (by the lane id
    land found, else by its branch), or, while the lane is live or held, its tab queued it, or (a ticket that names
    no lane: a run from a plain shell) its run folder is inside the lane's worktree (or its checkout). An older
    ticket without these keys belongs to no lane."""
    if not isinstance(rec, dict) or not isinstance(st, dict):
        return False
    if rec.get('branch'):  # land: the landed lane is finished, and an older lane may have had its branch
        return rec['lane'] == s if rec.get('lane') else rec['branch'] == st.get('branch')
    from nightlane import core
    if st.get('status') not in core.LIVE + core.HELD:
        return False  # a finished lane's tab and folder may now run a later lane's work
    if rec.get('lane'):  # the tab that queued it names its lane: that lane's run, nobody else's (R10: a manager's
        return rec['lane'] == s  # suite in the main checkout is no wait of a lane working there without a worktree)
    root, cwd = st.get('worktree') or st.get('repo'), rec.get('cwd')
    if not (isinstance(root, str) and root and isinstance(cwd, str) and cwd):
        return False
    root, cwd = os.path.realpath(root), os.path.realpath(cwd)
    return cwd == root or cwd.startswith(root.rstrip(os.sep) + os.sep)


def lane_holders(s, st, d=None):
    """[pid] of the live processes that hold a test slot now for a run of lane `s` (state `st`) that is part of its
    reply (its `nightlane verify --suite`, the tick gate): not the DETACHED start baseline, not a land check. The
    supervisor counts their CPU as the reply's wherever they sit in the process table. 20 Dec: a lane started its suite
    as `( nightlane verify … --suite … ) &` from a tool call; the subshell outlived the call and went under launchd, out
    of the tab's process tree, and the 30-min long-reply alert fired 28 min into a healthy run."""
    d = d or slot_dir()
    try:
        names = sorted(n for n in os.listdir(d) if n.startswith('slot-') and n.endswith('.lock'))
    except OSError:
        return []
    out = []
    for n in names:
        rec = _read(os.path.join(d, n))
        if not isinstance(rec, dict) or rec.get('branch') or rec.get('kind') in DETACHED:
            continue
        pid = rec.get('pid')
        if isinstance(pid, int) and not isinstance(pid, bool) and _alive(pid) and owns(s, st, rec):
            out.append(pid)
    return out


def lane_land(s, st, d=None, ws=None):
    """`nightlane land`'s check of lane `s` (state `st`) running now: ('checking', branch) while a live process holds a
    test slot for it, ('waiting for a test slot', branch) while its ticket queues, else None. A land names the landed
    branch (owns); a slot file or ticket left by a dead pid is no land. 18 Dec: a manager was nudged "nothing has run
    for 376 min" while two lands of its lanes were checking."""
    d = d or slot_dir()
    try:
        names = sorted(n for n in os.listdir(d) if n.startswith('slot-') and n.endswith('.lock'))
    except OSError:
        return None
    for n in names:
        rec = _read(os.path.join(d, n))
        if isinstance(rec, dict) and rec.get('branch') and _alive(rec.get('pid')) and owns(s, st, rec):
            return 'checking', str(rec['branch'])
    for _, rec in (waiters(d) if ws is None else ws):
        if rec.get('branch') and owns(s, st, rec):
            return 'waiting for a test slot', str(rec['branch'])
    return None


def lane_wait(s, st, at=None, ws=None, d=None, reply=False):
    """{ahead, running, n, since, min, label, kind, pid} for lane `s`'s run that waits for a test slot now, or None: its
    oldest run that is part of the agent's reply, else (unless reply=True, the watchers' case) its oldest DETACHED
    one such as the start baseline. `ws` = waiters(d) when the caller looks at many lanes."""
    d = d or slot_dir()
    ws = waiters(d) if ws is None else ws
    found = None
    for i, (_, rec) in enumerate(ws):
        if not owns(s, st, rec):
            continue
        if rec.get('kind') not in DETACHED:
            found = (i, rec)
            break
        if found is None and not reply:
            found = (i, rec)
    if found is None:
        return None
    i, rec = found
    n = limit() or 1
    since = rec.get('since') if isinstance(rec.get('since'), (int, float)) else None
    at = time.time() if at is None else at
    return {'ahead': i, 'running': running(d, n), 'n': n, 'since': since,
            'min': max(0, int((at - since) // 60)) if since else 0, 'label': str(rec.get('label') or ''),
            'kind': str(rec.get('kind') or ''), 'pid': rec.get('pid')}


class Slot:
    """`with Slot('lane x: Verify-all'):` waits for a free slot, holds it for the block, then frees it.
    say(msg) hears every change in the wait (default: stderr, which is the lane log for the gate); sleep and poll
    are for tests. lane (default: this tab's lane id; '' for none), cwd (default: here), branch and kind (e.g.
    'baseline', DETACHED) go into the waiter's ticket, so the wait shows on that lane (owns)."""

    def __init__(self, label='', say=None, sleep=None, poll=POLL_SECS, n=None, where=None, lane=None, cwd=None,
                 branch=None, kind=None):
        self.label, self.say = label, say or _stderr
        self.lane = _this_lane() if lane is None else lane
        self.cwd, self.branch, self.kind = cwd, branch, kind
        self.sleep, self.poll = sleep or time.sleep, poll
        self.auto = n is None  # the configured count, read again while waiting: a raised cap frees a waiter now
        self.n = limit() if n is None else n
        self.dir = where or slot_dir()
        self.fh = None
        self.waited = 0.0

    def _rec(self):
        """What a waiter ticket and a held slot file say: pid, label, since, lane, cwd, and branch / kind when set."""
        try:
            here = os.path.abspath(self.cwd or os.getcwd())
        except OSError:  # the folder is gone: the run still queues, it just shows on no lane by folder
            here = ''
        rec = {'pid': os.getpid(), 'label': self.label, 'since': int(time.time()), 'lane': self.lane or '',
               'cwd': here}
        if self.branch:
            rec['branch'] = self.branch
        if self.kind:
            rec['kind'] = self.kind
        return rec

    def _take(self):
        for i in range(self.n):
            path = os.path.join(self.dir, f'slot-{i}.lock')
            try:
                fh = open(path, 'a+')
            except OSError:
                continue
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                fh.close()
                continue
            fh.seek(0)
            fh.truncate()
            json.dump(self._rec(), fh)  # whose run holds it: a land's slot keeps its lane's repo busy (lane_land)
            fh.flush()
            return fh
        return None

    def __enter__(self):
        if not self.n:
            return self
        try:
            os.makedirs(self.dir, exist_ok=True)
        except OSError as e:  # a cap that can't work must not stop the tests themselves
            self.say(f'no test slot folder ({e}); running without waiting')
            return self
        ticket = os.path.join(self.dir, f'wait-{time.time_ns():020d}-{os.getpid()}.json')
        tmp = ticket[:-5] + '.tmp'
        rec = self._rec()
        try:
            with open(tmp, 'w') as f:
                json.dump(rec, f)
            os.replace(tmp, ticket)
        except OSError as e:  # same: a read-only slot folder must not stop the run
            self.say(f'cannot queue for a test slot ({e}); running without waiting')
            return self
        mine = os.path.basename(ticket)
        t0, last = time.monotonic(), None
        try:
            while True:
                if self.auto:  # 17 Dec: slots raised 2 → 4 at night; waiters kept the 2 they started with
                    self.n = limit() or self.n
                ahead = [n for n, _ in waiters(self.dir) if n < mine]
                if not ahead:
                    self.fh = self._take()
                    if self.fh:
                        break
                msg = (f'waiting for a test slot, {len(ahead)} ahead '
                       f'({running(self.dir, self.n)} of {self.n} running)')
                if msg != last:
                    self.say(msg)
                    last = msg
                self.sleep(self.poll)
        finally:
            try:
                os.remove(ticket)
            except OSError:
                pass
        self.waited = time.monotonic() - t0
        if last:
            self.say(f'got a test slot after {int(self.waited)} s')
        return self

    def __exit__(self, *exc):
        if self.fh:
            try:
                self.fh.seek(0)
                self.fh.truncate()
                self.fh.flush()
                fcntl.flock(self.fh, fcntl.LOCK_UN)
            finally:
                self.fh.close()
                self.fh = None
        return False


USAGE = "python3 -m nightlane.slots --label LABEL [--kind KIND] [--log FILE] -- CMD [ARG ...]"


def _end(child, grace=10):
    """Stop the command (SIGTERM, then SIGKILL after `grace` s) and wait for it, so its slot frees with it. A second
    Ctrl-C or SIGTERM meanwhile does not cut this short: it goes straight to SIGKILL and still waits."""
    if child.poll() is not None:
        return
    try:
        child.terminate()
        child.wait(timeout=grace)
        return
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        pass
    except OSError:
        return
    while True:
        try:
            child.kill()
            child.wait()
            return
        except KeyboardInterrupt:  # yet another signal: the command must still be gone before the slot frees
            continue
        except OSError:
            return


def main(argv=None, sleep=None):
    """`python3 -m nightlane.slots --label L -- cmd ...`: wait for a test slot, run cmd while holding it, exit with
    cmd's exit code (128+signal when a signal killed it). Slots off or an unusable slot folder runs cmd at once (Slot).
    Ctrl-C or SIGTERM, while waiting or running, ends cmd and frees the slot (exit 130 / 143). No command is a usage
    error (exit 2)."""
    argv = sys.argv[1:] if argv is None else list(argv)
    cmd = []
    if '--' in argv:
        i = argv.index('--')
        argv, cmd = argv[:i], argv[i + 1:]
    ap = argparse.ArgumentParser(prog='python3 -m nightlane.slots', usage=USAGE, allow_abbrev=False,
                                 description='Run a command inside a machine-wide test slot.')
    ap.add_argument('--label', default='', help='what the held slot and the ticket say, e.g. "release 1.2.3"')
    ap.add_argument('--kind', default='release', help='the ticket kind (default: release)')
    ap.add_argument('--log', default=None, help="write the command's stdout and stderr to this file")
    args = ap.parse_args(argv)  # an unknown option exits 2 with the usage
    if not cmd:
        ap.error('no command after --')  # exit 2
    out = None
    if args.log:
        try:
            out = open(args.log, 'w')
        except OSError as e:
            ap.exit(2, f'nightlane: cannot write {args.log}: {e}\n')

    got = []  # the SIGTERMs that asked this run to end

    def term(signum, _frame):
        got.append(signum)
        raise KeyboardInterrupt  # SIGTERM: the same clean end as Ctrl-C (it can be lost: see below)
    old = signal.signal(signal.SIGTERM, term) if sleep is None else None  # main thread only; tests call in-process
    code = 0
    try:
        with Slot(args.label, sleep=sleep, lane='', kind=args.kind or None):
            if got:  # a SIGTERM while waiting for the slot whose raise Python dropped (it does, inside a weakref
                raise KeyboardInterrupt  # callback or a __del__): the command still never starts
            child = subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT if out else None)
            try:
                code = child.wait()
                if code < 0:  # killed by a signal: the shell's 128+signal (137 for KILL), not sys.exit(-9) = 247
                    code = 128 - code
            except KeyboardInterrupt:  # end the command while the slot is still held: no other suite may start
                _end(child)            # beside it (the slot frees on leaving the `with`, after this)
                raise
    except KeyboardInterrupt:
        code = 128 + int(got[-1] if got else signal.SIGINT)
    except OSError as e:  # the command is not there
        _stderr(f'cannot run {cmd[0]}: {e}')
        code = 127
    finally:
        if old is not None:
            signal.signal(signal.SIGTERM, old)
        if out:
            out.close()
    return code


if __name__ == '__main__':
    sys.exit(main())
