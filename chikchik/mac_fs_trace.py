"""Opt-in timing markers for the macOS fullscreen experiment."""
import os
import sys
import time
from collections import deque
from contextlib import contextmanager

TRACE = sys.platform == "darwin" and os.environ.get("QTC_MAC_FS_TRACE") == "1"
STAGED = os.environ.get("QTC_MAC_FS_STAGED") == "1"
BATCH = not STAGED and os.environ.get("QTC_MAC_FS_BATCH") == "1"
TWO_PHASE = os.environ.get("QTC_MAC_FS_TWO_PHASE", "")
EXP4 = os.environ.get("QTC_MAC_FS_EXP4", "")
DIRECT = os.environ.get("QTC_MAC_FS_DIRECT", "") == "1"
loop_probe_until = 0.0
_events = deque(maxlen=8192)


def mark(event, *details):
    if TRACE:
        _events.append((time.perf_counter(), event, details))


@contextmanager
def span(event):
    mark(event + ".begin")
    try:
        yield
    finally:
        mark(event + ".end")


def dump(since):
    if TRACE:
        lines = [f"{(ts - since) * 1000:9.2f} ms {event} {details}\n"
                 for ts, event, details in tuple(_events) if ts >= since - 0.25]
        sys.stderr.write(f"\nmac fullscreen staged={STAGED} batch={BATCH} two_phase={TWO_PHASE or '-'} direct={DIRECT} exp4={EXP4 or '-'}\n" + "".join(lines))
        sys.stderr.flush()
