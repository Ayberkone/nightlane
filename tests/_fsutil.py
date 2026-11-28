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


# --- v3 U40: suite speed guard -------------------------------------------------------------------------------
# A test over NIGHTLANE_TEST_TIME_LIMIT seconds (default 60; 0 = off, for slow machines) fails with its name, so a
# real-clock wait (the 45-minute limit fallback that hid as "machine load" for a week, U39) can't pass silently.
# While a test runs past the limit, faulthandler dumps every thread's stack to stderr once, to show where it waits.
# Installed on import; every suite run imports this module (test_speed_u40 does, among ~25 others).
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


def _guarded_run(self, result=None):
    limit = time_limit()
    if limit <= 0 or result is None:
        return _ORIG_RUN(self, result)
    t0 = time.monotonic()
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
        took = time.monotonic() - t0
        if took > limit:
            msg = (f'{self.id()} took {took:.1f}s, over the {limit:g}s test time limit: a real-clock wait? '
                   f'Inject the clock, or set NIGHTLANE_TEST_TIME_LIMIT=0 on a slow machine.')
            result.addFailure(self, (AssertionError, AssertionError(msg), None))


if not getattr(unittest.TestCase.run, '_nightlane_guard', False):
    _ORIG_RUN = unittest.TestCase.run
    _guarded_run._nightlane_guard = True
    unittest.TestCase.run = _guarded_run
else:  # imported twice under two names (tests/ on sys.path and as a package): keep the first wrapper
    _ORIG_RUN = unittest.TestCase.run._nightlane_orig
_guarded_run._nightlane_orig = _ORIG_RUN
