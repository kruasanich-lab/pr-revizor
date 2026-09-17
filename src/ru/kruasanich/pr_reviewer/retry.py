"""Repeating calls that failed for a passing reason: rate limits and network glitches."""

from __future__ import annotations

import time
from collections.abc import Callable


def with_retries[T](
    action: Callable[[], T],
    retryable: type[Exception] | tuple[type[Exception], ...],
    attempts: int,
    delay: float,
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    """Run ``action``, repeating it after ``delay`` while it raises ``retryable``; the last failure is raised."""
    for attempt in range(1, attempts + 1):
        try:
            return action()
        except retryable:
            if attempt == attempts:
                raise
            sleep(delay)
    raise AssertionError("unreachable: the loop either returns or raises")
