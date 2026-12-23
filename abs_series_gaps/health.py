"""Liveness file for container health checks.

The loop touches CONFIG_DIR/.alive at start, before every series it checks and
before every hour of waiting. `--health` fails once the file is older than
MAX_AGE, so a hung or dead loop shows as unhealthy instead of just "running".
"""

import time
from pathlib import Path

NAME = ".alive"
# One hour of waiting between touches, plus room for a slow series or ABS fetch.
MAX_AGE = 2 * 3600
# How far ahead of the clock the file may be (small corrections).
MAX_AHEAD = 300


def touch(directory):
    """Mark the loop alive. A failed write is left to the health check to report."""
    path = Path(directory) / NAME
    try:
        path.touch()
    except OSError:
        pass


def check(directory, clock=time.time):
    """(exit code, message): 0 if the file was touched within MAX_AGE, else 1."""
    path = Path(directory) / NAME
    try:
        age = clock() - path.stat().st_mtime
    except OSError:
        return 1, f"unhealthy: {path} not found (not started yet, or CONFIG_DIR not writable)"
    if age < -MAX_AHEAD:
        # The clock went back: until it catches up, a dead loop would look healthy. A live one
        # touches the file again within the hour.
        return 1, f"unhealthy: {path} is {-age / 3600:.1f} hours ahead of the clock"
    if age > MAX_AGE:
        return 1, f"unhealthy: no sign of life for {age / 3600:.1f} hours (limit {MAX_AGE // 3600})"
    return 0, f"healthy: alive {max(age, 0) / 60:.0f} min ago"
