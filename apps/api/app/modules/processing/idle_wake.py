"""Coalesce queue wake hints after an empty claim without delaying busy work.

Notifications are hints, not durable work. Always preserve the existing
bounded poll timeout and interruptible shutdown. In particular, a stream of
NOTIFY events must not bypass the configured minimum idle interval.
"""
from __future__ import annotations

from threading import Event


def wait_after_empty_claim(
    shutdown: Event,
    wake: Event,
    *,
    delay_seconds: float,
    minimum_seconds: float,
) -> None:
    """Wait once; an early hint is consumed only after the idle floor.

    A caller must set both events on shutdown, as WorkerRuntime already does.
    A later hint still wakes the worker promptly; the total requested timeout
    is never increased. The following iteration performs the authoritative
    database claim even if a hint arrives just before clear().
    """
    if delay_seconds < 0 or minimum_seconds < 0:
        raise ValueError("idle wait intervals must be nonnegative")
    floor = min(delay_seconds, minimum_seconds)
    if shutdown.wait(floor):
        return
    remaining = delay_seconds - floor
    if remaining > 0:
        wake.wait(remaining)
    wake.clear()
