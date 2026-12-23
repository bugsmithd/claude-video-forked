#!/usr/bin/env python3
"""One shared turnstile per service, so parallel sessions stay under its limits.

State is one small JSON file per service: `next_at` (the next free slot) and
`blocked_until` (set when the service answered "too many requests"). The lock is
held only while that file is read and written, never across a request or a
sleep, so a long download in one session does not stall the others.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

try:
    import fcntl
except ImportError:  # native Windows
    fcntl = None
    import msvcrt

DEFAULT_MAX_WAIT = 900.0


class RateLimited(SystemExit):
    """The service asked for a pause longer than this run is willing to wait."""


def _state_dir() -> Path:
    override = os.environ.get("WATCH_STATE_DIR")
    base = Path(override).expanduser() if override else Path.home() / ".cache" / "watch" / "gate"
    try:
        base.mkdir(parents=True, exist_ok=True)
        if os.access(base, os.W_OK):
            return base
    except OSError:
        pass
    # A home folder that cannot be written, such as in a sandbox, must not stop the run.
    base = Path(tempfile.gettempdir()) / "watch-gate"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _lock(fh) -> None:
    """Hold the state file until it is closed; closing it lets the lock go."""
    if fcntl is not None:
        fcntl.flock(fh, fcntl.LOCK_EX)
        return
    give_up = time.time() + 10
    while time.time() < give_up:  # a drive without locking goes on unlocked, not forever
        # The locked byte sits far past the data, so it never gets in the way of it.
        os.lseek(fh.fileno(), 1 << 30, os.SEEK_SET)
        try:
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            return
        except OSError:
            time.sleep(0.05)


@contextlib.contextmanager
def _state(service: str):
    name = re.sub(r"[^A-Za-z0-9._-]", "_", service)
    with open(_state_dir() / f"{name}.json", "a+", encoding="utf-8") as fh:
        _lock(fh)
        fh.seek(0)
        try:
            data = json.loads(fh.read() or "{}")
        except json.JSONDecodeError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        yield data
        fh.seek(0)
        fh.truncate()
        json.dump(data, fh)


def wait(service: str, spacing: float, max_wait: float = DEFAULT_MAX_WAIT) -> None:
    """Block until this caller may send one request, or raise RateLimited."""
    deadline = time.time() + max_wait
    while True:
        now = time.time()
        with _state(service) as data:
            ready = max(float(data.get("next_at", 0)), float(data.get("blocked_until", 0)))
            if ready <= now:
                data["next_at"] = now + spacing
                return
        if ready > deadline:
            clear = time.strftime("%H:%M:%S", time.localtime(ready))
            raise RateLimited(
                f"{service} is rate limited until {clear}; run the same command again after that")
        if ready - now > 5:
            print(f"[watch] {service}: waiting {ready - now:.0f}s for a free slot", file=sys.stderr)
        time.sleep(min(ready - now, 30.0) + 0.01)


def block(service: str, seconds: float) -> None:
    """Record that the service asked everyone to stop for `seconds`."""
    with _state(service) as data:
        data["blocked_until"] = max(float(data.get("blocked_until", 0)), time.time() + seconds)
