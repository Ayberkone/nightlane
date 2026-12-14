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

Knobs: `[suite] slots` / NIGHTLANE_SUITE_SLOTS = how many at once (default max(1, cpu count // 6); 0 or off = no
cap); NIGHTLANE_SUITE_SLOTS_DIR = the folder (the test suite points it into its sandbox)."""
import fcntl
import json
import os
import sys
import time

from nightlane import config

POLL_SECS = 5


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


def _stderr(msg):
    print(f'nightlane: {msg}', file=sys.stderr, flush=True)


class Slot:
    """`with Slot('lane x: Verify-all'):` waits for a free slot, holds it for the block, then frees it.
    say(msg) hears every change in the wait (default: stderr, which is the lane log for the gate); sleep and poll
    are for tests."""

    def __init__(self, label='', say=None, sleep=None, poll=POLL_SECS, n=None, where=None):
        self.label, self.say = label, say or _stderr
        self.sleep, self.poll = sleep or time.sleep, poll
        self.n = limit() if n is None else n
        self.dir = where or slot_dir()
        self.fh = None
        self.waited = 0.0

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
            json.dump({'pid': os.getpid(), 'label': self.label, 'since': int(time.time())}, fh)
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
        try:
            with open(tmp, 'w') as f:
                json.dump({'pid': os.getpid(), 'label': self.label, 'since': int(time.time())}, f)
            os.replace(tmp, ticket)
        except OSError as e:  # same: a read-only slot folder must not stop the run
            self.say(f'cannot queue for a test slot ({e}); running without waiting')
            return self
        mine = os.path.basename(ticket)
        t0, last = time.monotonic(), None
        try:
            while True:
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
